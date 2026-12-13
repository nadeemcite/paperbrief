"""The pipeline, stage by stage. No database and no web here: the CLI and the web worker both
call this, and each saves the state its own way after every stage (so a restart can resume).

Stages, in order:
  extract   text per page, headings, captions (scanned PDFs are refused)
  language  detect the language of the paper
  translate non-English only: page text and headings to English (gemma4:31b)
  chunk     page-bounded chunks with their section
  outline   one model call: the five-part story arc
  memory    concepts, definitions, relations, and verified quote spans
  slides    the explainer slides: five story parts in arc order, each claim with a verified quote
  cards     20 to 40 flash cards from the concept map and outline, each with a verified quote
  quiz      a bank of up to 100 checked multiple choice questions (a second model checks each one)

The last three are "lesson stages". They are independent of each other: if one fails the others
still run, the paper stays readable, and a retry repeats only the stage that failed.

`--dry-run` runs extract, language and outline only, with at most one model call (gate G11).
"""

from __future__ import annotations

import dataclasses
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from paperbrief.config import Settings
from paperbrief.pipeline import cards, lang, memory, outline, pdfx, quiz, slides, translate
from paperbrief.pipeline import chunk as chunking
from paperbrief.pipeline.llm import LLM, LLMError, ModelOutputError
from paperbrief.pipeline.pdfx import Caption, Heading

LESSON_STAGES = ("slides", "cards", "quiz")
STAGES = ("extract", "language", "translate", "chunk", "outline", "memory", *LESSON_STAGES)
DRY_STAGES = ("extract", "language", "outline")


@dataclass
class PaperState:
    pages: list[str] = field(default_factory=list)
    headings: list[Heading] = field(default_factory=list)
    captions: list[Caption] = field(default_factory=list)
    title: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    language: str = "en"
    pages_en: list[str] | None = None  # set only when the paper was translated
    gen_headings: list[Heading] = field(default_factory=list)  # English, offsets on gen pages
    chunks: list[chunking.Chunk] = field(default_factory=list)
    outline: dict[str, Any] | None = None
    memory: memory.Memory = field(default_factory=memory.Memory)
    slides: dict[str, Any] | None = None
    cards: dict[str, Any] | None = None
    quiz: dict[str, Any] | None = None

    @property
    def translated(self) -> bool:
        return self.pages_en is not None

    @property
    def gen_pages(self) -> list[str]:
        """The English text that generation, chunks and quotes are checked against."""
        return self.pages_en if self.pages_en is not None else self.pages


@dataclass
class Context:
    settings: Settings
    llm: LLM | None = None
    pdf_path: Path | None = None
    dry_run: bool = False
    # Called with (stage, state) after each stage is finished, so it can be saved.
    on_stage_done: Callable[[str, PaperState], None] | None = None
    on_stage_start: Callable[[str], None] | None = None
    on_stage_failed: Callable[[str, str], None] | None = None
    timings: dict[str, float] = field(default_factory=dict)


def _need_llm(ctx: Context) -> LLM:
    if ctx.llm is None:
        from paperbrief.pipeline.llm import LLMError

        raise LLMError("The language model is not configured.")
    return ctx.llm


def _extract(state: PaperState, ctx: Context) -> None:
    assert ctx.pdf_path is not None
    ex = pdfx.extract(ctx.pdf_path, max_pages=ctx.settings.max_pages)
    state.pages, state.headings, state.captions = ex.pages, ex.headings, ex.captions
    state.title, state.meta = ex.title, ex.meta
    state.gen_headings = list(ex.headings)


def _language(state: PaperState, ctx: Context) -> None:
    state.language = lang.detect_language(state.pages)


def _translate(state: PaperState, ctx: Context) -> None:
    if state.language == "en":
        state.pages_en = None
        state.gen_headings = list(state.headings)
        return
    llm, model = _need_llm(ctx), ctx.settings.model_translate
    workers = ctx.settings.llm_concurrency
    state.pages_en = translate.translate_pages(
        state.pages, state.language, llm, model, workers=workers
    )
    english = translate.translate_headings(
        [h.text for h in state.headings], state.language, llm, model
    )
    gen: list[Heading] = []
    for h, text in zip(state.headings, english, strict=True):
        src_len = max(1, len(state.pages[h.page_no - 1]))
        scale = len(state.pages_en[h.page_no - 1]) / src_len
        gen.append(Heading(h.ordinal, h.level, text, h.page_no, int(h.offset * scale)))
    state.gen_headings = gen


def _chunk(state: PaperState, ctx: Context) -> None:
    state.chunks = chunking.build_chunks(state.gen_pages, state.gen_headings)


def _outline(state: PaperState, ctx: Context) -> None:
    note = ""
    pages, heads = state.gen_pages, state.gen_headings
    if ctx.dry_run and state.language != "en":
        # A dry run makes one call only, so the outline reads the original language.
        pages, heads = state.pages, state.headings
        note = f"The paper is written in {lang.language_name(state.language)}. Answer in English.\n"
    state.outline = outline.build_outline(
        pages,
        heads,
        _need_llm(ctx),
        ctx.settings.model_outline,
        language_note=note,
        retry=not ctx.dry_run,
    )


def _memory(state: PaperState, ctx: Context) -> None:
    state.memory = memory.build_memory(
        state.chunks,
        state.gen_pages,
        _need_llm(ctx),
        ctx.settings.model_glossary,
        workers=ctx.settings.llm_concurrency,
    )


