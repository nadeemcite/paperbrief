"""Database schema (SQLAlchemy 2.0).

Privacy model
-------------
* A paper has an owner (`papers.owner_user_id`). User-added papers (upload, arXiv, DOI) are
  private to that owner, and so is everything derived from them (pages, sections, chunks,
  captions, embeddings, the paper memory graph, notes, artifacts). Nothing is reused across users.
* Shared sample papers have `owner_user_id IS NULL` and `is_sample = true`. They are openly
  licensed, so their derived content is shared by all accounts.
* The original PDF file is deleted after text extraction (`pdf_deleted_at`). The extracted
  content stays, private to the owner.
* Every query that reaches a paper must go through `paperbrief.access` so it is scoped to the
  logged-in user.

Paper memory (built by the Phase 2 pipeline, schema only in Phase 1)
--------------------------------------------------------------------
pages -> sections -> chunks (+ captions, + embeddings) hold the text. `concepts`,
`concept_relations` and `quote_spans` form the "paper memory graph": concepts with
definitions, typed relations between them, and links back to verbatim source spans.
Future features (chat with paper, notes, deeper study, RAG) build on these tables.
"""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


def _now() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now())


# --------------------------------------------------------------------------- users


class User(Base):
    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("provider", "provider_sub", name="uq_users_provider_sub"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider: Mapped[str] = mapped_column(String(32))
    provider_sub: Mapped[str] = mapped_column(String(255))
    email: Mapped[str] = mapped_column(String(320), index=True)
    display_name: Mapped[str | None] = mapped_column(String(255))
    target_language: Mapped[str | None] = mapped_column(String(16))
    # Repeat-infringer policy: a disabled account cannot sign in.
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    disabled_reason: Mapped[str | None] = mapped_column(String(255))
    infringement_strikes: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = _now()
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    collections: Mapped[list[Collection]] = relationship(
        back_populates="user", cascade="all, delete-orphan", passive_deletes=True
    )


class Collection(Base):
    """A simple one-level set of papers. No parent column on purpose."""

    __tablename__ = "collections"
    __table_args__ = (UniqueConstraint("user_id", "name_key", name="uq_collections_user_name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(60))
    name_key: Mapped[str] = mapped_column(String(60))  # lower-cased, for uniqueness
    created_at: Mapped[datetime] = _now()

    user: Mapped[User] = relationship(back_populates="collections")


# --------------------------------------------------------------------------- papers


class Paper(Base):
    __tablename__ = "papers"
    __table_args__ = (
        UniqueConstraint("owner_user_id", "sha256", name="uq_papers_owner_sha"),
        UniqueConstraint("source_kind", "source_ref", "owner_user_id", name="uq_papers_source"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # NULL owner = shared openly licensed sample. Otherwise private to that user.
    owner_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    is_sample: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    sha256: Mapped[str | None] = mapped_column(String(64))  # of the original PDF, dedupe per owner
    title: Mapped[str] = mapped_column(String(500))
    authors: Mapped[list | None] = mapped_column(JSON)
    year: Mapped[int | None] = mapped_column(Integer)
    abstract: Mapped[str | None] = mapped_column(Text)
    summary_line: Mapped[str | None] = mapped_column(String(400))  # one-line teaser for cards
    source_language: Mapped[str | None] = mapped_column(String(16))
    page_count: Mapped[int | None] = mapped_column(Integer)
    # sample | upload | arxiv | doi
    source_kind: Mapped[str] = mapped_column(String(16))
    source_ref: Mapped[str | None] = mapped_column(String(255))  # arXiv id, DOI, sample key
    source_url: Mapped[str | None] = mapped_column(String(500))
    license: Mapped[str | None] = mapped_column(String(64))  # e.g. "CC BY 4.0", "CC0"
    license_url: Mapped[str | None] = mapped_column(String(500))
    attribution: Mapped[str | None] = mapped_column(Text)
    # pending | processing | ready | failed. The PDF file itself is never kept.
    extract_status: Mapped[str] = mapped_column(
        String(16), default="pending", server_default="pending"
    )
    pdf_deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _now()


class LibraryItem(Base):
    """A user's link to a paper. `collection_id IS NULL` means Unsorted."""

    __tablename__ = "library_items"
    __table_args__ = (UniqueConstraint("user_id", "paper_id", name="uq_library_user_paper"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    paper_id: Mapped[int] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"), index=True)
    collection_id: Mapped[int | None] = mapped_column(
        ForeignKey("collections.id", ondelete="SET NULL"), index=True
    )
    added_at: Mapped[datetime] = _now()

    paper: Mapped[Paper] = relationship()


# ------------------------------------------------------ consent and "add by link" design


class UploadConfirmation(Base):
    """The mandatory checkbox: the user confirms they may use this paper.

    One row is created for every upload or link-add, before anything is fetched or stored.
    """

    __tablename__ = "upload_confirmations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    # owner | open_access | legitimate
    basis: Mapped[str] = mapped_column(String(16))
    statement_version: Mapped[str] = mapped_column(String(16))
    statement_sha256: Mapped[str] = mapped_column(String(64))
    confirmed_at: Mapped[datetime] = _now()


class PaperSource(Base):
    """How a paper entered the system: file upload, arXiv link or DOI link.

    The fetch itself comes with ingest in Phase 2. A source always has a confirmation.
    """

    __tablename__ = "paper_sources"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    confirmation_id: Mapped[int] = mapped_column(
        ForeignKey("upload_confirmations.id", ondelete="CASCADE")
    )
    kind: Mapped[str] = mapped_column(String(16))  # upload | arxiv | doi
    identifier: Mapped[str | None] = mapped_column(String(255))  # normalised arXiv id or DOI
    original_filename: Mapped[str | None] = mapped_column(String(255))
    # pending | fetching | fetched | rejected | failed
    status: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    license_found: Mapped[str | None] = mapped_column(String(64))
    license_ok: Mapped[bool | None] = mapped_column(Boolean)
    error: Mapped[str | None] = mapped_column(String(500))
    paper_id: Mapped[int | None] = mapped_column(ForeignKey("papers.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# ------------------------------------------------------------- paper content (private)


class PaperPage(Base):
    """Full extracted text, one row per page, so page numbers and offsets are stable."""

    __tablename__ = "paper_pages"
    __table_args__ = (UniqueConstraint("paper_id", "page_no", name="uq_pages_paper_no"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    paper_id: Mapped[int] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"), index=True)
    page_no: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    language: Mapped[str | None] = mapped_column(String(16))
    # English text used for generation when the source is not English (page markers kept).
    text_en: Mapped[str | None] = mapped_column(Text)


class PaperSection(Base):
    __tablename__ = "paper_sections"
    __table_args__ = (UniqueConstraint("paper_id", "ordinal", name="uq_sections_paper_ord"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    paper_id: Mapped[int] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"), index=True)
    parent_id: Mapped[int | None] = mapped_column(
        ForeignKey("paper_sections.id", ondelete="SET NULL")
    )
    ordinal: Mapped[int] = mapped_column(Integer)
    level: Mapped[int] = mapped_column(Integer, default=1)
    heading: Mapped[str] = mapped_column(String(300))  # English (generation) wording
    heading_original: Mapped[str | None] = mapped_column(String(300))  # set when translated
    char_start: Mapped[int | None] = mapped_column(Integer)  # offset in the page's source text
    page_start: Mapped[int | None] = mapped_column(Integer)
    page_end: Mapped[int | None] = mapped_column(Integer)


class PaperChunk(Base):
    """Text chunks for retrieval, chat, and as anchors for quotes."""

    __tablename__ = "paper_chunks"
    __table_args__ = (UniqueConstraint("paper_id", "ordinal", name="uq_chunks_paper_ord"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    paper_id: Mapped[int] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"), index=True)
    section_id: Mapped[int | None] = mapped_column(
        ForeignKey("paper_sections.id", ondelete="SET NULL"), index=True
    )
    ordinal: Mapped[int] = mapped_column(Integer)
    page_start: Mapped[int | None] = mapped_column(Integer)
    page_end: Mapped[int | None] = mapped_column(Integer)
    # A chunk never crosses a page. Offsets are into the generation text of that page
    # (`text_en` when the paper was translated, otherwise `text`).
    char_start: Mapped[int | None] = mapped_column(Integer)
    char_end: Mapped[int | None] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    token_count: Mapped[int | None] = mapped_column(Integer)
    text_sha256: Mapped[str] = mapped_column(String(64))


class PaperCaption(Base):
    """Figure and table captions (the figures themselves are not stored)."""

    __tablename__ = "paper_captions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    paper_id: Mapped[int] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"), index=True)
    chunk_id: Mapped[int | None] = mapped_column(ForeignKey("paper_chunks.id", ondelete="SET NULL"))
    page_no: Mapped[int | None] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(16))  # figure | table
    label: Mapped[str | None] = mapped_column(String(64))  # "Figure 2"
    caption: Mapped[str] = mapped_column(Text)


class ChunkEmbedding(Base):
    """Portable embedding store (JSON). On Postgres with pgvector, migration 0001 also adds a
    native `embedding_vec vector` column (no fixed dimension yet) for ANN search later."""

    __tablename__ = "chunk_embeddings"
    __table_args__ = (UniqueConstraint("chunk_id", "model", name="uq_embeddings_chunk_model"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    chunk_id: Mapped[int] = mapped_column(
        ForeignKey("paper_chunks.id", ondelete="CASCADE"), index=True
    )
    model: Mapped[str] = mapped_column(String(100))
    dim: Mapped[int] = mapped_column(Integer)
    embedding: Mapped[list | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = _now()


# ------------------------------------------------- paper memory graph (private, schema only)


class QuoteSpan(Base):
    """A verbatim span of the source text. Concepts, relations, slides, cards and quiz
    questions point here, so every claim can show its quote and page."""

    __tablename__ = "quote_spans"
    __table_args__ = (Index("ix_quote_spans_paper_page", "paper_id", "page_no"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    paper_id: Mapped[int] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"), index=True)
    chunk_id: Mapped[int | None] = mapped_column(ForeignKey("paper_chunks.id", ondelete="SET NULL"))
    page_no: Mapped[int] = mapped_column(Integer)
    # Offsets are into the generation text of the page (`text_en` if translated, else `text`).
    char_start: Mapped[int | None] = mapped_column(Integer)
    char_end: Mapped[int | None] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    text_sha256: Mapped[str] = mapped_column(String(64))
    # True when the paper was translated: the quote is verbatim in our English text, not in
    # the original language, and the UI labels it "translated".
    is_translated: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")


class Concept(Base):
    __tablename__ = "concepts"
    __table_args__ = (UniqueConstraint("paper_id", "name_key", name="uq_concepts_paper_name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    paper_id: Mapped[int] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    name_key: Mapped[str] = mapped_column(String(200))
    # concept | term | method | result | dataset | metric | person | other
    kind: Mapped[str] = mapped_column(String(16), default="concept", server_default="concept")
    definition: Mapped[str | None] = mapped_column(Text)
    importance: Mapped[int | None] = mapped_column(Integer)  # 1 (minor) to 5 (central)
    aliases: Mapped[list | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = _now()


class ConceptRelation(Base):
    __tablename__ = "concept_relations"
    __table_args__ = (
        UniqueConstraint("source_id", "target_id", "relation", name="uq_relations_edge"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    paper_id: Mapped[int] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"), index=True)
    source_id: Mapped[int] = mapped_column(
        ForeignKey("concepts.id", ondelete="CASCADE"), index=True
    )
    target_id: Mapped[int] = mapped_column(
        ForeignKey("concepts.id", ondelete="CASCADE"), index=True
    )
    # is_a, part_of, uses, improves_on, contrasts_with, causes, evidence_for, defined_by,
    # related_to
    relation: Mapped[str] = mapped_column(String(24))
    description: Mapped[str | None] = mapped_column(Text)


class ConceptQuoteLink(Base):
    __tablename__ = "concept_quote_links"
    __table_args__ = (UniqueConstraint("concept_id", "quote_span_id", "role", name="uq_cql"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    concept_id: Mapped[int] = mapped_column(
        ForeignKey("concepts.id", ondelete="CASCADE"), index=True
    )
    quote_span_id: Mapped[int] = mapped_column(
        ForeignKey("quote_spans.id", ondelete="CASCADE"), index=True
    )
    # definition | evidence | example
    role: Mapped[str] = mapped_column(String(16), default="definition")


class RelationQuoteLink(Base):
    __tablename__ = "relation_quote_links"
    __table_args__ = (UniqueConstraint("relation_id", "quote_span_id", name="uq_rql"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    relation_id: Mapped[int] = mapped_column(
        ForeignKey("concept_relations.id", ondelete="CASCADE"), index=True
    )
    quote_span_id: Mapped[int] = mapped_column(
        ForeignKey("quote_spans.id", ondelete="CASCADE"), index=True
    )


class Note(Base):
    """A user's own note, optionally anchored to a quote or a concept (future feature)."""

    __tablename__ = "notes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    paper_id: Mapped[int] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"), index=True)
    quote_span_id: Mapped[int | None] = mapped_column(
        ForeignKey("quote_spans.id", ondelete="SET NULL")
    )
    concept_id: Mapped[int | None] = mapped_column(ForeignKey("concepts.id", ondelete="SET NULL"))
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = _now()
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# -------------------------------------------------------------- jobs, artifacts, limits


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # NULL for system jobs (processing the shared samples).
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    paper_id: Mapped[int | None] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"))
    source_id: Mapped[int | None] = mapped_column(
        ForeignKey("paper_sources.id", ondelete="SET NULL")
    )
    kind: Mapped[str] = mapped_column(String(24), default="ingest")
    # queued | running | done | failed
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    stage: Mapped[str | None] = mapped_column(String(32))
    # Only for translation jobs: the language to translate the lessons into.
    language: Mapped[str | None] = mapped_column(String(16))
    error: Mapped[str | None] = mapped_column(String(500))  # plain words, no internals
    counts_toward_limit: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    # The allowance used for this job was given back (failed jobs do not count).
    refunded: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    stages_done: Mapped[list | None] = mapped_column(JSON)  # finished stage names, for resume
    usage: Mapped[dict | None] = mapped_column(JSON)  # model calls, tokens and seconds per stage
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _now()
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Artifact(Base):
    """Generated lesson content, per paper and language (private to the paper's owner)."""

    __tablename__ = "artifacts"
    __table_args__ = (UniqueConstraint("paper_id", "kind", "language", name="uq_artifacts"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    paper_id: Mapped[int] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))  # outline | slides | flashcards | quiz
    language: Mapped[str] = mapped_column(String(16), default="en")
    content: Mapped[dict | None] = mapped_column(JSON)
    models: Mapped[dict | None] = mapped_column(JSON)
    gate_result: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = _now()


class DailyUsage(Base):
    __tablename__ = "daily_usage"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    count: Mapped[int] = mapped_column(Integer, default=0)
