"""Phase 4: flash cards, the quiz bank and translation."""

from __future__ import annotations

import json
import random
import re
from html import unescape

import pytest
from sqlalchemy import func, select

from conftest import csrf_of, make_settings, new_client, sign_in
from fakes import ES_SECTIONS, FakeLLM, paper_pdf
from paperbrief import ingest, store
from paperbrief.models import Base, Job, Paper, PaperPage, User
from paperbrief.pipeline import cards as cards_mod
from paperbrief.pipeline import core, localize
from paperbrief.pipeline import quiz as quiz_mod
from paperbrief.pipeline.llm import LLMTruncated
from paperbrief.pipeline.quotes import normalised
from paperbrief.worker import Worker
from test_slides import STATIC, Tags, add_paper


def seeded(n: int) -> random.Random:
    return random.Random(n)  # noqa: S311 - a fixed seed, so the test is repeatable


ES_PDF = paper_pdf("Ajuste suave de modelos grandes", ES_SECTIONS)


@pytest.fixture
def settings(tmp_path):
    return make_settings(PAPERBRIEF_UPLOAD_DIR=str(tmp_path / "uploads"))


def run_worker(settings, factory, llm=None) -> int:
    return Worker(settings, factory, llm_factory=lambda: llm or FakeLLM()).run_until_empty()


def artifact(factory, pid, kind, language="en") -> dict:
    with factory() as s:
        art = store.lesson_artifact(s, pid, kind, language)
        assert art is not None and art.content, (kind, language)
        return art.content


def paper_text(factory, pid) -> str:
    with factory() as s:
        pages = s.scalars(select(PaperPage).where(PaperPage.paper_id == pid)).all()
        return normalised(" ".join(p.text for p in pages))


# ------------------------------------------------------------------------- flash cards


def test_every_paper_gets_a_deck_with_all_the_fields(client, oauth, settings, factory):
    pid = add_paper(client, oauth, settings, factory)
    deck = artifact(factory, pid, "flashcards")
    cards = deck["cards"]
    assert cards_mod.valid_deck(deck)
    assert 1 <= len(cards) <= cards_mod.MAX_CARDS
    fields = ("id", "kind", "concept", "front", "back", "why", "quote")
    for card in cards:
        for field in fields:
            assert card[field], (card["id"], field)
        assert card["kind"] in cards_mod.KINDS
        assert card["quote"]["text"] and isinstance(card["quote"]["page"], int)
    assert len({c["id"] for c in cards}) == len(cards)
    assert len({c["front"].lower() for c in cards}) == len(cards)  # no repeated question
    assert all(c["front"] != c["back"] for c in cards)


def test_the_quote_on_every_card_is_found_word_for_word_in_the_paper(
    client, oauth, settings, factory
):
    pid = add_paper(client, oauth, settings, factory)
    text = paper_text(factory, pid)
    for card in artifact(factory, pid, "flashcards")["cards"]:
        assert normalised(card["quote"]["text"]) in text, card["id"]


def test_a_broken_deck_is_not_accepted():
    good = {
        "version": 1,
        "cards": [
            {
                "id": 1,
                "kind": "concept",
                "concept": "Adapter",
                "front": "What is an adapter?",
                "back": "A small trained block.",
                "why": "It keeps training cheap.",
                "quote": {"text": "Adapters are small.", "page": 1, "translated": False},
            }
        ],
    }
    assert cards_mod.valid_deck(good)
    assert not cards_mod.valid_deck({"cards": []})
    assert not cards_mod.valid_deck(None)
    broken = {**good, "cards": [{**good["cards"][0], "quote": None}]}
    assert not cards_mod.valid_deck(broken)
    no_back = {**good, "cards": [{k: v for k, v in good["cards"][0].items() if k != "back"}]}
    assert not cards_mod.valid_deck(no_back)


# ----------------------------------------------------------------------------- the quiz


def bank_of(factory, pid, language="en") -> dict:
    return artifact(factory, pid, "quiz", language)


def test_the_quiz_bank_is_valid_and_each_question_has_one_right_answer(
    client, oauth, settings, factory
):
    pid = add_paper(client, oauth, settings, factory)
    bank = bank_of(factory, pid)
    assert quiz_mod.valid_bank(bank)
    qs = bank["questions"]
    assert 8 <= len(qs) <= quiz_mod.TARGET
    text = paper_text(factory, pid)
    for q in qs:
        assert len(q["options"]) == 4 and len(set(q["options"])) == 4
        assert q["answer"] in (0, 1, 2, 3)
        assert q["explanation"] and q["quote"]["text"]
        assert normalised(q["quote"]["text"]) in text  # the explanation rests on a real quote
    assert len({q["id"] for q in qs}) == len(qs)
    gate = bank["gate"]
    assert gate["final"] == len(qs) and gate["requested"] == quiz_mod.TARGET


def test_the_bank_answers_are_spread_over_the_four_positions(client, oauth, settings, factory):
    pid = add_paper(client, oauth, settings, factory)
    answers = [q["answer"] for q in bank_of(factory, pid)["questions"]]
    assert len(set(answers)) >= 3  # the right answer is not always the same letter