def _slides(state: PaperState, ctx: Context) -> None:
    if not state.outline:
        raise ModelOutputError("The outline is missing, so slides cannot be made yet.")
    state.slides = slides.build_slides(
        state.outline,
        state.gen_pages,
        state.memory,
        _need_llm(ctx),
        ctx.settings.model_slides,
        translated=state.translated,
        workers=ctx.settings.llm_concurrency,
        max_tokens=ctx.settings.max_tokens * 2,
    )


def _cards(state: PaperState, ctx: Context) -> None:
    if not state.outline:
        raise ModelOutputError("The outline is missing, so flash cards cannot be made yet.")
    state.cards = cards.build_cards(
        state.outline,
        state.memory,
        _need_llm(ctx),
        ctx.settings.model_flashcards,
        translated=state.translated,
        workers=ctx.settings.llm_concurrency,
        max_tokens=ctx.settings.max_tokens,
    )


def _quiz(state: PaperState, ctx: Context) -> None:
    if not state.outline:
        raise ModelOutputError("The outline is missing, so the quiz cannot be made yet.")
    state.quiz = quiz.build_quiz(
        state.outline,
        state.gen_pages,
        state.memory,
        memory.windows(state.chunks, state.gen_pages),
        _need_llm(ctx),
        ctx.settings.model_quiz,
        ctx.settings.model_quiz_check,
        translated=state.translated,
        workers=ctx.settings.llm_concurrency,
        max_tokens=ctx.settings.max_tokens,
    )


RUNNERS: dict[str, Callable[[PaperState, Context], None]] = {
    "extract": _extract,
    "language": _language,
    "translate": _translate,
    "chunk": _chunk,
    "outline": _outline,
    "memory": _memory,
    "slides": _slides,
    "cards": _cards,
    "quiz": _quiz,
}


class LessonStagesFailed(Exception):
    """One or more lesson stages failed. The others finished and were saved.

    `failed` maps each failed stage to a message that is safe to show.
    """

    def __init__(self, failed: dict[str, str]) -> None:
        super().__init__(", ".join(failed))
        self.failed = failed


def _safe_message(exc: Exception) -> str:
    if isinstance(exc, LLMError):
        return str(exc)
    return "Something went wrong while making this part."


def stages_for(dry_run: bool) -> tuple[str, ...]:
    return DRY_STAGES if dry_run else STAGES


def run_pipeline(state: PaperState, ctx: Context, done: set[str] | None = None) -> PaperState:
    """Run the stages that are not in `done`, saving through `ctx.on_stage_done` after each."""
    done = set(done or ())
    failed: dict[str, str] = {}
    for stage in stages_for(ctx.dry_run):
        if stage in done:
            continue
        if ctx.on_stage_start:
            ctx.on_stage_start(stage)
        started = time.monotonic()
        if stage in LESSON_STAGES and not ctx.dry_run:
            try:
                RUNNERS[stage](state, ctx)
            except Exception as exc:  # one lesson part failing must not stop the others
                failed[stage] = _safe_message(exc)
                if ctx.on_stage_failed:
                    ctx.on_stage_failed(stage, failed[stage])
                continue
        else:
            RUNNERS[stage](state, ctx)
        ctx.timings[stage] = round(time.monotonic() - started, 1)
        done.add(stage)
        if ctx.on_stage_done:
            ctx.on_stage_done(stage, state)
    if failed:
        raise LessonStagesFailed(failed)
    return state


# ------------------------------------------------------------------ JSON for the CLI's files


def state_to_dict(state: PaperState) -> dict[str, Any]:
    return {
        "pages": state.pages,
        "headings": [dataclasses.asdict(h) for h in state.headings],
        "captions": [dataclasses.asdict(c) for c in state.captions],
        "title": state.title,
        "meta": state.meta,
        "language": state.language,
        "pages_en": state.pages_en,
        "gen_headings": [dataclasses.asdict(h) for h in state.gen_headings],
        "chunks": [dataclasses.asdict(c) for c in state.chunks],
        "outline": state.outline,
        "memory": {
            "concepts": [dataclasses.asdict(c) for c in state.memory.concepts],
            "relations": [dataclasses.asdict(r) for r in state.memory.relations],
            "gate": state.memory.gate.to_dict(),
        },
        "slides": state.slides,
        "cards": state.cards,
        "quiz": state.quiz,
    }


def state_from_dict(data: dict[str, Any]) -> PaperState:
    mem = data.get("memory") or {}
    gate = mem.get("gate") or {}
    return PaperState(
        pages=data.get("pages", []),
        headings=[Heading(**h) for h in data.get("headings", [])],
        captions=[Caption(**c) for c in data.get("captions", [])],
        title=data.get("title"),
        meta=data.get("meta", {}),
        language=data.get("language", "en"),
        pages_en=data.get("pages_en"),
        gen_headings=[Heading(**h) for h in data.get("gen_headings", [])],
        chunks=[chunking.Chunk(**c) for c in data.get("chunks", [])],
        outline=data.get("outline"),
        slides=data.get("slides"),
        cards=data.get("cards"),
        quiz=data.get("quiz"),
        memory=memory.Memory(
            concepts=[
                memory.ConceptItem(**{**c, "quote": memory.QuoteRef(**c["quote"])})
                for c in mem.get("concepts", [])
            ],
            relations=[
                memory.RelationItem(**{**r, "quote": memory.QuoteRef(**r["quote"])})
                for r in mem.get("relations", [])
            ],
            gate=memory.GateReport(
                **{k: gate[k] for k in ("checked", "passed", "repaired", "dropped") if k in gate}
            ),
        ),
    )
