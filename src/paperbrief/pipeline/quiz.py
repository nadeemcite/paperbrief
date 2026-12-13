"""The quiz bank: up to 100 interview-style multiple choice questions per paper.

Making the bank (batch, then top up):

1. The paper's text is split into windows. Many small model calls each write a handful of
   questions about one window from one angle (ideas, reasons, scenarios, results, limits, old
   versus new). Calls run side by side.
2. Every question is checked in code: exactly four distinct options, exactly one answer key, no
   "all of the above", sensible lengths, and a quote. The quote is one the memory step already
   verified (by number) or a new one that must pass the verbatim gate. The stored quote is the
   paper's own wording.
3. Near duplicates are dropped (same stem after normalising, or very similar wording).
4. An independent check: a second model call reads only the quote and its surrounding text plus
   the question and options (options in a different order, no key) and must pick the same single
   answer. If it picks another one, says none, or says more than one, the question is rejected.
5. If fewer than 100 remain, more calls top the bank up, avoiding what is already there. The final
   count is reported honestly when the paper has too little material for 100.

Serving an attempt is stateless: `pick_attempt` chooses 10 questions and a shuffled option order
for each, `sign_attempt` puts that in a signed token, and `score_attempt` marks the answers that
come back with the token. Nothing about an attempt is stored.
"""

from __future__ import annotations

import math
import random
import re
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from itsdangerous import BadSignature, URLSafeTimedSerializer

from paperbrief.pipeline.llm import LLM, LLMError, LLMTruncated, ModelOutputError, parse_json
from paperbrief.pipeline.memory import Memory
from paperbrief.pipeline.quotes import normalised, verify_quote
from paperbrief.pipeline.slides import Evidence, collect_evidence

SCHEMA_VERSION = 1
TARGET = 100
PER_CALL = 8
SERVE = 10
OPTION_COUNT = 4
MAX_TOPUP_ROUNDS = 4
PER_QUOTE = 3  # questions that may rest on one quote, before the cap is relaxed
CHECK_BATCH = 10
STEM_MIN, STEM_MAX = 20, 260
OPTION_MAX = 200
EXPLAIN_MIN, EXPLAIN_MAX = 20, 420
CONTEXT_CHARS = 500
SIMILAR = 0.6  # word overlap that counts as the same question
LETTERS = "ABCD"
RETRY_BASE_TOKENS = 16000

ANGLES = (
    "what the key ideas and terms mean",
    "why the authors did things the way they did (reasons, causes and effects)",
    "applying the idea to a new, realistic situation (scenario questions)",
    "what the results and numbers show and how to read them",
    "limits, trade-offs, risks and what could go wrong",
    "how this approach differs from the older way",
)

SYSTEM = """You write interview-style multiple choice questions that test real understanding of \
one research paper. You get a part of the paper with [p.N] page markers and some numbered quotes \
[Q1], [Q2] that were already checked against the paper. Write exactly the number of questions \
asked for, all about the part you are given and the angle you are given.

Style: the questions an interviewer or examiner asks to see whether someone really understood the \
paper: "Which best explains why...", "A teammate wants to apply this to ... What should they \
expect?", "What is the main limit of ...", "What does the result suggest about ...". Mix easy and \
harder ones. Each question must make sense on its own, without the text next to it (say "in this \
paper" or name the method; never "in the passage" or "above"). No trivia about authors, \
affiliations or citations.

Answer with one JSON object only, no other text, no markdown:
{"questions": [{"q": "the question",
  "options": ["first option", "second option", "third option", "fourth option"],
  "answer": 2,
  "explanation": "one or two sentences: why the answer is right, using what the paper says",
  "topic": "2 to 4 words",
  "quote_id": 3}]}
or, with a new quote instead of "quote_id":
  "quote": "one full sentence copied word for word from the text", "page": 4

Rules:
- Exactly 4 options. "answer" is the index of the one correct option: 0, 1, 2 or 3. Make the \
position of the correct option vary.
- Exactly one option is correct according to the paper's text. The three wrong options are \
plausible but clearly wrong according to the text. All four options are about the same length \
and style. Never "all of the above", "none of the above" or "both A and B".
- The explanation says why the answer is right and may say why a tempting option is wrong. It \
must agree with the quote.
- The quote must support the correct answer. Prefer "quote_id". A copied quote must match the \
text exactly, one full sentence, at most 500 characters. Never change or translate a quote.
- Use only what the paper says. Never invent numbers, names or results.
- Plain text only: no HTML, no markdown, no emoji. Write in English."""