def test_a_question_with_the_wrong_answer_marked_is_thrown_out(client, oauth, settings, factory):
    pid = add_paper(client, oauth, settings, factory, llm=FakeLLM(quiz_flaw="wrong_key"))
    bank = bank_of(factory, pid)
    assert sum(bank["gate"]["rejected"].values()) > 0
    for q in bank["questions"]:
        right = re.sub(r"\s*\(\d+\)$", "", q["options"][q["answer"]])
        assert normalised(right) in paper_text(factory, pid)  # the kept key is the real one


def test_duplicate_and_near_duplicate_questions_are_removed():
    def q(stem, quote="Q one.", answer_text="alpha beta"):
        return {
            "q": stem,
            "options": [answer_text, "w1 x", "w2 y", "w3 z"],
            "answer": 0,
            "explanation": "because",
            "topic": "t",
            "quote": {"text": quote, "page": 1, "translated": False},
        }

    a = q("Which method keeps training cheap by freezing most weights?")
    same = q("which method keeps training cheap by freezing most weights")
    near = q("Which method keeps training cheap by freezing the most weights?")
    other = q("What does the paper report about memory use?", "Q two.", "gamma delta")
    rep = quiz_mod.Report()
    kept = quiz_mod.dedupe([a, same, near, other], [], rep)
    assert [x["q"] for x in kept] == [a["q"], other["q"]] and rep.rejected == {"duplicate": 2}
    again = quiz_mod.Report()
    assert quiz_mod.dedupe([same], kept, again) == [] and again.rejected == {"duplicate": 1}


def test_the_quiz_tops_up_after_rejections(client, oauth, settings, factory):
    pid = add_paper(client, oauth, settings, factory, llm=FakeLLM(quiz_flaw="wrong_key"))
    gate = bank_of(factory, pid)["gate"]
    assert gate["asked"] > gate["final"]  # more were asked for than kept
    assert gate["top_up_rounds"] >= 1


class RunsOutOfRoom(FakeLLM):
    """A reasoning model that spends its whole budget thinking on the first try at each task."""

    def __init__(self) -> None:
        super().__init__()
        self.budgets: list[tuple[str, int | None]] = []
        self._cut: set[str] = set()

    def complete(self, *, model, system, user, stage, max_tokens=None):
        self.budgets.append((stage, max_tokens))
        key = f"{stage}:{hash(user)}"
        if stage in ("quiz", "quiz_check") and key not in self._cut:
            self._cut.add(key)
            self.calls.append({"model": model, "stage": stage, "user": user, "system": system})
            raise LLMTruncated("The language model ran out of room before it finished.")
        return super().complete(
            model=model, system=system, user=user, stage=stage, max_tokens=max_tokens
        )


def test_a_reply_cut_off_by_the_token_limit_is_retried_with_a_bigger_budget(
    client, oauth, settings, factory
):
    llm = RunsOutOfRoom()
    pid = add_paper(client, oauth, settings, factory, llm=llm)
    bank = bank_of(factory, pid)  # the quiz still got made
    assert len(bank["questions"]) >= 20
    quiz_budgets = {b for stage, b in llm.budgets if stage in ("quiz", "quiz_check")}
    assert len(quiz_budgets) >= 2 and max(b for b in quiz_budgets if b) >= 2 * 16000


# --------------------------------------------------------------------------- one attempt


@pytest.fixture
def bank():
    qs = []
    for i in range(1, 31):
        qs.append(
            {
                "id": i,
                "q": f"Question number {i}?",
                "options": [f"q{i} option {c}" for c in "ABCD"],
                "answer": i % 4,
                "explanation": f"Because of fact {i}.",
                "topic": "t",
                "quote": {"text": f"Fact {i}.", "page": 1, "translated": False},
            }
        )
    return {"version": 1, "translated": False, "questions": qs}


def test_an_attempt_serves_ten_different_questions_with_shuffled_options(bank):
    a = quiz_mod.pick_attempt(bank, seeded(1))
    b = quiz_mod.pick_attempt(bank, seeded(2))
    assert len(a) == quiz_mod.SERVE == 10 and len({p[0] for p in a}) == 10
    assert [p[0] for p in a] != [p[0] for p in b]  # a different draw and order each time
    assert all(sorted(order) == [0, 1, 2, 3] for _, order in a)
    assert any(order != [0, 1, 2, 3] for _, order in a)
    shown = quiz_mod.present_attempt(bank, a)
    assert len(shown) == 10 and all("answer" not in q and "explanation" not in q for q in shown)
    by_id = {q["id"]: q for q in bank["questions"]}
    for (qid, order), s in zip(a, shown, strict=True):
        assert s["options"] == [by_id[qid]["options"][i] for i in order]


def test_a_small_bank_serves_what_it_has(bank):
    bank["questions"] = bank["questions"][:6]
    assert len(quiz_mod.pick_attempt(bank, seeded(3))) == 6


