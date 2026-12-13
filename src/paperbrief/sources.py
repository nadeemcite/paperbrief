"""Adding a paper by link (arXiv or DOI).

Phase 1 designs and stores the request (with its confirmation). The actual fetch, the licence
check and extraction run in the Phase 2 pipeline, which picks up `paper_sources` rows with
status `pending`. Only the identifier is stored. No URL typed by the user is ever fetched
from the web layer.
"""

from __future__ import annotations

import re
from urllib.parse import unquote, urlparse

from sqlalchemy.orm import Session

from paperbrief.consent import ConsentError, record_confirmation
from paperbrief.models import PaperSource, User

_ARXIV_NEW = re.compile(r"^\d{4}\.\d{4,5}(v\d+)?$")
_ARXIV_OLD = re.compile(r"^[a-z\-]+(\.[A-Z]{2})?/\d{7}(v\d+)?$")
_DOI = re.compile(r"^10\.\d{4,9}/[^\s]+$")
MAX_LINK_LEN = 300


class SourceError(ValueError):
    """Raised for a link we cannot use. The message is safe to show."""


def parse_link(raw: str) -> tuple[str, str]:
    """Return (kind, identifier) for an arXiv or DOI reference, or raise SourceError."""
    text = (raw or "").strip()
    if not text or len(text) > MAX_LINK_LEN:
        raise SourceError("Paste an arXiv or DOI link.")
    low = text.lower()
    if low.startswith("arxiv:"):
        return _arxiv(text[6:].strip())
    if low.startswith("doi:"):
        return _doi(text[4:].strip())
    if low.startswith(("http://", "https://")):
        parsed = urlparse(text)
        host = (parsed.hostname or "").lower()
        path = unquote(parsed.path).strip("/")
        if host in ("arxiv.org", "www.arxiv.org"):
            for prefix in ("abs/", "pdf/"):
                if path.startswith(prefix):
                    return _arxiv(path[len(prefix) :].removesuffix(".pdf"))
            raise SourceError("That arXiv link is not a paper page.")
        if host in ("doi.org", "dx.doi.org", "www.doi.org"):
            return _doi(path)
        raise SourceError("Only arXiv and DOI links are supported.")
    if _ARXIV_NEW.match(text) or _ARXIV_OLD.match(text):
        return _arxiv(text)
    if text.startswith("10."):
        return _doi(text)
    raise SourceError("Only arXiv and DOI links are supported.")


def _arxiv(value: str) -> tuple[str, str]:
    value = value.strip()
    if not (_ARXIV_NEW.match(value) or _ARXIV_OLD.match(value)):
        raise SourceError("That does not look like an arXiv id.")
    return "arxiv", value


def _doi(value: str) -> tuple[str, str]:
    value = value.strip().rstrip(".,;")
    if not _DOI.match(value):
        raise SourceError("That does not look like a DOI.")
    return "doi", value.lower()


def request_link(
    session: Session, user: User, *, link: str, checked: bool, basis: str | None
) -> PaperSource:
    """Validate the link, record the confirmation, then queue it. No row is queued without one."""
    kind, identifier = parse_link(link)
    confirmation = record_confirmation(session, user, checked=checked, basis=basis)
    existing = (
        session.query(PaperSource)
        .filter_by(user_id=user.id, kind=kind, identifier=identifier)
        .filter(PaperSource.status.in_(("pending", "fetching", "fetched")))
        .first()
    )
    if existing:
        raise SourceError("You already added that paper.")
    row = PaperSource(
        user_id=user.id, confirmation_id=confirmation.id, kind=kind, identifier=identifier
    )
    session.add(row)
    session.flush()
    return row


__all__ = ["ConsentError", "SourceError", "parse_link", "request_link"]
