import json
from datetime import UTC, datetime

import pytest

from conftest import make_settings
from paperbrief.auth import login_google_user
from paperbrief.models import Job
from paperbrief.status import (
    admin_status,
    format_uptime,
    health,
    read_status_file,
    user_status,
    write_status_file,
)
from paperbrief.usage import LimitReached, consume, remaining, today


@pytest.fixture
def user(db):
    return login_google_user(db, {"sub": "s", "email": "a@example.org", "email_verified": True})[0]


def test_daily_limit_two_then_blocked(db, user, settings):
    assert remaining(db, settings, user) == 2
    assert consume(db, settings, user) == 1
    assert consume(db, settings, user) == 0
    with pytest.raises(LimitReached):
        consume(db, settings, user)
    assert remaining(db, settings, user) == 0


def test_day_rolls_over_in_configured_timezone(db, user, settings):
    # 17:30 UTC on 1 Jan is 00:30 on 2 Jan in Bangkok (UTC+7).
    late = datetime(2027, 1, 1, 17, 30, tzinfo=UTC)
    early = datetime(2027, 1, 1, 16, 30, tzinfo=UTC)
    assert today(settings, late).isoformat() == "2027-01-02"
    assert today(settings, early).isoformat() == "2027-01-01"
    consume(db, settings, user, early)
    consume(db, settings, user, early)
    with pytest.raises(LimitReached):
        consume(db, settings, user, early)
    assert remaining(db, settings, user, late) == 2


def test_limit_is_configurable(db, user):
    s = make_settings(PAPERBRIEF_DAILY_LIMIT="1")
    consume(db, s, user)
    with pytest.raises(LimitReached):
        consume(db, s, user)


def test_health_ok_and_unreachable(engine, settings):
    assert health(engine, settings).ok
    from sqlalchemy import create_engine

    bad = create_engine("sqlite:////nonexistent-dir/x.db")
    h = health(bad, settings)
    assert not h.ok and h.db == "database unreachable"
    assert "nonexistent" not in json.dumps(h.detail)


def test_user_status_counts(db, user, settings):
    db.add(Job(user_id=user.id, status="queued"))
    db.flush()
    s = user_status(db, settings, user)
    assert s["paper_count"] == 3 and s["remaining_today"] == 2 and len(s["jobs"]) == 1


def test_admin_status_has_no_secrets(db, engine):
    s = make_settings(PAPERBRIEF_API_KEY="super-secret-key", DB_PASSWORD="db-pass-secret")
    blob = json.dumps(admin_status(db, engine, s), default=str)
    assert "super-secret-key" not in blob and "db-pass-secret" not in blob
    assert "test-client-secret" not in blob and "test-secret-key" not in blob
    assert admin_status(db, engine, s)["api_key_set"] is True


def test_status_file_roundtrip(tmp_path):
    s = make_settings(PAPERBRIEF_STATUS_FILE=str(tmp_path / "var" / "status.json"))
    assert read_status_file(s) == {}
    write_status_file(
        s, through_phase=1, commit="abc1234", tests={"passed": 5, "failed": 0}, ruff_clean=True
    )
    data = read_status_file(s)
    assert data["commit"] == "abc1234" and data["current_phase"].startswith("Phase 1")
    assert [p["done"] for p in data["checklist"]][:3] == [True, True, False]


def test_format_uptime():
    assert format_uptime(59) == "0m"
    assert format_uptime(3700) == "1h 1m"
    assert format_uptime(90000) == "1d 1h"
