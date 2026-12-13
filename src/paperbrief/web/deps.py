"""Request helpers: DB session, current user, templates, flash messages."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from fastapi import HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from paperbrief.auth import is_admin
from paperbrief.config import Settings
from paperbrief.models import User
from paperbrief.web.security import csrf_token


class NeedLogin(Exception):
    def __init__(self, next_path: str) -> None:
        self.next_path = next_path


def get_settings_dep(request: Request) -> Settings:
    return request.app.state.settings


def get_db(request: Request) -> Iterator[Session]:
    session: Session = request.app.state.session_factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def optional_user(request: Request) -> User | None:
    uid = request.session.get("uid")
    if not uid:
        return None
    # The request-scoped session from get_db is not available here without a second
    # dependency, so use a short-lived one. Only the user row is read.
    session: Session = request.app.state.session_factory()
    try:
        user = session.get(User, uid)
        if user is None or user.disabled_at is not None:
            request.session.clear()
            return None
        session.expunge(user)
        return user
    finally:
        session.close()


def require_user(request: Request) -> User:
    user = optional_user(request)
    if user is None:
        nxt = request.url.path
        if request.url.query:
            nxt += "?" + request.url.query
        raise NeedLogin(nxt)
    return user


def require_admin(request: Request) -> User:
    """Non-admins (and signed-out visitors) get a plain 404, so the page is not discoverable."""
    user = optional_user(request)
    if not is_admin(request.app.state.settings, user):
        raise HTTPException(status_code=404)
    return user  # type: ignore[return-value]


def flash(request: Request, message: str, kind: str = "info") -> None:
    request.session.setdefault("flash", []).append({"m": message, "k": kind})


def render(request: Request, name: str, status_code: int = 200, **context: Any):
    settings: Settings = request.app.state.settings
    user = context.pop("user", None) or optional_user(request)
    messages = request.session.pop("flash", []) if "session" in request.scope else []
    base = {
        "user": user,
        "is_admin": is_admin(settings, user),
        "csrf_token": csrf_token(request),
        "messages": messages,
        "settings": settings,
        "takedown_email": settings.takedown_email,
    }
    return request.app.state.templates.TemplateResponse(
        request, name, {**base, **context}, status_code=status_code
    )


def redirect(url: str, status_code: int = 303) -> RedirectResponse:
    return RedirectResponse(url, status_code=status_code)
