import pytest
from sqlalchemy import func, select

from paperbrief.auth import login_google_user
from paperbrief.consent import BASES, STATEMENT, ConsentError, record_confirmation, statement_sha256
from paperbrief.models import PaperSource, UploadConfirmation
from paperbrief.sources import SourceError, parse_link, request_link


@pytest.fixture
def user(db):
    return login_google_user(db, {"sub": "s", "email": "a@example.org", "email_verified": True})[0]


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("https://arxiv.org/abs/2201.11903", ("arxiv", "2201.11903")),
        ("https://arxiv.org/pdf/2201.11903v2.pdf", ("arxiv", "2201.11903v2")),
        ("arXiv:2201.11903", ("arxiv", "2201.11903")),
        ("2201.11903", ("arxiv", "2201.11903")),
        ("https://arxiv.org/abs/hep-th/9901001", ("arxiv", "hep-th/9901001")),
        ("https://doi.org/10.1371/journal.pone.0015591", ("doi", "10.1371/journal.pone.0015591")),
        ("doi:10.1371/JOURNAL.pone.0069841.", ("doi", "10.1371/journal.pone.0069841")),
        ("10.1371/journal.pmed.0020124", ("doi", "10.1371/journal.pmed.0020124")),
    ],
)
def test_parse_link_ok(raw, expected):
    assert parse_link(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "https://example.com/paper.pdf",
        "http://169.254.169.254/latest",
        "file:///etc/passwd",
        "https://arxiv.org/list/cs.AI/recent",
        "https://evil.example/arxiv.org/abs/2201.11903",
        "not a link",
        "x" * 400,
    ],
)
def test_parse_link_rejects(raw):
    with pytest.raises(SourceError):
        parse_link(raw)


def test_unchecked_box_is_refused_and_nothing_is_stored(db, user):
    with pytest.raises(ConsentError):
        request_link(db, user, link="2201.11903", checked=False, basis="open_access")
    with pytest.raises(ConsentError):
        request_link(db, user, link="2201.11903", checked=True, basis="nonsense")
    assert db.scalar(select(func.count(PaperSource.id))) == 0
    assert db.scalar(select(func.count(UploadConfirmation.id))) == 0


def test_confirmation_is_recorded_with_versioned_statement(db, user):
    src = request_link(db, user, link="arXiv:2201.11903", checked=True, basis="open_access")
    conf = db.get(UploadConfirmation, src.confirmation_id)
    assert conf.user_id == user.id and conf.basis == "open_access"
    assert conf.statement_sha256 == statement_sha256()
    assert src.status == "pending" and src.identifier == "2201.11903"


def test_duplicate_pending_link_refused(db, user):
    request_link(db, user, link="2201.11903", checked=True, basis="open_access")
    with pytest.raises(SourceError, match="already"):
        request_link(db, user, link="https://arxiv.org/abs/2201.11903", checked=True, basis="owner")


def test_statement_covers_pdf_deleted_content_kept():
    assert "deletes the original PDF" in STATEMENT
    assert "extracted text" in STATEMENT and "privately" in STATEMENT
    assert set(BASES) == {"owner", "open_access", "legitimate"}
    assert record_confirmation  # public API exists