CHECK_SYSTEM = """You check multiple choice questions against a source text. For each question you \
get the question, lettered options, and the source passage it should rest on. Decide which \
single option the source passage supports as the correct answer.
Answer with one JSON object only: {"checks": [{"id": 12, "answer": "B"}]} with one entry per \
question id. For "answer" use one letter A, B, C or D; use "none" if the source does not settle \
the question, and "many" if more than one option is correct. Be strict: judge only from the \
source passage and common sense, never from how an option is phrased."""

_NONE_OF = re.compile(
    r"\b(all|none|neither|both)\b.{0,12}\b(of the above|of these|of them)\b"
    r"|\b(a and b|b and c|a and c|a, b and c|both a)\b",
    re.IGNORECASE,
)
_STOP = frozenset(
    "the a an of to in and or is are was were be been it its this that these those for on with "
    "as by at from which what how why when does do did can could should would will not than "
    "paper authors author study".split()
)


@dataclass
class Window:
    index: int
    text: str
    pages: list[int]
    evidence: list[Evidence]


@dataclass
class Report:
    """What happened to the questions, for the job record and the status page."""

    asked: int = 0
    rejected: dict[str, int] = field(default_factory=dict)
    final: int = 0
    rounds: int = 0

    def reject(self, why: str) -> None:
        self.rejected[why] = self.rejected.get(why, 0) + 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "requested": TARGET,
            "asked": self.asked,
            "rejected": dict(self.rejected),
            "final": self.final,
            "top_up_rounds": self.rounds,
        }


# ------------------------------------------------------------------------------ source windows

_PAGE_MARK = re.compile(r"\[p\.(\d+)\]")


def make_windows(texts: list[str], evidence: list[Evidence]) -> list[Window]:
    out: list[Window] = []
    for i, text in enumerate(texts):
        pages = sorted({int(m) for m in _PAGE_MARK.findall(text)})
        near = [e for e in evidence if e.page in pages]
        out.append(Window(i, text, pages, near[:14]))
    return out


# --------------------------------------------------------------------------- one question


def _clip(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit].strip()


def _answer_index(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float) and float(value).is_integer() and 0 <= int(value) < 4:
        return int(value)
    if isinstance(value, str) and value.strip()[:1].upper() in LETTERS and len(value.strip()) == 1:
        return LETTERS.index(value.strip().upper())
    return None


@lru_cache(maxsize=4096)
def _stem_key(text: str) -> tuple[str, frozenset[str]]:
    """A question stem as (normalised text, its meaningful words), worked out once per stem."""
    words = frozenset(w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _STOP)
    return normalised(text), words


def similar(a: str, b: str) -> bool:
    """True if two question stems are really the same question."""
    (na, wa), (nb, wb) = _stem_key(a), _stem_key(b)
    if na == nb:
        return True
    if not wa or not wb:
        return False
    return len(wa & wb) / len(wa | wb) >= SIMILAR


def clean_question(
    raw: Any, evidence: dict[int, Evidence], page_text: dict[int, str], translated: bool
) -> tuple[dict[str, Any] | None, str | None]:
    """One question from the model: (question, None) if it passes, or (None, reason)."""
    if not isinstance(raw, dict):
        return None, "shape"
    stem = _clip(raw.get("q"), STEM_MAX + 40)
    options_raw = raw.get("options")
    if not (STEM_MIN <= len(stem) <= STEM_MAX):
        return None, "shape"
    if not isinstance(options_raw, list) or len(options_raw) != OPTION_COUNT:
        return None, "options"
    options = [_clip(o, OPTION_MAX + 40) for o in options_raw]
    if any(not o or len(o) > OPTION_MAX for o in options):
        return None, "options"
    if len({normalised(o) for o in options}) != OPTION_COUNT:
        return None, "options"
    if any(_NONE_OF.search(o) for o in options):
        return None, "options"
    answer = _answer_index(raw.get("answer"))
    if answer is None:
        return None, "answer"
    explanation = _clip(raw.get("explanation"), EXPLAIN_MAX + 60)
    if len(explanation) < EXPLAIN_MIN:
        return None, "explanation"
    quote = _quote_of(raw, evidence, page_text)
    if quote is None:
        return None, "quote"
    return {
        "q": stem,
        "options": options,
        "answer": answer,
        "explanation": explanation[:EXPLAIN_MAX],
        "topic": _clip(raw.get("topic"), 40),
        "quote": {**quote, "translated": translated},
    }, None


