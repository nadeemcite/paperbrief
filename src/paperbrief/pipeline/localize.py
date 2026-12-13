"""Translate finished lessons (slides, flash cards, quiz) out of English, keeping their shape.

The lessons are always written in English first. This module walks a finished lesson, picks out
every piece of human-readable text, translates those pieces in batches with the translation
model, and puts them back in the same places. Nothing else changes: the structure, the numbers,
the answer key, the page numbers and the ids are copied as they were, so a translated lesson has
exactly the same shape as the English one (and the same checks apply).

Quotes are special. A quote is the paper's own wording, checked against the paper, so it is never
replaced. The translation is stored next to it as `text_tr`, and the page shows both: the
quote as the paper says it and a translation of it for reading.
"""

from __future__ import annotations

import copy
import json
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from paperbrief.pipeline.cards import BACK_WORDS_TRANSLATED, short_answer
from paperbrief.pipeline.lang import language_name
from paperbrief.pipeline.llm import LLM, LLMError, ModelOutputError, parse_json

BATCH_CHARS = 5000
BATCH_ITEMS = 40
# Keys whose text is a fixed word or a code, never prose: left as they are.
SKIP_KEYS = frozenset(
    {"kind", "part", "status", "icon", "type", "shape", "level", "id", "unit", "layout", "loop"}
)

SYSTEM = """You translate short pieces of a study lesson (slides, flash cards, quiz questions) \
from English into {language}. The reader is a student: use clear, natural, friendly wording at \
an easy level, and keep technical terms exact (give the common {language} term; if people \
normally keep the English term, keep it).
You get a JSON list of items: {{"i": number, "t": "text"}}. Translate every "t".
Rules:
- Return one JSON object only: {{"items": [{{"i": 0, "t": "translation"}}]}} with every item, in \
the same order, with the same "i".
- Keep numbers, units, percentages, names, abbreviations, formulas and anything inside quotation \
marks or code exactly as they are.
- Keep each item about as long as the original. Do not add or remove ideas, explain, or answer \
questions. Quiz options must stay different from each other and must keep their meaning.
- Flash card answers ("back") are quick answers of a word or two: keep them that short, \
never a sentence.
- Plain text only: no HTML, no markdown."""

SHORT_HINT = (
    "\nEvery item here is a flash card ANSWER. Your last try was too long. Give only the key "
    "word or short phrase (at most 5 words), no sentence."
)


class Slot:
    """One piece of text in a lesson: where it lives and what it says."""

    __slots__ = ("holder", "key", "text", "target")

    def __init__(self, holder: Any, key: Any, text: str, target: Any = None) -> None:
        self.holder, self.key, self.text = holder, key, text
        self.target = target if target is not None else key  # where the translation is put

    def put(self, translated: str) -> None:
        self.holder[self.target] = translated


def _is_quote(parent_key: str | None, node: dict[str, Any]) -> bool:
    return parent_key in ("quote", "quotes") and "text" in node and "page" in node


def collect(node: Any, slots: list[Slot], parent_key: str | None = None) -> None:
    """Find every piece of prose in `node`, in reading order."""
    if isinstance(node, dict):
        quote = _is_quote(parent_key, node)
        for key, value in node.items():
            if key in SKIP_KEYS or key.endswith("_tr"):
                continue
            if isinstance(value, str):
                if not value.strip():
                    continue
                if quote and key == "text":
                    slots.append(Slot(node, key, value, target="text_tr"))
                else:
                    slots.append(Slot(node, key, value))
            elif isinstance(value, dict | list):
                collect(value, slots, key)
    elif isinstance(node, list):
        for i, value in enumerate(node):
            if isinstance(value, str):
                if value.strip():
                    slots.append(Slot(node, i, value))
            elif isinstance(value, dict | list):
                collect(value, slots, parent_key)


def _batches(slots: list[Slot]) -> list[list[tuple[int, Slot]]]:
    out: list[list[tuple[int, Slot]]] = []
    current: list[tuple[int, Slot]] = []
    size = 0
    for n, slot in enumerate(slots):
        if current and (size + len(slot.text) > BATCH_CHARS or len(current) >= BATCH_ITEMS):
            out.append(current)
            current, size = [], 0
        current.append((n, slot))
        size += len(slot.text)
    if current:
        out.append(current)
    return out


