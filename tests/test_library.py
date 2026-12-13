import pytest
from sqlalchemy import func, select

from paperbrief import library
from paperbrief.auth import login_google_user
from paperbrief.models import (
    Concept,
    LibraryItem,
    Paper,
    PaperChunk,
    PaperPage,
    User,
)


def make_user(db, n):
    user, _ = login_google_user(
        db, {"sub": f"s{n}", "email": f"u{n}@example.org", "email_verified": True}
    )
    return user


def private_paper(db, user, title="Mine"):
    p = Paper(owner_user_id=user.id, title=title, source_kind="upload", sha256=title)
    db.add(p)
    db.flush()
    db.add(LibraryItem(user_id=user.id, paper_id=p.id))
    db.flush()
    return p


def test_collection_crud_and_unsorted(db):
    u = make_user(db, 1)
    col = library.create_collection(db, u, "  Sleep   science ")
    assert col.name == "Sleep science"
    with pytest.raises(library.LibraryError):
        library.create_collection(db, u, "sleep SCIENCE")
    with pytest.raises(library.LibraryError):
        library.create_collection(db, u, "   ")
    with pytest.raises(library.LibraryError):
        library.create_collection(db, u, "x" * 61)
    paper_id = library.list_papers(db, u)[0][1].id
    library.move_paper(db, u, paper_id, col.id)
    assert library.unsorted_count(db, u) == 2
    assert [c.count for c in library.list_collections(db, u)] == [1]
    library.rename_collection(db, u, col.id, "Sleep")
    library.delete_collection(db, u, col.id)
    assert library.unsorted_count(db, u) == 3
    assert library.list_collections(db, u) == []


def test_same_collection_name_allowed_for_different_users(db):
    a, b = make_user(db, 1), make_user(db, 2)
    library.create_collection(db, a, "Reading")
    library.create_collection(db, b, "Reading")


def test_collection_limit(db, monkeypatch):
    u = make_user(db, 1)
    monkeypatch.setattr(library, "MAX_COLLECTIONS", 2)
    library.create_collection(db, u, "a")
    library.create_collection(db, u, "b")
    with pytest.raises(library.LibraryError, match="limit"):
        library.create_collection(db, u, "c")


def test_users_cannot_touch_each_others_collections_or_papers(db):
    a, b = make_user(db, 1), make_user(db, 2)
    col_a = library.create_collection(db, a, "Private")
    mine = private_paper(db, a)
    assert library.get_paper(db, b, mine.id) is None
    with pytest.raises(library.LibraryError):
        library.move_paper(db, b, mine.id, None)
    with pytest.raises(library.LibraryError):
        library.remove_paper(db, b, mine.id)
    with pytest.raises(library.LibraryError):
        library.rename_collection(db, b, col_a.id, "Stolen")
    with pytest.raises(library.LibraryError):
        library.delete_collection(db, b, col_a.id)
    sample_id = library.list_papers(db, b)[0][1].id
    with pytest.raises(library.LibraryError):
        library.move_paper(db, b, sample_id, col_a.id)  # someone else's collection


def test_remove_sample_keeps_shared_row_but_private_paper_is_deleted(db):
    a, b = make_user(db, 1), make_user(db, 2)
    sample = next(p for _, p in library.list_papers(db, a) if p.is_sample)
    library.remove_paper(db, a, sample.id)
    assert db.get(Paper, sample.id) is not None
    assert library.get_paper(db, b, sample.id) is not None
    mine = private_paper(db, a)
    library.remove_paper(db, a, mine.id)
    assert db.get(Paper, mine.id) is None


def test_delete_account_removes_all_private_content(db):
    a, b = make_user(db, 1), make_user(db, 2)
    mine = private_paper(db, a)
    db.add(PaperPage(paper_id=mine.id, page_no=1, text="secret text"))
    chunk = PaperChunk(paper_id=mine.id, ordinal=0, text="secret", text_sha256="x")
    db.add(chunk)
    db.add(Concept(paper_id=mine.id, name="Idea", name_key="idea"))
    db.flush()
    keep = private_paper(db, b, "Theirs")
    library.delete_account(db, a)
    db.expire_all()
    assert db.get(User, a.id) is None
    assert db.scalar(select(func.count(PaperPage.id))) == 0
    assert db.scalar(select(func.count(PaperChunk.id))) == 0
    assert db.scalar(select(func.count(Concept.id))) == 0
    assert db.get(Paper, keep.id) is not None
    assert db.scalar(select(func.count(Paper.id)).where(Paper.is_sample)) == 3
