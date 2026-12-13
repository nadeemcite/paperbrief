import pytest
from sqlalchemy import func, select

from paperbrief.auth import LoginRefused, login_google_user, safe_next
from paperbrief.models import LibraryItem, Paper, User

CLAIMS = {"sub": "g-1", "email": "Ann@Example.org", "email_verified": True, "name": "Ann"}


def test_first_login_creates_user_and_seeds_three_samples(db):
    user, created = login_google_user(db, dict(CLAIMS))
    assert created and user.email == "ann@example.org"
    n = db.scalar(select(func.count(LibraryItem.id)).where(LibraryItem.user_id == user.id))
    assert n == 3
    licences = {p.license for p in db.scalars(select(Paper).where(Paper.is_sample))}
    assert licences == {"CC0", "CC BY", "CC BY 4.0"}


def test_second_login_does_not_duplicate_and_keeps_removed_samples_removed(db):
    user, _ = login_google_user(db, dict(CLAIMS))
    item = db.scalars(select(LibraryItem).where(LibraryItem.user_id == user.id)).first()
    db.delete(item)
    db.flush()
    again, created = login_google_user(db, dict(CLAIMS))
    assert again.id == user.id and not created
    assert db.scalar(select(func.count(LibraryItem.id))) == 2
    assert db.scalar(select(func.count(User.id))) == 1


def test_samples_are_shared_not_copied_per_user(db):
    login_google_user(db, dict(CLAIMS))
    login_google_user(db, {**CLAIMS, "sub": "g-2", "email": "bo@example.org"})
    assert db.scalar(select(func.count(Paper.id))) == 3
    assert db.scalar(select(func.count(LibraryItem.id))) == 6


@pytest.mark.parametrize(
    "claims",
    [
        {**CLAIMS, "email_verified": False},
        {**CLAIMS, "email_verified": "true"},
        {**CLAIMS, "email": ""},
        {**CLAIMS, "sub": ""},
    ],
)
def test_unverified_or_incomplete_claims_refused(db, claims):
    with pytest.raises(LoginRefused):
        login_google_user(db, claims)


def test_disabled_account_cannot_sign_in(db):
    from datetime import UTC, datetime

    user, _ = login_google_user(db, dict(CLAIMS))
    user.disabled_at = datetime.now(UTC)
    db.flush()
    with pytest.raises(LoginRefused, match="disabled"):
        login_google_user(db, dict(CLAIMS))


@pytest.mark.parametrize(
    "target,expected",
    [
        ("/library", "/library"),
        ("/papers/3?x=1", "/papers/3?x=1"),
        ("//evil.example", "/library"),
        ("https://evil.example", "/library"),
        ("/\\evil.example", "/library"),
        ("javascript:alert(1)", "/library"),
        ("/ok\nSet-Cookie: x", "/library"),
        ("", "/library"),
        (None, "/library"),
    ],
)
def test_safe_next(target, expected):
    assert safe_next(target) == expected
