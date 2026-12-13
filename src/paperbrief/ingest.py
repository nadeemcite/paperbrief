"""Accepting a paper: validation, the confirmation record, the daily allowance, and the job.

Order matters. Everything that can be refused for a plain reason (not a PDF, too big, scanned,
already added, no confirmation, no allowance left) is checked first, and the allowance is used
last, in the same transaction that creates the paper and the job. A request that is refused
never uses the allowance, and sample papers never do.
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from paperbrief import usage
from paperbrief.config import Settings
from paperbrief.consent import ConsentError, record_confirmation, require_consent
from paperbrief.models import Job, LibraryItem, Paper, PaperSource, User
from paperbrief.pipeline import pdfx
from paperbrief.samples import SAMPLES
from paperbrief.sources import SourceError, parse_link

__all__ = [
    "ConsentError",
    "IngestError",
    "STEP_LABELS",
    "job_view",
    "effective_language",
    "queue_lessons",
    "queue_slides",
    "queue_translation",
    "translate_view",
    "submit_link",
    "submit_upload",
]

STEP_LABELS: tuple[tuple[str, str], ...] = (
    ("fetch", "Fetch the paper"),
    ("extract", "Read the PDF"),
    ("language", "Check the language"),
    ("translate", "Translate to English"),
    ("chunk", "Split into sections"),
    ("outline", "Plan the story"),
    ("memory", "Build the concept map"),
    ("slides", "Make the story slides"),
    ("cards", "Write the flash cards"),
    ("quiz", "Write and check the quiz"),
)
TRANSLATE_LABELS: tuple[tuple[str, str], ...] = (
    ("slides", "Translate the slides"),
    ("flashcards", "Translate the flash cards"),
    ("quiz", "Translate the quiz"),
)
# The pipeline stage that makes each stored lesson part.
STAGE_KIND = {"slides": "slides", "cards": "flashcards", "quiz": "quiz"}


class IngestError(ValueError):
    """A request we refuse. The message is plain words and safe to show."""


def upload_dir(settings: Settings) -> Path:
    path = Path(settings.upload_dir)
    path.mkdir(parents=True, exist_ok=True)
    try:
        path.chmod(0o700)
    except OSError:
        pass
    return path


def pdf_path(settings: Settings, paper_id: int) -> Path:
    return upload_dir(settings) / f"paper-{paper_id}.pdf"


def _write_private(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)


def time_until_reset(settings: Settings, now: datetime | None = None) -> timedelta:
    moment = now.astimezone(settings.tz) if now else datetime.now(settings.tz)
    tomorrow = (moment + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return tomorrow - moment


def limit_message(settings: Settings) -> str:
    wait = time_until_reset(settings)
    hours, rem = divmod(int(wait.total_seconds()), 3600)
    minutes = rem // 60
    return (
        f"You have used your {settings.daily_limit} new papers for today. The limit resets at "
        f"midnight ({settings.day_tz} time), in about {hours}h {minutes}m. "
        "Your sample papers and papers you already added are not affected."
    )


def _take_allowance(session: Session, settings: Settings, user: User) -> None:
    try:
        usage.consume(session, settings, user)
    except usage.LimitReached as exc:
        raise IngestError(limit_message(settings)) from exc


def _sample_identifiers() -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for s in SAMPLES:
        try:
            found.add(parse_link(s.source_url))
        except SourceError:
            continue
    return found


def _clean_title(filename: str | None) -> str:
    stem = Path(filename or "").stem
    stem = re.sub(r"[_\-]+", " ", stem)
    stem = re.sub(r"[^\w\s.,:;()'&]", "", stem, flags=re.UNICODE).strip()
    return (stem or "Untitled paper")[:200]


def _new_paper_rows(
    session: Session,
    user: User,
    *,
    title: str,
    kind: str,
    ref: str | None,
    source: PaperSource,
) -> tuple[Paper, Job]:
    paper = Paper(
        owner_user_id=user.id,
        is_sample=False,
        title=title,
        source_kind=kind,
        source_ref=ref,
        extract_status="pending",
    )
    session.add(paper)
    session.flush()
    session.add(LibraryItem(user_id=user.id, paper_id=paper.id))
    job = Job(
        user_id=user.id,
        paper_id=paper.id,
        source_id=source.id,
        kind="ingest",
        status="queued",
        counts_toward_limit=True,
        stages_done=[],
    )
    session.add(job)
    session.flush()
    source.paper_id = paper.id
    session.flush()
    return paper, job


def submit_upload(
    session: Session,
    settings: Settings,
    user: User,
    *,
    data: bytes,
    filename: str | None,
    checked: bool,
    basis: str | None,
) -> Job:
    """Accept an uploaded PDF. Raises ConsentError or IngestError (both safe to show)."""
    require_consent(checked=checked, basis=basis)
    if len(data) > settings.max_upload_mb * 1024 * 1024:
        raise IngestError(f"That file is larger than {settings.max_upload_mb} MB.")
    try:
        pdfx.check_pdf_header(data)
    except pdfx.PdfError as exc:
        raise IngestError(str(exc)) from exc

    digest = hashlib.sha256(data).hexdigest()
    clash = session.scalar(
        select(PaperSource.id)
        .join(Paper, Paper.id == PaperSource.paper_id)
        .join(LibraryItem, LibraryItem.paper_id == Paper.id)
        .where(
            PaperSource.user_id == user.id,
            PaperSource.kind == "upload",
            PaperSource.identifier == digest,
            LibraryItem.user_id == user.id,
            PaperSource.status != "failed",
        )
    )
    if clash:
        raise IngestError("You already added this PDF.")

    # Quick checks on a temporary file: page limit, encryption, scanned pages.
    tmp = upload_dir(settings) / f"tmp-{secrets.token_hex(8)}.pdf"
    _write_private(tmp, data)
    try:
        try:
            pdfx.quick_check(tmp, max_pages=settings.max_pages)
        except pdfx.PdfError as exc:
            raise IngestError(str(exc)) from exc
        confirmation = record_confirmation(session, user, checked=checked, basis=basis)
        _take_allowance(session, settings, user)
        source = PaperSource(
            user_id=user.id,
            confirmation_id=confirmation.id,
            kind="upload",
            identifier=digest,
            original_filename=(filename or "")[:255] or None,
            status="fetched",
        )
        session.add(source)
        session.flush()
        _paper, job = _new_paper_rows(
            session, user, title=_clean_title(filename), kind="upload", ref=None, source=source
        )
        os.replace(tmp, pdf_path(settings, job.paper_id))
        return job
    finally:
        tmp.unlink(missing_ok=True)


def submit_link(
    session: Session,
    settings: Settings,
    user: User,
    *,
    link: str,
    checked: bool,
    basis: str | None,
) -> Job:
    """Accept an arXiv or DOI link. The fetch itself runs in the job."""
    require_consent(checked=checked, basis=basis)
    try:
        kind, identifier = parse_link(link)
    except SourceError as exc:
        raise IngestError(str(exc)) from exc
    if (kind, identifier) in _sample_identifiers():
        raise IngestError(
            "That is one of the sample papers. It is already in your library, or you can bring "
            "it back from the library page. It does not use your daily allowance."
        )
    taken = session.scalar(
        select(PaperSource.id).where(
            PaperSource.user_id == user.id,
            PaperSource.kind == kind,
            PaperSource.identifier == identifier,
            PaperSource.status.in_(("pending", "fetching", "fetched", "done")),
        )
    )
    if taken:
        raise IngestError("You already added that paper.")
    confirmation = record_confirmation(session, user, checked=checked, basis=basis)
    _take_allowance(session, settings, user)
    source = PaperSource(
        user_id=user.id,
        confirmation_id=confirmation.id,
        kind=kind,
        identifier=identifier,
        status="pending",
    )
    session.add(source)
    session.flush()
    _paper, job = _new_paper_rows(
        session,
        user,
        title=("arXiv:" if kind == "arxiv" else "doi:") + identifier,
        kind=kind,
        ref=identifier,
        source=source,
    )
    return job


# ------------------------------------------------------------------------ lesson jobs


def missing_lessons(session: Session, paper: Paper) -> list[str]:
    """The lesson stages (slides, cards, quiz) whose English content does not exist yet."""
    from paperbrief import store
    from paperbrief.pipeline import core

    out = []
    for stage in core.LESSON_STAGES:
        art = store.lesson_artifact(session, paper.id, STAGE_KIND[stage])
        if art is None or not art.content:
            out.append(stage)
    return out


def queue_lessons(session: Session, paper: Paper, *, force: bool = False) -> Job | None:
    """Queue a job that makes the missing lesson parts of a finished paper, or return None.

    Every other stage is marked done, so only what is missing is made, and a part that already
    exists is never made again. Nothing is queued when the paper is not ready, nothing is
    missing, or a job is already waiting or running. Without `force`, a paper whose lessons
    failed twice is left alone (a person can ask again).
    """
    from paperbrief.pipeline import core

    if paper.extract_status != "ready":
        return None
    missing = missing_lessons(session, paper)
    if not missing:
        return None
    jobs = list(session.scalars(select(Job).where(Job.paper_id == paper.id)))
    if any(j.status in ("queued", "running") for j in jobs):
        return None
    failed = sum(
        1
        for j in jobs
        if j.status == "failed" and j.kind != "translate" and "memory" in (j.stages_done or [])
    )
    if failed >= 2 and not force:
        return None
    job = Job(
        user_id=paper.owner_user_id,
        paper_id=paper.id,
        kind="lessons",
        status="queued",
        counts_toward_limit=False,
        stages_done=[s for s in core.STAGES if s not in missing],
    )
    session.add(job)
    session.flush()
    return job


def queue_slides(session: Session, paper: Paper, *, force: bool = False) -> Job | None:
    """Older name for `queue_lessons`."""
    return queue_lessons(session, paper, force=force)


def effective_language(user: User | None, paper: Paper) -> str:
    """The language a person reads this paper's lessons in: their own choice, or else the
    language the paper is written in. English when neither is known."""
    return (user.target_language if user and user.target_language else None) or (
        paper.source_language or "en"
    )


def queue_translation(
    session: Session, paper: Paper, language: str, *, user_id: int | None
) -> Job | None:
    """Queue a job that translates this paper's English lessons into `language`.

    Returns None for English, when there is nothing to translate yet, when everything is
    already translated, or when a translation job for this language is already waiting.
    """
    from paperbrief import store

    language = (language or "en").lower()
    if language == "en" or paper.extract_status != "ready":
        return None
    todo = []
    for kind, _label in TRANSLATE_LABELS:
        en = store.lesson_artifact(session, paper.id, kind)
        if en is None or not en.content:
            continue
        if store.lesson_artifact(session, paper.id, kind, language) is None:
            todo.append(kind)
    if not todo:
        return None
    waiting = session.scalar(
        select(Job.id).where(
            Job.paper_id == paper.id,
            Job.kind == "translate",
            Job.language == language,
            Job.status.in_(("queued", "running")),
        )
    )
    if waiting:
        return None
    job = Job(
        user_id=user_id,
        paper_id=paper.id,
        kind="translate",
        language=language,
        status="queued",
        counts_toward_limit=False,
        stages_done=[k for k, _ in TRANSLATE_LABELS if k not in todo],
    )
    session.add(job)
    session.flush()
    return job


# ------------------------------------------------------------------------- progress view


def job_view(job: Job, paper: Paper | None, source_kind: str | None = None) -> dict[str, Any]:
    """Everything the progress UI needs about one job, with no internals."""
    if job.kind == "translate":
        return translate_view(job, paper)
    done = set(job.stages_done or [])
    lessons = {"slides", "cards", "quiz"}
    sample_or_link = source_kind in ("arxiv", "doi") or (job.kind == "sample")
    steps = []
    translated = paper is not None and paper.source_language not in (None, "en")
    for key, label in STEP_LABELS:
        if key == "fetch" and not sample_or_link:
            continue
        if key in done:
            state = "done"
        elif job.status == "running" and job.stage == key:
            state = "active"
        else:
            state = "todo"
        if key == "translate" and "language" in done and not translated:
            state = "skipped"
        if job.status == "failed" and state == "active":
            state = "failed"
        if job.status == "failed" and key in lessons and key not in done and "memory" in done:
            state = "failed"
        steps.append({"key": key, "label": label, "state": state})
    counted = [s for s in steps if s["state"] != "skipped"]
    finished = sum(1 for s in counted if s["state"] == "done")
    percent = 100 if job.status == "done" else int(100 * finished / max(1, len(counted)))
    totals = job.usage or {}
    return {
        "id": job.id,
        "paper_id": job.paper_id,
        "title": paper.title if paper else "Paper",
        "status": job.status,
        "steps": steps,
        "percent": percent,
        "error": job.error,
        "tokens": int(totals.get("prompt_tokens", 0)) + int(totals.get("completion_tokens", 0)),
        "seconds": totals.get("seconds"),
        "active": job.status in ("queued", "running"),
        "slides_ready": "slides" in done,
        "slides_failed": job.status == "failed" and "memory" in done and "slides" not in done,
        "cards_ready": "cards" in done,
        "quiz_ready": "quiz" in done,
        "lessons_failed": [
            k for k in ("slides", "cards", "quiz") if job.status == "failed" and k not in done
        ]
        if "memory" in done
        else [],
        "kind": job.kind,
    }


def translate_view(job: Job, paper: Paper | None) -> dict[str, Any]:
    """Progress for a translation job: one step for each lesson part."""
    from paperbrief.pipeline.lang import language_name

    done = set(job.stages_done or [])
    steps = []
    for key, label in TRANSLATE_LABELS:
        if key in done:
            state = "done"
        elif job.status == "running" and job.stage == key:
            state = "active"
        else:
            state = "todo"
        if job.status == "failed" and state != "done":
            state = "failed"
        steps.append({"key": key, "label": label, "state": state})
    finished = sum(1 for s in steps if s["state"] == "done")
    percent = 100 if job.status == "done" else int(100 * finished / max(1, len(steps)))
    totals = job.usage or {}
    name = language_name(job.language)
    return {
        "id": job.id,
        "paper_id": job.paper_id,
        "title": f"{paper.title if paper else 'Paper'} ({name})",
        "status": job.status,
        "steps": steps,
        "percent": percent,
        "error": job.error,
        "tokens": int(totals.get("prompt_tokens", 0)) + int(totals.get("completion_tokens", 0)),
        "seconds": totals.get("seconds"),
        "active": job.status in ("queued", "running"),
        "slides_ready": False,
        "slides_failed": False,
        "cards_ready": False,
        "quiz_ready": False,
        "lessons_failed": [],
        "kind": "translate",
        "language": job.language,
        "language_name": name,
    }
