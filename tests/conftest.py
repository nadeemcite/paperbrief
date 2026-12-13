from __future__ import annotations

import re

import pytest
from fastapi.responses import RedirectResponse
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from paperbrief.config import Settings
from paperbrief.db import make_engine, make_session_factory
from paperbrief.models import Base
from paperbrief.web.app import create_app

ADMIN = "admin@example.org"


def make_settings(**overrides) -> Settings:
    base = {
        "DATABASE_URL": "sqlite://",
        "PAPERBRIEF_SECRET_KEY": "test-secret-key-not-real",
        "PAPERBRIEF_PUBLIC_URL": "https://paperbrief.example.org",
        "PAPERBRIEF_ADMIN_EMAILS": ADMIN,
        "GOOGLE_CLIENT_ID": "test-client-id",
        "GOOGLE_CLIENT_SECRET": "test-client-secret",
        "PAPERBRIEF_STATUS_FILE": "/nonexistent/status.json",
    }
    base.update(overrides)
    return _build(base)


def _build(env: dict) -> Settings:
    import os

    saved = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    try:
        return Settings(_env_file=None)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class FakeGoogle:
    def __init__(self) -> None:
        self.redirect_uri: str | None = None
        self.claims: dict = {}
        self.fail = False

    async def authorize_redirect(self, request, redirect_uri):
        self.redirect_uri = redirect_uri
        return RedirectResponse("https://accounts.example/auth", status_code=302)

    async def authorize_access_token(self, request):
        from authlib.integrations.base_client.errors import OAuthError

        if self.fail:
            raise OAuthError(error="access_denied")
        return {"userinfo": dict(self.claims)}


class FakeOAuth:
    def __init__(self) -> None:
        self.google = FakeGoogle()


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest.fixture
def engine(settings):
    eng = make_engine(settings)
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture
def factory(engine):
    return make_session_factory(engine)


@pytest.fixture
def db(factory) -> Session:
    s = factory()
    yield s
    s.close()


@pytest.fixture
def oauth() -> FakeOAuth:
    return FakeOAuth()


@pytest.fixture
def app(settings, engine, oauth):
    return create_app(settings, engine, oauth)


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app, base_url="https://paperbrief.example.org", follow_redirects=False)


def csrf_of(client: TestClient, path: str = "/login") -> str:
    html = client.get(path).text
    m = re.search(r'name="csrf_token" value="([^"]+)"', html)
    assert m, "no csrf token on page"
    return m.group(1)


def sign_in(client: TestClient, oauth: FakeOAuth, email: str, sub: str | None = None):
    oauth.google.claims = {
        "sub": sub or f"sub-{email}",
        "email": email,
        "email_verified": True,
        "name": email.split("@")[0],
    }
    return client.get("/auth/google/callback?code=x&state=y")


def new_client(app) -> TestClient:
    return TestClient(app, base_url="https://paperbrief.example.org", follow_redirects=False)
