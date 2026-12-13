"""The mandatory confirmation before any upload or link-add.

The rule: nothing is fetched or stored until the user has ticked the box and a row exists in
`upload_confirmations`. The wording is versioned and hashed, so we can show exactly what a user
agreed to. Enforced by `record_confirmation`, which `sources.request_link` calls first.
"""

from __future__ import annotations

import hashlib

from sqlalchemy.orm import Session

from paperbrief.models import UploadConfirmation, User

STATEMENT_VERSION = "1"

STATEMENT = (
    "I confirm that I have the right to use this paper: I own it, or it is open access or "
    "openly licensed, or I otherwise have legitimate access to it for my own study. I "
    "understand that Paperbrief deletes the original PDF file after reading it, keeps the "
    "extracted text and notes privately for my account only, and may remove my account if "
    "I repeatedly upload material I have no right to use."
)

BASES: dict[str, str] = {
    "owner": "I own it or have the rights to it",
    "open_access": "It is open access or openly licensed",
    "legitimate": "I have legitimate access for my own study",
}


class ConsentError(ValueError):
    """Raised when the confirmation is missing or invalid. The message is safe to show."""


def statement_sha256() -> str:
    return hashlib.sha256(f"{STATEMENT_VERSION}\n{STATEMENT}".encode()).hexdigest()


def require_consent(*, checked: bool, basis: str | None) -> None:
    """Raise ConsentError unless the box is ticked and a valid basis is chosen."""
    if not checked:
        raise ConsentError("Please tick the box to confirm you may use this paper.")
    if basis not in BASES:
        raise ConsentError("Please choose why you may use this paper.")


def record_confirmation(
    session: Session, user: User, *, checked: bool, basis: str | None
) -> UploadConfirmation:
    require_consent(checked=checked, basis=basis)
    row = UploadConfirmation(
        user_id=user.id,
        basis=basis,
        statement_version=STATEMENT_VERSION,
        statement_sha256=statement_sha256(),
    )
    session.add(row)
    session.flush()
    return row
