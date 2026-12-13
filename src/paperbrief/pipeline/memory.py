"""The paper memory graph: concepts, definitions, relations, and the verbatim quotes behind them.

The model reads the paper window by window and proposes concepts and relations, each with a
quote. Every quote goes through the quote gate (G1). A quote that fails gets one repair call,
and if it still fails, the item is dropped: a concept without a verified definition quote is not
kept, and a relation without a verified quote is not kept. What is stored is the paper's own
wording, never the model's copy.
"""

from __future__ import annotations

import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from paperbrief.pipeline.chunk import Chunk
from paperbrief.pipeline.llm import LLM, LLMError, ModelOutputError, parse_json
from paperbrief.pipeline.quotes import GateReport, QuoteMatch, verify_quote

KINDS = ("concept", "term", "method", "result", "dataset", "metric", "person", "other")
RELATIONS = (
    "is_a",
    "part_of",
    "uses",
    "improves_on",
    "contrasts_with",
    "causes",
    "evidence_for",
    "defined_by",
    "related_to",
)
MAX_CONCEPTS = 40
PER_WINDOW = 12
WINDOW_CHARS = 14000

SYSTEM = f"""You are a careful reader building a concept map of one research paper for students.
You get a part of the paper with [p.N] page markers. Find the main concepts, terms and methods
that this part defines or relies on, and how they relate.

Answer with one JSON object only, no other text:
{{
  "concepts": [
    {{"name": "short name", "kind": "one of {"|".join(KINDS)}",
      "definition": "one or two plain sentences for a student",
      "importance": 1-5 (5 = central to the paper),
      "aliases": ["other names used in the paper"],
      "quote": "ONE sentence copied word for word from the text that defines or describes it",
      "page": page number of the quote}}
  ],
  "relations": [
    {{"source": "concept name", "target": "concept name",
      "relation": "one of {"|".join(RELATIONS)}",
      "description": "one short sentence",
      "quote": "ONE sentence copied word for word from the text that shows the relation",
      "page": page number of the quote}}
  ]
}}
Rules: at most {PER_WINDOW} concepts. Every quote must be copied exactly, character for
character, from the text, at least one full sentence, and no longer than 500 characters.
Never change, shorten inside, or translate a quote. If you cannot find an exact quote for an
item, leave that item out. Use only what this part of the paper says."""

REPAIR = """Some quotes you gave were not found word for word in the text. For each item, copy the \
exact sentence from the text that supports it. If there is none, answer null for that item.
Answer with one JSON object only: {"fixed": [{"id": 0, "quote": "...", "page": 1}, ...]}
with one entry per item id given. Never write a quote that is not in the text."""


@dataclass
class QuoteRef:
    """A verified quote, as stored: the paper's wording, page and offsets."""

    page_no: int
    start: int
    end: int
    text: str


@dataclass
class ConceptItem:
    name: str
    kind: str
    definition: str
    importance: int
    aliases: list[str]
    quote: QuoteRef


@dataclass
class RelationItem:
    source: str
    target: str
    relation: str
    description: str
    quote: QuoteRef


@dataclass
class Memory:
    concepts: list[ConceptItem] = field(default_factory=list)
    relations: list[RelationItem] = field(default_factory=list)
    gate: GateReport = field(default_factory=GateReport)


def name_key(name: str) -> str:
    text = unicodedata.normalize("NFKC", name).casefold()
    return re.sub(r"[^a-z0-9À-￿]+", " ", text).strip()[:200]


def windows(chunks: list[Chunk], pages: list[str]) -> list[str]:
    """Group chunks (skipping references) into windows of about WINDOW_CHARS, with page markers."""
    out: list[str] = []
    current: list[str] = []
    size = 0
    last_page = 0
    for ch in chunks:
        if ch.is_references:
            continue
        marker = f"[p.{ch.page_no}] " if ch.page_no != last_page else ""
        last_page = ch.page_no
        piece = f"{marker}{ch.text}"
        if current and size + len(piece) > WINDOW_CHARS:
            out.append("\n\n".join(current))
            current, size, last_page = [], 0, 0
            piece = f"[p.{ch.page_no}] {ch.text}"
            last_page = ch.page_no
        current.append(piece)
        size += len(piece)
    if current:
        out.append("\n\n".join(current))
    return out


def _page_of(item: dict[str, Any]) -> int | None:
    page = item.get("page")
    return int(page) if isinstance(page, int | float) and not isinstance(page, bool) else None


def _ask_window(llm: LLM, model: str, text: str) -> dict[str, Any]:
    raw = llm.complete(model=model, system=SYSTEM, user=text, stage="memory")
    data = parse_json(raw)
    if not isinstance(data, dict):
        raise ModelOutputError("The concept list did not have the expected shape.")
    return data


def _repair(
    llm: LLM, model: str, window: str, failed: list[tuple[int, str]]
) -> dict[int, tuple[str, int | None]]:
    listing = "\n".join(f"{i}: {desc}" for i, desc in failed)
    try:
        raw = llm.complete(
            model=model,
            system=REPAIR,
            user=f"Items:\n{listing}\n\nText:\n{window}",
            stage="memory",
        )
        data = parse_json(raw)
    except LLMError:
        return {}
    fixes: dict[int, tuple[str, int | None]] = {}
    for entry in data.get("fixed", []) if isinstance(data, dict) else []:
        if isinstance(entry, dict) and isinstance(entry.get("id"), int):
            quote = entry.get("quote")
            if isinstance(quote, str):
                fixes[entry["id"]] = (quote, _page_of(entry))
    return fixes


