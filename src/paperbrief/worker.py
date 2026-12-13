"""The job worker: claims queued jobs and runs the pipeline, saving after every stage.

* A job is claimed with a row lock (`FOR UPDATE SKIP LOCKED` on Postgres), so two workers never
  take the same job.
* Each finished stage is saved with the job's `stages_done`. After a restart, running jobs go
  back to the queue and continue from the next unfinished stage.
* The original PDF is deleted as soon as its text is saved.
* A job that fails gives the allowance back, once, and shows the user a plain-words reason.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from paperbrief import ingest, store, usage
from paperbrief.config import Settings
from paperbrief.db import session_scope
from paperbrief.models import Job, Paper, PaperSource, User
from paperbrief.pipeline import core, fetch, localize
from paperbrief.pipeline.llm import LLM, LLMError, OpenAIChat, UsageMeter, merge_usage
from paperbrief.pipeline.pdfx import PdfError
from paperbrief.samples import SAMPLES

log = logging.getLogger("paperbrief.worker")
MAX_ATTEMPTS = 3
GENERIC_FAILURE = "Something went wrong while reading this paper. Please try again later."


def _now() -> datetime:
    return datetime.now(UTC)


class Worker:
    def __init__(
        self,
        settings: Settings,
        factory: sessionmaker[Session],
        *,
        llm_factory: Callable[[], LLM] | None = None,
        http: fetch.SafeHttp | None = None,
    ) -> None:
        self.settings = settings
        self.factory = factory
        self.llm_factory = llm_factory or (lambda: OpenAIChat(settings))
        self.http = http or fetch.SafeHttp()
        self.wake = threading.Event()

    # ------------------------------------------------------------------ queue

    def recover(self) -> int:
        """Put jobs that were running when the app stopped back in the queue."""
        n = 0
        with session_scope(self.factory) as db:
            for job in db.scalars(select(Job).where(Job.status == "running")):
                if job.attempts >= MAX_ATTEMPTS:
                    self._fail(db, job, "This paper could not be finished. Please add it again.")
                else:
                    job.status = "queued"
                    n += 1
        self.sweep_uploads()
        return n

    def sweep_uploads(self) -> None:
        """Remove stray PDF files: temporary ones, and any whose job is not waiting for them."""
        folder = ingest.upload_dir(self.settings)
        with session_scope(self.factory) as db:
            waiting = {
                j.paper_id
                for j in db.scalars(select(Job).where(Job.status.in_(("queued", "running"))))
            }
        for f in folder.glob("*.pdf"):
            keep = False
            if f.name.startswith("paper-"):
                try:
                    keep = int(f.stem.removeprefix("paper-")) in waiting
                except ValueError:
                    keep = False
            if not keep:
                f.unlink(missing_ok=True)

    def enqueue_samples(self) -> int:
        """Queue one system job per sample that has not been processed yet."""
        from paperbrief.samples import ensure_sample_papers

        n = 0
        with session_scope(self.factory) as db:
            for paper in ensure_sample_papers(db):
                if paper.extract_status == "ready":
                    continue
                active = db.scalar(
                    select(Job.id).where(
                        Job.paper_id == paper.id, Job.status.in_(("queued", "running"))
                    )
                )
                if active:
                    continue
                db.add(
                    Job(
                        user_id=None,
                        paper_id=paper.id,
                        kind="sample",
                        status="queued",
                        counts_toward_limit=False,
                        stages_done=[],
                    )
                )
                n += 1
        if n:
            self.wake.set()
        return n

    def enqueue_missing_slides(self, *, force_paper: int | None = None) -> int:
        """Older name for `enqueue_missing_lessons`."""
        return self.enqueue_missing_lessons(force_paper=force_paper)

    def enqueue_missing_lessons(self, *, force_paper: int | None = None) -> int:
        """Queue a job for each finished paper that lacks slides, flash cards or a quiz."""
        n = 0
        with session_scope(self.factory) as db:
            papers = select(Paper).where(Paper.extract_status == "ready")
            if force_paper is not None:
                papers = papers.where(Paper.id == force_paper)
            for paper in list(db.scalars(papers)):
                if ingest.queue_lessons(db, paper, force=force_paper is not None):
                    n += 1
        if n:
            self.wake.set()
        return n

    def claim(self) -> int | None:
        with session_scope(self.factory) as db:
            job = db.scalar(
                select(Job)
                .where(Job.status == "queued")
                .order_by(Job.user_id.is_(None), Job.id)  # people's papers before samples
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if job is None:
                return None
            job.status = "running"
            job.attempts += 1
            job.started_at = job.started_at or _now()
            job.heartbeat_at = _now()
            job.error = None
            return job.id

    def run_once(self) -> bool:
        job_id = self.claim()
        if job_id is None:
            return False
        self.run_job(job_id)
        return True

    def run_until_empty(self) -> int:
        n = 0
        while self.run_once():
            n += 1
        return n

    def run_forever(self, stop: threading.Event) -> None:
        self.recover()
        try:
            self.enqueue_missing_lessons()
        except Exception:  # never stop the worker over a housekeeping step
            log.error("could not queue missing lessons")
        while not stop.is_set():
            try:
                if not self.run_once():
                    self.wake.wait(timeout=3)
                    self.wake.clear()
            except Exception:  # keep the worker alive; log the type only
                log.error("worker loop error (%s)", "see job state")
                stop.wait(5)

    # -------------------------------------------------------------------- job

    def run_job(self, job_id: int) -> None:
        with session_scope(self.factory) as db:
            job = db.get(Job, job_id)
            assert job is not None and job.paper_id is not None
            paper = db.get(Paper, job.paper_id)
            assert paper is not None
            source = db.get(PaperSource, job.source_id) if job.source_id else None
            if job.kind == "translate":
                self._run_translate(db, job, paper)
                return
            try:
                self._run(db, job, paper, source)
            except core.LessonStagesFailed as exc:
                db.rollback()
                job = db.get(Job, job_id)
                self._lessons_failed(db, job, exc.failed)  # type: ignore[arg-type]
            except Exception as exc:
                db.rollback()
                job = db.get(Job, job_id)
                paper = db.get(Paper, job.paper_id)  # type: ignore[union-attr]
                source = db.get(PaperSource, job.source_id) if job and job.source_id else None
                message = self._message(exc)
                if message == GENERIC_FAILURE:
                    log.error("job %s failed (%s)", job_id, type(exc).__name__)
                self._fail(db, job, message, paper=paper, source=source)  # type: ignore[arg-type]

    @staticmethod
    def _lessons_failed(db: Session, job: Job, failed: dict[str, str]) -> None:
        """The paper is fully read and only some lesson parts failed: keep the paper usable.

        The parts that were made are already saved. The job goes back in the queue and, because
        its finished stages are remembered, repeats only the parts that failed. After
        MAX_ATTEMPTS the job is marked failed, the paper stays usable, and the missing parts can
        be asked for again from the paper page. No allowance is returned, because the paper
        itself was processed.
        """
        paper = db.get(Paper, job.paper_id) if job.paper_id else None
        if paper is not None:
            paper.extract_status = "ready"
        if job.attempts < MAX_ATTEMPTS:
            job.status = "queued"
            job.error = None
        else:
            names = {"slides": "slides", "cards": "flash cards", "quiz": "quiz"}
            what = " and ".join(names[k] for k in core.LESSON_STAGES if k in failed)
            reason = next(iter(failed.values()))
            job.status = "failed"
            job.finished_at = _now()
            job.error = (
                f"The {what} could not be made. {reason} Your paper is ready. "
                "You can ask for them again."
            )[:500]
        job.stage = None
        db.commit()

    def _run_translate(self, db: Session, job: Job, paper: Paper) -> None:
        """Translate the English lessons into `job.language`, one lesson part at a time."""
        language = job.language or "en"
        llm = self.llm_factory()
        baseline = job.usage
        failed: list[str] = []
        done = set(job.stages_done or [])
        try:
            for kind in ("slides", "flashcards", "quiz"):
                if kind in done:
                    continue
                en = store.lesson_artifact(db, paper.id, kind)
                if en is None or not en.content:
                    done.add(kind)  # nothing to translate
                    continue
                job.stage = kind
                job.heartbeat_at = _now()
                db.commit()
                try:
                    content = localize.translate_content(
                        en.content,
                        language,
                        llm,
                        self.settings.model_translate,
                        workers=self.settings.llm_concurrency,
                        max_tokens=self.settings.max_tokens,
                    )
                    store.save_translation(
                        db, paper.id, kind, language, content, self.settings.model_translate
                    )
                except Exception as exc:
                    db.rollback()
                    job = db.get(Job, job.id)  # type: ignore[assignment]
                    failed.append(kind)
                    log.error("translate %s failed (%s)", kind, type(exc).__name__)
                    continue
                done.add(kind)
                job.stages_done = sorted(done)
                job.usage = merge_usage(baseline, llm.usage.to_dict())
                db.commit()
        finally:
            job.usage = merge_usage(baseline, llm.usage.to_dict())
        job.stage = None
        job.stages_done = sorted(done)
        if not failed:
            job.status = "done"
            job.finished_at = _now()
            job.error = None
        elif job.attempts < MAX_ATTEMPTS:
            job.status = "queued"
        else:
            job.status = "failed"
            job.finished_at = _now()
            job.error = "The translation did not finish. You can ask for it again."
        db.commit()

    @staticmethod
    def _message(exc: Exception) -> str:
        if isinstance(exc, PdfError | fetch.FetchError | LLMError):
            return str(exc)
        return GENERIC_FAILURE

    def _run(self, db: Session, job: Job, paper: Paper, source: PaperSource | None) -> None:
        done = set(job.stages_done or [])
        path = ingest.pdf_path(self.settings, paper.id)
        is_sample = paper.is_sample
        started = datetime.now(UTC)
        if "memory" not in done:  # a lessons-only job leaves a finished paper readable
            paper.extract_status = "processing"
        db.commit()

        if "extract" not in done and "fetch" not in done and self._needs_fetch(job, source):
            self._fetch(db, job, paper, source, path)
            done = set(job.stages_done or [])

        state = store.load_state(db, paper) if "extract" in done else core.PaperState()
        meter_llm = self.llm_factory()
        baseline = job.usage

        def checkpoint(stage: str) -> None:
            job.usage = merge_usage(baseline, meter_llm.usage.to_dict())
            job.heartbeat_at = _now()
            job.stages_done = [*(job.stages_done or []), stage]
            db.commit()

        def on_start(stage: str) -> None:
            job.stage = stage
            job.heartbeat_at = _now()
            db.commit()

        def on_done(stage: str, st: core.PaperState) -> None:
            keep_title = is_sample or (source is not None and source.kind in ("arxiv", "doi"))
            store.save_stage(db, paper, stage, st, set_title=not keep_title)
            if stage == "extract":
                path.unlink(missing_ok=True)  # the original PDF is not kept
                paper.pdf_deleted_at = _now()
            checkpoint(stage)

        ctx = core.Context(
            self.settings,
            meter_llm,
            path,
            on_stage_start=on_start,
            on_stage_done=on_done,
        )
        if "extract" not in done and not path.exists():
            raise PdfError(
                "file_missing", "The uploaded file is no longer available. Please add it again."
            )
        try:
            core.run_pipeline(state, ctx, done - {"fetch"})
        except core.LessonStagesFailed:
            job.usage = merge_usage(baseline, meter_llm.usage.to_dict())
            self._finish_paper(paper, state, is_sample)  # the paper itself is read and usable
            db.commit()
            raise

        wall = (datetime.now(UTC) - started).total_seconds()
        usage_now = merge_usage(baseline, meter_llm.usage.to_dict())
        usage_now["wall_seconds"] = round(float(usage_now.get("wall_seconds", 0)) + wall, 1)
        usage_now["stage_seconds"] = {
            **((baseline or {}).get("stage_seconds") or {}),
            **ctx.timings,
        }
        job.usage = usage_now
        self._finish_paper(paper, state, is_sample)
        job.status = "done"
        job.stage = None
        job.finished_at = _now()
        if source is not None:
            source.status = "done"
            source.updated_at = _now()
        db.commit()
        self._queue_own_translation(db, paper)

    def _queue_own_translation(self, db: Session, paper: Paper) -> None:
        """A person's own paper is translated into their language (or the paper's own language)
        as soon as the lessons are done. Sample papers are translated when someone asks."""
        owner = db.get(User, paper.owner_user_id) if paper.owner_user_id else None
        if owner is None:
            return
        language = ingest.effective_language(owner, paper)
        if ingest.queue_translation(db, paper, language, user_id=owner.id):
            db.commit()
            self.wake.set()

    @staticmethod
    def _needs_fetch(job: Job, source: PaperSource | None) -> bool:
        return job.kind == "sample" or (source is not None and source.kind in ("arxiv", "doi"))

    def _fetch(
        self, db: Session, job: Job, paper: Paper, source: PaperSource | None, path: Path
    ) -> None:
        job.stage = "fetch"
        job.heartbeat_at = _now()
        max_bytes = self.settings.max_upload_mb * 1024 * 1024
        if job.kind == "sample":
            sample = next(s for s in SAMPLES if s.key == paper.source_ref)
            fetch.download_pdf(self.http, sample.pdf_url, path, max_bytes=max_bytes)
        else:
            assert source is not None and source.identifier
            source.status = "fetching"
            db.commit()
            meta = fetch.fetch_source(
                self.http, source.kind, source.identifier, path, max_bytes=max_bytes
            )
            paper.title = (meta.title or paper.title)[:500]
            paper.authors = meta.authors or None
            paper.year = meta.year
            paper.abstract = meta.abstract
            paper.license = meta.license
            paper.license_url = meta.license_url
            paper.source_url = meta.landing_url
            source.license_found = meta.license
            source.license_ok = meta.open_access
            source.status = "fetched"
        job.stages_done = [*(job.stages_done or []), "fetch"]
        db.commit()

    @staticmethod
    def _finish_paper(paper: Paper, state: core.PaperState, is_sample: bool) -> None:
        paper.extract_status = "ready"
        paper.source_language = state.language
        outline = state.outline or {}
        if not is_sample and outline.get("one_line"):
            paper.summary_line = str(outline["one_line"])[:400]
        if not paper.abstract:
            paper.abstract = _abstract_of(state)

    def _fail(
        self,
        db: Session,
        job: Job,
        message: str,
        *,
        paper: Paper | None = None,
        source: PaperSource | None = None,
    ) -> None:
        job.status = "failed"
        job.stage = None
        job.finished_at = _now()
        paper = paper or (db.get(Paper, job.paper_id) if job.paper_id else None)
        if paper is not None:
            paper.extract_status = "failed"
            ingest.pdf_path(self.settings, paper.id).unlink(missing_ok=True)
        if source is None and job.source_id:
            source = db.get(PaperSource, job.source_id)
        if source is not None:
            source.status = "failed"
            source.error = message[:500]
            source.updated_at = _now()
        refunded = False
        if job.user_id and job.counts_toward_limit and not job.refunded:
            usage.refund(db, self.settings, job.user_id, job.created_at)
            job.refunded = True
            refunded = True
        job.error = (message + (" Your allowance was returned." if refunded else ""))[:500]
        db.commit()


def _abstract_of(state: core.PaperState) -> str | None:
    """The text under an 'Abstract' heading, if the paper has one."""
    for i, h in enumerate(state.gen_headings):
        if h.text.strip().lower().rstrip(".") in ("abstract", "summary", "resumen", "résumé"):
            page = state.gen_pages[h.page_no - 1]
            nxt = state.gen_headings[i + 1] if i + 1 < len(state.gen_headings) else None
            end = nxt.offset if nxt and nxt.page_no == h.page_no else len(page)
            body = " ".join(page[h.offset + len(h.text) : end].split())
            return body[:1500] or None
    return None


def new_usage_meter() -> UsageMeter:
    return UsageMeter()
