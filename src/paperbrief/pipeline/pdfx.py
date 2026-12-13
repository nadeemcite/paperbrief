"""PDF checks and text extraction with page and section structure.

No OCR: a PDF that is only pictures of pages is rejected with a clear message. Text is read per
page in reading order (two-column pages are handled), running headers and footers are removed,
headings are found from font size, weight and numbering, and figure and table captions are
collected. Only text is kept. The PDF file itself is deleted by the caller after extraction.
"""

from __future__ import annotations

import re
import statistics
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PDF_MAGIC = b"%PDF-"
MIN_CHARS_PER_PAGE = 100  # below this a page counts as having no readable text
SCAN_MESSAGE = (
    "This PDF looks like a scan (pictures of pages) and has no text we can read. "
    "Paperbrief cannot read scans yet. Please upload a PDF with selectable text."
)


class PdfError(Exception):
    """A PDF we cannot use. `str(exc)` is plain words and safe to show to the user."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass
class Heading:
    ordinal: int
    level: int
    text: str
    page_no: int
    offset: int  # character offset of the heading inside its page text


@dataclass
class Caption:
    kind: str  # figure | table
    label: str  # "Figure 2"
    text: str
    page_no: int
    offset: int


@dataclass
class Extraction:
    pages: list[str]
    headings: list[Heading] = field(default_factory=list)
    captions: list[Caption] = field(default_factory=list)
    title: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def page_count(self) -> int:
        return len(self.pages)


@dataclass
class _Line:
    text: str
    size: float
    bold: bool
    top: float
    bottom: float
    x0: float
    x1: float
    page_no: int
    column: int = 0  # 0 full width, 1 left, 2 right


# --------------------------------------------------------------------------- validation


def check_pdf_header(data: bytes) -> None:
    if not data.startswith(PDF_MAGIC):
        raise PdfError("not_pdf", "That file is not a PDF. Please choose a .pdf file.")


def _open(path: Path):
    import pdfplumber
    from pdfminer.pdfdocument import PDFPasswordIncorrect

    try:
        return pdfplumber.open(path)
    except PDFPasswordIncorrect as exc:
        raise PdfError(
            "encrypted", "This PDF is password protected. Please remove the password and try again."
        ) from exc
    except Exception as exc:
        raise PdfError(
            "unreadable", "We could not read that PDF. It may be damaged. Please try another copy."
        ) from exc


def quick_check(path: Path, *, max_pages: int) -> int:
    """Cheap checks used before a paper is accepted (so a bad file never uses the daily
    allowance): real PDF, page limit, and not a scan. Returns the page count."""
    with path.open("rb") as fh:
        check_pdf_header(fh.read(8))
    with _open(path) as pdf:
        count = len(pdf.pages)
        if count == 0:
            raise PdfError("unreadable", "That PDF has no pages.")
        if count > max_pages:
            raise PdfError(
                "too_many_pages",
                f"That PDF has {count} pages. The limit is {max_pages} pages for now.",
            )
        picks = sorted({0, count // 4, count // 2, (3 * count) // 4, count - 1})
        try:
            with_text = sum(
                1
                for i in picks
                if len((pdf.pages[i].extract_text() or "").strip()) >= MIN_CHARS_PER_PAGE
            )
        except Exception as exc:
            raise PdfError("unreadable", "We could not read that PDF. It may be damaged.") from exc
        if with_text == 0:
            raise PdfError("scanned", SCAN_MESSAGE)
    return count


# --------------------------------------------------------------------------- text helpers

_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_NUMBERED = re.compile(r"^((?:\d{1,2}(?:\.\d{1,2}){0,3})|[IVX]{1,4}|[A-Z])[.)]?\s+\S")
_SECTION_NAMES = re.compile(
    r"^(?:(?:\d{1,2}(?:\.\d{1,2}){0,2}|[IVX]{1,4})[.)]?\s+)?"
    r"(abstract|summary|introduction|background|related work|methods?|materials and methods|"
    r"methodology|experiments?|results|results and discussion|discussion|conclusions?|"
    r"limitations|references|bibliography|acknowledg(?:e)?ments?|appendix(?:\s+[a-z0-9])?.*|"
    r"author contributions|funding|supporting information|data availability.*)$",
    re.IGNORECASE,
)
_CAPTION = re.compile(r"^(figure|fig\.|table)\s*([0-9]+[a-z]?|[ivx]+|s[0-9]+)\s*[.:|]\s*\S", re.I)
_REFERENCE_HEADINGS = re.compile(
    r"^(?:\d+[.)]?\s+)?(references|bibliography|works cited|literature cited)$", re.I
)


def clean_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = _CTRL.sub("", text)
    return text.replace("­", "").replace("​", "")


def is_reference_heading(text: str) -> bool:
    return bool(_REFERENCE_HEADINGS.match(text.strip()))


def _bold(fontname: str | None) -> bool:
    name = (fontname or "").lower()
    return any(k in name for k in ("bold", "black", "heavy", "semibold", "demi")) or name.endswith(
        "-bd"
    )


# ----------------------------------------------------------------------- page to lines


def _cluster(words: list[dict], tol_factor: float = 0.45) -> list[list[dict]]:
    """Group words into lines by vertical position."""
    if not words:
        return []
    sizes = [w["size"] for w in words]
    tol = max(1.5, tol_factor * statistics.median(sizes))
    ordered = sorted(words, key=lambda w: ((w["top"] + w["bottom"]) / 2, w["x0"]))
    lines: list[list[dict]] = []
    centers: list[float] = []
    for w in ordered:
        mid = (w["top"] + w["bottom"]) / 2
        if lines and abs(mid - centers[-1]) <= tol:
            lines[-1].append(w)
            centers[-1] = (centers[-1] * (len(lines[-1]) - 1) + mid) / len(lines[-1])
        else:
            lines.append([w])
            centers.append(mid)
    return [sorted(line, key=lambda w: w["x0"]) for line in lines]


def _to_line(words: list[dict], page_no: int, column: int) -> _Line | None:
    text = clean_text(" ".join(w["text"] for w in words)).strip()
    if not text:
        return None
    weights = [(w["size"], len(w["text"])) for w in words]
    size = max(weights, key=lambda t: t[1])[0] if weights else 10.0
    bold_chars = sum(len(w["text"]) for w in words if _bold(w.get("fontname")))
    total = sum(len(w["text"]) for w in words) or 1
    return _Line(
        text=text,
        size=round(size, 1),
        bold=bold_chars / total > 0.6,
        top=min(w["top"] for w in words),
        bottom=max(w["bottom"] for w in words),
        x0=min(w["x0"] for w in words),
        x1=max(w["x1"] for w in words),
        page_no=page_no,
        column=column,
    )


def _split_run_in_headings(words: list[dict]) -> list[dict]:
    """A bold section name that starts a paragraph on the same line ("Introduction  Text...")
    is moved up a little so it clusters as its own line."""
    out = [dict(w) for w in words]
    ordered = sorted(
        range(len(out)), key=lambda i: ((out[i]["top"] + out[i]["bottom"]) / 2, out[i]["x0"])
    )
    i = 0
    while i < len(ordered):
        j = i
        base = (out[ordered[i]]["top"] + out[ordered[i]]["bottom"]) / 2
        while (
            j < len(ordered)
            and abs((out[ordered[j]]["top"] + out[ordered[j]]["bottom"]) / 2 - base) <= 2.5
        ):
            j += 1
        row = sorted(ordered[i:j], key=lambda k: out[k]["x0"])
        lead = 0
        while lead < len(row) and _bold(out[row[lead]].get("fontname")):
            lead += 1
        if 0 < lead < len(row):
            name = " ".join(out[k]["text"] for k in row[:lead])
            if len(name.split()) <= 4 and _SECTION_NAMES.match(name):
                for k in row[:lead]:
                    out[k]["top"] -= 40
                    out[k]["bottom"] -= 40
        i = max(j, i + 1)
    return out


def _page_lines(page, page_no: int) -> list[_Line]:
    """Lines of one page in reading order, handling two-column layouts."""
    words = page.extract_words(
        extra_attrs=["size", "fontname", "upright"],
        keep_blank_chars=False,
        x_tolerance_ratio=0.1,
    )
    # Sideways text (the arXiv stamp in the margin, rotated labels) is not part of the paper.
    words = _split_run_in_headings([w for w in words if w["text"].strip() and w["upright"]])
    if not words:
        return []
    width = float(page.width)
    mid = width / 2
    margin = 0.03 * width
    full_clusters = _cluster(words)

    def kind(line: list[dict]) -> str:
        left = [w for w in line if w["x1"] <= mid + margin]
        right = [w for w in line if w["x0"] >= mid - margin]
        if len(left) == len(line):
            return "L"
        if len(right) == len(line):
            return "R"
        # words on both sides: a wide gap across the middle means two columns
        for a, b in zip(line, line[1:], strict=False):
            if (
                a.get("x1", 0) <= mid + margin
                and b["x0"] >= mid - margin
                and b["x0"] - a["x1"] > 0.02 * width
            ):
                return "S"
        return "F"

    kinds = [kind(line) for line in full_clusters]
    splits = kinds.count("S")
    two_column = splits >= 8 and splits >= 0.35 * len(full_clusters)
    if not two_column:
        out = [_to_line(line, page_no, 0) for line in full_clusters]
        return [x for x in out if x]

    full_ranges = [
        (min(w["top"] for w in line), max(w["bottom"] for w in line))
        for line, k in zip(full_clusters, kinds, strict=True)
        if k == "F"
    ]

    def in_full(w: dict) -> int | None:
        c = (w["top"] + w["bottom"]) / 2
        for i, (t, b) in enumerate(full_ranges):
            if t - 0.5 <= c <= b + 0.5:
                return i
        return None

    zone_words: dict[int, list[dict]] = {}
    for w in words:
        hit = in_full(w)
        if hit is not None:
            continue
        c = (w["top"] + w["bottom"]) / 2
        zone = sum(1 for _, b in full_ranges if b < c)  # zone index between full-width lines
        zone_words.setdefault(zone, []).append(w)

    out: list[_Line] = []
    full_lines = [
        _to_line(line, page_no, 0) for line, k in zip(full_clusters, kinds, strict=True) if k == "F"
    ]
    for zone in range(len(full_ranges) + 1):
        zw = zone_words.get(zone, [])
        left = [w for w in zw if (w["x0"] + w["x1"]) / 2 < mid]
        right = [w for w in zw if (w["x0"] + w["x1"]) / 2 >= mid]
        for col, group in ((1, left), (2, right)):
            for line in _cluster(group):
                ln = _to_line(line, page_no, col)
                if ln:
                    out.append(ln)
        if zone < len(full_ranges) and full_lines[zone]:
            out.append(full_lines[zone])
    return out


# ---------------------------------------------------------------------------- document


def _body_size(lines: list[_Line]) -> float:
    counts: Counter[float] = Counter()
    for ln in lines:
        counts[round(ln.size * 2) / 2] += len(ln.text)
    return counts.most_common(1)[0][0] if counts else 10.0


def _strip_running_lines(per_page: list[list[_Line]], heights: list[float]) -> None:
    """Remove page numbers and headers or footers that repeat on many pages."""
    n = len(per_page)
    shape = re.compile(r"\d+")
    seen: Counter[str] = Counter()
    for lines, h in zip(per_page, heights, strict=True):
        keys = {
            shape.sub("#", ln.text.lower())
            for ln in lines
            if ln.top < 0.08 * h or ln.bottom > 0.92 * h
        }
        seen.update(keys)
    for lines, h in zip(per_page, heights, strict=True):
        keep = []
        for ln in lines:
            margin = ln.top < 0.08 * h or ln.bottom > 0.92 * h
            key = shape.sub("#", ln.text.lower())
            pure_number = bool(
                re.fullmatch(r"(page\s*)?[\divxlc]+(\s*(of|/)\s*\d+)?", ln.text.strip(), re.I)
            )
            repeated = n >= 4 and seen[key] >= max(3, int(0.3 * n))
            if margin and (pure_number or repeated):
                continue
            keep.append(ln)
        lines[:] = keep


def _is_heading(ln: _Line, body: float, nxt: _Line | None) -> bool:
    text = ln.text.strip()
    words = text.split()
    if not text or len(text) > 140 or len(words) > 16 or _CAPTION.match(text):
        return False
    if text.endswith((",", ";")) or "@" in text:
        return False
    if (
        _SECTION_NAMES.match(text)
        and len(words) <= 8
        and (ln.bold or ln.size >= body * 1.05 or text.isupper() or text.istitle())
    ):
        return True
    big = ln.size >= body * 1.15
    if big and not text.endswith("."):
        return True
    if ln.bold and ln.size >= body * 0.92 and len(words) <= 12 and not text.endswith((".", ":")):
        numbered = bool(_NUMBERED.match(text))
        short_alone = nxt is None or nxt.top - ln.bottom > 0.2 * ln.size or nxt.size != ln.size
        return (numbered or len(words) <= 8) and short_alone
    return False


def _level(text: str, size: float, sizes: list[float]) -> int:
    m = re.match(r"^(\d{1,2}(?:\.\d{1,2}){0,3})[.)]?\s", text)
    if m:
        return min(3, m.group(1).count(".") + 1)
    rank = sizes.index(size) + 1 if size in sizes else len(sizes)
    return min(3, rank)


def _join(prev: str, nxt: str) -> str:
    if prev.endswith("-") and len(prev) > 1 and prev[-2].isalpha() and nxt[:1].islower():
        return prev[:-1] + nxt
    return prev + " " + nxt


def extract(path: Path, *, max_pages: int) -> Extraction:
    """Read a PDF into per-page text, headings and captions."""
    quick_check(path, max_pages=max_pages)
    per_page: list[list[_Line]] = []
    heights: list[float] = []
    meta: dict[str, Any] = {}
    with _open(path) as pdf:
        info = pdf.metadata or {}
        meta = {
            k: str(v) for k, v in info.items() if k in ("Title", "Author", "CreationDate") and v
        }
        for i, page in enumerate(pdf.pages, start=1):
            try:
                per_page.append(_page_lines(page, i))
            except Exception as exc:
                raise PdfError("unreadable", f"We could not read page {i} of that PDF.") from exc
            heights.append(float(page.height))
    _strip_running_lines(per_page, heights)

    all_lines = [ln for lines in per_page for ln in lines]
    body = _body_size(all_lines)
    chars = sum(len(ln.text) for ln in all_lines)
    readable = sum(
        1 for lines in per_page if sum(len(ln.text) for ln in lines) >= MIN_CHARS_PER_PAGE
    )
    if chars < MIN_CHARS_PER_PAGE * 2 or readable < max(1, len(per_page) // 4):
        raise PdfError("scanned", SCAN_MESSAGE)

    title = _title_from(per_page[0], body, meta) if per_page and per_page[0] else None

    # Heading sizes, largest first, for level ranking (first page title excluded).
    pages: list[str] = []
    headings: list[Heading] = []
    captions: list[Caption] = []
    heading_sizes: list[float] = []
    flagged: list[list[bool]] = []
    for lines in per_page:
        flags = []
        for idx, ln in enumerate(lines):
            nxt = lines[idx + 1] if idx + 1 < len(lines) else None
            flags.append(_is_heading(ln, body, nxt))
        flagged.append(flags)
        heading_sizes += [ln.size for ln, f in zip(lines, flags, strict=True) if f]
    size_rank = sorted({s for s in heading_sizes if s >= body * 1.1}, reverse=True)

    ordinal = 0
    for page_no, (lines, flags) in enumerate(zip(per_page, flagged, strict=True), start=1):
        parts: list[str] = []
        offset = 0
        for kind, text in _paragraphs(lines, flags, size_rank):
            if parts:
                offset += 2
            if kind.startswith("h:"):
                if not (title and page_no == 1 and _inside_title(text, title)):
                    ordinal += 1
                    headings.append(Heading(ordinal, int(kind[2:]), text, page_no, offset))
            elif m := _CAPTION.match(text):
                is_table = m.group(1).lower().rstrip(".") == "table"
                captions.append(
                    Caption(
                        "table" if is_table else "figure",
                        f"{'Table' if is_table else 'Figure'} {m.group(2)}",
                        text[:1500],
                        page_no,
                        offset,
                    )
                )
            parts.append(text)
            offset += len(text)
        pages.append("\n\n".join(parts))

    return Extraction(pages=pages, headings=headings, captions=captions, title=title, meta=meta)


def _inside_title(text: str, title: str) -> bool:
    a = re.sub(r"\W+", "", text).lower()
    b = re.sub(r"\W+", "", title).lower()
    return bool(a) and a in b


def _paragraphs(
    lines: list[_Line], flags: list[bool], size_rank: list[float]
) -> list[tuple[str, str]]:
    """Group the lines of one page into paragraphs and headings: ("p", text) or ("h:2", text)."""
    out: list[tuple[str, str]] = []
    current: list[_Line] = []

    def flush() -> None:
        if current:
            text = current[0].text
            for ln in current[1:]:
                text = _join(text, ln.text)
            out.append(("p", text.strip()))
            current.clear()

    prev: _Line | None = None
    i = 0
    while i < len(lines):
        ln = lines[i]
        if flags[i]:
            flush()
            text = ln.text
            j = i + 1
            while (
                j < len(lines)
                and flags[j]
                and lines[j].size == ln.size
                and lines[j].column == ln.column
                and lines[j].top - lines[j - 1].bottom < 0.6 * ln.size
            ):
                text = text + " " + lines[j].text
                j += 1
            out.append((f"h:{_level(text, ln.size, size_rank)}", text.strip()))
            prev = lines[j - 1]
            i = j
            continue
        if prev is not None and current:
            gap = ln.top - prev.bottom
            ends_sentence = prev.text.rstrip().endswith((".", "!", "?"))
            indent = ln.x0 - current[0].x0 > 1.0 * ln.size and (
                ends_sentence or prev.text.rstrip().endswith((":", '"', ")"))
            )
            if gap > 0.55 * ln.size or indent or (ln.column != prev.column and ends_sentence):
                flush()
        current.append(ln)
        prev = ln
        i += 1
    flush()
    return out


def _title_from(first: list[_Line], body: float, meta: dict[str, Any]) -> str | None:
    meta_title = (meta.get("Title") or "").strip()
    if (
        len(meta_title) >= 10
        and len(meta_title.split()) >= 3
        and not meta_title.lower().endswith((".pdf", ".dvi", ".tex", ".doc", ".docx"))
        and "untitled" not in meta_title.lower()
        and not meta_title.lower().startswith("microsoft word")
    ):
        return clean_text(meta_title)[:300]
    page_bottom = max(ln.bottom for ln in first)
    top = [ln for ln in first if ln.top < 0.45 * page_bottom]
    if not top:
        return None
    biggest = max(ln.size for ln in top)
    if biggest < body * 1.2:
        return None
    pieces = [ln.text for ln in top if ln.size >= biggest * 0.9][:4]
    title = " ".join(pieces).strip()
    return title[:300] or None
