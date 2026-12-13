"""Saving pipeline results to the database, one stage at a time, and loading them back.

Every function works on one paper id, so nothing here can touch another paper's rows. Saving a
stage twice replaces that stage's rows (a resumed job may redo a stage).
"""

from __future__ import annotations

import hashlib

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from paperbrief.models import (
    Artifact,
    Concept,
    ConceptQuoteLink,
    ConceptRelation,
    Job,
    Paper,
    PaperCaption,
    PaperChunk,
    PaperPage,
    PaperSection,
    QuoteSpan,
    RelationQuoteLink,
    User,
)
from paperbrief.pipeline import chunk as chunking
from paperbrief.pipeline import memory as memory_mod
from paperbrief.pipeline.core import PaperState
from paperbrief.pipeline.memory import QuoteRef, name_key
from paperbrief.pipeline.pdfx import Caption, Heading, is_reference_heading


def _chunk_for(chunks: list[tuple[int, int, int, int]], page_no: int, start: int) -> int | None:
    """Id of the chunk on `page_no` that contains offset `start` (chunks: id, page, from, to)."""
    for cid, page, lo, hi in chunks:
        if page == page_no and lo <= start < hi:
            return cid
    for cid, page, lo, _hi in chunks:
        if page == page_no and lo >= start:
            return cid
    return None


def save_stage(
    session: Session, paper: Paper, stage: str, state: PaperState, *, set_title: bool = True
) -> None:
    pid = paper.id
    if stage == "extract":
        session.execute(delete(PaperPage).where(PaperPage.paper_id == pid))
        session.execute(delete(PaperSection).where(PaperSection.paper_id == pid))
        session.execute(delete(PaperCaption).where(PaperCaption.paper_id == pid))
        for no, text in enumerate(state.pages, start=1):
            session.add(PaperPage(paper_id=pid, page_no=no, text=text))
        last_page = len(state.pages)
        for i, h in enumerate(state.headings):
            end = state.headings[i + 1].page_no if i + 1 < len(state.headings) else last_page
            session.add(
                PaperSection(
                    paper_id=pid,
                    ordinal=h.ordinal,
                    level=h.level,
                    heading=h.text[:300],
                    char_start=h.offset,
                    page_start=h.page_no,
                    page_end=max(h.page_no, end),
                )
            )
        for c in state.captions:
            session.add(
                PaperCaption(
                    paper_id=pid,
                    page_no=c.page_no,
                    kind=c.kind,
                    label=c.label[:64],
                    caption=c.text,
                )
            )
        paper.page_count = len(state.pages)
        if set_title and state.title:
            paper.title = state.title[:500]
    elif stage == "language":
        paper.source_language = state.language
        for page in session.scalars(select(PaperPage).where(PaperPage.paper_id == pid)):
            page.language = state.language
    elif stage == "translate":
        if state.pages_en is not None:
            by_no = {
                p.page_no: p
                for p in session.scalars(select(PaperPage).where(PaperPage.paper_id == pid))
            }
            for no, text in enumerate(state.pages_en, start=1):
                by_no[no].text_en = text
            sections = {
                s.ordinal: s
                for s in session.scalars(select(PaperSection).where(PaperSection.paper_id == pid))
            }
            for h in state.gen_headings:
                sec = sections.get(h.ordinal)
                if sec is not None:
                    sec.heading_original = sec.heading
                    sec.heading = h.text[:300]
    elif stage == "chunk":
        session.execute(delete(PaperChunk).where(PaperChunk.paper_id == pid))
        sections = {
            s.ordinal: s.id
            for s in session.scalars(select(PaperSection).where(PaperSection.paper_id == pid))
        }
        for ch in state.chunks:
            session.add(
                PaperChunk(
                    paper_id=pid,
                    section_id=sections.get(ch.section_ordinal) if ch.section_ordinal else None,
                    ordinal=ch.ordinal,
                    page_start=ch.page_no,
                    page_end=ch.page_no,
                    char_start=ch.char_start,
                    char_end=ch.char_end,
                    text=ch.text,
                    token_count=len(ch.text) // 4,
                    text_sha256=hashlib.sha256(ch.text.encode()).hexdigest(),
                )
            )
        session.flush()
        spans = _chunk_spans(session, pid)
        for cap in session.scalars(select(PaperCaption).where(PaperCaption.paper_id == pid)):
            cap.chunk_id = next((c[0] for c in spans if c[1] == cap.page_no), None)
    elif stage == "outline":
        _upsert_artifact(session, pid, "outline", state.outline or {})
    elif stage == "memory":
        _save_memory(session, paper, state)
    elif stage == "slides" and state.slides is not None:
        _upsert_artifact(
            session,
            pid,
            "slides",
            state.slides,
            gate=state.slides.get("grounding"),
        )
        _drop_translations(session, pid, "slides")
    elif stage == "cards" and state.cards is not None:
        _upsert_artifact(session, pid, "flashcards", state.cards, gate=state.cards.get("gate"))
        _drop_translations(session, pid, "flashcards")
    elif stage == "quiz" and state.quiz is not None:
        _upsert_artifact(session, pid, "quiz", state.quiz, gate=state.quiz.get("gate"))
        _drop_translations(session, pid, "quiz")