def _quote_of(raw: dict[str, Any], evidence: dict[int, Evidence], page_text: dict[int, str]):
    qid = raw.get("quote_id")
    if isinstance(qid, int | float) and not isinstance(qid, bool) and int(qid) in evidence:
        ev = evidence[int(qid)]
        return {"text": ev.text, "page": ev.page}
    quote = raw.get("quote")
    if isinstance(quote, str) and quote.strip():
        page = raw.get("page")
        hint = int(page) if isinstance(page, int | float) and not isinstance(page, bool) else None
        match = verify_quote(page_text, quote, hint)
        if match:
            return {"text": match.text, "page": match.page_no}
    return None


def parse_questions(
    text: str,
    evidence: dict[int, Evidence],
    page_text: dict[int, str],
    translated: bool,
    rep: Report,
) -> list[dict[str, Any]]:
    data = parse_json(text)
    entries = data.get("questions") if isinstance(data, dict) else data
    if not isinstance(entries, list):
        raise ModelOutputError("The quiz questions were not in the expected shape.")
    out: list[dict[str, Any]] = []
    for raw in entries:
        rep.asked += 1
        q, why = clean_question(raw, evidence, page_text, translated)
        if q is None:
            rep.reject(why or "shape")
        else:
            out.append(q)
    return out


# ---------------------------------------------------------------------------------- dedupe


def dedupe(
    new: Sequence[dict[str, Any]], have: Sequence[dict[str, Any]], rep: Report
) -> list[dict[str, Any]]:
    """Keep the questions that do not repeat one already kept (or one earlier in `new`)."""
    kept: list[dict[str, Any]] = []
    for q in new:
        if any(similar(q["q"], other["q"]) for other in (*have, *kept)):
            rep.reject("duplicate")
            continue
        answer = q["options"][q["answer"]]
        same = [
            o
            for o in (*have, *kept)
            if o["quote"]["text"] == q["quote"]["text"]
            and normalised(o["options"][o["answer"]]) == normalised(answer)
        ]
        if same:  # the same fact asked twice with the same answer
            rep.reject("duplicate")
            continue
        kept.append(q)
    return kept


# ------------------------------------------------------------------- independent check


def _context(q: dict[str, Any], page_text: dict[int, str]) -> str:
    page = page_text.get(q["quote"]["page"], "")
    at = page.find(q["quote"]["text"])
    if at < 0:
        return q["quote"]["text"]
    lo, hi = max(0, at - CONTEXT_CHARS), at + len(q["quote"]["text"]) + CONTEXT_CHARS
    return " ".join(page[lo:hi].split())


def _rotation(n: int) -> int:
    return 1 + (n % 3)  # 1, 2 or 3: the options are always shown in a different order


def check_batch(
    llm: LLM,
    model: str,
    items: list[tuple[int, dict[str, Any]]],
    page_text: dict[int, str],
    max_tokens: int | None,
) -> dict[int, str]:
    """{id: reply} for a batch, where the reply is the letter the checker chose, or none/many."""
    blocks = []
    for n, q in items:
        shift = _rotation(n)
        shown = [q["options"][(i + shift) % OPTION_COUNT] for i in range(OPTION_COUNT)]
        lines = "\n".join(f"  {LETTERS[i]}. {o}" for i, o in enumerate(shown))
        blocks.append(
            f"Question {n}: {q['q']}\n{lines}\n  Source passage: {_context(q, page_text)}"
        )
    raw = llm.complete(
        model=model,
        system=CHECK_SYSTEM,
        user="\n\n".join(blocks),
        stage="quiz_check",
        max_tokens=max_tokens,
    )
    data = parse_json(raw)
    entries = data.get("checks") if isinstance(data, dict) else data
    if not isinstance(entries, list):
        raise ModelOutputError("The quiz check was not in the expected shape.")
    replies: dict[int, str] = {}
    for e in entries:
        if isinstance(e, dict) and isinstance(e.get("id"), int):
            replies[e["id"]] = str(e.get("answer", "")).strip()
    return replies


