import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from conftest import ADMIN, csrf_of, make_settings, new_client, sign_in
from paperbrief.models import Job, LibraryItem, Paper, PaperSource, UploadConfirmation, User
from paperbrief.web.app import create_app

PUBLIC = ["/", "/login", "/terms", "/privacy", "/styleguide", "/healthz"]
PRIVATE = ["/library", "/add", "/me/status", "/account"]


# ------------------------------------------------------------------ public and safety


@pytest.mark.parametrize("path", PUBLIC)
def test_public_pages_ok(client, path):
    assert client.get(path).status_code == 200


@pytest.mark.parametrize("path", [*PUBLIC, "/does-not-exist"])
def test_security_headers_and_no_inline_code(client, path):
    r = client.get(path)
    csp = r.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "'unsafe-inline'" not in csp
    assert "frame-ancestors 'none'" in csp
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["strict-transport-security"].startswith("max-age=")
    if r.headers["content-type"].startswith("text/html"):
        assert not re.search(r"<script(?![^>]*\bsrc=)", r.text), "inline script"
        assert " style=" not in r.text, "inline style attribute"
        assert not re.search(r"\son[a-z]+=", r.text), "inline event handler"
        assert "<style" not in r.text


def test_pages_load_nothing_from_third_parties(client):
    for path in ["/", "/styleguide", "/login"]:
        html = client.get(path).text
        for url in re.findall(r'(?:src|href)="(https?://[^"]+)"', html):
            assert url.startswith("https://paperbrief.example.org") or "creativecommons" in url, url


@pytest.mark.parametrize("path", PRIVATE)
def test_private_pages_redirect_to_login_with_next(client, path):
    r = client.get(path)
    assert r.status_code == 303 and r.headers["location"].startswith("/login?next=")


def test_healthz_shape_has_no_secrets(client):
    r = client.get("/healthz")
    body = r.json()
    assert body["status"] == "ok" and body["db"] == "ok"
    assert "password" not in r.text.lower()


def test_healthz_503_when_db_down(settings, oauth, engine):
    from sqlalchemy import create_engine

    app = create_app(settings, create_engine("sqlite:////nonexistent-dir/x.db"), oauth)
    r = new_client(app).get("/healthz")
    assert r.status_code == 503 and r.json()["db"] == "database unreachable"


def test_app_refuses_to_start_without_secret_key(engine):
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        create_app(make_settings(PAPERBRIEF_SECRET_KEY=""), engine)


def test_docs_and_openapi_are_not_exposed(client):
    for p in ["/docs", "/redoc", "/openapi.json"]:
        assert client.get(p).status_code == 404


def test_terms_and_privacy_wording(client):
    terms = client.get("/terms").text
    privacy = client.get("/privacy").text
    for text in (terms, privacy):
        assert "deleted" in text and "privately" in text
    assert "responsibility" in terms and "takedown" in terms.lower()
    assert "repeatedly" in terms
    assert "no public share links" in terms.lower() or "no public share links" in privacy.lower()
    assert "Only you" in privacy
    # The takedown address comes from settings (see test_takedown_email_*), never a placeholder.
    assert "[takedown contact address to be added]" not in terms
    assert "mailto:" in terms and "mailto:" in privacy


def test_takedown_email_comes_from_the_environment_setting(engine, oauth):
    app = create_app(make_settings(TAKEDOWN_EMAIL="takedown@example.org"), engine, oauth)
    for path in ("/terms", "/privacy"):
        html = new_client(app).get(path).text
        assert "mailto:takedown@example.org" in html
        assert "paperbrief@devnadeem.com" not in html


def test_takedown_email_default_is_set_once_in_config(engine, oauth, monkeypatch):
    monkeypatch.delenv("TAKEDOWN_EMAIL", raising=False)
    settings = make_settings()
    assert settings.takedown_email == "paperbrief@devnadeem.com"
    html = new_client(create_app(settings, engine, oauth)).get("/terms").text
    assert "mailto:paperbrief@devnadeem.com" in html
    # The address is written in exactly one source file, so changing the env is enough.
    import pathlib

    src = pathlib.Path(__file__).resolve().parents[1] / "src"
    hits = [
        str(p)
        for p in src.rglob("*")
        if p.is_file()
        and p.suffix in (".py", ".html", ".js")
        and "paperbrief@devnadeem.com" in p.read_text()
    ]
    assert [pathlib.Path(h).name for h in hits] == ["config.py"]