def _chunk_spans(session: Session, pid: int) -> list[tuple[int, int, int, int]]:
    rows = session.execute(
        select(PaperChunk.id, PaperChunk.page_start, PaperChunk.char_start, PaperChunk.char_end)
        .where(PaperChunk.paper_id == pid)
        .order_by(PaperChunk.ordinal)
    ).all()
    return [(r[0], r[1], r[2] or 0, r[3] or 0) for r in rows]


def _upsert_artifact(
    session: Session,
    pid: int,
    kind: str,
    content: dict,
    gate: dict | None = None,
    language: str = "en",
) -> None:
    art = session.scalar(
        select(Artifact).where(
            Artifact.paper_id == pid, Artifact.kind == kind, Artifact.language == language
        )
    )
    if art is None:
        art = Artifact(paper_id=pid, kind=kind, language=language)
        session.add(art)
    art.content = content
    if gate is not None:
        art.gate_result = gate


def _drop_translations(session: Session, pid: int, kind: str) -> None:
    """New English content makes every cached translation of it out of date."""
    session.execute(
        delete(Artifact).where(
            Artifact.paper_id == pid, Artifact.kind == kind, Artifact.language != "en"
        )
    )


def save_translation(
    session: Session, pid: int, kind: str, language: str, content: dict, model: str
) -> None:
    """Cache a translated lesson (the English one stays as it is)."""
    _upsert_artifact(session, pid, kind, content, language=language)
    art = session.scalar(
        select(Artifact).where(
            Artifact.paper_id == pid, Artifact.kind == kind, Artifact.language == language
        )
    )
    if art is not None:
        art.models = {"translate": model}


