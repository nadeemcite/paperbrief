"""Library: one level of collections plus Unsorted. Every function is scoped to one user."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from paperbrief.models import Collection, LibraryItem, Paper, User

MAX_NAME = 60
MAX_COLLECTIONS = 100


class LibraryError(ValueError):
    """Raised for bad input. The message is safe to show."""


@dataclass(frozen=True)
class CollectionRow:
    id: int
    name: str
    count: int


def clean_name(raw: str) -> str:
    name = " ".join((raw or "").split())
    if not name:
        raise LibraryError("Give the collection a name.")
    if len(name) > MAX_NAME:
        raise LibraryError(f"Names can be up to {MAX_NAME} characters.")
    return name


def list_collections(session: Session, user: User) -> list[CollectionRow]:
    rows = session.execute(
        select(Collection.id, Collection.name, func.count(LibraryItem.id))
        .outerjoin(LibraryItem, LibraryItem.collection_id == Collection.id)
        .where(Collection.user_id == user.id)
        .group_by(Collection.id, Collection.name)
        .order_by(func.lower(Collection.name))
    ).all()
    return [CollectionRow(*r) for r in rows]


def unsorted_count(session: Session, user: User) -> int:
    return (
        session.scalar(
            select(func.count(LibraryItem.id)).where(
                LibraryItem.user_id == user.id, LibraryItem.collection_id.is_(None)
            )
        )
        or 0
    )


def get_collection(session: Session, user: User, collection_id: int) -> Collection | None:
    return session.scalar(
        select(Collection).where(Collection.id == collection_id, Collection.user_id == user.id)
    )


def create_collection(session: Session, user: User, raw_name: str) -> Collection:
    name = clean_name(raw_name)
    count = session.scalar(select(func.count(Collection.id)).where(Collection.user_id == user.id))
    if (count or 0) >= MAX_COLLECTIONS:
        raise LibraryError("You have reached the collection limit.")
    key = name.lower()
    if session.scalar(
        select(Collection.id).where(Collection.user_id == user.id, Collection.name_key == key)
    ):
        raise LibraryError("You already have a collection with that name.")
    col = Collection(user_id=user.id, name=name, name_key=key)
    session.add(col)
    session.flush()
    return col


def rename_collection(session: Session, user: User, collection_id: int, raw_name: str) -> None:
    col = get_collection(session, user, collection_id)
    if col is None:
        raise LibraryError("Collection not found.")
    name = clean_name(raw_name)
    key = name.lower()
    clash = session.scalar(
        select(Collection.id).where(
            Collection.user_id == user.id, Collection.name_key == key, Collection.id != col.id
        )
    )
    if clash:
        raise LibraryError("You already have a collection with that name.")
    col.name, col.name_key = name, key
    session.flush()


def delete_collection(session: Session, user: User, collection_id: int) -> None:
    """Deleting a collection never deletes papers. They move back to Unsorted."""
    col = get_collection(session, user, collection_id)
    if col is None:
        raise LibraryError("Collection not found.")
    session.execute(
        update(LibraryItem)
        .where(LibraryItem.user_id == user.id, LibraryItem.collection_id == col.id)
        .values(collection_id=None)
    )
    session.delete(col)
    session.flush()


def list_papers(
    session: Session, user: User, *, collection_id: int | None = None, only_unsorted: bool = False
) -> list[tuple[LibraryItem, Paper]]:
    q = (
        select(LibraryItem, Paper)
        .join(Paper, Paper.id == LibraryItem.paper_id)
        .where(LibraryItem.user_id == user.id)
        .order_by(LibraryItem.added_at.desc(), LibraryItem.id.desc())
    )
    if collection_id is not None:
        q = q.where(LibraryItem.collection_id == collection_id)
    elif only_unsorted:
        q = q.where(LibraryItem.collection_id.is_(None))
    return [(i, p) for i, p in session.execute(q).all()]


def get_paper(session: Session, user: User, paper_id: int) -> tuple[LibraryItem, Paper] | None:
    """The only way a page reaches a paper: through the caller's own library link."""
    row = session.execute(
        select(LibraryItem, Paper)
        .join(Paper, Paper.id == LibraryItem.paper_id)
        .where(LibraryItem.user_id == user.id, Paper.id == paper_id)
    ).first()
    return (row[0], row[1]) if row else None


def move_paper(session: Session, user: User, paper_id: int, collection_id: int | None) -> None:
    found = get_paper(session, user, paper_id)
    if found is None:
        raise LibraryError("Paper not found.")
    if collection_id is not None and get_collection(session, user, collection_id) is None:
        raise LibraryError("Collection not found.")
    found[0].collection_id = collection_id
    session.flush()


def remove_paper(session: Session, user: User, paper_id: int) -> None:
    """Remove from this user's library. A private paper is deleted with its content."""
    found = get_paper(session, user, paper_id)
    if found is None:
        raise LibraryError("Paper not found.")
    item, paper = found
    session.delete(item)
    if paper.owner_user_id == user.id:
        session.flush()
        session.execute(delete(Paper).where(Paper.id == paper.id, Paper.owner_user_id == user.id))
    session.flush()


def delete_account(session: Session, user: User) -> None:
    """Delete the user and everything private to them (DB cascades do the rest)."""
    session.execute(delete(User).where(User.id == user.id))
    session.flush()
