"""Daily paper allowance per user, counted in the configured day timezone."""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from paperbrief.config import Settings
from paperbrief.models import DailyUsage, User


class LimitReached(Exception):
    """The user has used today's allowance."""


def today(settings: Settings, now: datetime | None = None) -> date:
    moment = now.astimezone(settings.tz) if now else datetime.now(settings.tz)
    return moment.date()


def used_today(
    session: Session, settings: Settings, user: User, now: datetime | None = None
) -> int:
    row = session.scalar(
        select(DailyUsage.count).where(
            DailyUsage.user_id == user.id, DailyUsage.day == today(settings, now)
        )
    )
    return row or 0


def remaining(session: Session, settings: Settings, user: User, now: datetime | None = None) -> int:
    return max(0, settings.daily_limit - used_today(session, settings, user, now))


def consume(session: Session, settings: Settings, user: User, now: datetime | None = None) -> int:
    """Use one paper from today's allowance. Raises LimitReached when none is left."""
    day = today(settings, now)
    row = session.scalar(
        select(DailyUsage).where(DailyUsage.user_id == user.id, DailyUsage.day == day)
    )
    if row is None:
        row = DailyUsage(user_id=user.id, day=day, count=0)
        session.add(row)
    if row.count >= settings.daily_limit:
        raise LimitReached
    row.count += 1
    session.flush()
    return settings.daily_limit - row.count