def _translate_batch(
    batch: list[tuple[int, Slot]],
    language: str,
    llm: LLM,
    model: str,
    max_tokens: int | None,
    hint: str = "",
) -> dict[int, str]:
    payload = [{"i": n, "t": slot.text} for n, slot in batch]
    raw = llm.complete(
        model=model,
        system=SYSTEM.format(language=language_name(language)) + hint,
        user=json.dumps(payload, ensure_ascii=False),
        stage="localize",
        max_tokens=max_tokens,
    )
    data = parse_json(raw)
    entries = data.get("items") if isinstance(data, dict) else data
    if not isinstance(entries, list):
        raise ModelOutputError("The translation was not in the expected shape.")
    got: dict[int, str] = {}
    for e in entries:
        if isinstance(e, dict) and isinstance(e.get("i"), int) and isinstance(e.get("t"), str):
            if e["t"].strip():
                got[e["i"]] = " ".join(e["t"].split())
    return got


def translate_content(
    content: dict[str, Any],
    language: str,
    llm: LLM,
    model: str,
    *,
    workers: int = 2,
    max_tokens: int | None = None,
) -> dict[str, Any]:
    """A translated copy of a lesson, same shape. Raises if too much could not be translated."""
    result = copy.deepcopy(content)
    slots: list[Slot] = []
    collect(result, slots)
    if not slots:
        return result
    batches = _batches(slots)

    def run(batch: list[tuple[int, Slot]]) -> dict[int, str]:
        wanted = {n for n, _ in batch}
        got: dict[int, str] = {}
        for _attempt in range(3):
            todo = [(n, s) for n, s in batch if n not in got]
            if not todo:
                break
            try:
                got.update(
                    {
                        n: t
                        for n, t in _translate_batch(todo, language, llm, model, max_tokens).items()
                        if n in wanted
                    }
                )
            except ModelOutputError:
                continue
        return got

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        replies: dict[int, str] = {}
        for part in pool.map(run, batches):
            replies.update(part)
    _shorten_cards(slots, replies, language, llm, model, max_tokens)
    missing = 0
    for n, slot in enumerate(slots):
        text = replies.get(n)
        if text is None:
            missing += 1
            continue
        slot.put(text)
    if missing > max(2, len(slots) // 10):
        raise ModelOutputError("The translation was incomplete.")
    # Anything left untranslated keeps its English text (a few small labels at most).
    result["language"] = language
    return result


def _too_long(slot: Slot, text: str) -> bool:
    """A flash card answer must stay a quick answer in the other language too."""
    return (
        slot.key == "back"
        and isinstance(slot.holder, dict)
        and "front" in slot.holder
        and not short_answer(text.rstrip(" ."), BACK_WORDS_TRANSLATED)
    )


def _shorten_cards(
    slots: list[Slot],
    replies: dict[int, str],
    language: str,
    llm: LLM,
    model: str,
    max_tokens: int | None,
) -> None:
    """Ask again, a few times, for card answers that came back long. If one is still long it is
    rejected: the translation fails rather than showing a paragraph on a flash card."""
    for _ in range(3):
        bad = [(n, slots[n]) for n, t in replies.items() if _too_long(slots[n], t)]
        if not bad:
            return
        try:
            replies.update(_translate_batch(bad, language, llm, model, max_tokens, SHORT_HINT))
        except ModelOutputError:
            continue
    if any(_too_long(slots[n], t) for n, t in replies.items()):
        raise ModelOutputError("A translated flash card answer was too long.")


def same_shape(english: Any, other: Any) -> bool:
    """True if `other` has the same structure as `english`: same keys, same list lengths, same
    non-text values. Text values may differ; `_tr` and `language` keys are ignored."""
    if isinstance(english, dict):
        if not isinstance(other, dict):
            return False
        keys = {k for k in other if not k.endswith("_tr") and k != "language"}
        if keys != {k for k in english if k != "language"}:
            return False
        return all(same_shape(v, other[k]) for k, v in english.items() if k != "language")
    if isinstance(english, list):
        return (
            isinstance(other, list)
            and len(english) == len(other)
            and all(same_shape(a, b) for a, b in zip(english, other, strict=True))
        )
    if isinstance(english, str):
        return isinstance(other, str)
    return english == other


__all__ = ["LLMError", "same_shape", "translate_content"]