def test_styleguide_shows_design_and_reduced_motion(client):
    html = client.get("/styleguide").text
    for word in ("Fraunces", "Inter", "#4338CA", "reduced motion"):
        assert word in html
    css = client.get("/static/css/app.css").text
    assert "prefers-reduced-motion" in css and 'data-motion="reduced"' in css
    assert "prefers-color-scheme: dark" in css


def test_static_fonts_are_served_locally(client):
    for f in ["fraunces", "inter", "jetbrains-mono"]:
        r = client.get(f"/static/fonts/{f}-latin-wght-normal.woff2")
        assert r.status_code == 200 and len(r.content) > 10_000


# ----------------------------------------------------------------------------- sign-in


def test_login_redirect_uses_exact_fixed_callback(client, oauth):
    r = client.get("/auth/google/login", headers={"host": "evil.example"})
    assert r.status_code == 302
    assert oauth.google.redirect_uri == "https://paperbrief.example.org/auth/google/callback"


def test_login_unconfigured_google_shows_message(engine, oauth):
    app = create_app(make_settings(GOOGLE_CLIENT_ID="", GOOGLE_CLIENT_SECRET=""), engine, oauth)
    c = new_client(app)
    r = c.get("/auth/google/login")
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert "not set up" in c.get("/login").text


def test_callback_signs_in_and_library_has_three_samples(client, oauth):
    r = sign_in(client, oauth, "ann@example.org")
    assert r.status_code == 303 and r.headers["location"] == "/library"
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=lax" in cookie
    page = client.get("/library")
    assert page.status_code == 200
    for title in ("Placebos without Deception", "Facebook Use Predicts", "Chain-of-Thought"):
        assert title in page.text
    assert "Welcome" in page.text
    assert "Welcome" not in client.get("/library").text  # flash shown once


def test_callback_failure_returns_to_login_without_session(client, oauth):
    oauth.google.fail = True
    r = client.get("/auth/google/callback?error=access_denied")
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert client.get("/library").status_code == 303


def test_callback_refuses_unverified_email(client, oauth):
    oauth.google.claims = {"sub": "x", "email": "a@example.org", "email_verified": False}
    r = client.get("/auth/google/callback?code=1")
    assert r.headers["location"] == "/login"
    assert client.get("/library").status_code == 303


def test_next_is_honoured_when_safe_and_ignored_when_not(client, oauth):
    client.get("/login?next=/add")
    assert sign_in(client, oauth, "a@example.org").headers["location"] == "/add"
    other = new_client(client.app)
    other.get("/login?next=//evil.example/x")
    assert sign_in(other, oauth, "b@example.org").headers["location"] == "/library"


def test_session_is_rotated_on_login(client, oauth):
    client.get("/login")
    before = client.cookies.get("pb_session")
    sign_in(client, oauth, "a@example.org")
    assert client.cookies.get("pb_session") != before


def test_disabled_user_loses_access_immediately(client, oauth, db):
    from datetime import UTC, datetime

    sign_in(client, oauth, "a@example.org")
    user = db.scalar(select(User))
    user.disabled_at = datetime.now(UTC)
    db.commit()
    assert client.get("/library").status_code == 303


def test_logout_requires_csrf_and_clears_session(client, oauth):
    sign_in(client, oauth, "a@example.org")
    assert client.post("/logout").status_code == 403
    token = csrf_of(client, "/library")
    assert client.post("/logout", data={"csrf_token": token}).status_code == 303
    assert client.get("/library").status_code == 303


def test_dev_login_is_off_by_default(client, oauth):
    sign_in(client, oauth, "a@example.org")
    token = csrf_of(client, "/library")
    assert (
        client.post("/dev-login", data={"email": "a@b.org", "csrf_token": token}).status_code == 404
    )
    assert "Dev login" not in client.get("/login").text


def test_dev_login_works_when_enabled(engine, oauth):
    app = create_app(make_settings(PAPERBRIEF_DEV_LOGIN="true"), engine, oauth)
    c = new_client(app)
    token = csrf_of(c)
    r = c.post("/dev-login", data={"email": "dev@example.org", "csrf_token": token})
    assert r.status_code == 303 and c.get("/library").status_code == 200


