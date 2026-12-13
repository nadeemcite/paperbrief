"""Phase 3: the explainer slides (story arc, grounding, rendering, escaping, resume, privacy)."""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from sqlalchemy import select

from conftest import csrf_of, make_settings, new_client, sign_in
from fakes import EN_SECTIONS, FakeLLM, paper_pdf
from paperbrief import checks, ingest, store
from paperbrief.models import Artifact, Job, Paper, PaperPage
from paperbrief.pipeline import core, slides
from paperbrief.pipeline.outline import ARC
from paperbrief.worker import MAX_ATTEMPTS, Worker

EN_PDF = paper_pdf("Gentle Tuning of Large Models", EN_SECTIONS)
STATIC = Path(__file__).resolve().parent.parent / "src" / "paperbrief" / "static"


@pytest.fixture
def settings(tmp_path):
    return make_settings(PAPERBRIEF_UPLOAD_DIR=str(tmp_path / "uploads"))


def run_worker(settings, factory, llm=None) -> int:
    return Worker(settings, factory, llm_factory=lambda: llm or FakeLLM()).run_until_empty()


def add_paper(client, oauth, settings, factory, email="a@example.org", llm=None) -> int:
    """Sign in, upload the sample PDF, run the whole pipeline, and return the paper id."""
    sign_in(client, oauth, email)
    token = csrf_of(client, "/add")
    r = client.post(
        "/add/upload",
        data={"csrf_token": token, "basis": "owner", "confirm": "yes"},
        files={"file": ("paper.pdf", EN_PDF, "application/pdf")},
    )
    assert r.status_code == 303
    run_worker(settings, factory, llm)
    with factory() as s:
        return s.scalars(select(Paper).order_by(Paper.id.desc())).first().id


