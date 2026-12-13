"""Flash cards, the quiz and translation: the pages and forms for them.

Every route reaches a paper through the signed-in person's own library (`library.get_paper`), so
nobody can open another person's cards or quiz. Quiz attempts are stateless: the questions chosen
for an attempt travel in a signed token that the page sends back with the answers. Nothing about
an attempt (what was asked, what was answered, the score) is saved, and these pages are never
cached.
"""

from __future__ import annotations

import random
from typing import Any

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from paperbrief import ingest, library, store
from paperbrief.models import Paper, User
from paperbrief.pipeline import cards as cards_mod
from paperbrief.pipeline import quiz as quiz_mod
from paperbrief.pipeline.lang import LANGUAGE_NAMES, language_name
from paperbrief.web.deps import flash, get_db, redirect, render, require_user
from paperbrief.web.security import verify_csrf

router = APIRouter()
csrf = [Depends(verify_csrf)]
RTL = frozenset({"ar", "he", "fa", "ur"})
NO_STORE = {"Cache-Control": "no-store"}
LESSON_NAMES = {"slides": "story slides", "flashcards": "flash cards", "quiz": "quiz"}


def own_paper(db: Session, user: User, paper_id: int) -> Paper:
    found = library.get_paper(db, user, paper_id)
    if found is None:
        raise HTTPException(status_code=404)
    return found[1]


def choose_language(
    db: Session, user: User, paper: Paper, kind: str, requested: str | None
) -> tuple[str, list[dict[str, str]]]:
    """The language to show, and the choices to offer. Only languages that exist are allowed,
    so a made-up `lang` in the address falls back to the default."""
    have = store.available_languages(db, paper.id, kind)
    wanted = ingest.effective_language(user, paper)
    if requested and requested in have:
        lang = requested
    elif wanted in have:
        lang = wanted
    else:
        lang = "en"
    choices = [{"code": c, "name": language_name(c)} for c in have]
    return lang, choices


def lesson_context(user: User, paper: Paper, lang: str, choices: list[dict[str, str]]) -> dict:
    return {
        "lang": lang,
        "page_lang": lang,
        "page_dir": "rtl" if lang in RTL else "ltr",
        "lang_choices": choices,
        "lang_name": language_name(lang),
        "missing_translation": _missing_translation(user, paper, choices),
    }


def _missing_translation(user: User, paper: Paper, choices: list[dict[str, str]]) -> str | None:
    """The person's language, when these lessons have not been translated into it yet."""
    wanted = ingest.effective_language(user, paper)
    if wanted == "en" or any(c["code"] == wanted for c in choices):
        return None
    return wanted


# -------------------------------------------------------------------------- flash cards


