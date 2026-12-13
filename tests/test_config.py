import pytest

from conftest import make_settings


def test_google_redirect_uri_is_fixed_from_public_url():
    s = make_settings(PAPERBRIEF_PUBLIC_URL="https://paperbrief.devnadeem.com/")
    assert s.google_redirect_uri == "https://paperbrief.devnadeem.com/auth/google/callback"


def test_admin_emails_are_normalised():
    s = make_settings(PAPERBRIEF_ADMIN_EMAILS=" A@x.org , b@x.org ,")
    assert s.admin_email_set == {"a@x.org", "b@x.org"}


def test_postgres_url_uses_verify_full_and_only_paperbrief_db():
    s = make_settings(
        DATABASE_URL="",
        DB_HOST="db.example",
        DB_USER="u",
        DB_PASSWORD="p",
        DB_SSLROOTCERT="/tmp/ca.crt",
    )
    url = s.sqlalchemy_url()
    assert url.database == "paperbrief"
    assert url.query["sslmode"] == "verify-full"
    assert url.query["sslrootcert"] == "/tmp/ca.crt"
    assert "search_path=paperbrief" in url.query["options"]


def test_refuses_any_other_postgres_database():
    s = make_settings(
        DATABASE_URL="", DB_HOST="h", DB_USER="u", DB_PASSWORD="p", DB_NAME="defaultdb"
    )
    with pytest.raises(RuntimeError, match="must be 'paperbrief'"):
        s.sqlalchemy_url()
    other = make_settings(DATABASE_URL="postgresql+psycopg://u:p@h/other")
    with pytest.raises(RuntimeError):
        other.sqlalchemy_url()


def test_secrets_not_in_repr():
    s = make_settings(DB_PASSWORD="hunter2-secret", PAPERBRIEF_API_KEY="key-abc-123")
    text = repr(s) + str(s)
    assert "hunter2-secret" not in text
    assert "key-abc-123" not in text
    assert "test-secret-key-not-real" not in text


def test_defaults():
    s = make_settings()
    assert s.base_url == "https://ollama.com/v1"
    assert s.daily_limit == 2
    assert s.day_tz == "Asia/Bangkok"
    assert s.dev_login is False
    assert s.cookie_secure is True
