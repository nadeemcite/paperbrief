"""Flash cards: built from the paper memory graph and the outline (never HTML or JavaScript).

Every card starts from something the paper memory already holds: a concept with its verified
quote, a relation between two concepts with its verified quote, or one part of the story arc with
a verified quote from the pages it covers. The model only turns each of these into a front
(a question or a prompt), a back (a short answer) and a "why it matters" line, using the facts it
is given. It cannot add a quote: the quote on a card is always the one the memory step verified,
so the card's quote reference is the paper's own wording.

Cards are checked in code: fields present and not too long, the front is not the back, no
duplicate fronts, and every card has a quote. About 20 to 40 cards come out for a normal paper.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from paperbrief.pipeline.llm import LLM, LLMError, ModelOutputError, parse_json
from paperbrief.pipeline.memory import Memory, QuoteRef
from paperbrief.pipeline.outline import ARC, ARC_TITLES
from paperbrief.pipeline.quotes import normalised

SCHEMA_VERSION = 1
MIN_CARDS = 20
MAX_CARDS = 40
BATCH = 7
FRONT_MAX = 140
BACK_MAX = 48
BACK_WORDS = 5  # a quick answer: one or two words, a short phrase at most
BACK_WORDS_TRANSLATED = 8  # other languages need a little more room
WHY_MAX = 110
NAME_MAX = 80
KINDS = ("story", "concept", "relation")

SYSTEM = """You write flash cards for a curious student who is learning from one research paper. \
Easy level, warm and clear, never childish. You get a numbered list of items. Each item gives \
facts taken from the paper, with a quote that was already checked. Write ONE card per item.

Answer with one JSON object only, no other text, no markdown:
{"cards": [{"id": "c3", "front": "...", "back": "...", "why": "..."}]}

For each card:
- "id": the item's id, copied exactly.
- "front": a question or prompt that makes the student recall the idea. For example "What is X?", \
"Why does X matter?", "How does X relate to Y?" or "What happens when ...?". Vary the wording \
between cards. At most 120 characters. Do not put the answer in the front.
- "back": a QUICK ANSWER of one or two words (a term, a name, a number, yes/no, a direction such \
as "Lower"). Only if a term or number truly needs it, a short phrase of at most 5 words. Never a \
sentence, never a full explanation, no full stop. So write the front so that a very short answer \
fits it, for example "Which method lets the model write its reasoning steps first?" -> \
"Chain-of-thought prompting". Use only the facts given. Never invent numbers, names or results.
- "why": a tiny hint of under one sentence, at most 12 words, no full stop needed.
Write plain text only: no HTML, no markdown, no emoji. Write in English."""


@dataclass
class Candidate:
    """Something a card can be made from, with the checked quote behind it."""

    id: str
    kind: str  # story | concept | relation
    name: str
    facts: str
    quote: QuoteRef
    part: str | None = None


def _clip(text: Any, limit: int) -> str:
    return " ".join(str(text or "").split())[:limit].strip()


def _cut(text: str, limit: int) -> str:
    """Shorten at a word boundary, so a card never ends in the middle of a word."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0].rstrip(",;:- ")
    return cut + "…"


def short_answer(back: str, words: int = BACK_WORDS) -> bool:
    """A quick answer: a few words, no sentence. Longer answers are rejected, not shortened."""
    return 0 < len(back.split()) <= words and len(back) <= BACK_MAX


def _quote_for_part(memory: Memory, pages: list[int]) -> QuoteRef | None:
    """A verified quote from the pages a story part covers (closest page first)."""
    quotes = [c.quote for c in memory.concepts] + [r.quote for r in memory.relations]
    wanted = set(pages)
    near = wanted | {p + 1 for p in wanted} | {p - 1 for p in wanted}
    inside = [q for q in quotes if q.page_no in wanted]
    if inside:
        return inside[0]
    around = [q for q in quotes if q.page_no in near]
    return around[0] if around else None