def passes_check(n: int, q: dict[str, Any], reply: str | None) -> bool:
    """The checker saw the options rotated by `_rotation(n)`; map its letter back to the key."""
    if not reply or reply.upper()[:1] not in LETTERS or len(reply.strip()) != 1:
        return False
    shift = _rotation(n)
    original = (LETTERS.index(reply.strip().upper()) + shift) % OPTION_COUNT
    return original == q["answer"]


def run_check(
    qs: list[dict[str, Any]],
    llm: LLM,
    model: str,
    page_text: dict[int, str],
    rep: Report,
    *,
    workers: int,
    max_tokens: int | None,
    start: int,
) -> list[dict[str, Any]]:
    """Keep the questions an independent reader answers the same way as the key."""
    numbered = [(start + i, q) for i, q in enumerate(qs)]
    batches = [numbered[i : i + CHECK_BATCH] for i in range(0, len(numbered), CHECK_BATCH)]

    def one(batch: list[tuple[int, dict[str, Any]]]) -> dict[int, str]:
        for attempt in range(2):
            try:
                return check_batch(llm, model, batch, page_text, _budget(max_tokens, attempt))
            except LLMTruncated:
                if attempt:
                    return {}  # unchecked questions are dropped, and the top-up replaces them
            except ModelOutputError:
                if attempt:
                    raise
        return {}

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        replies: dict[int, str] = {}
        for part in pool.map(one, batches):
            replies.update(part)
    kept = []
    for n, q in numbered:
        if passes_check(n, q, replies.get(n)):
            kept.append(q)
        else:
            rep.reject("check")
    return kept


# ---------------------------------------------------------------------------- the whole bank


def _budget(max_tokens: int | None, attempt: int) -> int | None:
    """A reasoning model can spend its whole budget thinking. The second try gets twice as much."""
    if not attempt:
        return max_tokens
    return (max_tokens or RETRY_BASE_TOKENS) * 2


def _ask(
    llm: LLM,
    model: str,
    outline: dict[str, Any],
    window: Window,
    angle: str,
    count: int,
    avoid: list[str],
    max_tokens: int | None,
) -> str:
    quotes = "\n".join(f"[Q{e.id}] p.{e.page} ({e.label}): {e.text[:500]}" for e in window.evidence)
    skip = ""
    if avoid:
        skip = "\nQuestions that already exist (do not repeat them or their idea):\n" + "\n".join(
            f"- {a}" for a in avoid[:120]
        )
    user = (
        f"Paper: {outline.get('title', '')}\nIn one line: {outline.get('one_line', '')}\n\n"
        f"Write {count} questions about the angle: {angle}.\n{skip}\n\n"
        f"Checked quotes you can point to by number:\n{quotes or '(none)'}\n\n"
        f"The part of the paper:\n{window.text}"
    )
    return llm.complete(model=model, system=SYSTEM, user=user, stage="quiz", max_tokens=max_tokens)


def plan_calls(windows: list[Window], calls: int, load: dict[int, int]) -> list[tuple[Window, str]]:
    """Which (window, angle) each call covers: the least covered windows first, angles rotating."""
    order = sorted(windows, key=lambda w: (load.get(w.index, 0), w.index))
    out: list[tuple[Window, str]] = []
    seen: dict[int, int] = {}
    for i in range(calls):
        w = order[i % len(order)]
        n = seen.get(w.index, 0)
        seen[w.index] = n + 1
        out.append((w, ANGLES[(w.index + n) % len(ANGLES)]))
    return out


def select(accepted: list[dict[str, Any]], limit: int = TARGET) -> list[dict[str, Any]]:
    """Up to `limit` questions, spread over the paper: at most PER_QUOTE per quote first."""
    chosen: list[dict[str, Any]] = []
    used: dict[str, int] = {}
    for cap in (PER_QUOTE, 2 * PER_QUOTE):
        for q in accepted:
            if len(chosen) >= limit:
                return chosen
            if q in chosen:
                continue
            key = q["quote"]["text"]
            if used.get(key, 0) < cap:
                chosen.append(q)
                used[key] = used.get(key, 0) + 1
    return chosen


def balance(q: dict[str, Any]) -> dict[str, Any]:
    """Shuffle the options (the same way every time for the same question), so the correct
    answer does not sit in one place. The answer index follows the correct option."""
    order = list(range(OPTION_COUNT))
    random.Random(normalised(q["q"])).shuffle(order)  # noqa: S311 - layout only
    return {**q, "options": [q["options"][i] for i in order], "answer": order.index(q["answer"])}