def right_choices(bank, picks):
    by_id = {q["id"]: q for q in bank["questions"]}
    return [order.index(by_id[qid]["answer"]) for qid, order in picks]


def test_scoring_counts_right_answers_and_explains_each_question(bank):
    picks = quiz_mod.pick_attempt(bank, seeded(4))
    right = right_choices(bank, picks)
    full = quiz_mod.score_attempt(bank, picks, right)
    assert full["score"] == 10 and full["total"] == 10 and all(r["ok"] for r in full["results"])
    wrong = [(c + 1) % 4 for c in right]
    none_right = quiz_mod.score_attempt(bank, picks, wrong)
    assert none_right["score"] == 0
    mixed = quiz_mod.score_attempt(bank, picks, right[:6] + wrong[6:8] + [None, None])
    assert mixed["score"] == 6
    assert mixed["results"][9]["chosen"] is None and not mixed["results"][9]["ok"]
    for r in mixed["results"]:
        assert r["explanation"] and r["quote"]["text"] and r["options"][r["correct"]]


def test_the_attempt_token_cannot_be_forged_or_borrowed(bank):
    picks = quiz_mod.pick_attempt(bank, seeded(5))
    token = quiz_mod.sign_attempt("secret-one", 7, 3, "en", picks)
    assert quiz_mod.read_attempt("secret-one", token, 7, 3) == ("en", picks)
    for bad in (
        lambda: quiz_mod.read_attempt("another-secret", token, 7, 3),
        lambda: quiz_mod.read_attempt("secret-one", token, 8, 3),  # someone else
        lambda: quiz_mod.read_attempt("secret-one", token, 7, 4),  # another paper
        lambda: quiz_mod.read_attempt("secret-one", token + "x", 7, 3),
    ):
        with pytest.raises(quiz_mod.AttemptError):
            bad()
    with pytest.raises(quiz_mod.AttemptError):
        quiz_mod.score_attempt(bank, picks, [0, 1])  # the wrong number of answers


# ---------------------------------------------------------------------- the pages (web)


def start_quiz(client, pid, lang="en"):
    token = csrf_of(client, f"/papers/{pid}/quiz")
    return client.post(f"/papers/{pid}/quiz/start", data={"csrf_token": token, "lang": lang})


def answers_from(page: str, factory, pid, *, right: int) -> dict:
    """Form fields that answer the shown questions: `right` of them correctly."""
    bank = bank_of(factory, pid)
    by_text = {}
    for q in bank["questions"]:
        by_text[q["q"]] = q
    fields = {}
    stems = re.findall(r'<span class="qq-stem">(.*?)</span>', page, re.S)
    from html import unescape

    for n, stem in enumerate(stems, start=1):
        q = by_text[unescape(stem)]
        opts = re.findall(
            rf'name="q{n}" value="(\d)"[^>]*>\s*<span class="opt-letter"[^>]*>[A-D]</span>\s*'
            rf'<span class="opt-text">(.*?)</span>',
            page,
            re.S,
        )
        correct = next(int(i) for i, text in opts if unescape(text) == q["options"][q["answer"]])
        fields[f"q{n}"] = str(correct if n <= right else (correct + 1) % 4)
    return fields


def test_the_cards_page_is_server_rendered_with_flip_and_swipe_hooks(
    client, oauth, settings, factory
):
    pid = add_paper(client, oauth, settings, factory)
    r = client.get(f"/papers/{pid}/cards")
    assert r.status_code == 200
    deck = artifact(factory, pid, "flashcards")
    page = r.text
    assert page.count("data-card ") == len(deck["cards"])
    for hook in ("data-flip", "data-prev", "data-next", "data-shuffle", 'aria-live="polite"'):
        assert hook in page, hook
    assert "/static/js/cards.js" in page
    first = deck["cards"][0]
    assert first["concept"] in page and first["quote"]["text"][:30] in page
    js = (STATIC / "js" / "cards.js").read_text(encoding="utf-8")
    for needle in (
        "ArrowRight",
        "ArrowLeft",
        "pointerdown",
        "pointerup",
        "prefers-reduced-motion",
        'data-motion") === "reduced"',
        "inert",
    ):
        assert needle in js, needle
    assert "innerHTML" not in js and "eval(" not in js and "document.write" not in js
    assert client.get("/static/js/cards.js").status_code == 200


def test_the_quiz_page_serves_ten_questions_and_never_shows_the_answers(
    client, oauth, settings, factory
):
    pid = add_paper(client, oauth, settings, factory)
    intro = client.get(f"/papers/{pid}/quiz")
    assert intro.status_code == 200 and "Start the quiz" in intro.text
    assert "are not saved" in intro.text or "do not save" in intro.text
    r = start_quiz(client, pid)
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-store"
    n = min(quiz_mod.SERVE, len(bank_of(factory, pid)["questions"]))
    assert r.text.count('<fieldset class="qq"') == n
    assert r.text.count('type="radio"') == 4 * n
    bank = bank_of(factory, pid)
    # no answer or explanation is on the page before the quiz is marked
    assert all(q["explanation"] not in r.text for q in bank["questions"])
    assert 'name="token"' in r.text