class Tags(HTMLParser):
    """Every real tag on a page, so tests can tell markup from text that merely looks like it."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.tags: list[tuple[str, dict]] = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def names(self) -> set[str]:
        return {t for t, _ in self.tags}

    def attrs(self) -> set[str]:
        return {a for _, attrs in self.tags for a in attrs}


def deck_of(factory, paper_id) -> dict:
    with factory() as s:
        art = store.slides_artifact(s, paper_id)
        assert art is not None
        return art.content


# ------------------------------------------------------------------------------- the arc


def test_deck_follows_the_story_arc_in_order(client, oauth, settings, factory):
    pid = add_paper(client, oauth, settings, factory)
    deck = deck_of(factory, pid)
    assert slides.arc_order_ok(deck)
    parts = []
    for s in deck["slides"][1:-1]:
        if not parts or parts[-1] != s["part"]:
            parts.append(s["part"])
    assert parts == ["problem", "background", "before", "story", "technique"] == list(ARC)
    assert deck["slides"][0]["kind"] == "title" and deck["slides"][-1]["kind"] == "recap"
    assert [s["id"] for s in deck["slides"]] == list(range(1, len(deck["slides"]) + 1))


def test_a_shuffled_or_incomplete_deck_is_not_accepted():
    def mk(*parts):
        body = [{"kind": "text", "part": p} for p in parts]
        return {"slides": [{"kind": "title"}, *body, {"kind": "recap"}]}

    assert slides.arc_order_ok(mk(*ARC))
    assert not slides.arc_order_ok(mk("background", "problem", "before", "story", "technique"))
    assert not slides.arc_order_ok(mk("problem", "background", "before", "story"))
    assert not slides.arc_order_ok({"slides": [{"kind": "text", "part": "problem"}]})


def test_the_deck_has_every_kind_of_slide_and_illustrations_are_labelled(
    client, oauth, settings, factory
):
    pid = add_paper(client, oauth, settings, factory)
    deck = deck_of(factory, pid)
    assert deck["version"] == slides.SCHEMA_VERSION
    kinds = {s["kind"] for s in deck["slides"]}
    assert {"title", "text", "quote", "recap"} <= kinds
    assert not kinds & {"steps", "compare"}  # the old kinds are only read, never made
    types = {v["type"] for s in deck["slides"] for v in s.get("visuals", [])}
    assert {"flow", "scenario", "anatomy", "simulator", "timeline"} <= types
    assert all(len(s.get("visuals", [])) <= 2 for s in deck["slides"])
    page = client.get(f"/papers/{pid}/slides").text
    assert page.count("data-viz-box") == sum(len(s.get("visuals", [])) for s in deck["slides"])
    # every picture says what it is: made up, or drawn from the paper's own numbers and ideas
    labels = page.count("Illustration") + page.count("From the paper’s")
    assert labels >= page.count("data-viz-box")
    assert 'class="hook"' in page  # the curiosity questions are shown
    # each picture also comes as plain text, for screen readers and for pages without scripts
    assert page.count('class="viz-text"') == page.count("data-viz-box")


def test_slides_use_the_slides_model_and_a_generous_token_budget(client, oauth, settings, factory):
    llm = FakeLLM()
    add_paper(client, oauth, settings, factory, llm=llm)
    calls = [c for c in llm.calls if c["stage"] == "slides"]
    assert len(calls) >= len(ARC)
    assert {c["model"] for c in calls} == {settings.model_slides}
    assert settings.model_slides == "glm-5.4"


def test_dry_run_never_makes_slides():
    assert "slides" not in core.DRY_STAGES
    assert core.STAGES[-3:] == core.LESSON_STAGES and core.LESSON_STAGES[0] == "slides"


# ---------------------------------------------------------------------------- grounding


def test_every_quote_on_a_slide_is_found_word_for_word_in_the_paper(
    client, oauth, settings, factory
):
    pid = add_paper(client, oauth, settings, factory)
    deck = deck_of(factory, pid)
    with factory() as s:
        pages = {p.page_no: p.text for p in s.scalars(select(PaperPage))}
    quotes = slides.quote_texts(deck)
    assert quotes
    for page, text in quotes:
        assert slides.verify_quote(pages, text, page) is not None
    assert all(
        s["status"] in ("grounded", "background", "ungrounded", "title", "recap")
        for s in deck["slides"]
    )
    assert deck["grounding"]["verified"] >= 1 and deck["grounding"]["quotes"] == len(quotes)


def test_claims_with_no_verifiable_quote_go_to_the_unsure_box(client, oauth, settings, factory):
    pid = add_paper(client, oauth, settings, factory, llm=FakeLLM(bad_quotes=True))
    deck = deck_of(factory, pid)
    assert slides.quote_texts(deck) == []  # nothing invented is ever kept as a quote
    content = [s for s in deck["slides"] if s["status"] in ("grounded", "ungrounded", "background")]
    assert content and all(s["status"] != "grounded" for s in content)
    for s in content:
        if s["status"] == "ungrounded":
            assert s["unsure"], "an ungrounded slide must say so in its Unsure box"
        assert s["kind"] != "quote"  # a quote slide without a verified quote is not shown as one
    assert any("No matching quote" in u for s in content for u in s["unsure"])
    page = client.get(f"/papers/{pid}/slides").text
    assert 'class="unsure"' in page and "Not backed by a quote" in page


def test_background_slides_are_labelled_and_need_no_quote(client, oauth, settings, factory):
    pid = add_paper(client, oauth, settings, factory)
    deck = deck_of(factory, pid)
    bg = [s for s in deck["slides"] if s["status"] == "background"]
    assert bg and all(not s["quotes"] for s in bg)
    assert "Background · general knowledge" in client.get(f"/papers/{pid}/slides").text


def test_the_grounding_report_is_stored_with_the_slides(client, oauth, settings, factory):
    pid = add_paper(client, oauth, settings, factory)
    with factory() as s:
        art = store.slides_artifact(s, pid)
        assert art.gate_result == art.content["grounding"]
        assert art.gate_result["content_slides"] >= 5


def test_check_folder_data_covers_slide_quotes():
    state = {
        "pages": ["Gentle Tuning adjusts only a tiny set of parameters, nothing more."],
        "slides": {
            "slides": [
                {"id": 2, "quotes": [{"page": 1, "text": "adjusts only a tiny set of parameters"}]},
                {"id": 3, "quotes": [{"page": 1, "text": "words the paper never wrote at all"}]},
            ]
        },
    }
    checked, problems = checks.check_quotes(state)
    assert checked == 2 and len(problems) == 1 and "slide 3" in problems[0]


# ---------------------------------------------------------------------------- rendering


def test_the_player_page_has_the_hooks_for_keyboard_and_touch_navigation(
    client, oauth, settings, factory
):
    pid = add_paper(client, oauth, settings, factory)
    page = client.get(f"/papers/{pid}/slides").text
    total = len(deck_of(factory, pid)["slides"])
    assert f'data-total="{total}"' in page and page.count("data-slide ") == total
    for hook in (
        "data-prev",
        "data-next",
        "data-stage",
        "data-progress",
        "data-live",
        'aria-live="polite"',
        'aria-roledescription="slide"',
        'tabindex="0"',
        'id="s1"',
        f'id="s{total}"',
        "/static/js/slides.js",
        "/static/js/viz.js",
    ):
        assert hook in page, hook
    assert page.count("data-sec=") == 5  # the five story parts, as a progress strip
    js = (STATIC / "js" / "slides.js").read_text(encoding="utf-8")
    for needle in (
        "ArrowRight",
        "ArrowLeft",
        "PageDown",
        "Home",
        "End",
        "touchstart",
        "touchend",
        "hashchange",
        "aria-hidden",
        "prefers-reduced-motion",
        "scrollTo",  # every slide change starts at the top
        "scrollTop",
    ):
        assert needle in js, needle
    assert "innerHTML" not in js and "eval(" not in js and "document.write" not in js
    assert client.get("/static/js/slides.js").status_code == 200


def test_slide_pages_follow_the_content_security_policy(client, oauth, settings, factory):
    pid = add_paper(client, oauth, settings, factory)
    page = client.get(f"/papers/{pid}/slides").text
    assert ' style="' not in page
    tags = Tags(page)
    assert not {a for a in tags.attrs() if a.startswith("on")}  # no inline event handlers
    scripts = [a for t, a in tags.tags if t == "script"]
    assert scripts and all(a.get("src") for a in scripts)  # only external scripts
    csp = client.get(f"/papers/{pid}/slides").headers.get("content-security-policy", "")
    assert "'unsafe-inline'" not in csp


def test_the_stylesheet_matches_the_styleguide_tokens():
    css = (STATIC / "css" / "app.css").read_text(encoding="utf-8")
    for needle in (
        ".player",
        ".slide",
        ".qcard",
        ".unsure",
        ".viz-box",
        ".slide-viz",
        ".hook",
        ".proof",
        "env(safe-area-inset-left)",
        "--primary",
        "--t-slow",
        "@keyframes highlight-sweep",
        "prefers-reduced-motion",
        "max-width: 720px",
    ):
        assert needle in css, needle


def malicious_deck() -> dict:
    evil = "<script>alert(1)</script>\"><img src=x onerror=alert(2)>'-alert(3)-'"
    base = {
        "background": False,
        "bullets": [],
        "example": "",
        "hook": "",
        "visuals": [],
        "quotes": [],
        "unsure": [],
    }
    flow = {
        "type": "flow",
        "caption": evil,
        "nodes": [
            {"label": evil, "detail": evil, "icon": evil},
            {"label": "b", "detail": evil},
        ],
    }
    scenario = {
        "type": "scenario",
        "caption": evil,
        "before": {"label": evil, "steps": [evil, evil], "outcome": evil, "level": 10},
        "after": {"label": evil, "steps": [evil, evil], "outcome": evil, "level": 90},
        "metric": evil,
    }
    deck = {
        "version": 2,
        "title": evil,
        "one_line": evil,
        "translated": True,
        "grounding": {"content_slides": 3, "grounded": 1, "background": 0, "ungrounded": 2},
        "slides": [
            {
                **base,
                "id": 1,
                "kind": "title",
                "part": None,
                "status": "title",
                "heading": evil,
                "body": evil,
            },
            {
                **base,
                "id": 2,
                "kind": "text",
                "part": "technique",
                "status": "grounded",
                "heading": evil,
                "hook": evil,
                "body": evil,
                "example": evil,
                "visuals": [flow, scenario],
                "quotes": [{"claim": evil, "text": evil, "page": 3, "translated": True}],
                "unsure": [evil],
            },
            {
                **base,
                "id": 3,
                "kind": "quote",
                "part": "before",
                "status": "ungrounded",
                "heading": "h",
                "body": "b",
                "bullets": [evil],
                "quotes": [{"claim": evil, "text": evil, "page": 1, "translated": False}],
                "unsure": [evil],
            },
            {
                **base,
                "id": 4,
                "kind": "recap",
                "part": None,
                "status": "recap",
                "heading": evil,
                "bullets": [evil],
            },
        ],
    }
    return deck


def test_everything_from_the_paper_is_escaped(client, oauth, settings, factory):
    pid = add_paper(client, oauth, settings, factory)
    with factory() as s:
        art = store.slides_artifact(s, pid)
        art.content = malicious_deck()
        s.commit()
    page = client.get(f"/papers/{pid}/slides").text
    assert "<script>alert" not in page and "<img src=x" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    # the picture data sits in a single-quoted attribute: it must not be able to close it
    spec = re.search(r"data-spec='([^']*)'", page)
    assert spec and "<" not in spec.group(1) and ">" not in spec.group(1)
    assert page.count("data-spec='") == 2
    tags = Tags(page)
    assert "img" not in tags.names()  # the pretend image tag stayed text
    assert not {a for a in tags.attrs() if a.startswith("on")} and "style" not in tags.attrs()
    assert all(a.get("src") for t, a in tags.tags if t == "script")


def test_slides_not_made_yet_gives_a_friendly_page(client, oauth, settings, factory):
    sign_in(client, oauth, "a@example.org")
    token = csrf_of(client, "/add")
    client.post(
        "/add/upload",
        data={"csrf_token": token, "basis": "owner", "confirm": "yes"},
        files={"file": ("p.pdf", EN_PDF, "application/pdf")},
    )
    with factory() as s:
        pid = s.scalars(select(Paper)).first().id
    r = client.get(f"/papers/{pid}/slides")
    assert r.status_code == 200 and "still being read" in r.text
    assert "data-player" not in r.text  # no player until there are slides


def test_the_paper_page_links_to_the_slides_cards_and_quiz(client, oauth, settings, factory):
    pid = add_paper(client, oauth, settings, factory)
    page = client.get(f"/papers/{pid}").text
    assert f'href="/papers/{pid}/slides"' in page and "Play the slides" in page
    assert "Coming in the next update" not in page
    assert f'href="/papers/{pid}/cards"' in page and f'href="/papers/{pid}/quiz"' in page


# ---------------------------------------------------------------------------- privacy


def test_slides_are_private_to_the_person_who_added_the_paper(
    client, oauth, app, settings, factory
):
    pid = add_paper(client, oauth, settings, factory, email="a@example.org")
    other = new_client(app)
    anon = other.get(f"/papers/{pid}/slides")
    assert anon.status_code in (303, 401, 403)
    sign_in(other, oauth, "b@example.org")
    assert other.get(f"/papers/{pid}/slides").status_code == 404
    token = csrf_of(other, "/library")
    assert other.post(f"/papers/{pid}/slides/retry", data={"csrf_token": token}).status_code == 404
    assert "Gentle" not in other.get("/library").text


def test_my_status_shows_the_slides_step_for_my_papers_only(client, oauth, app, settings, factory):
    pid = add_paper(client, oauth, settings, factory, email="a@example.org")
    mine = client.get("/me/status").text
    assert "Make the story slides" in mine and f'href="/papers/{pid}/slides"' in mine
    other = new_client(app)
    sign_in(other, oauth, "b@example.org")
    theirs = other.get("/me/status").text
    assert "Make the story slides" not in theirs and f"/papers/{pid}" not in theirs
    data = other.get("/me/jobs.json").json()
    assert data["jobs"] == []


def test_the_step_list_ends_with_the_slides_step():
    assert ("slides", "Make the story slides") in ingest.STEP_LABELS
    assert [k for k, _ in ingest.STEP_LABELS if k != "fetch"] == [s for s in core.STAGES]


# ---------------------------------------------------------------- failure, resume, backfill


def test_a_slides_failure_retries_only_the_slides_and_keeps_the_paper(
    client, oauth, settings, factory
):
    llm = FakeLLM(fail_stage="slides")
    pid = add_paper(client, oauth, settings, factory, llm=llm)
    with factory() as s:
        job = s.scalars(select(Job)).first()
        paper = s.get(Paper, pid)
        assert paper.extract_status == "ready"  # the paper is never lost for a slides failure
        assert job.status == "failed" and job.attempts == MAX_ATTEMPTS
        assert "memory" in job.stages_done and "slides" not in job.stages_done
        assert "ask for them again" in job.error and "allowance was returned" not in job.error
        assert store.slides_artifact(s, pid) is None
    # nothing before the slides was repeated while retrying
    assert {c["stage"] for c in llm.calls} - {
        "slides",
        "outline",
        "memory",
        "translate",
        "cards",
        "quiz",
        "quiz_check",
    } == set()
    assert sum(1 for c in llm.calls if c["stage"] == "outline") == 1
    assert sum(1 for c in llm.calls if c["stage"] == "memory") >= 1
    assert client.get(f"/papers/{pid}").status_code == 200
    assert "Make the slides" in client.get(f"/papers/{pid}").text


def test_asking_again_makes_the_slides_without_repeating_earlier_stages(
    client, oauth, settings, factory
):
    pid = add_paper(client, oauth, settings, factory, llm=FakeLLM(fail_stage="slides"))
    token = csrf_of(client, f"/papers/{pid}")
    r = client.post(f"/papers/{pid}/slides/retry", data={"csrf_token": token})
    assert r.status_code == 303 and r.headers["location"] == f"/papers/{pid}"
    llm = FakeLLM()
    assert run_worker(settings, factory, llm) == 1
    assert {c["stage"] for c in llm.calls} == {"slides"}
    assert slides.arc_order_ok(deck_of(factory, pid))
    with factory() as s:
        newest = s.scalars(select(Job).order_by(Job.id.desc())).first()
        assert newest.kind == "lessons" and newest.status == "done"
        assert newest.counts_toward_limit is False  # asking again costs no allowance
    assert "Play the slides" in client.get(f"/papers/{pid}").text


def test_retry_needs_a_csrf_token(client, oauth, settings, factory):
    pid = add_paper(client, oauth, settings, factory, llm=FakeLLM(fail_stage="slides"))
    r = client.post(f"/papers/{pid}/slides/retry", data={"csrf_token": "wrong"})
    assert r.status_code == 403


def test_backfill_queues_slides_for_ready_papers_once(client, oauth, settings, factory):
    pid = add_paper(client, oauth, settings, factory)
    with factory() as s:
        s.delete(store.slides_artifact(s, pid))
        s.commit()
    w = Worker(settings, factory, llm_factory=lambda: FakeLLM())
    assert w.enqueue_missing_slides() == 1
    assert w.enqueue_missing_slides() == 0  # one already waiting
    llm = FakeLLM()
    assert Worker(settings, factory, llm_factory=lambda: llm).run_until_empty() == 1
    assert {c["stage"] for c in llm.calls} == {"slides"}
    assert w.enqueue_missing_slides() == 0  # slides exist now
    assert slides.arc_order_ok(deck_of(factory, pid))


def test_backfill_gives_up_after_two_failed_jobs_unless_asked(client, oauth, settings, factory):
    pid = add_paper(client, oauth, settings, factory, llm=FakeLLM(fail_stage="slides"))
    w = Worker(settings, factory, llm_factory=lambda: FakeLLM(fail_stage="slides"))
    assert w.enqueue_missing_slides() == 1  # the second automatic try
    w.run_until_empty()
    assert w.enqueue_missing_slides() == 0  # two failures: stop trying on its own
    assert w.enqueue_missing_slides(force_paper=pid) == 1


def test_a_failure_before_the_paper_is_read_still_fails_the_paper_and_refunds(
    client, oauth, settings, factory
):
    pid = add_paper(client, oauth, settings, factory, llm=FakeLLM(fail_stage="outline"))
    with factory() as s:
        assert s.get(Paper, pid).extract_status == "failed"
        job = s.scalars(select(Job)).first()
        assert job.refunded and "allowance was returned" in job.error


def test_sample_slides_are_made_for_papers_without_an_owner(settings, factory, db):
    paper = Paper(title="S", is_sample=True, source_kind="sample", extract_status="ready")
    db.add(paper)
    db.commit()
    w = Worker(settings, factory, llm_factory=lambda: FakeLLM())
    assert w.enqueue_missing_slides() == 1
    job = db.scalars(select(Job)).first()
    assert job.user_id is None and job.kind == "lessons" and job.counts_toward_limit is False
    assert db.scalars(select(Artifact)).first() is None


# ------------------------------------------------------------ stylesheet collisions (no browser)


def _css_rules(css: str) -> list[tuple[list[str], str]]:
    """(selectors, declarations) for every innermost rule, ignoring comments and @media wrappers."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    return [
        ([s.strip() for s in sel.split(",")], body)
        for sel, body in re.findall(r"([^{}@]+)\{([^{}]*)\}", css)
    ]


