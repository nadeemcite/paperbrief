"""Translate a non-English paper to English with the translation model.

The English text is what quotes are checked against, so quotes from a translated paper are
labelled "translated" everywhere they are shown. Paragraph breaks are kept, page by page.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

from paperbrief.pipeline.lang import language_name
from paperbrief.pipeline.llm import LLM, LLMError, parse_json

SYSTEM = (
    "You are a careful scientific translator. Translate the text into English. Keep the meaning "
    "and the technical terms exact. Keep paragraph breaks (blank lines) as they are. Keep numbers, "
    "citations and names unchanged. Output only the translation, with no notes and no quotes "
    "around it."
)
PART_CHARS = 6000


def _parts(text: str) -> list[str]:
    if len(text) <= PART_CHARS:
        return [text]
    parts: list[str] = []
    current = ""
    for para in text.split("\n\n"):
        if current and len(current) + len(para) > PART_CHARS:
            parts.append(current)
            current = para
        else:
            current = f"{current}\n\n{para}" if current else para
    if current:
        parts.append(current)
    return parts


def _translate_text(text: str, lang: str, llm: LLM, model: str) -> str:
    if len(text.strip()) < 20:
        return text
    done = []
    for part in _parts(text):
        out = llm.complete(
            model=model,
            system=SYSTEM,
            user=f"Source language: {language_name(lang)}.\n\nText:\n{part}",
            stage="translate",
        )
        done.append(out.strip())
    return "\n\n".join(done)


def translate_pages(
    pages: list[str], lang: str, llm: LLM, model: str, *, workers: int = 2
) -> list[str]:
    if not pages:
        return []
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        return list(pool.map(lambda p: _translate_text(p, lang, llm, model), pages))


def translate_headings(headings: list[str], lang: str, llm: LLM, model: str) -> list[str]:
    """One call for all headings. If anything is off, keep the original headings."""
    if not headings:
        return []
    try:
        raw = llm.complete(
            model=model,
            system=SYSTEM
            + " The input is a JSON list of section headings. Return a JSON list of the same "
            "length with each heading translated.",
            user=f"Source language: {language_name(lang)}.\n"
            + json.dumps(headings, ensure_ascii=False),
            stage="translate",
        )
        data = parse_json(raw)
    except LLMError:
        return headings
    if (
        isinstance(data, list)
        and len(data) == len(headings)
        and all(isinstance(x, str) for x in data)
    ):
        return [x.strip() or h for x, h in zip(data, headings, strict=True)]
    return headings
