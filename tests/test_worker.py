"""Accepting papers and running them through the job queue with a fake model."""

from __future__ import annotations

import threading

import httpx
import pytest
from sqlalchemy import func, select

from conftest import make_settings
from fakes import EN_SECTIONS, ES_SECTIONS, FakeLLM, make_pdf, paper_pdf
from paperbrief import ingest, store
from paperbrief.auth import login_google_user
from paperbrief.consent import ConsentError
from paperbrief.models import (
    Artifact,
    Concept,
    DailyUsage,
    Job,
    LibraryItem,
    Paper,
    PaperChunk,
    PaperPage,
    QuoteSpan,
    User,
)
from paperbrief.pipeline.fetch import SafeHttp
from paperbrief.usage import remaining
from paperbrief.worker import Worker

EN_PDF = paper_pdf("Gentle Tuning of Large Models", EN_SECTIONS)
ES_PDF = paper_pdf("Ajuste suave de modelos grandes", ES_SECTIONS)


@pytest.fixture
def settings(tmp_path):
    return make_settings(PAPERBRIEF_UPLOAD_DIR=str(tmp_path / "uploads"))


def make_user(db, email="a@example.org") -> User:
    return login_google_user(db, {"sub": f"s-{email}", "email": email, "email_verified": True})[0]


@pytest.fixture
def user(db):
    return make_user(db)


def upload(db, settings, user, data=EN_PDF, name="paper.pdf", *, checked=True, basis="owner"):
    job = ingest.submit_upload(
        db, settings, user, data=data, filename=name, checked=checked, basis=basis
    )
    db.commit()
    return job


def worker_for(settings, factory, llm=None, http=None) -> Worker:
    return Worker(settings, factory, llm_factory=lambda: llm or FakeLLM(), http=http)


# ------------------------------------------------------------------------------ happy path


def test_upload_is_processed_and_the_pdf_is_deleted(db, factory, settings, user):
    job = upload(db, settings, user)
    path = ingest.pdf_path(settings, job.paper_id)
    assert path.exists() and (path.stat().st_mode & 0o077) == 0
    assert worker_for(settings, factory).run_until_empty() == 1
    db.expire_all()
    job, paper = db.get(Job, job.id), db.get(Paper, job.paper_id)
    assert job.status == "done" and paper.extract_status == "ready"
    assert not path.exists()  # only the original file is deleted
    assert paper.source_language == "en" and paper.page_count >= 1
    assert db.scalar(select(func.count()).select_from(PaperPage)) >= 1
    assert db.scalar(select(func.count()).select_from(PaperChunk)) >= 1
    assert db.scalar(select(func.count()).select_from(Concept)) >= 1
    assert db.scalar(select(Artifact).where(Artifact.kind == "outline")) is not None
    assert job.usage["calls"] >= 2 and job.usage["completion_tokens"] > 0


def test_stored_quotes_are_verbatim_and_not_labelled_translated_for_english(
    db, factory, settings, user
):
    upload(db, settings, user)
    worker_for(settings, factory).run_until_empty()
    pages = {p.page_no: p.text for p in db.scalars(select(PaperPage))}
    spans = list(db.scalars(select(QuoteSpan)))
    assert spans
    for q in spans:
        assert pages[q.page_no][q.char_start : q.char_end] == q.text
        assert q.is_translated is False


def test_non_english_paper_is_translated_and_its_quotes_say_so(db, factory, settings, user):
    llm = FakeLLM()
    job = upload(db, settings, user, data=ES_PDF)
    worker_for(settings, factory, llm).run_until_empty()
    db.expire_all()
    paper = db.get(Paper, db.get(Job, job.id).paper_id)
    assert paper.extract_status == "ready" and paper.source_language == "es"
    assert any(c["stage"] == "translate" for c in llm.calls)
    assert all(
        c["model"] == settings.model_translate for c in llm.calls if c["stage"] == "translate"
    )
    spans = list(db.scalars(select(QuoteSpan)))
    assert spans and all(q.is_translated for q in spans)
    view = store.paper_view(db, paper)
    assert view["translated"] and all(
        c["quote"]["translated"] for c in view["concepts"] if c["quote"]
    )


