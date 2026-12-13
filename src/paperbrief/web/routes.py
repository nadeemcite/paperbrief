"""All HTML routes."""

from __future__ import annotations

import secrets

from authlib.integrations.base_client.errors import OAuthError
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from paperbrief import ingest, library, store
from paperbrief.auth import LoginRefused, login_google_user, safe_next
from paperbrief.config import Settings
from paperbrief.consent import BASES, STATEMENT, STATEMENT_VERSION, ConsentError
from paperbrief.ingest import IngestError
from paperbrief.models import Paper, User
from paperbrief.pipeline import slides as slides_mod
from paperbrief.pipeline.lang import LANGUAGE_NAMES
from paperbrief.samples import seed_user_samples
from paperbrief.status import admin_status, format_uptime, health, user_status
from paperbrief.web import lessons
from paperbrief.web.deps import (
    flash,
    get_db,
    optional_user,
    redirect,
    render,
    require_admin,
    require_user,
)
from paperbrief.web.security import verify_csrf

router = APIRouter()
csrf = [Depends(verify_csrf)]


# ----------------------------------------------------------------------------- public


@router.get("/")
def landing(request: Request):
    if optional_user(request):
        return redirect("/library", 302)
    return render(request, "landing.html")


@router.get("/healthz")
def healthz(request: Request):
    h = health(request.app.state.engine, request.app.state.settings)
    return JSONResponse(h.detail, status_code=200 if h.ok else 503)


@router.get("/terms")
def terms(request: Request):
    return render(request, "terms.html")


@router.get("/privacy")
def privacy(request: Request):
    return render(request, "privacy.html")


@router.get("/styleguide")
def styleguide(request: Request):
    return render(request, "styleguide.html")


# ------------------------------------------------------------------------------- auth


@router.get("/login")
def login_page(request: Request, next: str | None = None):
    if optional_user(request):
        return redirect(safe_next(next), 302)
    if next:
        request.session["next"] = safe_next(next)
    return render(request, "login.html", dev_login=request.app.state.settings.dev_login)


@router.get("/auth/google/login")
async def google_login(request: Request):
    settings: Settings = request.app.state.settings
    if not (settings.google_client_id and settings.google_client_secret):
        flash(request, "Google sign-in is not set up yet.", "error")
        return redirect("/login")
    return await request.app.state.oauth.google.authorize_redirect(
        request, settings.google_redirect_uri
    )


@router.get("/auth/google/callback")
async def google_callback(request: Request, db: Session = Depends(get_db)):
    try:
        token = await request.app.state.oauth.google.authorize_access_token(request)
        claims = dict(token.get("userinfo") or {})
        user, created = login_google_user(db, claims)
    except LoginRefused as exc:
        flash(request, str(exc), "error")
        return redirect("/login")
    except (OAuthError, KeyError, ValueError):
        flash(request, "Sign-in did not complete. Please try again.", "error")
        return redirect("/login")
    nxt = safe_next(request.session.get("next"))
    request.session.clear()  # new session on login: no fixation
    request.session["uid"] = user.id
    request.session["csrf"] = secrets.token_urlsafe(32)
    if created:
        flash(request, "Welcome! Three open-access sample papers are in your library.", "success")
    return redirect(nxt)


@router.post("/dev-login", dependencies=csrf)
def dev_login(request: Request, email: str = Form(...), db: Session = Depends(get_db)):
    """Local testing only. A 404 unless PAPERBRIEF_DEV_LOGIN is set."""
    settings: Settings = request.app.state.settings
    if not settings.dev_login:
        raise HTTPException(status_code=404)
    email = email.strip().lower()
    try:
        user, _ = login_google_user(
            db, {"sub": f"dev:{email}", "email": email, "email_verified": True, "name": email}
        )
    except LoginRefused as exc:
        flash(request, str(exc), "error")
        return redirect("/login")
    request.session.clear()
    request.session["uid"] = user.id
    request.session["csrf"] = secrets.token_urlsafe(32)
    return redirect("/library")


@router.post("/logout", dependencies=csrf)
def logout(request: Request):
    request.session.clear()
    return redirect("/")


# ----------------------------------------------------------------------------- library


