"""Split page text into chunks and sections of text.

Chunks never cross a page, so every chunk (and every quote) has one page number and offsets
into that page's text. They are the units for retrieval, chat and quoting later.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from paperbrief.pipeline.pdfx import Heading, is_reference_heading

MAX_CHARS = 1800
MIN_CHARS = 300


@dataclass
class Chunk:
    ordinal: int
    page_no: int
    char_start: int
    char_end: int
    text: str
    section_ordinal: int | None = None
    is_references: bool = False


def _paragraphs(text: str) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    pos = 0
    for part in text.split("\n\n"):
        if part.strip():
            out.append((pos, part))
        pos += len(part) + 2
    return out


def _split_long(start: int, text: str) -> list[tuple[int, str]]:
    """Cut an over-long paragraph at sentence ends."""
    if len(text) <= MAX_CHARS:
        return [(start, text)]
    pieces: list[tuple[int, str]] = []
    cursor = 0
    while len(text) - cursor > MAX_CHARS:
        window = text[cursor : cursor + MAX_CHARS]
        cut = max(window.rfind(". "), window.rfind("? "), window.rfind("! "))
        cut = cut + 1 if cut > MAX_CHARS // 3 else window.rfind(" ")
        if cut <= 0:
            cut = MAX_CHARS
        pieces.append((start + cursor, text[cursor : cursor + cut].rstrip()))
        cursor += cut
        while cursor < len(text) and text[cursor] == " ":
            cursor += 1
    if text[cursor:].strip():
        pieces.append((start + cursor, text[cursor:]))
    return pieces


def build_chunks(
    pages: list[str],
    headings: list[Heading],
    *,
    offset_scale: list[float] | None = None,
) -> list[Chunk]:
    """Chunk the generation text. `offset_scale[i]` rescales heading offsets of page i+1 when
    the text was translated (so the heading offsets, measured on the source text, still land in
    about the right place)."""
    marks = sorted(
        (
            (
                h.page_no,
                int(h.offset * (offset_scale[h.page_no - 1] if offset_scale else 1.0)),
                h,
            )
            for h in headings
        ),
        key=lambda m: (m[0], m[1]),
    )
    chunks: list[Chunk] = []
    for page_no, text in enumerate(pages, start=1):
        pieces: list[tuple[int, str]] = []
        for start, para in _paragraphs(text):
            pieces.extend(_split_long(start, para))
        _chunk_page(chunks, page_no, text, pieces, marks)
    return _merge_tiny(chunks, pages)


def _chunk_page(
    chunks: list[Chunk],
    page_no: int,
    text: str,
    pieces: list[tuple[int, str]],
    marks: list[tuple[int, int, Heading]],
) -> None:
    group: list[tuple[int, str]] = []
    size = 0
    on_page = [off for pg, off, _ in marks if pg == page_no]
    for start, piece in pieces:
        crosses = bool(group) and any(group[-1][0] < off <= start for off in on_page)
        if group and (crosses or size + len(piece) > MAX_CHARS):
            chunks.append(_make(len(chunks) + 1, page_no, text, group, marks))
            group, size = [], 0
        group.append((start, piece))
        size += len(piece) + 2
    if group:
        chunks.append(_make(len(chunks) + 1, page_no, text, group, marks))


def _make(
    ordinal: int,
    page_no: int,
    text: str,
    group: list[tuple[int, str]],
    marks: list[tuple[int, int, Heading]],
) -> Chunk:
    first = group[0][0]
    last_start, last_text = group[-1]
    end = last_start + len(last_text)
    sec = _section_at(marks, page_no, first)
    return Chunk(
        ordinal=ordinal,
        page_no=page_no,
        char_start=first,
        char_end=end,
        text=text[first:end],
        section_ordinal=sec.ordinal if sec else None,
        is_references=bool(sec and is_reference_heading(sec.text)),
    )


def _section_at(marks: list[tuple[int, int, Heading]], page_no: int, offset: int) -> Heading | None:
    found = None
    for m_page, m_off, heading in marks:
        if (m_page, m_off) <= (page_no, offset):
            found = heading
        else:
            break
    return found


def _merge_tiny(chunks: list[Chunk], pages: list[str]) -> list[Chunk]:
    out: list[Chunk] = []
    for ch in chunks:
        prev = out[-1] if out else None
        if (
            prev
            and prev.page_no == ch.page_no
            and len(ch.text) < MIN_CHARS
            and len(prev.text) + len(ch.text) + 2 <= int(MAX_CHARS * 1.3)
            and prev.is_references == ch.is_references
            and prev.section_ordinal == ch.section_ordinal
        ):
            prev.char_end = ch.char_end
            prev.text = pages[ch.page_no - 1][prev.char_start : ch.char_end]
            continue
        out.append(ch)
    for i, ch in enumerate(out, start=1):
        ch.ordinal = i
    return out


def section_digest(
    pages: list[str], headings: list[Heading], per_section: int = 800, total: int = 20000
) -> str:
    """A compact view of the paper for the outline: each heading with the start of its text."""
    out: list[str] = []
    used = 0
    first = pages[0][:2500] if pages else ""
    out.append(f"[first page]\n{first}")
    used += len(first)
    for h in headings:
        if is_reference_heading(h.text):
            continue
        page = pages[h.page_no - 1] if 0 < h.page_no <= len(pages) else ""
        body = page[h.offset + len(h.text) : h.offset + len(h.text) + per_section]
        body = re.sub(r"\s+", " ", body).strip()
        piece = f"[p.{h.page_no}] {h.text}\n{body}"
        if used + len(piece) > total:
            break
        out.append(piece)
        used += len(piece)
    return "\n\n".join(out)
