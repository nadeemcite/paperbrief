"""Daily paper allowance per user, counted in the configured day timezone."""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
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
    """Use one paper from today's allowance. Raises LimitReached when none is left.

    The check and the increment are one conditional UPDATE, so two requests at the same moment
    cannot both take the last slot."""
    day = today(settings, now)
    exists = session.scalar(
        select(DailyUsage.user_id).where(DailyUsage.user_id == user.id, DailyUsage.day == day)
    )
    if exists is None:
        try:
            with session.begin_nested():
                session.add(DailyUsage(user_id=user.id, day=day, count=0))
                session.flush()
        except IntegrityError:
            pass  # another request created the row first
    taken = session.execute(
        update(DailyUsage)
        .where(
            DailyUsage.user_id == user.id,
            DailyUsage.day == day,
            DailyUsage.count < settings.daily_limit,
        )
        .values(count=DailyUsage.count + 1)
    )
    if taken.rowcount != 1:
        raise LimitReached
    session.expire_all()
    return settings.daily_limit - used_today(session, settings, user, now)


def refund(
    session: Session, settings: Settings, user_id: int, accepted_at: datetime | None = None
) -> None:
    """Give one paper back (a job that failed). Applies to the day the job was accepted."""
    day = today(settings, accepted_at)
    session.execute(
        update(DailyUsage)
        .where(DailyUsage.user_id == user_id, DailyUsage.day == day, DailyUsage.count > 0)
        .values(count=DailyUsage.count - 1)
    )