def build_quiz(
    outline: dict[str, Any],
    pages: list[str],
    memory: Memory,
    window_texts: list[str],
    llm: LLM,
    model: str,
    check_model: str,
    *,
    translated: bool = False,
    workers: int = 2,
    max_tokens: int | None = None,
    target: int = TARGET,
) -> dict[str, Any]:
    evidence = collect_evidence(memory)
    by_id = {e.id: e for e in evidence}
    page_text = {i: t for i, t in enumerate(pages, start=1)}
    windows = make_windows(window_texts, evidence)
    if not windows:
        raise ModelOutputError("There was not enough text to write quiz questions.")
    rep = Report()
    accepted: list[dict[str, Any]] = []
    load: dict[int, int] = {}
    first = math.ceil(target * 1.5 / PER_CALL)
    wanted_calls = first
    number = 1

    for round_no in range(MAX_TOPUP_ROUNDS + 1):
        plan = plan_calls(windows, wanted_calls, load)
        avoid = [q["q"] for q in accepted][-120:]

        def one(job: tuple[Window, str], avoid: list[str] = avoid) -> list[dict[str, Any]]:
            window, angle = job
            for attempt in range(2):
                try:
                    raw = _ask(
                        llm,
                        model,
                        outline,
                        window,
                        angle,
                        PER_CALL,
                        avoid,
                        _budget(max_tokens, attempt),
                    )
                    return parse_questions(raw, by_id, page_text, translated, rep)
                except (ModelOutputError, LLMTruncated):
                    if attempt:
                        return []  # the top-up rounds make up for a batch that never came
            return []

        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            batches = list(pool.map(one, plan))
        new: list[dict[str, Any]] = []
        for (window, _angle), qs in zip(plan, batches, strict=True):
            for q in dedupe(qs, [*accepted, *new], rep):
                q["window"] = window.index
                new.append(q)
        if new:
            checked = run_check(
                new,
                llm,
                check_model,
                page_text,
                rep,
                workers=workers,
                max_tokens=max_tokens,
                start=number,
            )
            number += len(new)
            for q in checked:
                load[q["window"]] = load.get(q["window"], 0) + 1
            accepted.extend(checked)
        rep.rounds = round_no
        if len(select(accepted, target)) >= target or round_no == MAX_TOPUP_ROUNDS:
            break
        missing = target - len(select(accepted, target))
        wanted_calls = max(2, math.ceil(missing * 2.2 / PER_CALL))

    questions = [balance(q) for q in select(accepted, target)]
    for i, q in enumerate(questions, start=1):
        q.pop("window", None)
        q["id"] = i
    if not questions:
        raise ModelOutputError("No quiz question passed the checks.")
    rep.final = len(questions)
    return {
        "version": SCHEMA_VERSION,
        "title": outline.get("title", ""),
        "translated": translated,
        "questions": questions,
        "gate": rep.to_dict(),
    }


def valid_bank(bank: Any) -> bool:
    """The rules every stored question must meet, checked again when a bank is loaded."""
    if not isinstance(bank, dict) or not isinstance(bank.get("questions"), list):
        return False
    seen: list[str] = []
    for q in bank["questions"]:
        if not isinstance(q, dict) or not isinstance(q.get("id"), int):
            return False
        opts = q.get("options")
        if not isinstance(opts, list) or len(opts) != OPTION_COUNT:
            return False
        if not all(isinstance(o, str) and o for o in opts):
            return False
        if len({normalised(o) for o in opts}) != OPTION_COUNT:
            return False
        if not isinstance(q.get("answer"), int) or not 0 <= q["answer"] < OPTION_COUNT:
            return False
        if not isinstance(q.get("q"), str) or not q["q"]:
            return False
        if not isinstance(q.get("explanation"), str) or not q["explanation"]:
            return False
        quote = q.get("quote")
        if not isinstance(quote, dict) or not quote.get("text"):
            return False
        if any(similar(q["q"], s) for s in seen):
            return False
        seen.append(q["q"])
    return True


# ------------------------------------------------------------------------- one attempt


class AttemptError(ValueError):
    """The attempt token or the answers sent back are not valid."""


SALT = "paperbrief-quiz-attempt"
ATTEMPT_MAX_AGE = 3 * 3600


