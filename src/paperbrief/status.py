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
    ("Phase 2: Ingest and pipeline", ("Upload and links", "Extraction", "Memory graph")),
    ("Phase 3: Lessons", ("Slides", "Flash cards", "Quiz bank")),
    ("Phase 4: Polish and release", ("Evals", "CI", "Report")),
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
    jobs = session.scalars(
        select(Job).where(Job.user_id == user.id).order_by(Job.created_at.desc()).limit(20)
    ).all()
    by_status = dict(
        session.execute(
            select(Paper.extract_status, func.count())
            .join(LibraryItem, LibraryItem.paper_id == Paper.id)
            .where(LibraryItem.user_id == user.id)
            .group_by(Paper.extract_status)
        ).all()
    )
    pending_links = session.scalar(
        select(func.count(PaperSource.id)).where(
            PaperSource.user_id == user.id, PaperSource.status == "pending"
        )
    )
    return {
        "used_today": used_today(session, settings, user),
        "remaining_today": remaining(session, settings, user),
        "daily_limit": settings.daily_limit,
        "paper_count": sum(by_status.values()),
        "papers_by_status": by_status,
        "pending_links": pending_links or 0,
        "jobs": jobs,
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
