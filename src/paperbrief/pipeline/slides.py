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
* All text is plain text. The web page escapes it, so a paper's own wording cannot inject markup.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from paperbrief.pipeline.llm import LLM, LLMError, ModelOutputError, parse_json
from paperbrief.pipeline.memory import Memory
from paperbrief.pipeline.outline import ARC, ARC_TITLES
from paperbrief.pipeline.quotes import verify_quote

SCHEMA_VERSION = 1
KINDS = ("text", "steps", "compare", "quote")
MAX_PER_PART = 6
MAX_STEPS = 6
MAX_TOKENS = 14
MAX_CLAIMS = 3
PART_TEXT_CHARS = 9000
EVIDENCE_PER_PART = 12

# How many slides each part gets, and what they should do.
PART_PLAN: dict[str, str] = {
    "problem": (
        "2 or 3 slides. Say the problem in plain words with one everyday example. "
        "Use kind text. Make the first slide the hook: why should a student care?"
    ),
    "background": (
        "2 or 3 slides. Teach what a newcomer must know first. Most of this is general "
        'background: set "background": true on slides that are not about this paper itself. '
        "Include one everyday example (for example an analogy)."
    ),
    "before": (
        "2 or 3 slides. How people did it before this paper, and what went wrong with that. "
        "Include one slide of kind compare: before (the old way and its problem) against "
        "what people wanted."
    ),
    "story": (
        "2 or 3 slides. How the idea came, what the researchers did, what they found and how "
        "it solved the problem. Include one slide of kind quote with the paper's key sentence."
    ),
    "technique": (
        "4 to 6 slides. The full technique, step by step, easy to follow. Include at least one "
        "slide of kind steps (3 to 6 steps) and, if it helps, a short example sentence as "
        "tokens that the steps light up. Include one slide of kind compare (without vs with the "
        "technique) and one slide of kind quote."
    ),
}

SYSTEM = f"""You are an expert teacher who turns one part of a research paper into explainer \
slides for a curious student. Easy level, warm and clear, never childish. Short sentences.
One idea per slide. You will get the part of the story to write, the paper's own text with \
[p.N] page markers, and numbered quotes [Q1], [Q2] that were already checked against the paper.

Answer with one JSON object only, no other text, no markdown:
{{"slides": [
  {{"kind": "{"|".join(KINDS)}",
    "heading": "short headline, at most 90 characters",
    "body": "1 to 3 plain sentences",
    "bullets": ["optional, up to 4 short points, kind text"],
    "example": "optional everyday example or analogy, one or two sentences",
    "background": false,
    "steps": [{{"label": "2 to 4 words", "detail": "one sentence",
               "highlight": [0, 1]}}],
    "tokens": ["optional", "short", "example", "sentence", "words"],
    "before": {{"label": "the old way", "points": ["..."]}},
    "after": {{"label": "the new way", "points": ["..."]}},
    "claims": [{{"text": "one statement this slide makes about the paper",
                "quote_id": 3}},
               {{"text": "another statement",
                "quote": "sentence copied word for word from the text", "page": 4}}],
    "unsure": ["anything you inferred or are not sure the paper says"]}}
]}}
Rules:
- "steps" is for kind steps only (3 to {MAX_STEPS} steps). "tokens" (at most {MAX_TOKENS}) are \
optional words of one short example; each step's "highlight" lists the token numbers (from 0) \
that the step is about. Leave tokens out if they do not help.
- "before" and "after" are for kind compare only, 1 to 3 points each.
- Kind quote shows one claim's quote on a card; give it a heading and a body that says why the \
quote matters.
- Every statement about what THIS paper says, did or found goes in "claims" with a quote. Prefer \
"quote_id" from the numbered list. A copied "quote" must match the text exactly, character for \
character, one full sentence, at most 500 characters. Never change or translate a quote.
- General knowledge that is not from this paper: set "background": true. It needs no quote.
- Never invent numbers, results, names or citations. Put doubts in "unsure".
- Write plain text only: no HTML, no markdown, no emoji."""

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


def _clean_steps(raw: Any, token_count: int) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        label, detail = _clean(item.get("label"), 60), _clean(item.get("detail"), 240)
        if not label and not detail:
            continue
        marks = [_as_int(i) for i in item.get("highlight") or [] if _as_int(i) is not None]
        steps.append(
            {
                "label": label or detail[:40],
                "detail": detail,
                "highlight": sorted({i for i in marks if i is not None and 0 <= i < token_count}),
            }
        )
    return steps[:MAX_STEPS]


def _clean_side(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    points = _clean_list(raw.get("points"), 200, 3)
    if not points:
        return None
    return {"label": _clean(raw.get("label"), 60), "points": points}


def clean_slide(raw: Any, part: str) -> dict[str, Any] | None:
    """One slide from the model, reduced to the known fields, or None if it is unusable.
    Claims keep their raw quote or quote id here; the gate resolves them afterwards."""
    if not isinstance(raw, dict):
        return None
    heading = _clean(raw.get("heading"), 120)
    body = _clean(raw.get("body"), 600)
    bullets = _clean_list(raw.get("bullets"), 200, 4)
    kind = raw.get("kind") if raw.get("kind") in KINDS else "text"
    tokens = _clean_list(raw.get("tokens"), 24, MAX_TOKENS) if kind == "steps" else []
    steps = _clean_steps(raw.get("steps"), len(tokens)) if kind == "steps" else []
    before, after = _clean_side(raw.get("before")), _clean_side(raw.get("after"))
    if kind == "steps" and len(steps) < 2:
        kind, tokens = "text", []
        bullets = bullets or [s["label"] for s in steps]
        steps = []
    if kind == "compare" and not (before and after):
        kind, before, after = "text", None, None
    if kind != "compare":
        before = after = None
    if not heading or not (body or bullets or steps or before):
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
        "body": body,
        "bullets": bullets if kind == "text" else [],
        "example": _clean(raw.get("example"), 400),
        "background": bool(raw.get("background")),
        "steps": steps,
        "tokens": tokens,
        "before": before,
        "after": after,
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


def finish_slide(slide: dict[str, Any]) -> None:
    """After the gate: a quote slide needs a verified quote, and every slide gets its status."""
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


# ------------------------------------------------------------------------------- the deck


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
            "status": "title",
            "quotes": [],
            "unsure": [],
        }
    ]
    for slides, window, _chosen in results:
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
            finish_slide(s)
        deck_slides.extend(slides)
    deck_slides.append(
        {
            "part": None,
            "kind": "recap",
            "heading": "The story in five lines",
            "body": "",
            "bullets": [f"{a['title']}: {a['headline']}" for a in outline["arc"]],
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
