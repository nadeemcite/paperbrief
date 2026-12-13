"""Data for the status pages and /healthz. Nothing here returns a secret or a host name."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from paperbrief import __version__
from paperbrief.config import Settings
from paperbrief.db import check_database
from paperbrief.ingest import job_view
from paperbrief.models import Job, LibraryItem, Paper, PaperSource, User
from paperbrief.usage import remaining, used_today

STARTED_AT = time.time()

PHASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "Phase 0: Plan and requirements",
        ("Plan v4 and requirements", "Secrets and database checked", "Sample candidates"),
    ),
    (
        "Phase 1: Auth, library, database, status",
        (
            "Google sign-in",
            "Library with collections and 3 samples",
            "Status pages and health check",
            "Terms and privacy",
            "Design styleguide",
            "Served on the public URL with restart",
        ),
    ),
    (
        "Phase 2: Ingest and pipeline",
        (
            "PDF upload and arXiv/DOI fetch",
            "Text extraction, language detection and translation",
            "Job queue with progress and the daily limit",
            "Outline and paper memory graph",
            "Verbatim quote gate and CLI make",
        ),
    ),
    ("Phase 3: Explainer slides", ("Story slides", "Animated illustrations", "Slide redesign")),
    (
        "Phase 4: Flash cards, quiz bank and translation",
        (
            "Flash cards with flip, keyboard and swipe",
            "Quiz bank of 100 questions, 10 served per attempt",
            "Translation of slides, cards and quiz",
        ),
    ),
    ("Phase 5: Polish and release", ("Evals", "CI", "Report")),
)

JOB_STATES = ("queued", "running", "done", "failed")


@dataclass(frozen=True)
class Health:
    ok: bool
    db: str
    detail: dict


def health(engine: Engine, settings: Settings) -> Health:
    ok, state = check_database(engine)
    detail = {
        "status": "ok" if ok else "degraded",
        "db": state,
        "db_connection": "direct TLS, verify-full" if settings.is_postgres else "local",
        "version": __version__,
    }
    return Health(ok=ok, db=state, detail=detail)


def read_status_file(settings: Settings) -> dict:
    path = Path(settings.status_file)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_status_file(
    settings: Settings,
    *,
    through_phase: int,
    commit: str | None,
    tests: dict | None,
    ruff_clean: bool | None,
) -> dict:
    checklist = [
        {"phase": name, "items": list(items), "done": idx <= through_phase}
        for idx, (name, items) in enumerate(PHASES)
    ]
    data = {
        "updated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "current_phase": PHASES[min(through_phase, len(PHASES) - 1)][0],
        "checklist": checklist,
        "commit": commit,
        "tests": tests,
        "ruff_clean": ruff_clean,
    }
    path = Path(settings.status_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(path)
    return data


def user_status(session: Session, settings: Settings, user: User) -> dict:
    rows = session.execute(
        select(Job, Paper, PaperSource.kind)
        .join(Paper, Paper.id == Job.paper_id, isouter=True)
        .join(PaperSource, PaperSource.id == Job.source_id, isouter=True)
        .where(Job.user_id == user.id)
        .order_by(Job.created_at.desc(), Job.id.desc())
        .limit(20)
    ).all()
    by_status = dict(
        session.execute(
            select(Paper.extract_status, func.count())
            .join(LibraryItem, LibraryItem.paper_id == Paper.id)
            .where(LibraryItem.user_id == user.id)
            .group_by(Paper.extract_status)
        ).all()
    )
    return {
        "used_today": used_today(session, settings, user),
        "remaining_today": remaining(session, settings, user),
        "daily_limit": settings.daily_limit,
        "paper_count": sum(by_status.values()),
        "papers_by_status": by_status,
        "jobs": [job_view(j, p, kind) for j, p, kind in rows],
    }


def admin_status(session: Session, engine: Engine, settings: Settings) -> dict:
    h = health(engine, settings)
    queue = dict(session.execute(select(Job.status, func.count()).group_by(Job.status)).all())
    file_data = read_status_file(settings)
    return {
        "health": h.detail,
        "uptime_seconds": int(time.time() - STARTED_AT),
        "version": __version__,
        "users": session.scalar(select(func.count(User.id))) or 0,
        "papers": session.scalar(select(func.count(Paper.id))) or 0,
        "queue": {s: queue.get(s, 0) for s in JOB_STATES},
        "queue_length": queue.get("queued", 0) + queue.get("running", 0),
        "recent_jobs": _recent_jobs(session),
        "worker_enabled": settings.run_worker,
        "api_key_set": settings.api_key is not None,
        "google_configured": bool(settings.google_client_id and settings.google_client_secret),
        "models": {
            "outline": settings.model_outline,
            "glossary": settings.model_glossary,
            "slides": settings.model_slides,
            "flashcards": settings.model_flashcards,
            "quiz": settings.model_quiz,
            "translate": settings.model_translate,
        },
        "daily_limit": settings.daily_limit,
        "status_file": file_data,
    }


def format_uptime(seconds: int) -> str:
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


def _recent_jobs(session: Session, limit: int = 12) -> list[dict]:
    """Recent jobs for the admin page. User paper titles are private, so only sample titles show."""
    rows = session.execute(
        select(Job, Paper.title, Paper.is_sample)
        .join(Paper, Paper.id == Job.paper_id, isouter=True)
        .order_by(Job.id.desc())
        .limit(limit)
    ).all()
    out = []
    for job, title, is_sample in rows:
        usage = job.usage or {}
        out.append(
            {
                "id": job.id,
                "kind": job.kind,
                "title": title if is_sample else "(private paper)",
                "status": job.status,
                "stage": job.stage,
                "tokens": int(usage.get("prompt_tokens", 0))
                + int(usage.get("completion_tokens", 0)),
                "model_seconds": usage.get("seconds"),
                "wall_seconds": usage.get("wall_seconds"),
                "attempts": job.attempts,
                "error": job.error,
            }
        )
    return out
