"""The outline step: one model call that maps the paper onto the five-part story arc.

The outline is what later steps (slides, flash cards, quiz) are planned from. It is also the only
model call in `--dry-run` (gate G11).
"""

from __future__ import annotations

from typing import Any

from paperbrief.pipeline.chunk import section_digest
from paperbrief.pipeline.llm import LLM, ModelOutputError, parse_json
from paperbrief.pipeline.pdfx import Heading

ARC = ("problem", "background", "before", "story", "technique")
ARC_TITLES = {
    "problem": "The problem",
    "background": "Why it matters",
    "before": "Before this paper",
    "story": "The paper's story",
    "technique": "The technique, step by step",
}

SYSTEM = """You are an expert teacher who explains research papers to students in plain, \
friendly language. You will be given the first page and the section starts of a paper. \
Plan a short explainer as a story with exactly these five parts, in this order:
1. problem: what problem exists, in plain words.
2. background: why the problem matters, with a simple everyday example.
3. before: how people did it before this paper, and what went wrong.
4. story: how the idea came, what research they did, what they found, how it solved the problem.
5. technique: the full technique, step by step.

Answer with one JSON object only, no other text:
{
  "title": "paper title in English",
  "one_line": "one sentence (max 220 characters) saying what the paper does",
  "level": "easy | medium | advanced (how hard the paper is for a newcomer)",
  "arc": [
    {"part": "problem", "headline": "short slide-style headline",
     "summary": "2-3 plain sentences", "pages": [1, 2]},
    ... one entry for each of the five parts, in the order above ...
  ],
  "key_terms": ["up to 12 important terms a student must know"]
}
"pages" lists the page numbers where the paper discusses that part (use the [p.N] markers).
Use only what the paper says for the paper's own claims. Do not invent results."""


def _clean_text(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def validate_outline(data: Any, page_count: int) -> dict[str, Any]:
    """Check the model's answer and return a clean outline, or raise ModelOutputError."""
    if not isinstance(data, dict) or not isinstance(data.get("arc"), list):
        raise ModelOutputError("The outline did not have the expected shape.")
    by_part: dict[str, dict[str, Any]] = {}
    for item in data["arc"]:
        if isinstance(item, dict) and item.get("part") in ARC and item["part"] not in by_part:
            by_part[item["part"]] = item
    missing = [p for p in ARC if p not in by_part]
    if missing:
        raise ModelOutputError("The outline was missing parts of the story.")
    arc = []
    for part in ARC:
        item = by_part[part]
        pages = [
            int(n)
            for n in (item.get("pages") or [])
            if isinstance(n, int | float) and 1 <= int(n) <= page_count
        ]
        summary = _clean_text(item.get("summary"), 700)
        if not summary:
            raise ModelOutputError("The outline had an empty part.")
        arc.append(
            {
                "part": part,
                "title": ARC_TITLES[part],
                "headline": _clean_text(item.get("headline"), 120) or ARC_TITLES[part],
                "summary": summary,
                "pages": sorted(set(pages)),
            }
        )
    terms = [
        _clean_text(t, 80)
        for t in (data.get("key_terms") or [])
        if isinstance(t, str) and t.strip()
    ][:12]
    level = str(data.get("level") or "medium").lower()
    return {
        "title": _clean_text(data.get("title"), 300),
        "one_line": _clean_text(data.get("one_line"), 300),
        "level": level if level in ("easy", "medium", "advanced") else "medium",
        "arc": arc,
        "key_terms": terms,
    }


def build_outline(
    pages: list[str],
    headings: list[Heading],
    llm: LLM,
    model: str,
    *,
    language_note: str = "",
    retry: bool = True,
) -> dict[str, Any]:
    """Ask for the outline. If the answer is unusable and `retry` is set, ask once more.
    `--dry-run` passes retry=False so it never makes more than one model call (gate G11)."""
    digest = section_digest(pages, headings)
    user = f"{language_note}Paper has {len(pages)} pages.\n\n{digest}"
    last: ModelOutputError | None = None
    for _ in range(2 if retry else 1):
        raw = llm.complete(model=model, system=SYSTEM, user=user, stage="outline")
        try:
            return validate_outline(parse_json(raw), len(pages))
        except ModelOutputError as exc:
            last = exc
    raise last or ModelOutputError("The outline could not be made.")