def test_two_attempts_differ(client, oauth, settings, factory):
    pid = add_paper(client, oauth, settings, factory)
    orders = {
        tuple(re.findall(r'<span class="qq-stem">(.*?)</span>', start_quiz(client, pid).text))
        for _ in range(6)
    }
    assert len(orders) > 1


def test_scoring_through_the_page_shows_score_explanations_and_quotes(
    client, oauth, settings, factory
):
    pid = add_paper(client, oauth, settings, factory)
    page = start_quiz(client, pid).text
    token = re.search(r'name="token" value="([^"]+)"', page).group(1)
    csrf = csrf_of(client, f"/papers/{pid}/quiz")
    fields = answers_from(page, factory, pid, right=7)
    total = len(fields)
    r = client.post(
        f"/papers/{pid}/quiz/score", data={"csrf_token": csrf, "token": token, **fields}
    )
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert f'aria-label="7 out of {total} correct"' in r.text
    assert r.text.count('class="rv ') == total
    assert r.text.count("From the paper · page") == total
    assert "Correct answer" in r.text and "Your answer" in r.text


def test_a_tampered_or_missing_token_is_refused_politely(client, oauth, settings, factory):
    pid = add_paper(client, oauth, settings, factory)
    csrf = csrf_of(client, f"/papers/{pid}/quiz")
    r = client.post(
        f"/papers/{pid}/quiz/score", data={"csrf_token": csrf, "token": "nonsense", "q1": "0"}
    )
    assert r.status_code == 303 and r.headers["location"] == f"/papers/{pid}/quiz"


def test_quiz_posts_need_a_csrf_token(client, oauth, settings, factory):
    pid = add_paper(client, oauth, settings, factory)
    assert client.post(f"/papers/{pid}/quiz/start", data={"csrf_token": "x"}).status_code == 403
    assert client.post(f"/papers/{pid}/quiz/score", data={"csrf_token": "x"}).status_code == 403
    assert client.post(f"/papers/{pid}/translate", data={"csrf_token": "x"}).status_code == 403
    assert client.post("/account/language", data={"csrf_token": "x"}).status_code == 403


def test_no_attempt_history_is_ever_stored(client, oauth, settings, factory):
    pid = add_paper(client, oauth, settings, factory)

    def counts() -> dict[str, int]:
        with factory() as s:
            return {
                t.name: s.scalar(select(func.count()).select_from(t)) or 0
                for t in Base.metadata.sorted_tables
            }

    names = {t.name for t in Base.metadata.sorted_tables}
    assert not {n for n in names if "attempt" in n or "score" in n or "answer" in n}
    for table in Base.metadata.sorted_tables:
        assert not {c.name for c in table.columns} & {"score", "answers", "attempt", "picks"}
    before = counts()
    page = start_quiz(client, pid).text
    token = re.search(r'name="token" value="([^"]+)"', page).group(1)
    csrf = csrf_of(client, f"/papers/{pid}/quiz")
    fields = answers_from(page, factory, pid, right=4)
    client.post(f"/papers/{pid}/quiz/score", data={"csrf_token": csrf, "token": token, **fields})
    assert counts() == before


def test_cards_quiz_and_translation_are_private_to_the_owner(client, oauth, app, settings, factory):
    pid = add_paper(client, oauth, settings, factory, email="a@example.org")
    other = new_client(app)
    for path in (f"/papers/{pid}/cards", f"/papers/{pid}/quiz"):
        assert other.get(path).status_code in (303, 401, 403)  # signed out
    sign_in(other, oauth, "b@example.org")
    token = csrf_of(other, "/library")
    for path in (f"/papers/{pid}/cards", f"/papers/{pid}/quiz"):
        assert other.get(path).status_code == 404
    for path in ("quiz/start", "quiz/score", "translate", "lessons/retry"):
        r = other.post(f"/papers/{pid}/{path}", data={"csrf_token": token})
        assert r.status_code == 404, path
    # a token made for the owner does not work for anyone else
    page = start_quiz(client, pid).text
    owner_token = re.search(r'name="token" value="([^"]+)"', page).group(1)
    r = other.post(f"/papers/{pid}/quiz/score", data={"csrf_token": token, "token": owner_token})
    assert r.status_code == 404


def test_lesson_pages_follow_the_content_security_policy(client, oauth, settings, factory):
    pid = add_paper(client, oauth, settings, factory)
    pages = [
        client.get(f"/papers/{pid}/cards"),
        client.get(f"/papers/{pid}/quiz"),
        start_quiz(client, pid),
    ]
    for r in pages:
        assert r.status_code == 200 and ' style="' not in r.text
        tags = Tags(r.text)
        assert not {a for a in tags.attrs() if a.startswith("on")}
        assert all(a.get("src") for t, a in tags.tags if t == "script")
        assert "'unsafe-inline'" not in r.headers["content-security-policy"]