def pick_attempt(bank: dict[str, Any], rng: random.Random, n: int = SERVE) -> list[list[Any]]:
    """[[question id, option order], ...]: n different questions in random order. The option
    order is a shuffle of 0..3: displayed option j is the question's option order[j]."""
    ids = [q["id"] for q in bank["questions"]]
    chosen = rng.sample(ids, min(n, len(ids)))
    picks = []
    for qid in chosen:
        order = list(range(OPTION_COUNT))
        rng.shuffle(order)
        picks.append([qid, order])
    return picks


def _by_id(bank: dict[str, Any]) -> dict[int, dict[str, Any]]:
    return {q["id"]: q for q in bank["questions"]}


def present_attempt(bank: dict[str, Any], picks: list[list[Any]]) -> list[dict[str, Any]]:
    """What the page shows: the stem and the options in their shuffled order. No answers."""
    by_id = _by_id(bank)
    out = []
    for n, (qid, order) in enumerate(picks, start=1):
        q = by_id[qid]
        out.append(
            {"n": n, "q": q["q"], "options": [q["options"][i] for i in order], "topic": q["topic"]}
        )
    return out


def sign_attempt(secret: str, user_id: int, paper_id: int, lang: str, picks: list) -> str:
    data = {"u": user_id, "p": paper_id, "l": lang, "k": picks}
    return URLSafeTimedSerializer(secret, salt=SALT).dumps(data)


def read_attempt(secret: str, token: str, user_id: int, paper_id: int) -> tuple[str, list]:
    """(language, picks) from a token made for this person and this paper, or AttemptError."""
    try:
        data = URLSafeTimedSerializer(secret, salt=SALT).loads(token, max_age=ATTEMPT_MAX_AGE)
    except BadSignature as exc:
        raise AttemptError("This quiz has expired. Please start a new one.") from exc
    if not isinstance(data, dict) or data.get("u") != user_id or data.get("p") != paper_id:
        raise AttemptError("This quiz does not belong to you.")
    picks = data.get("k")
    if not isinstance(picks, list):
        raise AttemptError("This quiz is not valid.")
    return str(data.get("l") or "en"), picks


def score_attempt(
    bank: dict[str, Any], picks: list[list[Any]], chosen: list[int | None]
) -> dict[str, Any]:
    """Mark the answers. `chosen[i]` is the option the person picked for the i-th question as it
    was displayed (0 to 3), or None if they left it empty."""
    by_id = _by_id(bank)
    if len(chosen) != len(picks):
        raise AttemptError("The answers do not match the quiz.")
    results = []
    right = 0
    for n, ((qid, order), pick) in enumerate(zip(picks, chosen, strict=True), start=1):
        q = by_id.get(qid)
        if q is None or sorted(order) != list(range(OPTION_COUNT)):
            raise AttemptError("This quiz is not valid.")
        shown = [q["options"][i] for i in order]
        correct = order.index(q["answer"])
        ok = pick == correct
        right += ok
        results.append(
            {
                "n": n,
                "q": q["q"],
                "options": shown,
                "chosen": pick,
                "correct": correct,
                "ok": ok,
                "explanation": q["explanation"],
                "quote": q["quote"],
                "topic": q["topic"],
            }
        )
    return {"score": right, "total": len(picks), "results": results}


def check_answer(
    bank: dict[str, Any], picks: list[list[Any]], n: int, choice: int
) -> dict[str, Any]:
    """Mark ONE answer straight away (practice, not an exam). `n` is the question number as shown
    (1 to len(picks)) and `choice` the displayed option picked. Nothing is stored: the signed
    token already says which questions were asked."""
    if not 1 <= n <= len(picks):
        raise AttemptError("That question is not part of this quiz.")
    if not 0 <= choice < OPTION_COUNT:
        raise AttemptError("That option does not exist.")
    got = score_attempt(bank, picks, [choice if i == n - 1 else None for i in range(len(picks))])
    r = got["results"][n - 1]
    return {**r, "chosen": choice}


def window_texts_for(chunks: list, pages: list[str], builder: Any) -> list[str]:
    """The paper's text windows for question writing (builder is memory.windows)."""
    return builder(chunks, pages)


__all__ = [
    "ANGLES",
    "AttemptError",
    "LLMError",
    "TARGET",
    "build_quiz",
    "check_answer",
    "pick_attempt",
    "present_attempt",
    "read_attempt",
    "score_attempt",
    "sign_attempt",
    "valid_bank",
]