@router.get("/library")
def library_page(
    request: Request,
    c: str | None = None,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    collections = library.list_collections(db, user)
    current = None
    if c == "unsorted":
        items = library.list_papers(db, user, only_unsorted=True)
    elif c and c.isdigit():
        current = library.get_collection(db, user, int(c))
        if current is None:
            raise HTTPException(status_code=404)
        items = library.list_papers(db, user, collection_id=current.id)
    else:
        c = None
        items = library.list_papers(db, user)
    return render(
        request,
        "library.html",
        user=user,
        items=items,
        collections=collections,
        unsorted=library.unsorted_count(db, user),
        current=current,
        view=c or "all",
    )


@router.post("/collections", dependencies=csrf)
def collection_create(
    request: Request,
    name: str = Form(""),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    try:
        col = library.create_collection(db, user, name)
    except library.LibraryError as exc:
        flash(request, str(exc), "error")
        return redirect("/library")
    flash(request, f"Created “{col.name}”.", "success")
    return redirect(f"/library?c={col.id}")


@router.post("/collections/{collection_id}/rename", dependencies=csrf)
def collection_rename(
    collection_id: int,
    request: Request,
    name: str = Form(""),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    try:
        library.rename_collection(db, user, collection_id, name)
        flash(request, "Renamed.", "success")
    except library.LibraryError as exc:
        flash(request, str(exc), "error")
    return redirect(f"/library?c={collection_id}")


@router.post("/collections/{collection_id}/delete", dependencies=csrf)
def collection_delete(
    collection_id: int,
    request: Request,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    try:
        library.delete_collection(db, user, collection_id)
        flash(request, "Collection deleted. Its papers are in Unsorted.", "success")
    except library.LibraryError as exc:
        flash(request, str(exc), "error")
    return redirect("/library")


@router.post("/library/samples", dependencies=csrf)
def restore_samples(
    request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)
):
    added = seed_user_samples(db, user)
    flash(
        request,
        f"Added {added} sample paper{'s' if added != 1 else ''}."
        if added
        else "You have them all.",
        "success",
    )
    return redirect("/library")


@router.get("/papers/{paper_id}")
def paper_page(
    paper_id: int,
    request: Request,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    found = library.get_paper(db, user, paper_id)
    if found is None:
        raise HTTPException(status_code=404)
    item, paper = found
    view = store.paper_view(db, paper) if paper.extract_status == "ready" else None
    return render(
        request,
        "paper.html",
        user=user,
        item=item,
        paper=paper,
        view=view,
        slides=store.slides_state(db, paper),
        cards=store.lesson_state(db, paper, "flashcards"),
        quiz=store.lesson_state(db, paper, "quiz"),
        translation=store.translation_state(db, paper, user),
        collections=library.list_collections(db, user),
    )


@router.get("/papers/{paper_id}/slides")
def paper_slides(
    paper_id: int,
    request: Request,
    lang: str | None = None,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    found = library.get_paper(db, user, paper_id)
    if found is None:
        raise HTTPException(status_code=404)
    _item, paper = found
    art = store.slides_artifact(db, paper.id)
    if art is not None and art.content:
        shown, choices = lessons.choose_language(db, user, paper, "slides", lang)
        art = store.lesson_artifact(db, paper.id, "slides", shown) or art
    if art is None or not art.content:
        return render(
            request,
            "slides_wait.html",
            user=user,
            paper=paper,
            slides=store.slides_state(db, paper),
        )
    return render(
        request,
        "slides.html",
        user=user,
        paper=paper,
        deck=slides_mod.present(art.content),
        **lessons.lesson_context(user, paper, shown, choices),
    )


@router.post("/papers/{paper_id}/slides/retry", dependencies=csrf)
def paper_slides_retry(
    paper_id: int,
    request: Request,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    found = library.get_paper(db, user, paper_id)
    if found is None:
        raise HTTPException(status_code=404)
    _item, paper = found
    if paper.owner_user_id != user.id:  # sample slides are made by the service itself
        flash(request, "Only the person who added a paper can ask for its slides again.", "error")
        return redirect(f"/papers/{paper_id}")
    job = ingest.queue_slides(db, paper, force=True)
    if job is None:
        flash(request, "The slides are already made, or are being made now.", "info")
    else:
        flash(request, "We are making the slides. Follow them on My status.", "success")
        wake = getattr(request.app.state, "worker_wake", None)
        if wake is not None:
            wake.set()
    return redirect(f"/papers/{paper_id}")


@router.post("/papers/{paper_id}/move", dependencies=csrf)
def paper_move(
    paper_id: int,
    request: Request,
    collection: str = Form(""),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    target = int(collection) if collection.isdigit() else None
    try:
        library.move_paper(db, user, paper_id, target)
        flash(request, "Moved.", "success")
    except library.LibraryError as exc:
        flash(request, str(exc), "error")
    return redirect(f"/papers/{paper_id}")


@router.post("/papers/{paper_id}/remove", dependencies=csrf)
def paper_remove(
    paper_id: int,
    request: Request,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    try:
        library.remove_paper(db, user, paper_id)
        flash(request, "Removed from your library.", "success")
    except library.LibraryError as exc:
        flash(request, str(exc), "error")
    return redirect("/library")


# ------------------------------------------------------------------------------- add


def _add_form(request: Request, user: User, *, status_code: int = 200, **extra):
    return render(
        request,
        "add.html",
        status_code=status_code,
        user=user,
        statement=STATEMENT,
        statement_version=STATEMENT_VERSION,
        bases=BASES,
        max_upload_mb=request.app.state.settings.max_upload_mb,
        max_pages=request.app.state.settings.max_pages,
        daily_limit=request.app.state.settings.daily_limit,
        form=extra.pop("form", {}),
        **extra,
    )


def _wake_worker(request: Request) -> None:
    wake = getattr(request.app.state, "worker_wake", None)
    if wake is not None:
        wake.set()


@router.get("/add")
def add_page(request: Request, user: User = Depends(require_user)):
    return _add_form(request, user)


@router.post("/add/link", dependencies=csrf)
def add_link(
    request: Request,
    link: str = Form(""),
    basis: str = Form(""),
    confirm: str = Form(""),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    try:
        ingest.submit_link(
            db,
            request.app.state.settings,
            user,
            link=link,
            checked=confirm == "yes",
            basis=basis or None,
        )
    except (ConsentError, IngestError) as exc:
        db.rollback()
        return _add_form(
            request,
            user,
            status_code=400,
            form={"link": link, "basis": basis},
            error=str(exc),
            error_in="link",
        )
    db.commit()
    _wake_worker(request)
    flash(request, "Added. We are fetching the paper now. Follow its progress below.", "success")
    return redirect("/me/status")


@router.post("/add/upload", dependencies=csrf)
async def add_upload(
    request: Request,
    file: UploadFile = File(...),
    basis: str = Form(""),
    confirm: str = Form(""),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    settings: Settings = request.app.state.settings
    limit = settings.max_upload_mb * 1024 * 1024
    data = await file.read(limit + 1)
    await file.close()
    try:
        ingest.submit_upload(
            db,
            settings,
            user,
            data=data,
            filename=file.filename,
            checked=confirm == "yes",
            basis=basis or None,
        )
    except (ConsentError, IngestError) as exc:
        db.rollback()
        return _add_form(
            request,
            user,
            status_code=400,
            form={"basis": basis},
            error=str(exc),
            error_in="upload",
        )
    db.commit()
    _wake_worker(request)
    flash(request, "Uploaded. We are reading your paper now. Follow its progress below.", "success")
    return redirect("/me/status")


# --------------------------------------------------------------------------- status


@router.get("/me/status")
def my_status(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    return render(
        request, "status_me.html", user=user, s=user_status(db, request.app.state.settings, user)
    )


@router.get("/me/jobs.json")
def my_jobs(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    """Progress of the signed-in user's own jobs. Polled by the status page."""
    data = user_status(db, request.app.state.settings, user)
    return JSONResponse(
        {
            "jobs": data["jobs"],
            "remaining_today": data["remaining_today"],
            "daily_limit": data["daily_limit"],
        }
    )


@router.get("/admin/status")
def admin_status_page(
    request: Request, user: User = Depends(require_admin), db: Session = Depends(get_db)
):
    data = admin_status(db, request.app.state.engine, request.app.state.settings)
    return render(
        request,
        "status_admin.html",
        user=user,
        a=data,
        uptime=format_uptime(data["uptime_seconds"]),
    )


# -------------------------------------------------------------------------- account


@router.get("/account")
def account_page(
    request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)
):
    owned = db.scalar(select(func.count(Paper.id)).where(Paper.owner_user_id == user.id)) or 0
    return render(
        request,
        "account.html",
        user=user,
        owned=owned,
        languages=[(c, n) for c, n in LANGUAGE_NAMES.items() if c != "en"],
    )


@router.post("/account/delete", dependencies=csrf)
def account_delete(
    request: Request,
    confirm: str = Form(""),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    if confirm.strip().upper() != "DELETE":
        flash(request, "Type DELETE to confirm.", "error")
        return redirect("/account")
    library.delete_account(db, user)
    request.session.clear()
    flash(request, "Your account and everything private to it were deleted.", "success")
    return redirect("/")