def test_everything_on_the_new_pages_is_escaped(client, oauth, settings, factory):
    pid = add_paper(client, oauth, settings, factory)
    evil = "<script>alert(1)</script><img src=x onerror=alert(2)>"
    with factory() as s:
        deck = store.lesson_artifact(s, pid, "flashcards")
        content = dict(deck.content)
        cards = [dict(c) for c in content["cards"]]
        cards[0].update(concept=evil, front=evil, back="<script>alert(1)</script>", why=evil)
        cards[0]["quote"] = {**cards[0]["quote"], "text": evil}
        content["cards"] = cards
        deck.content = content
        quiz = store.lesson_artifact(s, pid, "quiz")
        qc = dict(quiz.content)
        qs = [dict(q) for q in qc["questions"]]
        for q in qs:
            q.update(q=evil, options=[evil + str(i) for i in range(4)], explanation=evil)
        qc["questions"] = qs
        quiz.content = qc
        s.commit()
    attempt = start_quiz(client, pid)
    page = client.get(f"/papers/{pid}/cards").text
    for text in (page, attempt.text):
        assert "<script>alert" not in text and "<img src=x" not in text
        assert "img" not in Tags(text).names()
        assert not {a for a in Tags(text).attrs() if a.startswith("on")}
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page


def test_the_paper_page_shows_both_new_tiles_with_their_counts(client, oauth, settings, factory):
    pid = add_paper(client, oauth, settings, factory)
    page = client.get(f"/papers/{pid}").text
    n_cards = len(artifact(factory, pid, "flashcards")["cards"])
    n_qs = len(bank_of(factory, pid)["questions"])
    assert f"Open the cards · {n_cards} cards" in page
    assert f"Take a quiz · {n_qs} questions" in page


# ------------------------------------------------------ stages, retry and my status


def test_a_cards_failure_keeps_the_slides_and_quiz_and_retries_only_the_cards(
    client, oauth, settings, factory
):
    llm = FakeLLM(fail_stage="cards")
    pid = add_paper(client, oauth, settings, factory, llm=llm)
    with factory() as s:
        paper = s.get(Paper, pid)
        job = s.scalars(select(Job).where(Job.paper_id == pid)).first()
        assert paper.extract_status == "ready"
        assert {"slides", "quiz"} <= set(job.stages_done) and "cards" not in job.stages_done
        assert job.status == "failed" and "flash cards" in job.error
        assert store.lesson_artifact(s, pid, "slides") is not None
        assert store.lesson_artifact(s, pid, "quiz") is not None
        assert store.lesson_artifact(s, pid, "flashcards") is None
    page = client.get(f"/papers/{pid}/cards").text
    assert "not ready yet" in page and "Make what is missing" in page
    token = csrf_of(client, f"/papers/{pid}")
    r = client.post(f"/papers/{pid}/lessons/retry", data={"csrf_token": token})
    assert r.status_code == 303
    again = FakeLLM()
    run_worker(settings, factory, again)
    assert {c["stage"] for c in again.calls} == {"cards"}
    assert cards_mod.valid_deck(artifact(factory, pid, "flashcards"))


def test_my_status_links_to_cards_and_quiz_for_my_papers_only(
    client, oauth, app, settings, factory
):
    pid = add_paper(client, oauth, settings, factory, email="a@example.org")
    mine = client.get("/me/status").text
    assert f'href="/papers/{pid}/cards"' in mine and f'href="/papers/{pid}/quiz"' in mine
    other = new_client(app)
    sign_in(other, oauth, "b@example.org")
    theirs = other.get("/me/status").text
    assert f"/papers/{pid}" not in theirs


def test_the_step_list_names_cards_and_quiz():
    keys = [k for k, _ in ingest.STEP_LABELS]
    assert keys[-3:] == ["slides", "cards", "quiz"] and set(core.LESSON_STAGES) == {
        "slides",
        "cards",
        "quiz",
    }


def test_long_card_answers_are_rejected_and_asked_for_again():
    known = {"c1", "c2", "c3"}
    raw = json.dumps(
        {
            "cards": [
                {
                    "id": "c1",
                    "front": "What is an adapter?",
                    "back": "Small block",
                    "why": "Cheap.",
                },
                {
                    "id": "c2",
                    "front": "What does the adapter do?",
                    "back": "It trains a small block of weights while the rest stays frozen.",
                    "why": "Cheap.",
                },
                {"id": "c3", "front": "How many runs were there?", "back": "12.", "why": "Scale."},
            ]
        }
    )
    got = cards_mod.parse_cards(raw, known)
    assert set(got) == {"c1", "c3"}  # the paragraph answer is dropped, the quick ones stay
    assert got["c3"]["back"] == "12"
    assert cards_mod.short_answer("Chain-of-thought prompting")
    assert not cards_mod.short_answer("one two three four five six")


