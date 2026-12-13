"""The verbatim quote gate (G1).

A quote counts only if it appears word for word in the paper text, after normalising the things
a PDF changes: case, spacing, hyphenation at line ends, ligatures and quote or dash styles. The
comparison keeps only letters and digits, so none of those can cause a false failure, and a
changed word always causes a failure. A match returns the page and the offsets of the real text,
and the stored quote is the paper's own wording, never the model's copy.
"""

from __future__ import annotations

import hashlib
import unicodedata
from dataclasses import dataclass

MIN_QUOTE_CHARS = 25  # letters and digits, so a few words cannot pass as a quote
MAX_QUOTE_SOURCE_CHARS = 700


@dataclass(frozen=True)
class QuoteMatch:
    page_no: int
    start: int
    end: int
    text: str  # the paper's own wording, sliced from the page text

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()


def _normalise(text: str) -> tuple[str, list[int]]:
    """Letters and digits only, lower case. Returns the string and, per character, the index
    in `text` it came from."""
    chars: list[str] = []
    index: list[int] = []
    for i, ch in enumerate(text):
        for c in unicodedata.normalize("NFKC", ch).casefold():
            if c.isalnum():
                chars.append(c)
                index.append(i)
    return "".join(chars), index


def normalised(text: str) -> str:
    return _normalise(text)[0]


def find_quote(page_text: str, quote: str) -> tuple[int, int] | None:
    """Offsets (start, end) of `quote` inside `page_text`, or None if it is not verbatim."""
    want = normalised(quote)
    if len(want) < MIN_QUOTE_CHARS:
        return None
    have, index = _normalise(page_text)
    pos = have.find(want)
    if pos < 0:
        return None
    start = index[pos]
    end = index[pos + len(want) - 1] + 1
    if end - start > MAX_QUOTE_SOURCE_CHARS:
        return None
    return start, end


def verify_quote(
    pages: dict[int, str], quote: str, page_hint: int | None = None
) -> QuoteMatch | None:
    """Find `quote` on `page_hint` first, then on the other pages."""
    order = [page_hint] if page_hint in pages else []
    order += [p for p in sorted(pages) if p != page_hint]
    for page_no in order:
        found = find_quote(pages[page_no], quote)
        if found:
            start, end = found
            return QuoteMatch(page_no, start, end, pages[page_no][start:end])
    return None


@dataclass
class GateReport:
    """Result of the quote gate over a set of quotes."""

    checked: int = 0
    passed: int = 0
    repaired: int = 0
    dropped: int = 0

    @property
    def pass_rate(self) -> float:
        return round(self.passed / self.checked, 3) if self.checked else 1.0

    def to_dict(self) -> dict:
        return {
            "checked": self.checked,
            "passed": self.passed,
            "repaired": self.repaired,
            "dropped": self.dropped,
            "pass_rate": self.pass_rate,
        }