def _save_memory(session: Session, paper: Paper, state: PaperState) -> None:
    pid = paper.id
    session.execute(delete(Concept).where(Concept.paper_id == pid))  # cascades links + relations
    session.execute(delete(QuoteSpan).where(QuoteSpan.paper_id == pid))
    session.flush()
    spans = _chunk_spans(session, pid)
    translated = state.translated
    seen_quotes: dict[tuple[int, int, int], int] = {}

    def span_id(q: QuoteRef) -> int:
        key = (q.page_no, q.start, q.end)
        if key not in seen_quotes:
            row = QuoteSpan(
                paper_id=pid,
                chunk_id=_chunk_for(spans, q.page_no, q.start),
                page_no=q.page_no,
                char_start=q.start,
                char_end=q.end,
                text=q.text,
                text_sha256=hashlib.sha256(q.text.encode("utf-8")).hexdigest(),
                is_translated=translated,
            )
            session.add(row)
            session.flush()
            seen_quotes[key] = row.id
        return seen_quotes[key]

    ids: dict[str, int] = {}
    for c in state.memory.concepts:
        row = Concept(
            paper_id=pid,
            name=c.name,
            name_key=name_key(c.name),
            kind=c.kind,
            definition=c.definition,
            importance=c.importance,
            aliases=c.aliases,
        )
        session.add(row)
        session.flush()
        ids[row.name_key] = row.id
        session.add(
            ConceptQuoteLink(concept_id=row.id, quote_span_id=span_id(c.quote), role="definition")
        )
    for r in state.memory.relations:
        src, dst = ids.get(name_key(r.source)), ids.get(name_key(r.target))
        if src is None or dst is None:
            continue
        rel = ConceptRelation(
            paper_id=pid,
            source_id=src,
            target_id=dst,
            relation=r.relation,
            description=r.description,
        )
        session.add(rel)
        session.flush()
        session.add(RelationQuoteLink(relation_id=rel.id, quote_span_id=span_id(r.quote)))
    art = session.scalar(
        select(Artifact).where(Artifact.paper_id == pid, Artifact.kind == "outline")
    )
    if art is not None:
        art.gate_result = {"quotes": state.memory.gate.to_dict()}
    session.flush()


def load_state(session: Session, paper: Paper) -> PaperState:
    """Rebuild what the stages after `extract` need, from what was saved."""
    pid = paper.id
    state = PaperState(language=paper.source_language or "en")
    pages = list(
        session.scalars(
            select(PaperPage).where(PaperPage.paper_id == pid).order_by(PaperPage.page_no)
        )
    )
    state.pages = [p.text for p in pages]
    if pages and any(p.text_en is not None for p in pages):
        state.pages_en = [p.text_en if p.text_en is not None else p.text for p in pages]
    sections = list(
        session.scalars(
            select(PaperSection).where(PaperSection.paper_id == pid).order_by(PaperSection.ordinal)
        )
    )
    for s in sections:
        src_text = s.heading_original or s.heading
        offset = s.char_start or 0
        state.headings.append(Heading(s.ordinal, s.level, src_text, s.page_start or 1, offset))
        page_no = s.page_start or 1
        scale = 1.0
        if state.pages_en is not None and 0 < page_no <= len(state.pages):
            scale = len(state.pages_en[page_no - 1]) / max(1, len(state.pages[page_no - 1]))
        state.gen_headings.append(
            Heading(s.ordinal, s.level, s.heading, page_no, int(offset * scale))
        )
    for c in session.scalars(select(PaperCaption).where(PaperCaption.paper_id == pid)):
        state.captions.append(Caption(c.kind, c.label or "", c.caption, c.page_no or 1, 0))
    ordinal_by_id = {s.id: s.ordinal for s in sections}
    heading_text = {s.ordinal: s.heading for s in sections}
    for ch in session.scalars(
        select(PaperChunk).where(PaperChunk.paper_id == pid).order_by(PaperChunk.ordinal)
    ):
        ordinal = ordinal_by_id.get(ch.section_id) if ch.section_id else None
        state.chunks.append(
            chunking.Chunk(
                ordinal=ch.ordinal,
                page_no=ch.page_start or 1,
                char_start=ch.char_start or 0,
                char_end=ch.char_end or 0,
                text=ch.text,
                section_ordinal=ordinal,
                is_references=bool(ordinal and is_reference_heading(heading_text.get(ordinal, ""))),
            )
        )
    art = session.scalar(
        select(Artifact).where(Artifact.paper_id == pid, Artifact.kind == "outline")
    )
    if art is not None and art.content:
        state.outline = art.content
    state.memory = load_memory(session, pid)
    return state