def test_a_rejected_long_answer_is_generated_again():
    from paperbrief.pipeline.memory import ConceptItem, Memory, QuoteRef

    def concept(i):
        q = QuoteRef(1, 0, 10, f"Fact number {i} is stated here.")
        return ConceptItem(f"Idea{i}", "method", "A thing.", 3, [], q)

    mem = Memory(concepts=[concept(i) for i in range(8)])
    calls = {"n": 0}

    class Wordy(FakeLLM):
        def complete(self, **kw):
            raw = super().complete(**kw)
            if kw.get("stage") != "cards":
                return raw
            calls["n"] += 1
            if calls["n"] == 1:  # the first answer is a paragraph for every card
                data = json.loads(raw)
                for c in data["cards"]:
                    c["back"] = "A long explanation that goes on and on for far too many words."
                return json.dumps(data)
            return raw

    deck = cards_mod.build_cards({"title": "T", "one_line": "x"}, mem, Wordy(), "m", workers=1)
    assert calls["n"] >= 2 and len(deck["cards"]) == 8
    assert all(cards_mod.short_answer(c["back"]) for c in deck["cards"])


def test_a_deck_with_a_paragraph_answer_is_not_valid():
    card = {
        "id": 1,
        "kind": "concept",
        "concept": "Adapter",
        "front": "What is an adapter?",
        "back": "A small trained block that is added to the frozen model and learns the task.",
        "why": "Cheap.",
        "quote": {"text": "Adapters are small.", "page": 1, "translated": False},
    }
    assert not cards_mod.valid_deck({"cards": [card]})
    assert cards_mod.valid_deck({"cards": [{**card, "back": "A small block"}]})


def test_a_translated_card_answer_that_stays_long_is_refused(client, oauth, settings, factory):
    pid = add_paper(client, oauth, settings, factory)
    deck = artifact(factory, pid, "flashcards")

    class Wordy(FakeLLM):
        def complete(self, **kw):
            raw = super().complete(**kw)
            data = json.loads(raw)
            for e in data.get("items", []):
                if "[ES]" in e["t"] and len(e["t"]) < 40:
                    e["t"] += " y además una explicación larga que sigue y sigue sin parar"
            return json.dumps(data)

    with pytest.raises(Exception, match="too long"):
        localize.translate_content(deck, "es", Wordy(), "m", workers=1, max_tokens=4000)


# ------------------------------------------------------------------------ translation


def test_translation_keeps_the_structure_and_the_original_quote(client, oauth, settings, factory):
    pid = add_paper(client, oauth, settings, factory)
    deck = artifact(factory, pid, "flashcards")
    out = localize.translate_content(deck, "es", FakeLLM(), "m", workers=2, max_tokens=4000)
    assert localize.same_shape(deck, out)
    for en, es in zip(deck["cards"], out["cards"], strict=True):
        assert es["id"] == en["id"] and es["kind"] == en["kind"] and es["part"] == en["part"]
        assert es["front"] == "[ES] " + en["front"] and es["concept"].startswith("[ES] ")
        assert es["quote"]["text"] == en["quote"]["text"]  # the paper's wording is never changed
        assert " ".join(es["quote"]["text_tr"].split()) == " ".join(
            ("[ES] " + en["quote"]["text"]).split()
        )
        assert es["quote"]["page"] == en["quote"]["page"]
    assert deck["cards"][0]["front"] == artifact(factory, pid, "flashcards")["cards"][0]["front"]


def test_a_translated_quiz_keeps_the_same_answers(client, oauth, settings, factory):
    pid = add_paper(client, oauth, settings, factory)
    en = bank_of(factory, pid)
    es = localize.translate_content(en, "es", FakeLLM(), "m", workers=2, max_tokens=4000)
    assert quiz_mod.valid_bank(es) and localize.same_shape(en, es)
    for a, b in zip(en["questions"], es["questions"], strict=True):
        assert a["answer"] == b["answer"] and len(b["options"]) == 4
        assert b["options"][b["answer"]] == "[ES] " + a["options"][a["answer"]]


def test_a_translation_with_missing_pieces_is_refused(client, oauth, settings, factory):
    pid = add_paper(client, oauth, settings, factory)
    deck = artifact(factory, pid, "flashcards")

    class Lazy(FakeLLM):
        def complete(self, **kw):  # answers with nothing at all
            super().complete(**kw)
            return '{"items": []}'

    with pytest.raises(Exception, match="."):
        localize.translate_content(deck, "es", Lazy(), "m", workers=1, max_tokens=4000)


def set_language(client, code):
    token = csrf_of(client, "/account")
    return client.post("/account/language", data={"csrf_token": token, "language": code})