def test_quotes_the_model_alters_never_reach_the_database(db, factory, settings, user):
    upload(db, settings, user)
    worker_for(settings, factory, FakeLLM(bad_quotes=True)).run_until_empty()
    pages = " ".join(p.text for p in db.scalars(select(PaperPage)))
    for q in db.scalars(select(QuoteSpan)):
        assert q.text in pages
    # a concept needs a verified quote, so altered ones leave no concept behind
    assert db.scalar(select(func.count()).select_from(Concept)) == 0


# ------------------------------------------------------------------------- validation


def test_a_missing_confirmation_stops_everything_and_costs_nothing(db, settings, user):
    with pytest.raises(ConsentError):
        ingest.submit_upload(
            db, settings, user, data=EN_PDF, filename="a.pdf", checked=False, basis="owner"
        )
    with pytest.raises(ConsentError):
        ingest.submit_upload(
            db, settings, user, data=EN_PDF, filename="a.pdf", checked=True, basis=None
        )
    db.rollback()
    assert remaining(db, settings, user) == 2
    assert not list(ingest.upload_dir(settings).iterdir())


@pytest.mark.parametrize(
    "data,message",
    [
        (b"hello, not a pdf at all", "PDF"),
        (b"%PDF-1.4\n" + b"garbage" * 10, "PDF"),
    ],
)
def test_files_that_are_not_pdfs_are_refused_without_using_the_allowance(
    db, settings, user, data, message
):
    with pytest.raises(ingest.IngestError, match=message):
        ingest.submit_upload(
            db, settings, user, data=data, filename="x.pdf", checked=True, basis="owner"
        )
    db.rollback()
    assert remaining(db, settings, user) == 2
    assert not list(ingest.upload_dir(settings).iterdir())


def test_too_large_files_are_refused(db, user, tmp_path):
    small = make_settings(PAPERBRIEF_UPLOAD_DIR=str(tmp_path / "u"), PAPERBRIEF_MAX_UPLOAD_MB="1")
    with pytest.raises(ingest.IngestError, match="larger than 1 MB"):
        ingest.submit_upload(
            db, small, user, data=b"%PDF-" + b"0" * (1024 * 1024), filename="b.pdf",
            checked=True, basis="owner",
        )  # fmt: skip
    assert remaining(db, small, user) == 2


def test_page_limit_is_enforced(db, user, tmp_path):
    short = make_settings(PAPERBRIEF_UPLOAD_DIR=str(tmp_path / "u"), PAPERBRIEF_MAX_PAGES="1")
    with pytest.raises(ingest.IngestError, match="pages"):
        ingest.submit_upload(
            db, short, user, data=EN_PDF, filename="p.pdf", checked=True, basis="owner"
        )
    assert remaining(db, short, user) == 2


def test_scanned_pdf_is_rejected_with_a_clear_message_and_the_allowance_comes_back(
    db, factory, settings, user
):
    scan = make_pdf([[], []])
    try:
        job = upload(db, settings, user, data=scan)
    except ingest.IngestError as exc:  # caught at upload time
        assert "scan" in str(exc).lower()
        db.rollback()
        assert remaining(db, settings, user) == 2
        return
    worker_for(settings, factory).run_until_empty()  # or at extraction time
    db.expire_all()
    job = db.get(Job, job.id)
    assert job.status == "failed" and "scan" in job.error.lower()
    assert remaining(db, settings, user) == 2
    assert not ingest.pdf_path(settings, job.paper_id).exists()


def test_adding_the_same_pdf_twice_is_refused_and_free(db, settings, user):
    upload(db, settings, user)
    assert remaining(db, settings, user) == 1
    with pytest.raises(ingest.IngestError, match="already added"):
        upload(db, settings, user)
    db.rollback()
    assert remaining(db, settings, user) == 1


# ------------------------------------------------------------------------ daily limit