@router.get("/papers/{paper_id}/cards")
def paper_cards(
    paper_id: int,
    request: Request,
    lang: str | None = None,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    paper = own_paper(db, user, paper_id)
    art = store.lesson_artifact(db, paper.id, "flashcards")
    if art is None or not art.content or not cards_mod.valid_deck(art.content):
        return render(
            request,
            "lesson_wait.html",
            user=user,
            paper=paper,
            kind="flashcards",
            what="flash cards",
            state=store.lesson_state(db, paper, "flashcards"),
        )
    shown, choices = choose_language(db, user, paper, "flashcards", lang)
    deck = store.lesson_artifact(db, paper.id, "flashcards", shown) or art
    return render(
        request,
        "cards.html",
        user=user,
        paper=paper,
        deck=deck.content,
        **lesson_context(user, paper, shown, choices),
    )


# -------------------------------------------------------------------------------- quiz


def _bank(db: Session, paper: Paper, lang: str) -> dict[str, Any] | None:
    art = store.lesson_artifact(db, paper.id, "quiz", lang)
    if art is None or not art.content or not quiz_mod.valid_bank(art.content):
        return None
    return art.content


def _quiz_page(request: Request, name: str, status_code: int = 200, **context: Any):
    response = render(request, name, status_code=status_code, **context)
    response.headers.update(NO_STORE)
    return response


@router.get("/papers/{paper_id}/quiz")
def paper_quiz(
    paper_id: int,
    request: Request,
    lang: str | None = None,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    paper = own_paper(db, user, paper_id)
    english = _bank(db, paper, "en")
    if english is None:
        return render(
            request,
            "lesson_wait.html",
            user=user,
            paper=paper,
            kind="quiz",
            what="quiz",
            state=store.lesson_state(db, paper, "quiz"),
        )
    shown, choices = choose_language(db, user, paper, "quiz", lang)
    bank = _bank(db, paper, shown) or english
    return _quiz_page(
        request,
        "quiz.html",
        user=user,
        paper=paper,
        phase="intro",
        total=len(bank["questions"]),
        serve=min(quiz_mod.SERVE, len(bank["questions"])),
        **lesson_context(user, paper, shown, choices),
    )


@router.post("/papers/{paper_id}/quiz/start", dependencies=csrf)
def quiz_start(
    paper_id: int,
    request: Request,
    lang: str = Form("en"),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    paper = own_paper(db, user, paper_id)
    shown, choices = choose_language(db, user, paper, "quiz", lang)
    bank = _bank(db, paper, shown)
    if bank is None:
        raise HTTPException(status_code=404)
    picks = quiz_mod.pick_attempt(bank, random.SystemRandom())
    secret = request.app.state.settings.secret_key.get_secret_value()
    token = quiz_mod.sign_attempt(secret, user.id, paper.id, shown, picks)
    return _quiz_page(
        request,
        "quiz.html",
        user=user,
        paper=paper,
        phase="ask",
        token=token,
        questions=quiz_mod.present_attempt(bank, picks),
        total=len(bank["questions"]),
        letters=quiz_mod.LETTERS,
        **lesson_context(user, paper, shown, choices),
    )


@router.post("/papers/{paper_id}/quiz/check", dependencies=csrf)
async def quiz_check(
    paper_id: int,
    request: Request,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Feedback for one answer, right after it is picked. The answer is only revealed for the
    question that was just answered, and nothing is saved."""
    paper = own_paper(db, user, paper_id)
    form = await request.form()
    secret = request.app.state.settings.secret_key.get_secret_value()
    try:
        lang, picks = quiz_mod.read_attempt(secret, str(form.get("token", "")), user.id, paper.id)
        bank = _bank(db, paper, lang)
        if bank is None:
            raise quiz_mod.AttemptError("This quiz is no longer available. Please start a new one.")
        number, choice = str(form.get("n", "")), _answer(form.get("choice"))
        if not number.isdigit() or choice is None:
            raise quiz_mod.AttemptError("That answer could not be read.")
        r = quiz_mod.check_answer(bank, picks, int(number), choice)
    except quiz_mod.AttemptError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400, headers=NO_STORE)
    html = request.app.state.templates.env.get_template("_quiz_feedback.html").render(
        r=r, letters=quiz_mod.LETTERS
    )
    return JSONResponse({"ok": r["ok"], "correct": r["correct"], "html": html}, headers=NO_STORE)


@router.post("/papers/{paper_id}/quiz/score", dependencies=csrf)
async def quiz_score(
    paper_id: int,
    request: Request,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    paper = own_paper(db, user, paper_id)
    form = await request.form()
    secret = request.app.state.settings.secret_key.get_secret_value()
    try:
        lang, picks = quiz_mod.read_attempt(secret, str(form.get("token", "")), user.id, paper.id)
        bank = _bank(db, paper, lang)
        if bank is None:
            raise quiz_mod.AttemptError("This quiz is no longer available. Please start a new one.")
        chosen = [_answer(form.get(f"q{n}")) for n in range(1, len(picks) + 1)]
        result = quiz_mod.score_attempt(bank, picks, chosen)
    except quiz_mod.AttemptError as exc:
        flash(request, str(exc), "error")
        return redirect(f"/papers/{paper_id}/quiz")
    _shown, choices = choose_language(db, user, paper, "quiz", lang)
    return _quiz_page(
        request,
        "quiz_result.html",
        user=user,
        paper=paper,
        result=result,
        letters=quiz_mod.LETTERS,
        **lesson_context(user, paper, lang, choices),
    )


def _answer(value: Any) -> int | None:
    text = str(value) if value is not None else ""
    return int(text) if text in ("0", "1", "2", "3") else None


# ------------------------------------------------------------------- translate and retry


@router.post("/papers/{paper_id}/translate", dependencies=csrf)
def paper_translate(
    paper_id: int,
    request: Request,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    paper = own_paper(db, user, paper_id)
    language = ingest.effective_language(user, paper)
    if language == "en":
        flash(request, "Your lessons are in English already.", "info")
    else:
        job = ingest.queue_translation(db, paper, language, user_id=user.id)
        if job is None:
            flash(request, "The translation is already made, or is being made now.", "info")
        else:
            flash(
                request,
                f"We are translating the lessons into {language_name(language)}. "
                "Follow it on My status.",
                "success",
            )
            _wake(request)
    return redirect(f"/papers/{paper_id}")


@router.post("/papers/{paper_id}/lessons/retry", dependencies=csrf)
def lessons_retry(
    paper_id: int,
    request: Request,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    paper = own_paper(db, user, paper_id)
    if paper.owner_user_id != user.id:  # sample lessons are made by the service itself
        flash(request, "Only the person who added a paper can ask for its lessons again.", "error")
        return redirect(f"/papers/{paper_id}")
    job = ingest.queue_lessons(db, paper, force=True)
    if job is None:
        flash(request, "Everything is already made, or is being made now.", "info")
    else:
        flash(request, "We are making what is missing. Follow it on My status.", "success")
        _wake(request)
    return redirect(f"/papers/{paper_id}")


@router.post("/account/language", dependencies=csrf)
def account_language(
    request: Request,
    language: str = Form(""),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    code = language.strip().lower()
    row = db.get(User, user.id)
    assert row is not None
    if not code:
        row.target_language = None
        flash(request, "Lessons will use each paper's own language.", "success")
    elif code in LANGUAGE_NAMES:
        row.target_language = code
        flash(
            request,
            f"Lessons will be shown in {language_name(code)} when a translation exists.",
            "success",
        )
    else:
        flash(request, "That language is not on the list.", "error")
    return redirect("/account")


def _wake(request: Request) -> None:
    wake = getattr(request.app.state, "worker_wake", None)
    if wake is not None:
        wake.set()