# ------------------------------------------------------------------------------- library


def test_csrf_required_on_every_post(client, oauth):
    sign_in(client, oauth, "a@example.org")
    for path in [
        "/collections",
        "/library/samples",
        "/add/link",
        "/account/delete",
        "/papers/1/move",
    ]:
        assert client.post(path, data={}).status_code == 403, path
        assert client.post(path, data={"csrf_token": "wrong"}).status_code == 403, path


def test_collection_flow(client, oauth):
    sign_in(client, oauth, "a@example.org")
    t = csrf_of(client, "/library")
    r = client.post("/collections", data={"name": "Mind", "csrf_token": t})
    cid = re.search(r"c=(\d+)", r.headers["location"]).group(1)
    assert "Mind" in client.get(f"/library?c={cid}").text
    # duplicate name is explained, not a crash
    client.post("/collections", data={"name": "mind", "csrf_token": t})
    assert "already have a collection" in client.get("/library").text
    pid = re.search(r"/papers/(\d+)", client.get("/library").text).group(1)
    client.post(f"/papers/{pid}/move", data={"collection": cid, "csrf_token": t})
    assert f"/papers/{pid}" in client.get(f"/library?c={cid}").text
    assert f"/papers/{pid}" not in client.get("/library?c=unsorted").text
    client.post(f"/collections/{cid}/rename", data={"name": "Minds", "csrf_token": t})
    assert "Minds" in client.get("/library").text
    client.post(f"/collections/{cid}/delete", data={"csrf_token": t})
    assert f"/papers/{pid}" in client.get("/library?c=unsorted").text
    assert client.get(f"/library?c={cid}").status_code == 404


def test_remove_samples_then_restore(client, oauth):
    sign_in(client, oauth, "a@example.org")
    t = csrf_of(client, "/library")
    for pid in re.findall(r"/papers/(\d+)", client.get("/library").text)[:3]:
        client.post(f"/papers/{pid}/remove", data={"csrf_token": t})
    assert "Nothing here yet" in client.get("/library").text
    client.post("/library/samples", data={"csrf_token": t})
    assert client.get("/library").text.count('class="card paper-card"') == 3


def test_paper_page_shows_licence_and_source(client, oauth):
    sign_in(client, oauth, "a@example.org")
    html = client.get("/library").text
    pid = re.search(r"/papers/(\d+)", html).group(1)
    page = client.get(f"/papers/{pid}").text
    assert "Source and licence" in page and "Original paper" in page


def test_users_are_isolated_from_each_others_papers(app, oauth, db):
    a, b = new_client(app), new_client(app)
    sign_in(a, oauth, "a@example.org")
    sign_in(b, oauth, "b@example.org")
    owner = db.scalar(select(User).where(User.email == "a@example.org"))
    secret = Paper(owner_user_id=owner.id, title="Secret thesis", source_kind="upload")
    db.add(secret)
    db.flush()
    db.add(LibraryItem(user_id=owner.id, paper_id=secret.id))
    db.commit()
    assert "Secret thesis" in a.get("/library").text
    assert a.get(f"/papers/{secret.id}").status_code == 200
    assert b.get(f"/papers/{secret.id}").status_code == 404
    assert "Secret thesis" not in b.get("/library").text
    t = csrf_of(b, "/library")
    assert b.post(f"/papers/{secret.id}/remove", data={"csrf_token": t}).status_code == 303
    db.expire_all()
    assert db.get(Paper, secret.id) is not None  # b's attempt did nothing


# ---------------------------------------------------------------------------- add a paper


def test_add_page_has_confirmation_on_every_submit_path(client, oauth):
    sign_in(client, oauth, "a@example.org")
    html = client.get("/add").text
    assert "I confirm" in html and "deletes the original PDF" in html
    # the link form and the upload form each have their own consent box and basis choice
    assert html.count("data-consent-box") == 2 and html.count("data-consent-go") == 2
    assert 'enctype="multipart/form-data"' in html and 'action="/add/upload"' in html
    assert "(soon)" not in html and "Your PDF is deleted" in html


