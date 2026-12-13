"""Upload, progress and paper pages through the web app, and the limits around them."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from conftest import csrf_of, make_settings, new_client, sign_in
from fakes import EN_SECTIONS, ES_SECTIONS, FakeLLM, paper_pdf
from paperbrief import ingest
from paperbrief.models import Job, Paper, PaperSource, UploadConfirmation, User
from paperbrief.worker import Worker

EN_PDF = paper_pdf("Gentle Tuning of Large Models", EN_SECTIONS)
ES_PDF = paper_pdf("Ajuste suave de modelos grandes", ES_SECTIONS)


@pytest.fixture
def settings(tmp_path):
    return make_settings(
        PAPERBRIEF_UPLOAD_DIR=str(tmp_path / "uploads"), PAPERBRIEF_MAX_UPLOAD_MB="1"
    )


def post_upload(client, data=EN_PDF, *, name="paper.pdf", confirm=True, basis="owner", token=None):
    token = token or csrf_of(client, "/add")
    form = {"csrf_token": token, "basis": basis}
    if confirm:
        form["confirm"] = "yes"
    return client.post("/add/upload", data=form, files={"file": (name, data, "application/pdf")})


def process(app, settings, factory, llm=None):
    return Worker(settings, factory, llm_factory=lambda: llm or FakeLLM()).run_until_empty()


def test_upload_creates_a_queued_job_and_the_status_page_shows_it(client, oauth, db, settings):
    sign_in(client, oauth, "a@example.org")
    r = post_upload(client)
    assert r.status_code == 303 and r.headers["location"] == "/me/status"
    job = db.scalar(select(Job))
    assert job.status == "queued" and job.user_id is not None and job.counts_toward_limit
    assert db.scalar(select(UploadConfirmation)).basis == "owner"
    page = client.get("/me/status").text
    assert "<progress" in page and "Waiting its turn" in page and "Read the PDF" in page
    assert 'style="' not in page  # the content security policy forbids inline styles


def test_upload_without_the_box_ticked_is_refused_and_keeps_the_user_on_the_form(client, oauth, db):
    sign_in(client, oauth, "a@example.org")
    r = post_upload(client, confirm=False)
    assert r.status_code == 400 and "tick the box" in r.text
    assert db.scalar(select(Job)) is None and db.scalar(select(UploadConfirmation)) is None


def test_upload_needs_a_csrf_token(client, oauth, db):
    sign_in(client, oauth, "a@example.org")
    r = post_upload(client, token="wrong")
    assert r.status_code == 403 and db.scalar(select(Job)) is None


def test_upload_needs_a_signed_in_user(client, db):
    r = client.post(
        "/add/upload", data={"basis": "owner", "confirm": "yes"}, files={"file": ("a.pdf", EN_PDF)}
    )
    assert r.status_code in (303, 401, 403) and db.scalar(select(Job)) is None


def test_a_file_that_is_not_a_pdf_gets_a_plain_message(client, oauth, db):
    sign_in(client, oauth, "a@example.org")
    r = post_upload(client, data=b"just some text, not a pdf", name="notes.pdf")
    assert r.status_code == 400 and "PDF" in r.text and db.scalar(select(Job)) is None


def test_an_oversized_upload_is_cut_off_before_it_is_read(client, oauth, db):
    sign_in(client, oauth, "a@example.org")
    r = post_upload(client, data=b"%PDF-" + b"0" * (2 * 1024 * 1024))
    assert r.status_code == 413 and db.scalar(select(Job)) is None


def test_the_size_middleware_wants_a_content_length(app):
    import asyncio

    from paperbrief.web.security import UploadSizeMiddleware

    sent = []

    async def inner(scope, receive, send):  # pragma: no cover - must not be reached
        sent.append("reached")

    mw = UploadSizeMiddleware(inner, path="/add/upload", max_bytes=100)

    async def call(headers):
        out = []

        async def send(message):
            out.append(message)

        scope = {"type": "http", "method": "POST", "path": "/add/upload", "headers": headers}
        await mw(scope, None, send)
        return out[0]["status"] if out else None

    assert asyncio.run(call([])) == 411
    assert asyncio.run(call([(b"content-length", b"101")])) == 413
    assert sent == []


def test_the_third_new_paper_of_the_day_is_refused_with_the_reset_time(client, oauth, db):
    sign_in(client, oauth, "a@example.org")
    assert post_upload(client, paper_pdf("One", EN_SECTIONS)).status_code == 303
    assert post_upload(client, paper_pdf("Two", EN_SECTIONS[:3])).status_code == 303
    r = post_upload(client, paper_pdf("Three", EN_SECTIONS[:4]))
    assert r.status_code == 400 and "midnight" in r.text and "Bangkok" in r.text
    assert len(list(db.scalars(select(Job)))) == 2
    assert '0</b><span class="muted">of 2 new papers left today' in client.get("/me/status").text


def test_a_processed_upload_shows_outline_ideas_and_a_deleted_pdf(
    client, oauth, db, app, settings, factory
):
    sign_in(client, oauth, "a@example.org")
    post_upload(client)
    job = db.scalar(select(Job))
    assert process(app, settings, factory) == 1
    db.expire_all()
    paper = db.get(Paper, job.paper_id)
    assert not ingest.pdf_path(settings, paper.id).exists()
    html = client.get(f"/papers/{paper.id}").text
    assert "The paper in five parts" in html and "Key ideas" in html and "Gentle Tuning" in html
    assert "translated" not in html.lower().split("key ideas", 1)[1].split("structure", 1)[0]
    assert "Ready" in client.get("/library").text
    done = client.get("/me/jobs.json").json()["jobs"][0]
    assert done["status"] == "done" and done["percent"] == 100 and done["tokens"] > 0


def test_quotes_of_a_translated_paper_are_labelled(client, oauth, db, app, settings, factory):
    sign_in(client, oauth, "a@example.org")
    post_upload(client, ES_PDF, name="es.pdf")
    job = db.scalar(select(Job))
    process(app, settings, factory)
    db.expire_all()
    html = client.get(f"/papers/{db.get(Job, job.id).paper_id}").text
    assert "not in English" in html and 'chip chip-warm">translated' in html
    assert "Translated from es" in client.get("/library").text


def test_failed_jobs_say_why_and_return_the_allowance(client, oauth, db, app, settings, factory):
    sign_in(client, oauth, "a@example.org")
    post_upload(client)
    process(app, settings, factory, FakeLLM(fail_stage="outline"))
    data = client.get("/me/jobs.json").json()
    assert (
        data["jobs"][0]["status"] == "failed"
        and "allowance was returned" in data["jobs"][0]["error"]
    )
    assert data["remaining_today"] == 2
    page = client.get("/me/status").text
    assert "Needs attention" in page and "allowance was returned" in page


def test_people_only_see_their_own_jobs_and_papers(app, oauth, db, settings, factory):
    a, b = new_client(app), new_client(app)
    sign_in(a, oauth, "a@example.org")
    sign_in(b, oauth, "b@example.org")
    post_upload(a)
    process(app, settings, factory)
    paper = db.scalar(select(Paper).where(Paper.owner_user_id.is_not(None)))
    assert len(a.get("/me/jobs.json").json()["jobs"]) == 1
    assert b.get("/me/jobs.json").json()["jobs"] == []
    assert "Gentle Tuning of Large Models" not in b.get("/me/status").text
    assert b.get(f"/papers/{paper.id}").status_code == 404
    assert "Gentle Tuning of Large Models" not in b.get("/library").text


def test_jobs_json_needs_a_signed_in_user(client):
    assert client.get("/me/jobs.json").status_code in (303, 401, 403)


def test_link_form_shows_its_error_on_the_link_form_only(client, oauth):
    sign_in(client, oauth, "a@example.org")
    t = csrf_of(client, "/add")
    r = client.post(
        "/add/link",
        data={
            "csrf_token": t,
            "link": "https://evil.example/x.pdf",
            "basis": "owner",
            "confirm": "yes",
        },
    )
    html = r.text
    link_form, upload_form = html.split('action="/add/upload"')
    assert "arXiv and DOI" in link_form and "arXiv and DOI" not in upload_form


def test_the_admin_sees_the_queue_without_private_titles(app, oauth, db, settings):
    admin, user = new_client(app), new_client(app)
    sign_in(user, oauth, "someone@example.org")
    post_upload(user, paper_pdf("My Secret Thesis Title", EN_SECTIONS))
    from conftest import ADMIN

    sign_in(admin, oauth, ADMIN)
    html = admin.get("/admin/status").text
    assert "Job queue" in html and "My Secret Thesis Title" not in html
    assert admin.get("/admin/status").status_code == 200
    assert user.get("/admin/status").status_code == 404


def test_a_user_cannot_use_the_other_users_confirmation_or_papers(db, app, oauth):
    a, b = new_client(app), new_client(app)
    sign_in(a, oauth, "a@example.org")
    sign_in(b, oauth, "b@example.org")
    post_upload(a)
    ua, ub = (
        db.scalar(select(User).where(User.email == e)) for e in ("a@example.org", "b@example.org")
    )
    assert db.scalar(select(Job).where(Job.user_id == ub.id)) is None
    assert db.scalar(select(Job).where(Job.user_id == ua.id)) is not None
    assert db.scalar(select(PaperSource).where(PaperSource.user_id == ub.id)) is None
