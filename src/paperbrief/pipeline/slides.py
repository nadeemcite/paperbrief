"""Explainer slides: the story arc as structured data (never HTML or JavaScript).

The model fills a small JSON schema, one call per story part, and this module checks it:

* Arc order is enforced by code: title, then problem, background, before, story, technique, then
  a recap. The model cannot reorder parts or leave one out.
* Every claim that comes from the paper carries a quote. A quote is either one the memory step
  already verified (referred to by id) or a new one that must pass the verbatim gate (G1) after at
  most one repair call. What is stored is the paper's own wording, never the model's copy.
* A claim whose quote cannot be verified is kept visible but labelled: it goes to the slide's
  "Unsure" box. A slide with no verified claim at all is marked ungrounded. Slides that only give
  general background are labelled "Background" and need no quote.
* Illustrations are picked from a fixed library (see visuals.py) and filled with plain data. A
  chart may only show numbers the paper's own text states. The concept map is made by the server
  from the paper's memory graph, not by the model.
* All text is plain text. The web page escapes it, so a paper's own wording cannot inject markup.

Version 1 decks (kinds text, steps, compare, quote) are still readable: `present` turns steps into
a flow illustration and compare into a scenario illustration when a deck is shown.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from paperbrief.pipeline import visuals as viz
from paperbrief.pipeline.llm import LLM, LLMError, ModelOutputError, parse_json
from paperbrief.pipeline.memory import Memory, name_key
from paperbrief.pipeline.outline import ARC, ARC_TITLES
from paperbrief.pipeline.quotes import verify_quote

SCHEMA_VERSION = 2
KINDS = ("text", "quote")
LEGACY_KINDS = ("steps", "compare")  # version 1 only
MAX_PER_PART = 6
MAX_CLAIMS = 3
MAX_BULLETS = 3
PART_TEXT_CHARS = 9000
EVIDENCE_PER_PART = 12
MAP_NODES = 7

# How many slides each part gets, and what they should do.
PART_PLAN: dict[str, str] = {
    "problem": (
        '3 slides. Slide 1 is the hook: give it a "hook" question that makes a student curious, '
        "then say the problem in plain words with an everyday picture (use a scene or a timeline). "
        "Slide 2 shows who feels the problem and how. Slide 3 says what is at stake. "
        "Every slide has an illustration."
    ),
    "background": (
        "3 slides. Teach what a newcomer must know first, one idea per slide, each with an "
        "illustration (anatomy, flow, scene or simulator). Most of this is general background: set "
        '"background": true on slides that are not about this paper itself. Use one everyday '
        "analogy as a scene."
    ),
    "before": (
        "3 slides. How people did it before this paper, and where that went wrong. One slide is a "
        "scenario: the old way playing out step by step, with problem_at at the step where it "
        "breaks, against what people wanted. Another shows the cost or the limit (a chart if the "
        "paper states numbers, otherwise a simulator or timeline)."
    ),
    "story": (
        "3 or 4 slides. How the idea came, what the researchers did, what they found, how it "
        "solved the problem. Use a timeline or scene for the idea, a chart for the paper's "
        "results when the text states numbers, and one slide of kind quote with the key sentence."
    ),
    "technique": (
        "4 or 5 slides. The full technique, step by step, easy to follow. Use a flow (3 to 6 "
        "steps) for the whole method, an anatomy for the main part, a scenario of without against "
        "with the technique, and a simulator if one setting matters. Add one slide of kind quote "
        "and end with a takeaway slide."
    ),
}

SYSTEM = f"""You are an expert teacher who turns one part of a research paper into lively \
explainer slides for a curious student. Easy level, warm and clear, never childish. Short \
sentences. One idea per slide, and every slide must fit on one screen. You will get the part of \
the story to write, the paper's own text with [p.N] page markers, and numbered quotes [Q1], [Q2] \
that were already checked against the paper.

Answer with one JSON object only, no other text, no markdown:
{{"slides": [
  {{"kind": "text or quote",
    "heading": "short headline, at most 70 characters",
    "hook": "optional: one question that makes the student curious, at most 100 characters",
    "body": "one or two short sentences, at most 40 words",
    "bullets": ["optional, up to {MAX_BULLETS} points of at most 12 words"],
    "example": "optional everyday example or analogy, one sentence",
    "background": false,
    "visuals": [ILLUSTRATION],
    "claims": [{{"text": "one statement this slide makes about the paper", "quote_id": 3}},
               {{"text": "another statement",
                "quote": "sentence copied word for word from the text", "page": 4}}],
    "unsure": ["anything you inferred or are not sure the paper says"]}}
]}}