def load_memory(session: Session, pid: int) -> memory_mod.Memory:
    """The saved concepts and relations with their verified quotes, as the pipeline sees them."""
    spans = {q.id: q for q in session.scalars(select(QuoteSpan).where(QuoteSpan.paper_id == pid))}

    def ref(span_id: int | None) -> QuoteRef | None:
        q = spans.get(span_id) if span_id is not None else None
        return QuoteRef(q.page_no, q.char_start or 0, q.char_end or 0, q.text) if q else None

    first: dict[int, int] = {}
    for link in session.scalars(
        select(ConceptQuoteLink)
        .join(Concept, Concept.id == ConceptQuoteLink.concept_id)
        .where(Concept.paper_id == pid)
        .order_by(ConceptQuoteLink.id)
    ):
        first.setdefault(link.concept_id, link.quote_span_id)
    mem = memory_mod.Memory()
    names: dict[int, str] = {}
    for c in session.scalars(select(Concept).where(Concept.paper_id == pid).order_by(Concept.id)):
        names[c.id] = c.name
        quote = ref(first.get(c.id))
        if quote:
            mem.concepts.append(
                memory_mod.ConceptItem(
                    c.name,
                    c.kind,
                    c.definition or "",
                    c.importance or 3,
                    list(c.aliases or []),
                    quote,
                )
            )
    rel_first: dict[int, int] = {}
    for rl in session.scalars(
        select(RelationQuoteLink)
        .join(ConceptRelation, ConceptRelation.id == RelationQuoteLink.relation_id)
        .where(ConceptRelation.paper_id == pid)
        .order_by(RelationQuoteLink.id)
    ):
        rel_first.setdefault(rl.relation_id, rl.quote_span_id)
    for r in session.scalars(
        select(ConceptRelation).where(ConceptRelation.paper_id == pid).order_by(ConceptRelation.id)
    ):
        quote = ref(rel_first.get(r.id))
        if quote and r.source_id in names and r.target_id in names:
            mem.relations.append(
                memory_mod.RelationItem(
                    names[r.source_id], names[r.target_id], r.relation, r.description or "", quote
                )
            )
    return mem


LESSON_KINDS = ("slides", "flashcards", "quiz")
LESSON_ITEMS = {"slides": "slides", "flashcards": "cards", "quiz": "questions"}


def lesson_artifact(
    session: Session, paper_id: int, kind: str, language: str = "en"
) -> Artifact | None:
    return session.scalar(
        select(Artifact).where(
            Artifact.paper_id == paper_id, Artifact.kind == kind, Artifact.language == language
        )
    )


def slides_artifact(session: Session, paper_id: int) -> Artifact | None:
    return lesson_artifact(session, paper_id, "slides")


def lesson_state(session: Session, paper: Paper, kind: str) -> dict:
    """What the paper page needs to know about one lesson part: ready, being made, or failed."""
    art = lesson_artifact(session, paper.id, kind)
    if art is not None and art.content:
        items = art.content.get(LESSON_ITEMS[kind]) or []
        return {"state": "ready", "count": len(items)}
    if paper.extract_status != "ready":
        return {"state": "waiting", "count": 0}
    last = session.scalar(
        select(Job)
        .where(Job.paper_id == paper.id, Job.kind != "translate")
        .order_by(Job.id.desc())
        .limit(1)
    )
    if last is not None and last.status in ("queued", "running"):
        return {"state": "making", "count": 0}
    failed = last is not None and last.status == "failed"
    return {"state": "failed" if failed else "missing", "count": 0}


def slides_state(session: Session, paper: Paper) -> dict:
    return lesson_state(session, paper, "slides")


def available_languages(session: Session, paper_id: int, kind: str) -> list[str]:
    """English first, then every language this lesson part has been translated into."""
    langs = list(
        session.scalars(
            select(Artifact.language).where(Artifact.paper_id == paper_id, Artifact.kind == kind)
        )
    )
    return ["en", *sorted(x for x in set(langs) if x != "en")]