def test_a_translation_job_makes_slides_cards_and_quiz_and_is_cached(
    client, oauth, settings, factory
):
    pid = add_paper(client, oauth, settings, factory)
    assert set_language(client, "es").status_code == 303
    page = client.get(f"/papers/{pid}").text
    assert "Translate into Spanish" in page
    token = csrf_of(client, f"/papers/{pid}")
    r = client.post(f"/papers/{pid}/translate", data={"csrf_token": token})
    assert r.status_code == 303
    again = client.post(f"/papers/{pid}/translate", data={"csrf_token": token})
    assert again.status_code == 303
    with factory() as s:
        jobs = s.scalars(select(Job).where(Job.kind == "translate")).all()
        assert len(jobs) == 1 and jobs[0].language == "es" and not jobs[0].counts_toward_limit
    llm = FakeLLM()
    run_worker(settings, factory, llm)
    assert {c["stage"] for c in llm.calls} == {"localize"}
    with factory() as s:
        for kind in ("slides", "flashcards", "quiz"):
            assert store.available_languages(s, pid, kind) == ["en", "es"]
        assert s.scalars(select(Job).where(Job.kind == "translate")).first().status == "done"
        assert ingest.queue_translation(s, s.get(Paper, pid), "es", user_id=None) is None  # cached
    cached = FakeLLM()
    client.post(f"/papers/{pid}/translate", data={"csrf_token": token})
    run_worker(settings, factory, cached)
    assert cached.calls == []  # nothing was translated a second time


def test_the_cards_and_quiz_show_in_the_chosen_language_and_english_stays(
    client, oauth, settings, factory
):
    pid = add_paper(client, oauth, settings, factory)
    set_language(client, "es")
    token = csrf_of(client, f"/papers/{pid}")
    client.post(f"/papers/{pid}/translate", data={"csrf_token": token})
    run_worker(settings, factory)
    first = artifact(factory, pid, "flashcards")["cards"][0]
    es_page = client.get(f"/papers/{pid}/cards").text  # the person's language by default
    assert 'lang="es"' in es_page and "[ES] " + first["front"] in es_page
    assert "Spanish" in es_page and "English" in es_page  # the switch offers both
    en_page = client.get(f"/papers/{pid}/cards?lang=en").text
    assert first["front"] in en_page and "[ES] " + first["front"] not in en_page
    assert "[ES] " in client.get(f"/papers/{pid}/slides").text
    quiz = start_quiz(client, pid, lang="es")
    assert "[ES] " in quiz.text and 'lang="es"' in quiz.text
    # a made-up language falls back to the default and never errors
    assert client.get(f"/papers/{pid}/cards?lang=xx").status_code == 200
    assert client.get(f"/papers/{pid}/quiz?lang=../../etc").status_code == 200


def test_a_translated_quiz_is_scored_in_that_language(client, oauth, settings, factory):
    pid = add_paper(client, oauth, settings, factory)
    set_language(client, "es")
    token = csrf_of(client, f"/papers/{pid}")
    client.post(f"/papers/{pid}/translate", data={"csrf_token": token})
    run_worker(settings, factory)
    page = start_quiz(client, pid, lang="es").text
    tok = re.search(r'name="token" value="([^"]+)"', page).group(1)
    r = client.post(
        f"/papers/{pid}/quiz/score", data={"csrf_token": token, "token": tok, "q1": "0"}
    )
    assert r.status_code == 200 and "[ES] " in r.text and 'lang="es"' in r.text


def check(client, pid, token, csrf, n, choice):
    return client.post(
        f"/papers/{pid}/quiz/check",
        data={"csrf_token": csrf, "token": token, "n": str(n), "choice": str(choice)},
    )


def test_each_answer_is_checked_right_away_with_the_explanation(client, oauth, settings, factory):
    pid = add_paper(client, oauth, settings, factory)
    page = start_quiz(client, pid).text
    token = re.search(r'name="token" value="([^"]+)"', page).group(1)
    csrf = csrf_of(client, f"/papers/{pid}/quiz")
    bank = bank_of(factory, pid)
    stems = [unescape(x) for x in re.findall(r'<span class="qq-stem">(.*?)</span>', page, re.S)]
    q = next(q for q in bank["questions"] if q["q"] == stems[0])
    shown = [
        unescape(x) for x in re.findall(r'<span class="opt-text">(.*?)</span>', page, re.S)[:4]
    ]
    right = shown.index(q["options"][q["answer"]])
    good = check(client, pid, token, csrf, 1, right)
    assert good.status_code == 200 and good.headers["cache-control"] == "no-store"
    body = good.json()
    assert body["ok"] is True and body["correct"] == right
    assert "Correct!" in body["html"] and "From the paper · page" in body["html"]
    wrong = (right + 1) % 4
    bad = check(client, pid, token, csrf, 1, wrong).json()
    assert bad["ok"] is False and bad["correct"] == right  # the right one is shown
    assert "Not quite." in bad["html"] and q["options"][q["answer"]] in bad["html"]
    assert q["explanation"] in bad["html"] and q["quote"]["text"] in bad["html"]
    # asking about one question does not give away another
    assert stems[1] not in bad["html"]