def test_two_new_papers_a_day_then_a_clear_message(db, settings, user):
    upload(db, settings, user, data=paper_pdf("One", EN_SECTIONS))
    upload(db, settings, user, data=paper_pdf("Two", EN_SECTIONS[:3]))
    with pytest.raises(ingest.IngestError) as exc:
        upload(db, settings, user, data=paper_pdf("Three", EN_SECTIONS[:4]))
    db.rollback()
    assert "midnight" in str(exc.value) and "Bangkok" in str(exc.value)
    assert (
        db.scalar(select(func.count()).select_from(Paper).where(Paper.owner_user_id == user.id))
        == 2
    )
    assert remaining(db, settings, user) == 0


def test_a_failed_job_gives_the_allowance_back_once(db, factory, settings, user):
    job = upload(db, settings, user)
    assert remaining(db, settings, user) == 1
    worker_for(settings, factory, FakeLLM(fail_stage="outline")).run_until_empty()
    db.expire_all()
    job = db.get(Job, job.id)
    assert job.status == "failed" and job.refunded and "allowance was returned" in job.error
    assert db.get(Paper, job.paper_id).extract_status == "failed"
    assert remaining(db, settings, user) == 2
    # a second failure path for the same job must not refund again
    w = worker_for(settings, factory)
    with factory() as s:
        w._fail(s, s.get(Job, job.id), "again")
    db.expire_all()
    assert remaining(db, settings, user) == 2


def test_users_have_separate_allowances(db, settings):
    a, b = make_user(db, "a@example.org"), make_user(db, "b@example.org")
    upload(db, settings, a, data=paper_pdf("One", EN_SECTIONS))
    upload(db, settings, a, data=paper_pdf("Two", EN_SECTIONS[:3]))
    assert remaining(db, settings, a) == 0 and remaining(db, settings, b) == 2


# ------------------------------------------------------------------------- the queue


def test_a_crash_between_stages_resumes_without_repeating_finished_work(
    db, factory, settings, user
):
    class Crash(BaseException):
        """Stands in for the process being killed."""

    class CrashAt(FakeLLM):
        def complete(self, **kw):
            if kw["stage"] == "memory":
                raise Crash
            return super().complete(**kw)

    job = upload(db, settings, user)
    w = worker_for(settings, factory, CrashAt())
    with pytest.raises(Crash):
        w.run_until_empty()
    db.expire_all()
    job = db.get(Job, job.id)
    assert job.status == "running" and "outline" in job.stages_done
    assert "memory" not in job.stages_done
    assert not ingest.pdf_path(settings, job.paper_id).exists()  # extraction already finished
    second = FakeLLM()
    w2 = worker_for(settings, factory, second)
    assert w2.recover() == 1
    assert w2.run_until_empty() == 1
    db.expire_all()
    assert db.get(Job, job.id).status == "done"
    stages = {c["stage"] for c in second.calls}
    assert "outline" not in stages and "memory" in stages


def test_recover_gives_up_on_a_job_that_keeps_crashing(db, factory, settings, user):
    job = upload(db, settings, user)
    with factory() as s:
        j = s.get(Job, job.id)
        j.status, j.attempts = "running", 3
        s.commit()
    worker_for(settings, factory).recover()
    db.expire_all()
    assert db.get(Job, job.id).status == "failed" and remaining(db, settings, user) == 2


def test_each_job_is_claimed_once_and_people_come_before_samples(db, factory, settings, user):
    sample = Job(user_id=None, kind="sample", status="queued", counts_toward_limit=False)
    paper = Paper(title="S", is_sample=True, source_kind="sample", extract_status="pending")
    db.add(paper)
    db.flush()
    sample.paper_id = paper.id
    db.add(sample)
    db.commit()
    mine = upload(db, settings, user)
    w = worker_for(settings, factory)
    first, second, third = w.claim(), w.claim(), w.claim()
    assert first == mine.id and second == sample.id and third is None