def translation_state(session: Session, paper: Paper, user: User | None) -> dict:
    """Where this person stands on reading the lessons in their own language."""
    language = (user.target_language if user and user.target_language else None) or (
        paper.source_language or "en"
    )
    base = {"language": language, "state": "none"}
    if language == "en" or paper.extract_status != "ready":
        return base
    kinds = [k for k in LESSON_ITEMS if lesson_artifact(session, paper.id, k) is not None]
    if not kinds:
        return base
    missing = [k for k in kinds if lesson_artifact(session, paper.id, k, language) is None]
    if not missing:
        return {**base, "state": "ready"}
    last = session.scalar(
        select(Job)
        .where(Job.paper_id == paper.id, Job.kind == "translate", Job.language == language)
        .order_by(Job.id.desc())
        .limit(1)
    )
    if last is not None and last.status in ("queued", "running"):
        return {**base, "state": "making"}
    if last is not None and last.status == "failed":
        return {**base, "state": "failed"}
    return {**base, "state": "missing"}


def paper_view(session: Session, paper: Paper) -> dict:
    """What the paper page shows: outline, concepts with their quotes, relations, structure.
    The caller has already checked that the user may see this paper."""
    pid = paper.id
    art = session.scalar(
        select(Artifact).where(Artifact.paper_id == pid, Artifact.kind == "outline")
    )
    spans = {q.id: q for q in session.scalars(select(QuoteSpan).where(QuoteSpan.paper_id == pid))}
    first_quote: dict[int, int] = {}
    for link in session.scalars(
        select(ConceptQuoteLink)
        .join(Concept, Concept.id == ConceptQuoteLink.concept_id)
        .where(Concept.paper_id == pid)
    ):
        first_quote.setdefault(link.concept_id, link.quote_span_id)
    concepts = []
    names: dict[int, str] = {}
    for c in session.scalars(
        select(Concept)
        .where(Concept.paper_id == pid)
        .order_by(Concept.importance.desc(), Concept.name)
    ):
        names[c.id] = c.name
        q = spans.get(first_quote.get(c.id, -1))
        concepts.append(
            {
                "name": c.name,
                "kind": c.kind,
                "definition": c.definition,
                "importance": c.importance,
                "quote": _quote_dict(q),
            }
        )
    rel_quote: dict[int, int] = {}
    for rl in session.scalars(
        select(RelationQuoteLink)
        .join(ConceptRelation, ConceptRelation.id == RelationQuoteLink.relation_id)
        .where(ConceptRelation.paper_id == pid)
    ):
        rel_quote.setdefault(rl.relation_id, rl.quote_span_id)
    relations = [
        {
            "source": names.get(r.source_id, "?"),
            "target": names.get(r.target_id, "?"),
            "relation": r.relation.replace("_", " "),
            "description": r.description,
            "quote": _quote_dict(spans.get(rel_quote.get(r.id, -1))),
        }
        for r in session.scalars(select(ConceptRelation).where(ConceptRelation.paper_id == pid))
    ]
    sections = [
        {"heading": s.heading, "level": s.level, "page": s.page_start}
        for s in session.scalars(
            select(PaperSection).where(PaperSection.paper_id == pid).order_by(PaperSection.ordinal)
        )
    ]
    captions = [
        {"label": c.label, "kind": c.kind, "page": c.page_no, "caption": c.caption}
        for c in session.scalars(
            select(PaperCaption).where(PaperCaption.paper_id == pid).order_by(PaperCaption.id)
        )
    ]
    language = paper.source_language
    return {
        "outline": art.content if art is not None else None,
        "quote_gate": (art.gate_result or {}).get("quotes") if art is not None else None,
        "concepts": concepts,
        "relations": relations,
        "sections": sections,
        "captions": captions,
        "translated": bool(language and language != "en"),
    }


def _quote_dict(q: QuoteSpan | None) -> dict | None:
    if q is None:
        return None
    return {"text": q.text, "page": q.page_no, "translated": q.is_translated}