def test_add_link_requires_confirmation(client, oauth, db):
    sign_in(client, oauth, "a@example.org")
    t = csrf_of(client, "/add")
    r = client.post(
        "/add/link", data={"link": "2201.11903", "basis": "open_access", "csrf_token": t}
    )
    assert r.status_code == 400 and "tick the box" in r.text
    assert db.scalar(select(PaperSource)) is None
    assert db.scalar(select(UploadConfirmation)) is None


def test_add_link_rejects_bad_links_and_saves_good_ones(client, oauth, db):
    sign_in(client, oauth, "a@example.org")
    t = csrf_of(client, "/add")
    good = {"basis": "open_access", "confirm": "yes", "csrf_token": t}
    bad = client.post("/add/link", data={**good, "link": "https://evil.example/x.pdf"})
    assert bad.status_code == 400 and "arXiv and DOI" in bad.text
    ok = client.post("/add/link", data={**good, "link": "https://arxiv.org/abs/1706.03762"})
    assert ok.status_code == 303 and ok.headers["location"] == "/me/status"
    row = db.scalar(select(PaperSource))
    assert row.identifier == "1706.03762" and row.status == "pending"
    assert db.scalar(select(UploadConfirmation)).basis == "open_access"
    job = db.scalar(select(Job))
    assert job is not None and job.status == "queued"
    assert client.get("/me/status").status_code == 200


def test_add_link_for_a_sample_paper_is_refused_and_free(client, oauth, db):
    sign_in(client, oauth, "a@example.org")
    t = csrf_of(client, "/add")
    r = client.post(
        "/add/link",
        data={
            "link": "2201.11903",
            "basis": "open_access",
            "confirm": "yes",
            "csrf_token": t,
        },
    )
    assert r.status_code == 400 and "sample papers" in r.text
    assert db.scalar(select(PaperSource)) is None
    assert db.scalar(select(UploadConfirmation)) is None


# --------------------------------------------------------------------------------- status


def test_my_status_page(client, oauth):
    sign_in(client, oauth, "a@example.org")
    html = client.get("/me/status").text
    assert "new papers left today" in html and "No jobs yet" in html


def test_admin_status_is_404_for_everyone_but_the_admin(app, oauth):
    anon, user, admin = new_client(app), new_client(app), new_client(app)
    sign_in(user, oauth, "someone@example.org")
    sign_in(admin, oauth, ADMIN)
    assert anon.get("/admin/status").status_code == 404
    assert user.get("/admin/status").status_code == 404
    r = admin.get("/admin/status")
    assert r.status_code == 200 and "Admin status" in r.text
    assert "/admin/status" not in anon.get("/").text
    assert "/admin/status" not in user.get("/library").text
    assert "/admin/status" in admin.get("/library").text


def test_admin_page_shows_no_secret_values(app, oauth):
    admin = new_client(app)
    sign_in(admin, oauth, ADMIN)
    html = admin.get("/admin/status").text
    for secret in ("test-client-secret", "test-secret-key-not-real"):
        assert secret not in html
    assert "Model API key set" in html


def test_admin_email_is_not_published_on_public_pages(client):
    for path in ["/", "/terms", "/privacy", "/styleguide", "/login"]:
        assert ADMIN not in client.get(path).text


# -------------------------------------------------------------------------------- account


def test_account_delete_removes_user_and_private_papers(app, oauth, db):
    c = new_client(app)
    sign_in(c, oauth, "a@example.org")
    owner = db.scalar(select(User))
    p = Paper(owner_user_id=owner.id, title="Mine", source_kind="upload")
    db.add(p)
    db.commit()
    paper_id = p.id
    t = csrf_of(c, "/account")
    wrong = c.post("/account/delete", data={"confirm": "nope", "csrf_token": t})
    assert wrong.headers["location"] == "/account"
    done = c.post("/account/delete", data={"confirm": "delete", "csrf_token": t})
    assert done.status_code == 303 and done.headers["location"] == "/"
    db.expire_all()
    assert db.scalar(select(User)) is None and db.get(Paper, paper_id) is None
    assert c.get("/library").status_code == 303


def test_unknown_page_is_a_friendly_404(client):
    r = client.get("/nope")
    assert r.status_code == 404 and "Page not found" in r.text


def test_client_type(client):
    assert isinstance(client, TestClient)
