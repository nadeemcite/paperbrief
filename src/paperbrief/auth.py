"""Sign-in rules (Google only). The OAuth dance itself lives in the web layer.

`login_google_user` takes the verified OpenID claims and returns the local user, creating the
account (and seeding the three samples) on first sign-in.
"""

from __future__ import annotations

from datetime import UTC, datetime
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from paperbrief.config import Settings
from paperbrief.models import User
from paperbrief.samples import seed_user_samples

PROVIDER = "google"


class LoginRefused(Exception):
    """Sign-in not allowed. The message is safe to show the user."""


def login_google_user(session: Session, claims: dict) -> tuple[User, bool]:
    """Return (user, created). Only verified Google emails are accepted."""
    sub = str(claims.get("sub") or "")
    email = str(claims.get("email") or "").strip().lower()
    if not sub or not email:
        raise LoginRefused("Google did not share your email address.")
    if claims.get("email_verified") is not True:
        raise LoginRefused("Your Google email address is not verified.")
    user = session.scalar(select(User).where(User.provider == PROVIDER, User.provider_sub == sub))
    created = user is None
    if user is None:
        user = User(provider=PROVIDER, provider_sub=sub, email=email)
        session.add(user)
    if user.disabled_at is not None:
        raise LoginRefused("This account has been disabled.")
    user.email = email
    name = claims.get("name")
    user.display_name = str(name)[:255] if name else user.display_name
    user.last_login_at = datetime.now(UTC)
    session.flush()
    if created:
        seed_user_samples(session, user)
    return user, created


def is_admin(settings: Settings, user: User | None) -> bool:
    return bool(user and user.email.lower() in settings.admin_email_set)


def safe_next(target: str | None, default: str = "/library") -> str:
    """Only allow same-site relative paths, so `next` cannot become an open redirect."""
    if not target or not target.startswith("/") or target.startswith(("//", "/\\")):
        return default
    parsed = urlparse(target)
    if parsed.scheme or parsed.netloc or "\\" in target or any(ord(c) < 32 for c in target):
        return default
    return target