def test_samples_run_without_using_anyones_allowance(db, factory, settings, user, monkeypatch):
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=EN_PDF)

    http = SafeHttp(resolver=lambda h: ["93.184.216.34"], transport=httpx.MockTransport(handler))
    w = worker_for(settings, factory, http=http)
    assert w.enqueue_samples() == 3
    assert w.enqueue_samples() == 0  # not twice
    assert w.run_until_empty() == 3
    db.expire_all()
    samples = list(db.scalars(select(Paper).where(Paper.is_sample)))
    assert len(samples) == 3 and all(p.extract_status == "ready" for p in samples)
    assert all(p.owner_user_id is None for p in samples)
    assert db.scalar(select(func.count()).select_from(DailyUsage)) == 0
    assert remaining(db, settings, user) == 2
    assert w.enqueue_samples() == 0  # processed ones are not queued again


def test_arxiv_link_is_fetched_by_the_worker_and_the_licence_is_recorded(
    db, factory, settings, user
):
    atom = (
        '<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><entry>'
        "<title>Attention Paper</title><summary>About attention.</summary>"
        "<published>2017-06-12T00:00:00Z</published><author><name>A. Vaswani</name></author>"
        "</entry></feed>"
    )

    def handler(req: httpx.Request) -> httpx.Response:
        if req.headers["host"] == "export.arxiv.org":
            return httpx.Response(200, content=atom.encode())
        return httpx.Response(200, content=EN_PDF)

    http = SafeHttp(resolver=lambda h: ["93.184.216.34"], transport=httpx.MockTransport(handler))
    job = ingest.submit_link(
        db,
        settings,
        user,
        link="https://arxiv.org/abs/1706.03762",
        checked=True,
        basis="open_access",
    )
    db.commit()
    assert job.status == "queued" and remaining(db, settings, user) == 1
    worker_for(settings, factory, http=http).run_until_empty()
    db.expire_all()
    job = db.get(Job, job.id)
    paper = db.get(Paper, job.paper_id)
    assert job.status == "done" and paper.extract_status == "ready"
    assert paper.title == "Attention Paper" and paper.authors == ["A. Vaswani"]
    assert paper.license and paper.owner_user_id == user.id
    assert not ingest.pdf_path(settings, paper.id).exists()


def test_a_paywalled_link_fails_politely_and_refunds(db, factory, settings, user):
    def handler(req: httpx.Request) -> httpx.Response:
        if req.headers["host"] == "api.openalex.org":
            return httpx.Response(200, json={"title": "Closed", "open_access": {"is_oa": False}})
        return httpx.Response(404)

    http = SafeHttp(resolver=lambda h: ["93.184.216.34"], transport=httpx.MockTransport(handler))
    job = ingest.submit_link(
        db, settings, user, link="10.1000/closed", checked=True, basis="open_access"
    )
    db.commit()
    worker_for(settings, factory, http=http).run_until_empty()
    db.expire_all()
    job = db.get(Job, job.id)
    assert job.status == "failed" and "not open access" in job.error
    assert remaining(db, settings, user) == 2


def test_the_embedded_worker_thread_stops_cleanly(factory, settings):
    stop = threading.Event()
    w = worker_for(settings, factory)
    t = threading.Thread(target=w.run_forever, args=(stop,), daemon=True)
    t.start()
    stop.set()
    w.wake.set()
    t.join(timeout=10)
    assert not t.is_alive()


def test_deleting_a_paper_removes_everything_saved_from_it(db, factory, settings, user):
    job = upload(db, settings, user)
    worker_for(settings, factory).run_until_empty()
    db.expire_all()
    pid = db.get(Job, job.id).paper_id
    from paperbrief import library

    library.remove_paper(db, user, pid)
    db.commit()
    for model in (PaperPage, PaperChunk, Concept, QuoteSpan, Artifact):
        assert db.scalar(select(func.count()).select_from(model)) == 0, model.__name__
    assert db.get(Paper, pid) is None
    assert db.scalar(select(LibraryItem).where(LibraryItem.paper_id == pid)) is None