def candidates(memory: Memory, outline: dict[str, Any] | None) -> list[Candidate]:
    """The cards to make, in the order a student should meet them: the story first, then the
    key ideas (most important first), then the connections between them."""
    out: list[Candidate] = []
    for entry in (outline or {}).get("arc", []):
        part = entry.get("part")
        if part not in ARC:
            continue
        quote = _quote_for_part(memory, [p for p in entry.get("pages", []) if isinstance(p, int)])
        if quote is None:
            continue
        facts = f"{ARC_TITLES[part]}: {entry.get('headline', '')}. {entry.get('summary', '')}"
        out.append(Candidate(f"s{len(out) + 1}", "story", ARC_TITLES[part], facts, quote, part))
    concepts = sorted(memory.concepts, key=lambda c: (-c.importance, c.name))
    relations = list(memory.relations)
    room = MAX_CARDS - len(out)
    # Ideas get most of the room; connections fill what is left, and all ideas are kept first.
    n_relations = min(len(relations), max(room - len(concepts), min(10, room // 4)))
    n_concepts = min(len(concepts), room - n_relations)
    for c in concepts[:n_concepts]:
        facts = f"{c.name} ({c.kind}): {c.definition}"
        out.append(Candidate(f"c{len(out) + 1}", "concept", c.name, facts, c.quote))
    for r in relations[:n_relations]:
        facts = f"{r.source} {r.relation.replace('_', ' ')} {r.target}. {r.description}"
        out.append(
            Candidate(f"r{len(out) + 1}", "relation", f"{r.source} → {r.target}", facts, r.quote)
        )
    return out[:MAX_CARDS]


def _listing(items: list[Candidate]) -> str:
    lines = []
    for c in items:
        lines.append(
            f"[{c.id}] type: {c.kind}; topic: {c.name}\n"
            f"  facts: {_clip(c.facts, 600)}\n"
            f"  checked quote (p.{c.quote.page_no}): {_clip(c.quote.text, 400)}"
        )
    return "\n".join(lines)


def parse_cards(text: str, known: set[str]) -> dict[str, dict[str, str]]:
    """The model's answer as {item id: {front, back, why}}. Bad entries are left out."""
    data = parse_json(text)
    entries = data.get("cards") if isinstance(data, dict) else data
    if not isinstance(entries, list):
        raise ModelOutputError("The flash cards were not in the expected shape.")
    out: dict[str, dict[str, str]] = {}
    for e in entries:
        if not isinstance(e, dict) or str(e.get("id")) not in known:
            continue
        front = _clip(e.get("front"), FRONT_MAX + 40)
        back = _clip(e.get("back"), 400).rstrip(" .")
        why = _clip(e.get("why"), WHY_MAX + 60)
        if len(front) < 6 or not back or not why or not short_answer(back):
            continue
        if normalised(front) == normalised(back):
            continue
        out[str(e["id"])] = {
            "front": _cut(front, FRONT_MAX),
            "back": back,
            "why": _cut(why, WHY_MAX),
        }
    return out


def _ask(
    llm: LLM, model: str, outline: dict[str, Any], items: list[Candidate], max_tokens: int | None
) -> dict[str, dict[str, str]]:
    user = (
        f"Paper: {outline.get('title', '')}\nIn one line: {outline.get('one_line', '')}\n\n"
        f"Items:\n{_listing(items)}"
    )
    known = {c.id for c in items}
    found: dict[str, dict[str, str]] = {}
    last: ModelOutputError | None = None
    for _ in range(2):  # a second try for a whole batch that came back unusable
        try:
            raw = llm.complete(
                model=model, system=SYSTEM, user=user, stage="cards", max_tokens=max_tokens
            )
            found = parse_cards(raw, known)
        except ModelOutputError as exc:
            last = exc
            continue
        if found:
            return found
    if last and not found:
        raise last
    return found


def _card(n: int, c: Candidate, text: dict[str, str], translated: bool) -> dict[str, Any]:
    return {
        "id": n,
        "kind": c.kind,
        "part": c.part,
        "concept": _cut(c.name, NAME_MAX),
        "front": text["front"],
        "back": text["back"],
        "why": text["why"],
        "quote": {"text": c.quote.text, "page": c.quote.page_no, "translated": translated},
    }


def build_cards(
    outline: dict[str, Any],
    memory: Memory,
    llm: LLM,
    model: str,
    *,
    translated: bool = False,
    workers: int = 2,
    max_tokens: int | None = None,
) -> dict[str, Any]:
    """The deck: one card per candidate the model could write, in teaching order."""
    items = candidates(memory, outline)
    if not items:
        raise ModelOutputError("There was not enough checked material to make flash cards.")
    batches = [items[i : i + BATCH] for i in range(0, len(items), BATCH)]

    def one(batch: list[Candidate]) -> dict[str, dict[str, str]]:
        return _ask(llm, model, outline, batch, max_tokens)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        answers: dict[str, dict[str, str]] = {}
        for part in pool.map(one, batches):
            answers.update(part)
    for _ in range(2):  # more goes for items skipped or rejected (for example a long answer)
        missing = [c for c in items if c.id not in answers]
        if not missing:
            break
        try:
            answers.update(_ask(llm, model, outline, missing, max_tokens))
        except LLMError:
            pass
    cards = finish(items, answers, translated)
    if not cards:
        raise ModelOutputError("The flash cards could not be made.")
    return {
        "version": SCHEMA_VERSION,
        "title": outline.get("title", ""),
        "translated": translated,
        "cards": cards,
        "gate": gate_report(cards, len(items)),
    }


def finish(items: list[Candidate], answers: dict[str, dict[str, str]], translated: bool) -> list:
    """Cards in order, without repeated fronts, numbered from 1."""
    cards: list[dict[str, Any]] = []
    seen: set[str] = set()
    for c in items:
        text = answers.get(c.id)
        if not text:
            continue
        key = normalised(text["front"])
        if key in seen:
            continue
        seen.add(key)
        cards.append(_card(len(cards) + 1, c, text, translated))
    return cards


def gate_report(cards: list[dict[str, Any]], wanted: int) -> dict[str, Any]:
    return {
        "cards": len(cards),
        "wanted": wanted,
        "with_quote": sum(1 for c in cards if c.get("quote", {}).get("text")),
        "by_kind": {k: sum(1 for c in cards if c["kind"] == k) for k in KINDS},
    }


def valid_deck(deck: Any) -> bool:
    """The shape a stored deck must have to be shown."""
    if not isinstance(deck, dict) or not isinstance(deck.get("cards"), list) or not deck["cards"]:
        return False
    for c in deck["cards"]:
        if not isinstance(c, dict):
            return False
        if not all(isinstance(c.get(k), str) and c[k] for k in ("front", "back", "why", "concept")):
            return False
        if not short_answer(c["back"], BACK_WORDS_TRANSLATED):
            return False
        q = c.get("quote")
        if not isinstance(q, dict) or not q.get("text") or not isinstance(q.get("page"), int):
            return False
    return True