An ILLUSTRATION is one of these (pick the one that teaches the slide best; at most 2 per slide, \
different types; do not use the same type on two slides in a row). Give about one slide in \
three TWO illustrations that show the idea from different sides (for example a flow plus an \
anatomy, or a chart plus a timeline), and give most slides a hook question. Each has an optional \
"caption" (one sentence, at most 100 characters). Text inside is short and plain.
- flow: {{"type": "flow", "loop": false, "nodes": [{{"label": "2-4 words", "detail": "one \
sentence", "icon": "gear"}}]}}  (2 to 6 nodes; a dot travels along the arrows; loop true if the \
last step feeds the first)
- scenario: {{"type": "scenario", "metric": "what the bar measures, e.g. Memory needed", \
"before": {{"label": "Old way", "steps": ["3 or 4 short steps"], "problem_at": 2, \
"outcome": "what ended up happening", "level": 90}}, "after": {{"label": "New way", "steps": \
["..."], "outcome": "...", "level": 15}}}}  (both sides play out together; level is 0 to 100 \
and is a made-up scale for the metric; problem_at is the step number from 0 where the old way \
breaks)
- chart: {{"type": "chart", "shape": "bars" or "line", "title": "...", "unit": "%", \
"highlight": 1, "items": [{{"label": "...", "value": 71.5}}]}}  (2 to 8 items; use ONLY numbers \
that the paper's text states, copied exactly as written; if the text has no usable numbers, do \
not use a chart)
- anatomy: {{"type": "anatomy", "center": "the thing", "parts": [{{"label": "2-4 words", \
"note": "one sentence"}}]}}  (2 to 6 labelled parts that draw in around one thing)
- simulator: {{"type": "simulator", "knob": {{"label": "the setting the student can move", \
"low": "few", "high": "many"}}, "meters": [{{"label": "what changes", "at_low": 20, \
"at_high": 90}}], "readout": ["sentence when low", "sentence in the middle", "sentence when \
high"]}}  (1 to 3 meters, values 0 to 100, made-up scale; a slider moves the meters)
- timeline: {{"type": "timeline", "events": [{{"when": "1950s", "label": "short", "detail": \
"one sentence"}}]}}  (3 to 6 events in order)
- scene: {{"type": "scene", "actors": [{{"icon": "person", "label": "Student"}}], "beats": \
[{{"text": "one sentence", "focus": [0], "arrow": [0, 1]}}]}}  (2 to 4 actors act out an \
analogy; 2 to 5 beats; focus lists the actors to light up, arrow is [from, to] or null)
Icons you may use: {", ".join(viz.ICONS)}.

Rules:
- Every statement about what THIS paper says, did or found goes in "claims" with a quote. Prefer \
"quote_id" from the numbered list. A copied "quote" must match the text exactly, character for \
character, one full sentence, at most 500 characters. Never change or translate a quote.
- Kind quote shows one claim's quote on a card; give it a heading and a body that says why the \
quote matters.
- Illustrations other than a chart are made-up teaching pictures. Do not present them as the \
paper's own data. Never invent numbers, results, names or citations for the paper.
- General knowledge that is not from this paper: set "background": true. It needs no quote.
- Put doubts in "unsure". Write plain text only: no HTML, no markdown, no emoji."""

REPAIR = """Some quotes you gave were not found word for word in the text. For each item, copy the \
exact sentence from the text that supports it. If there is none, answer null for that item.
Answer with one JSON object only: {"fixed": [{"id": 0, "quote": "...", "page": 1}, ...]}
with one entry per item id given. Never write a quote that is not in the text."""


@dataclass
class Evidence:
    """A quote the memory step already verified, offered to the model by number."""

    id: int
    page: int
    text: str
    label: str


def collect_evidence(memory: Memory) -> list[Evidence]:
    """Every distinct verified quote in the paper memory, concepts first (most important first)."""
    out: list[Evidence] = []
    seen: set[tuple[int, int, int]] = set()

    def add(q: Any, label: str) -> None:
        key = (q.page_no, q.start, q.end)
        if key in seen:
            return
        seen.add(key)
        out.append(Evidence(len(out) + 1, q.page_no, q.text, label))

    for c in sorted(memory.concepts, key=lambda c: (-c.importance, c.name)):
        add(c.quote, c.name)
    for r in memory.relations:
        add(r.quote, f"{r.source} / {r.target}")
    return out


def _part_pages(outline_part: dict[str, Any], page_count: int) -> list[int]:
    pages = [p for p in outline_part.get("pages", []) if 1 <= p <= page_count]
    return pages[:6] or list(range(1, min(page_count, 3) + 1))


def _part_text(pages: list[str], numbers: list[int]) -> str:
    out: list[str] = []
    size = 0
    for n in numbers:
        piece = f"[p.{n}] {pages[n - 1].strip()}"
        room = PART_TEXT_CHARS - size
        if room <= 200:
            break
        out.append(piece[:room])
        size += len(piece[:room])
    return "\n\n".join(out)


def _part_evidence(evidence: list[Evidence], numbers: list[int]) -> list[Evidence]:
    near = set(numbers) | {n + 1 for n in numbers} | {n - 1 for n in numbers}
    ranked = sorted(evidence, key=lambda e: (e.page not in near, e.id))
    return sorted(ranked[:EVIDENCE_PER_PART], key=lambda e: e.id)


def _clean(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def _clean_list(value: Any, limit: int, count: int) -> list[str]:
    if not isinstance(value, list):
        return []
    items = [_clean(v, limit) for v in value if isinstance(v, str | int | float)]
    return [i for i in items if i][:count]


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _legacy_visuals(raw: dict[str, Any]) -> list[dict[str, Any]]:
    """Version 1 steps and compare slides, as the illustrations that replaced them."""
    out: list[dict[str, Any]] = []
    steps = [s for s in raw.get("steps") or [] if isinstance(s, dict)]
    if raw.get("kind") == "steps" and len(steps) >= 2:
        nodes = [
            {"label": s.get("label") or s.get("detail"), "detail": s.get("detail")} for s in steps
        ]
        v = viz.clean_visual({"type": "flow", "nodes": nodes})
        out += [v] if v else []
    before, after = raw.get("before"), raw.get("after")
    if raw.get("kind") == "compare" and isinstance(before, dict) and isinstance(after, dict):

        def side(x: dict[str, Any], bad: bool) -> dict[str, Any]:
            points = [p for p in x.get("points") or [] if isinstance(p, str)]
            return {
                "label": x.get("label"),
                "steps": points[:4] if len(points) >= 2 else [*points, "…"][:2] or ["…", "…"],
                "outcome": points[-1] if points else "",
                "level": 85 if bad else 20,
                "problem_at": (len(points[:4]) - 1) if bad and points else None,
            }

        v = viz.clean_visual(
            {"type": "scenario", "before": side(before, True), "after": side(after, False)}
        )
        out += [v] if v else []
    return out


def clean_slide(raw: Any, part: str) -> dict[str, Any] | None:
    """One slide from the model, reduced to the known fields, or None if it is unusable.
    Claims keep their raw quote or quote id here; the gate resolves them afterwards."""
    if not isinstance(raw, dict):
        return None
    heading = _clean(raw.get("heading"), 120)
    body = _clean(raw.get("body"), 500)
    bullets = _clean_list(raw.get("bullets"), 160, MAX_BULLETS)
    kind = raw.get("kind") if raw.get("kind") in KINDS else "text"
    visuals = viz.clean_visuals(raw.get("visuals"), viz.MODEL_TYPES)
    if not visuals and raw.get("kind") in LEGACY_KINDS:
        visuals = viz.clean_visuals(_legacy_visuals(raw), viz.MODEL_TYPES)
    if not heading or not (body or bullets or visuals):
        return None
    claims = []
    for c in raw.get("claims") or []:
        if not isinstance(c, dict):
            continue
        text = _clean(c.get("text"), 300)
        quote_id = _as_int(c.get("quote_id"))
        quote = c.get("quote") if isinstance(c.get("quote"), str) else None
        if text and (quote_id is not None or quote):
            claims.append(
                {"text": text, "quote_id": quote_id, "quote": quote, "page": _as_int(c.get("page"))}
            )
        elif text:
            claims.append({"text": text, "quote_id": None, "quote": None, "page": None})
    return {
        "part": part,
        "kind": kind,
        "heading": heading,
        "hook": _clean(raw.get("hook"), 140),
        "body": body,
        "bullets": bullets,
        "example": _clean(raw.get("example"), 300),
        "background": bool(raw.get("background")),
        "visuals": visuals,
        "claims": claims[:MAX_CLAIMS],
        "unsure": _clean_list(raw.get("unsure"), 300, 3),
    }


def parse_part(text: str, part: str) -> list[dict[str, Any]]:
    data = parse_json(text)
    items = data.get("slides") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise ModelOutputError("The slides did not have the expected shape.")
    slides = [s for s in (clean_slide(i, part) for i in items) if s]
    if not slides:
        raise ModelOutputError("The slides for one part were empty.")
    return slides[:MAX_PER_PART]


# ------------------------------------------------------------------------------- the gate


@dataclass
class GroundingTally:
    claims: int = 0
    verified: int = 0
    repaired: int = 0
    unverified: int = 0


def _repair(
    llm: LLM, model: str, window: str, failed: list[tuple[int, str]], max_tokens: int | None
) -> dict[int, tuple[str, int | None]]:
    listing = "\n".join(f"{i}: {text}" for i, text in failed)
    try:
        raw = llm.complete(
            model=model,
            system=REPAIR,
            user=f"Items:\n{listing}\n\nText:\n{window}",
            stage="slides",
            max_tokens=max_tokens,
        )
        data = parse_json(raw)
    except LLMError:
        return {}
    fixes: dict[int, tuple[str, int | None]] = {}
    for entry in data.get("fixed", []) if isinstance(data, dict) else []:
        if isinstance(entry, dict) and isinstance(entry.get("id"), int):
            if isinstance(entry.get("quote"), str):
                fixes[entry["id"]] = (entry["quote"], _as_int(entry.get("page")))
    return fixes


def ground_slides(
    slides: list[dict[str, Any]],
    *,
    evidence: dict[int, Evidence],
    page_text: dict[int, str],
    window: str,
    translated: bool,
    llm: LLM,
    model: str,
    tally: GroundingTally,
    max_tokens: int | None = None,
) -> None:
    """Turn each slide's raw claims into `quotes` (verified) and `unsure` notes, in place."""
    pending: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for slide in slides:
        slide["quotes"] = []
        for claim in slide.pop("claims"):
            tally.claims += 1
            ev = evidence.get(claim["quote_id"]) if claim["quote_id"] is not None else None
            if ev is not None:
                tally.verified += 1
                _add_quote(slide, claim["text"], ev.text, ev.page, translated)
                continue
            match = None
            if claim["quote"]:
                match = verify_quote(page_text, claim["quote"], claim["page"])
            if match:
                tally.verified += 1
                _add_quote(slide, claim["text"], match.text, match.page_no, translated)
            elif claim["quote"]:
                pending.append((slide, claim))
            else:
                tally.unverified += 1
                _unsure(slide, claim["text"])
    if not pending:
        return
    fixes = _repair(
        llm, model, window, [(i, claim["text"]) for i, (_, claim) in enumerate(pending)], max_tokens
    )
    for i, (slide, claim) in enumerate(pending):
        fixed = fixes.get(i)
        match = verify_quote(page_text, fixed[0], fixed[1]) if fixed else None
        if match:
            tally.verified += 1
            tally.repaired += 1
            _add_quote(slide, claim["text"], match.text, match.page_no, translated)
        else:
            tally.unverified += 1
            _unsure(slide, claim["text"])


def _add_quote(slide: dict[str, Any], claim: str, text: str, page: int, translated: bool) -> None:
    slide["quotes"].append({"claim": claim, "text": text, "page": page, "translated": translated})


def _unsure(slide: dict[str, Any], claim: str) -> None:
    note = f"No matching quote was found in the paper for: {claim}"
    slide["unsure"] = [*slide["unsure"], note][:4]


def finish_slide(slide: dict[str, Any], window: str = "") -> None:
    """After the gate: a quote slide needs a verified quote, a chart needs numbers that the paper
    states, and every slide gets its status."""
    if slide["kind"] == "quote" and not slide["quotes"]:
        slide["kind"] = "text"
        if not slide["body"] and slide["unsure"]:
            slide["body"] = slide["heading"]
    if slide["background"] and not slide["quotes"]:
        slide["status"] = "background"
    elif slide["quotes"]:
        slide["status"] = "grounded"
    else:
        slide["status"] = "ungrounded"
        if not slide["unsure"]:
            slide["unsure"] = ["No quote from the paper backs this slide. Please check it."]
    kept = []
    for v in slide["visuals"]:
        if v["type"] == "chart":
            # numbers are the paper's claim: only on a backed slide, and only ones the text states
            v = viz.keep_stated_numbers(v, window) if slide["status"] == "grounded" else None
        if v:
            kept.append(v)
    slide["visuals"] = kept


# ------------------------------------------------------------------------------- the deck


def _map_slide(memory: Memory, part: str) -> list[dict[str, Any]]:
    """A concept map slide made from the paper's memory graph, with the graph's verified quotes.
    Returns an empty list when the graph is too small to draw."""
    concepts = {name_key(c.name): c for c in memory.concepts}
    edges = [
        r
        for r in memory.relations
        if name_key(r.source) in concepts
        and name_key(r.target) in concepts
        and name_key(r.source) != name_key(r.target)
    ]
    degree: dict[str, int] = {}
    for r in edges:
        for key in (name_key(r.source), name_key(r.target)):
            degree[key] = degree.get(key, 0) + 1
    ranked = sorted(
        concepts.values(),
        key=lambda c: (-(degree.get(name_key(c.name), 0) > 0), -c.importance, c.name),
    )[:MAP_NODES]
    index = {name_key(c.name): i for i, c in enumerate(ranked)}
    links = [
        {
            "from": index[name_key(r.source)],
            "to": index[name_key(r.target)],
            "label": r.relation.replace("_", " "),
        }
        for r in edges
        if name_key(r.source) in index and name_key(r.target) in index
    ]
    visual = viz.clean_visual(
        {
            "type": "map",
            "caption": "Each box is an idea the paper uses. Arrows show how the ideas connect.",
            "nodes": [{"label": c.name} for c in ranked],
            "links": links,
        }
    )
    if visual is None:
        return []
    quotes = []
    used = {(c["from"], c["to"]) for c in visual["links"]}
    for r in edges:
        if (index.get(name_key(r.source)), index.get(name_key(r.target))) in used and len(
            quotes
        ) < 2:
            quotes.append(
                {
                    "claim": r.description or "",
                    "text": r.quote.text,
                    "page": r.quote.page_no,
                    "translated": False,
                }
            )
    top = ranked[0]
    if not quotes:
        quotes.append(
            {
                "claim": top.definition,
                "text": top.quote.text,
                "page": top.quote.page_no,
                "translated": False,
            }
        )
    return [
        {
            "part": part,
            "kind": "text",
            "heading": "The big ideas and how they connect",
            "hook": "",
            "body": f"{top.name} is at the heart of this paper. Here is how they fit.",
            "bullets": [],
            "example": "",
            "background": False,
            "visuals": [visual],
            "unsure": [],
            "quotes": quotes,
            "status": "grounded",
        }
    ]


def _ask_part(
    llm: LLM,
    model: str,
    part: str,
    outline: dict[str, Any],
    pages: list[str],
    evidence: list[Evidence],
    max_tokens: int | None,
) -> tuple[list[dict[str, Any]], str, list[Evidence]]:
    entry = next(a for a in outline["arc"] if a["part"] == part)
    numbers = _part_pages(entry, len(pages))
    window = _part_text(pages, numbers)
    chosen = _part_evidence(evidence, numbers)
    quotes = "\n".join(f"[Q{e.id}] p.{e.page} ({e.label}): {e.text[:500]}" for e in chosen)
    user = (
        f"Paper: {outline.get('title', '')}\n"
        f"In one line: {outline.get('one_line', '')}\n"
        f"Key terms: {', '.join(outline.get('key_terms', []))}\n\n"
        f"Write the slides for part: {ARC_TITLES[part]} ({part}).\n"
        f"What this part covers: {entry['headline']}. {entry['summary']}\n"
        f"Plan: {PART_PLAN[part]}\n\n"
        f"Checked quotes you can point to by number:\n{quotes or '(none)'}\n\n"
        f"The paper's text:\n{window}"
    )
    last: ModelOutputError | None = None
    for _ in range(2):
        raw = llm.complete(
            model=model, system=SYSTEM, user=user, stage="slides", max_tokens=max_tokens
        )
        try:
            return parse_part(raw, part), window, chosen
        except ModelOutputError as exc:
            last = exc
    raise last or ModelOutputError("The slides could not be made.")


def build_slides(
    outline: dict[str, Any],
    pages: list[str],
    memory: Memory,
    llm: LLM,
    model: str,
    *,
    translated: bool = False,
    workers: int = 2,
    max_tokens: int | None = None,
) -> dict[str, Any]:
    """The whole deck: title, the five parts in arc order, recap, and the grounding report."""
    evidence = collect_evidence(memory)
    by_id = {e.id: e for e in evidence}
    page_text = {i: t for i, t in enumerate(pages, start=1)}
    tally = GroundingTally()

    def one(part: str) -> tuple[list[dict[str, Any]], str, list[Evidence]]:
        return _ask_part(llm, model, part, outline, pages, evidence, max_tokens)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        results = list(pool.map(one, ARC))  # map keeps arc order and re-raises the first error

    deck_slides: list[dict[str, Any]] = [
        {
            "part": None,
            "kind": "title",
            "heading": outline.get("title") or "Untitled paper",
            "body": outline.get("one_line", ""),
            "level": outline.get("level", "medium"),
            "visuals": [],
            "status": "title",
            "quotes": [],
            "unsure": [],
        }
    ]
    for part, (slides, window, _chosen) in zip(ARC, results, strict=True):
        ground_slides(
            slides,
            evidence=by_id,
            page_text=page_text,
            window=window,
            translated=translated,
            llm=llm,
            model=model,
            tally=tally,
            max_tokens=max_tokens,
        )
        for s in slides:
            finish_slide(s, window)
        if part == "technique":
            slides = [*_map_slide(memory, part), *slides]
        deck_slides.extend(slides)
    deck_slides.append(
        {
            "part": None,
            "kind": "recap",
            "heading": "The story in five lines",
            "body": "",
            "bullets": [f"{a['title']}: {a['headline']}" for a in outline["arc"]],
            "visuals": [],
            "status": "recap",
            "quotes": [],
            "unsure": [],
        }
    )
    for i, s in enumerate(deck_slides, start=1):
        s["id"] = i
    return {
        "version": SCHEMA_VERSION,
        "title": outline.get("title", ""),
        "one_line": outline.get("one_line", ""),
        "translated": translated,
        "slides": deck_slides,
        "grounding": grounding_report(deck_slides, tally),
    }


def grounding_report(slides: list[dict[str, Any]], tally: GroundingTally | None = None) -> dict:
    content = [s for s in slides if s["status"] in ("grounded", "ungrounded", "background")]
    grounded = sum(1 for s in content if s["status"] == "grounded")
    report = {
        "slides": len(slides),
        "content_slides": len(content),
        "grounded": grounded,
        "background": sum(1 for s in content if s["status"] == "background"),
        "ungrounded": sum(1 for s in content if s["status"] == "ungrounded"),
        "quotes": sum(len(s["quotes"]) for s in slides),
        "illustrations": sum(len(s.get("visuals", [])) for s in slides),
    }
    if tally is not None:
        report.update(
            claims=tally.claims,
            verified=tally.verified,
            repaired=tally.repaired,
            unverified=tally.unverified,
        )
    return report


def arc_order_ok(deck: dict[str, Any]) -> bool:
    """True if the deck is title, then parts in arc order (each present), then recap."""
    slides = deck.get("slides", [])
    if not slides or slides[0].get("kind") != "title" or slides[-1].get("kind") != "recap":
        return False
    seen: list[str] = []
    for s in slides[1:-1]:
        if s.get("part") not in ARC:
            return False
        if not seen or seen[-1] != s["part"]:
            seen.append(s["part"])
    return seen == list(ARC)


def quote_texts(deck: dict[str, Any]) -> list[tuple[int, str]]:
    """(page, text) of every quote in the deck, for re-checking against the paper."""
    return [(q["page"], q["text"]) for s in deck.get("slides", []) for q in s.get("quotes", [])]


def present(deck: dict[str, Any]) -> dict[str, Any]:
    """A deck ready to show: old (version 1) slides become illustrations, every illustration is
    checked again, and each gets its plain-text version. The stored deck is not changed."""
    slides = []
    for raw in deck.get("slides", []):
        s = dict(raw)
        found = viz.clean_visuals(s.get("visuals"))
        if not found and s.get("kind") in LEGACY_KINDS:
            found = viz.clean_visuals(_legacy_visuals(s))
        if s.get("kind") in LEGACY_KINDS:
            s["kind"] = "text"
        s["hook"] = _clean(s.get("hook"), 140)
        s["visuals"] = [{**v, "summary": viz.summary(v)} for v in found]
        s.setdefault("quotes", [])
        s.setdefault("unsure", [])
        s.setdefault("bullets", [])
        slides.append(s)
    return {**deck, "slides": slides}