def test_checking_needs_a_valid_token_a_real_question_and_csrf(client, oauth, settings, factory):
    pid = add_paper(client, oauth, settings, factory)
    page = start_quiz(client, pid).text
    token = re.search(r'name="token" value="([^"]+)"', page).group(1)
    csrf = csrf_of(client, f"/papers/{pid}/quiz")
    assert check(client, pid, "nonsense", csrf, 1, 0).status_code == 400
    assert check(client, pid, token, csrf, 99, 0).status_code == 400
    assert check(client, pid, token, csrf, 1, 7).status_code == 400
    assert check(client, pid, token, "bad", 1, 0).status_code == 403


def test_a_check_makes_nothing_in_the_database(client, oauth, settings, factory):
    pid = add_paper(client, oauth, settings, factory)
    page = start_quiz(client, pid).text
    token = re.search(r'name="token" value="([^"]+)"', page).group(1)
    csrf = csrf_of(client, f"/papers/{pid}/quiz")
    with factory() as s:
        before = {
            t: s.scalar(select(func.count()).select_from(Base.metadata.tables[t]))
            for t in Base.metadata.tables
        }
    check(client, pid, token, csrf, 1, 0)
    with factory() as s:
        after = {
            t: s.scalar(select(func.count()).select_from(Base.metadata.tables[t]))
            for t in Base.metadata.tables
        }
    assert before == after


def test_the_quiz_script_gives_feedback_locks_and_has_next_with_keys():
    js = (STATIC / "js" / "quiz.js").read_text(encoding="utf-8")
    assert "/quiz/check" not in js and "data-check-url" in js  # the url comes from the page
    for needle in ("is-right", "is-wrong", "is-correct", "disabled", '"enter"', "data-next"):
        assert needle in js
    css = (STATIC / "css" / "app.css").read_text(encoding="utf-8")
    for cls in (".opt.is-right", ".opt.is-wrong", ".qq-feedback"):
        assert cls in css


def test_a_translated_answer_is_checked_in_that_language(client, oauth, settings, factory):
    pid = add_paper(client, oauth, settings, factory)
    set_language(client, "es")
    token = csrf_of(client, f"/papers/{pid}")
    client.post(f"/papers/{pid}/translate", data={"csrf_token": token})
    run_worker(settings, factory)
    page = start_quiz(client, pid, lang="es").text
    tok = re.search(r'name="token" value="([^"]+)"', page).group(1)
    body = check(client, pid, tok, token, 1, 0).json()
    assert "[ES] " in body["html"]


def test_a_right_to_left_language_sets_the_page_direction(client, oauth, settings, factory):
    pid = add_paper(client, oauth, settings, factory)
    set_language(client, "ar")
    token = csrf_of(client, f"/papers/{pid}")
    client.post(f"/papers/{pid}/translate", data={"csrf_token": token})
    run_worker(settings, factory)
    page = client.get(f"/papers/{pid}/cards").text
    assert 'lang="ar"' in page and 'dir="rtl"' in page


def test_the_language_choice_is_checked_and_can_be_cleared(client, oauth, settings, factory):
    sign_in(client, oauth, "a@example.org")
    assert "Language for your lessons" in client.get("/account").text
    set_language(client, "fr")
    with factory() as s:
        assert s.scalars(select(User)).first().target_language == "fr"
    set_language(client, "klingon")  # not on the list
    with factory() as s:
        assert s.scalars(select(User)).first().target_language == "fr"
    set_language(client, "")
    with factory() as s:
        assert s.scalars(select(User)).first().target_language is None


def test_a_spanish_paper_gets_spanish_lessons_by_default(client, oauth, settings, factory):
    sign_in(client, oauth, "a@example.org")
    token = csrf_of(client, "/add")
    client.post(
        "/add/upload",
        data={"csrf_token": token, "basis": "owner", "confirm": "yes"},
        files={"file": ("es.pdf", ES_PDF, "application/pdf")},
    )
    run_worker(settings, factory)
    with factory() as s:
        paper = s.scalars(select(Paper).order_by(Paper.id.desc())).first()
        assert paper.source_language == "es"
        pid = paper.id
        for kind in ("slides", "flashcards", "quiz"):
            assert store.available_languages(s, pid, kind) == ["en", "es"]
        assert ingest.effective_language(s.scalars(select(User)).first(), paper) == "es"
    page = client.get(f"/papers/{pid}/cards").text
    assert 'lang="es"' in page and "[ES] " in page
    assert 'href="?lang=en"' in page  # English is always one click away


def test_making_the_english_cards_again_drops_their_old_translations(
    client, oauth, settings, factory
):
    pid = add_paper(client, oauth, settings, factory)
    set_language(client, "es")
    token = csrf_of(client, f"/papers/{pid}")
    client.post(f"/papers/{pid}/translate", data={"csrf_token": token})
    run_worker(settings, factory)
    with factory() as s:
        assert store.available_languages(s, pid, "flashcards") == ["en", "es"]
        state = core.PaperState()
        state.cards = dict(artifact(factory, pid, "flashcards"))
        store.save_stage(s, s.get(Paper, pid), "cards", state)
        s.commit()
        assert store.available_languages(s, pid, "flashcards") == ["en"]
        assert store.available_languages(s, pid, "quiz") == ["en", "es"]  # only the cards changed