def test_landing_page_card_styles_cannot_leak_into_the_player():
    # The first player shipped piled up because the landing hero's `.slide { position: absolute }`
    # also matched the player's slides. Anything that targets the bare `.slide` class (or its
    # `.slide-N` / `small` / `h3` helpers) must stay inside `.stack`, the hero's own wrapper.
    css = (STATIC / "css" / "app.css").read_text()
    hero_only = re.compile(r"^\.slide(?:-\d)?(?:\s+(?:small|h3))?$")
    for selectors, body in _css_rules(css):
        for sel in selectors:
            if hero_only.match(sel):
                assert not re.search(r"position:\s*(absolute|fixed)|\binset\s*:", body), sel
                assert "transform" not in body or sel == ".slide", sel
                assert "animation" not in body, sel
    assert re.search(r"\.stack\s+\.slide\s*\{", css), "the hero cards should be scoped to .stack"


def test_the_player_has_the_css_that_shows_one_slide_at_a_time():
    css = (STATIC / "css" / "app.css").read_text()
    rules: dict[str, str] = {}
    for sels, body in _css_rules(css):
        for sel in sels:
            rules[sel] = rules.get(sel, "") + body
    stage = rules[".player[data-ready] .stage"]
    assert "display: grid" in stage
    slide = rules[".player[data-ready] .slide"]
    assert "grid-area: 1 / 1" in slide and "visibility: hidden" in slide and "opacity: 0" in slide
    assert "visibility: visible" in rules[".player[data-ready] .slide.is-active"]
    # a wide child can never stretch the page sideways
    assert "minmax(0, 1fr)" in rules[".player"]


def test_the_deck_page_loads_its_script_and_style_from_allowed_static_paths(
    client, oauth, settings, factory
):
    pid = add_paper(client, oauth, settings, factory)
    r = client.get(f"/papers/{pid}/slides")
    page = Tags(r.text)
    srcs = [a["src"] for t, a in page.tags if t == "script" and "src" in a]
    sheets = [a["href"] for t, a in page.tags if t == "link" and a.get("rel") == "stylesheet"]
    assert any(s.startswith("/static/js/slides.js") for s in srcs)
    assert any(h.startswith("/static/css/app.css") for h in sheets)
    # the URL changes when the files do, so an old cached copy is never served after a deploy
    for ref in srcs + sheets:
        if ref.startswith("/static/") and "?v=" in ref:
            assert re.search(r"\?v=[\d.]+-[0-9a-f]{10}$", ref), ref
    assert "script-src 'self'" in r.headers["content-security-policy"]
    assert "style-src 'self'" in r.headers["content-security-policy"]
    for path in [s.split("?")[0] for s in srcs + sheets]:
        got = client.get(path)
        assert got.status_code == 200 and len(got.content) > 100, path