def _gate(
    items: list[dict[str, Any]],
    describe: Any,
    page_text: dict[int, str],
    window: str,
    llm: LLM,
    model: str,
    report: GateReport,
) -> list[tuple[dict[str, Any], QuoteMatch]]:
    """Verify each item's quote. One repair call for the failures. Returns survivors."""
    good: list[tuple[dict[str, Any], QuoteMatch]] = []
    failed: list[int] = []
    for i, item in enumerate(items):
        report.checked += 1
        quote = item.get("quote")
        match = verify_quote(page_text, quote, _page_of(item)) if isinstance(quote, str) else None
        if match:
            report.passed += 1
            good.append((item, match))
        else:
            failed.append(i)
    if failed:
        fixes = _repair(llm, model, window, [(i, describe(items[i])) for i in failed])
        for i in failed:
            fixed = fixes.get(i)
            match = verify_quote(page_text, fixed[0], fixed[1]) if fixed else None
            if match:
                report.repaired += 1
                good.append((items[i], match))
            else:
                report.dropped += 1
    return good


def build_memory(
    chunks: list[Chunk],
    pages: list[str],
    llm: LLM,
    model: str,
    *,
    workers: int = 2,
) -> Memory:
    """Run the concept pass over the paper and keep only what is backed by a verified quote."""
    page_text = {i: t for i, t in enumerate(pages, start=1)}
    parts = windows(chunks, pages)
    memory = Memory()
    if not parts:
        return memory

    def one(part: str) -> tuple[dict[str, Any], str] | None:
        try:
            return _ask_window(llm, model, part), part
        except LLMError:
            return None  # one bad window must not lose the whole paper

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        answers = [a for a in pool.map(one, parts) if a]
    if not answers:
        raise LLMError("The language model could not read the paper. Please try again later.")

    by_key: dict[str, ConceptItem] = {}
    pending_rel: list[tuple[dict[str, Any], QuoteMatch]] = []
    for data, part in answers:
        raw_concepts = [c for c in data.get("concepts", []) if _valid_concept(c)][:PER_WINDOW]
        raw_rels = [r for r in data.get("relations", []) if _valid_relation(r)][: PER_WINDOW * 2]
        items = [("c", c) for c in raw_concepts] + [("r", r) for r in raw_rels]
        survivors = _gate(
            [x[1] for x in items],
            _describe,
            page_text,
            part,
            llm,
            model,
            memory.gate,
        )
        concept_ids = {id(c) for c in raw_concepts}
        for item, match in survivors:
            if id(item) in concept_ids:
                _merge_concept(by_key, item, match)
            else:
                pending_rel.append((item, match))

    ranked = sorted(by_key.values(), key=lambda c: (-c.importance, c.name))[:MAX_CONCEPTS]
    memory.concepts = ranked
    keys = {name_key(c.name) for c in ranked}
    aliases = {name_key(a): name_key(c.name) for c in ranked for a in c.aliases}
    seen: set[tuple[str, str, str]] = set()
    for item, match in pending_rel:
        src = _resolve(str(item["source"]), keys, aliases)
        dst = _resolve(str(item["target"]), keys, aliases)
        rel = item["relation"] if item["relation"] in RELATIONS else "related_to"
        if not src or not dst or src == dst or (src, dst, rel) in seen:
            continue
        seen.add((src, dst, rel))
        names = {name_key(c.name): c.name for c in ranked}
        memory.relations.append(
            RelationItem(
                names[src],
                names[dst],
                rel,
                " ".join(str(item.get("description") or "").split())[:400],
                QuoteRef(match.page_no, match.start, match.end, match.text),
            )
        )
    return memory


def _describe(item: dict[str, Any]) -> str:
    if "name" in item:
        return f"{item['name']}: {item.get('definition', '')}"
    return f"{item.get('source', '')} -> {item.get('target', '')}: {item.get('description', '')}"


def _valid_concept(c: Any) -> bool:
    return (
        isinstance(c, dict)
        and bool(str(c.get("name") or "").strip())
        and bool(str(c.get("definition") or "").strip())
        and bool(c.get("quote"))
    )


def _valid_relation(r: Any) -> bool:
    return (
        isinstance(r, dict)
        and bool(str(r.get("source") or "").strip())
        and bool(str(r.get("target") or "").strip())
        and bool(r.get("quote"))
    )


def _resolve(name: str, keys: set[str], aliases: dict[str, str]) -> str | None:
    key = name_key(name)
    if key in keys:
        return key
    return aliases.get(key)


def _merge_concept(by_key: dict[str, ConceptItem], item: dict[str, Any], match: QuoteMatch) -> None:
    name = " ".join(str(item["name"]).split())[:200]
    key = name_key(name)
    if not key:
        return
    kind = item.get("kind") if item.get("kind") in KINDS else "concept"
    try:
        importance = max(1, min(5, int(item.get("importance") or 3)))
    except (TypeError, ValueError):
        importance = 3
    definition = " ".join(str(item.get("definition") or "").split())[:800]
    aliases = [
        " ".join(a.split())[:100]
        for a in (item.get("aliases") or [])
        if isinstance(a, str) and a.strip()
    ][:6]
    new = ConceptItem(
        name,
        str(kind),
        definition,
        importance,
        aliases,
        QuoteRef(match.page_no, match.start, match.end, match.text),
    )
    old = by_key.get(key)
    if old is None or new.importance > old.importance:
        if old is not None:
            new.aliases = sorted({*new.aliases, *old.aliases})[:6]
        by_key[key] = new
    else:
        old.aliases = sorted({*old.aliases, *aliases})[:6]
