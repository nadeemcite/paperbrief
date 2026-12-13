"""The slide player in a real browser (Chromium via Playwright).

This exists because the first player shipped with string-matching tests only, and the landing
page's old `.slide { position: absolute }` rule leaked into it: every slide piled on top of the
others. The checks here are about what a person sees, so they run a real page.

They skip themselves when Playwright or its Chromium is not installed
(`pip install playwright && playwright install chromium`).
"""

from __future__ import annotations

import re
import socket
import threading
import time
from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api")
import uvicorn  # noqa: E402
from playwright.sync_api import Error as PlaywrightError  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

from conftest import csrf_of, make_settings, sign_in  # noqa: E402
from fakes import EN_SECTIONS, paper_pdf  # noqa: E402
from paperbrief.models import LibraryItem, Paper, User  # noqa: E402
from test_slides import run_worker  # noqa: E402

STATIC = Path(__file__).resolve().parent.parent / "src" / "paperbrief" / "static"
EMAIL = "reader@example.org"

VIEWPORTS = {"desktop": {"width": 1280, "height": 800}, "mobile": {"width": 390, "height": 844}}

# What a person can see of each slide, from the browser's own computed styles.
VISIBLE_SLIDES = """() => [...document.querySelectorAll('[data-slide]')].filter(s => {
  const c = getComputedStyle(s);
  return c.display !== 'none' && c.visibility !== 'hidden' && parseFloat(c.opacity) > 0.01;
}).length"""


@pytest.fixture
def settings(tmp_path):
    return make_settings(
        PAPERBRIEF_UPLOAD_DIR=str(tmp_path / "uploads"),
        PAPERBRIEF_DEV_LOGIN="1",
        PAPERBRIEF_COOKIE_SECURE="0",
    )


@pytest.fixture
def live(app, settings, engine, factory, oauth, client):
    """A real server on localhost with one finished deck, and a signed-in-able dev user."""
    sign_in(client, oauth, "owner@example.org")
    token = csrf_of(client, "/add")
    pdf = paper_pdf("Gentle Tuning of Large Models", EN_SECTIONS)
    r = client.post(
        "/add/upload",
        data={"csrf_token": token, "basis": "owner", "confirm": "yes"},
        files={"file": ("paper.pdf", pdf, "application/pdf")},
    )
    assert r.status_code == 303
    run_worker(settings, factory)
    with factory() as s:
        paper_id = s.query(Paper).filter(Paper.owner_user_id.is_not(None)).one().id

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started, "the test server did not start"
    yield {"base": f"http://127.0.0.1:{port}", "paper_id": paper_id, "factory": factory}
    server.should_exit = True
    thread.join(timeout=5)


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except PlaywrightError as exc:  # Chromium is not installed here
            pytest.skip(f"no Chromium for Playwright: {str(exc).splitlines()[0]}")
        yield b
        b.close()


def open_deck(browser, live, viewport, javascript=True):
    """Sign in through the dev login, give that user the paper, and open its deck."""
    ctx = browser.new_context(viewport=viewport, java_script_enabled=javascript)
    page = ctx.new_page()
    problems: list[str] = []
    page.on(
        "console", lambda m: problems.append(m.text) if m.type in ("error", "warning") else None
    )
    page.on("pageerror", lambda e: problems.append(str(e)))
    # The login page is a normal form, so it works with scripts on or off.
    page.goto(live["base"] + "/login")
    page.fill("form[action='/dev-login'] input[name=email]", EMAIL)
    page.click("form[action='/dev-login'] button")
    with live["factory"]() as s:
        user = s.query(User).filter(User.email == EMAIL).one()
        s.add(LibraryItem(user_id=user.id, paper_id=live["paper_id"]))
        s.commit()
    page.goto(f"{live['base']}/papers/{live['paper_id']}/slides")
    page.wait_for_load_state("load")
    return ctx, page, problems


@pytest.mark.parametrize("device", ["desktop", "mobile"])
def test_one_slide_shows_at_a_time_and_navigation_works(browser, live, device):
    ctx, page, problems = open_deck(browser, live, VIEWPORTS[device])
    try:
        page.wait_for_selector("[data-player][data-ready]")
        page.wait_for_timeout(700)  # let the page's own rise-in animation finish before measuring
        total = page.locator("[data-slide]").count()
        assert total >= 5

        # Slide 1: exactly one slide is visible, and nothing is positioned over the others.
        assert page.evaluate(VISIBLE_SLIDES) == 1
        positions = page.evaluate(
            "() => [...document.querySelectorAll('[data-slide]')]"
            ".map(s => getComputedStyle(s).position)"
        )
        assert "absolute" not in positions and "fixed" not in positions
        assert page.evaluate("window.scrollY") == 0, "the page jumped away from the top"
        # The stage and the buttons below it are on screen together, and the page is not wider
        # than the window.
        bar = page.locator(".player-bar").bounding_box()
        assert bar and bar["y"] + bar["height"] <= VIEWPORTS[device]["height"] + 1
        assert page.evaluate(
            "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
        )
        active = page.locator(".slide.is-active").bounding_box()
        stage = page.locator("[data-stage]").bounding_box()
        assert active and stage
        assert (
            stage["x"] - 1 <= active["x"]
            and active["x"] + active["width"] <= stage["x"] + stage["width"] + 1
        )

        # The bar's own Next/Back drive the player: Back is off on slide 1, and not Next.
        assert page.locator(".player-bar [data-prev]").is_disabled()
        assert not page.locator(".player-bar [data-next]").is_disabled()

        # Forward with the button: one slide, the counter moves, and the change is animated
        # (partway through the cross-fade the new slide is neither hidden nor fully shown).
        page.click(".player-bar [data-next]")
        page.wait_for_timeout(60)
        fading = page.evaluate(
            "parseFloat(getComputedStyle(document.querySelectorAll('[data-slide]')[1]).opacity)"
        )
        assert 0 < fading < 1, f"expected a cross-fade in progress, opacity was {fading}"
        page.wait_for_timeout(700)
        assert page.evaluate(VISIBLE_SLIDES) == 1
        assert page.locator("[data-count]").inner_text() == f"2 / {total}"

        # Keyboard: a middle slide, then the recap at the end.
        page.keyboard.press("ArrowRight")
        page.wait_for_timeout(700)
        assert page.locator("[data-count]").inner_text() == f"3 / {total}"
        assert page.evaluate(VISIBLE_SLIDES) == 1
        page.keyboard.press("End")
        page.wait_for_timeout(700)
        assert page.evaluate(VISIBLE_SLIDES) == 1
        assert page.locator("[data-count]").inner_text() == f"{total} / {total}"
        assert "recap" in page.locator(".slide.is-active").inner_text().lower()
        assert page.locator(".player-bar [data-next]").is_disabled()
        page.keyboard.press("ArrowLeft")
        page.wait_for_timeout(700)
        assert page.locator("[data-count]").inner_text() == f"{total - 1} / {total}"

        assert problems == [], problems
    finally:
        ctx.close()


def test_a_shared_slide_link_opens_that_slide_without_scrolling_away(browser, live):
    ctx, page, problems = open_deck(browser, live, VIEWPORTS["desktop"])
    try:
        url = f"{live['base']}/papers/{live['paper_id']}/slides#s3"
        page.goto(url)
        page.wait_for_selector("[data-player][data-ready]")
        page.wait_for_timeout(400)
        assert page.evaluate(VISIBLE_SLIDES) == 1
        assert re.match(r"3 / \d+$", page.locator("[data-count]").inner_text())
        assert page.evaluate("window.scrollY") == 0
        assert problems == [], problems
    finally:
        ctx.close()


def test_without_javascript_the_slides_read_as_a_page_not_a_pile(browser, live):
    ctx, page, _ = open_deck(browser, live, VIEWPORTS["desktop"], javascript=False)
    try:
        boxes = page.evaluate(
            """() => [...document.querySelectorAll('[data-slide]')].map(s => {
                 const r = s.getBoundingClientRect();
                 return {top: r.top + scrollY, bottom: r.bottom + scrollY, height: r.height};
               })"""
        )
        assert len(boxes) >= 5
        assert all(b["height"] > 20 for b in boxes)
        for before, after in zip(boxes, boxes[1:], strict=False):
            assert after["top"] >= before["bottom"] - 1, "slides overlap each other"
        assert (
            page.evaluate("document.querySelector('[data-player]').hasAttribute('data-ready')")
            is False
        )
    finally:
        ctx.close()


# ---------------------------------------------------------------- the redesign (Phase 3 rework)

OVERFLOW = """() => [...document.querySelectorAll('[data-slide]')].map(s => ({
  n: s.dataset.index, kind: s.dataset.kind, over: s.scrollHeight - s.clientHeight}))"""


def slide_of(page, viz_type):
    """The 1-based number of the first slide that carries this kind of illustration."""
    n = page.evaluate(
        "(t) => { const f = document.querySelector(`[data-viz='${t}']`);"
        " return f ? Number(f.closest('[data-slide]').dataset.index) + 1 : 0 }",
        viz_type,
    )
    assert n, f"the test deck has no {viz_type} illustration"
    return n


def open_slide(page, live, n):
    page.goto(f"{live['base']}/papers/{live['paper_id']}/slides#s{n}")
    page.wait_for_selector("[data-player][data-ready]")
    page.wait_for_timeout(900)


def test_every_slide_fits_the_desktop_window_without_scrolling(browser, live):
    ctx, page, problems = open_deck(browser, live, VIEWPORTS["desktop"])
    try:
        page.wait_for_selector("[data-player][data-ready]")
        page.wait_for_timeout(900)
        total = page.locator("[data-slide]").count()
        for i in range(total):
            if i:
                page.keyboard.press("ArrowRight")
                page.wait_for_timeout(750)
            m = page.evaluate(
                "() => { const s = document.querySelector('.slide.is-active');"
                " const st = document.querySelector('[data-stage]');"
                " return {over: s.scrollHeight - s.clientHeight, top: s.scrollTop,"
                " stage: st.getBoundingClientRect().bottom, bar: "
                "document.querySelector('.player-bar').getBoundingClientRect().bottom,"
                " inner: innerHeight, y: scrollY} }"
            )
            assert m["over"] <= 1, f"slide {i + 1} is taller than its stage by {m['over']}px"
            assert m["top"] == 0 and m["y"] == 0
            assert m["bar"] <= m["inner"] + 1, "the Back/Next bar fell below the window"
        assert problems == [], problems
    finally:
        ctx.close()


def test_changing_slide_scrolls_back_to_the_top_on_a_phone(browser, live):
    ctx, page, problems = open_deck(browser, live, VIEWPORTS["mobile"])
    try:
        page.wait_for_selector("[data-player][data-ready]")
        page.wait_for_timeout(900)
        n = slide_of(page, "flow")
        open_slide(page, live, n)
        # Scroll the slide itself and the page, then go on: the next slide starts at its top.
        page.evaluate("document.querySelector('.slide.is-active').scrollTop = 400")
        page.evaluate("window.scrollTo(0, 150)")
        page.click(".player-bar [data-next]")
        page.wait_for_timeout(800)
        assert page.evaluate("document.querySelector('.slide.is-active').scrollTop") == 0
        top = page.evaluate("document.querySelector('[data-player]').getBoundingClientRect().top")
        assert top >= -1, "the top of the player is scrolled out of view"
        assert problems == [], problems
    finally:
        ctx.close()


@pytest.mark.parametrize("device", ["desktop", "mobile"])
def test_the_illustrations_are_drawn_and_move(browser, live, device):
    ctx, page, problems = open_deck(browser, live, VIEWPORTS[device])
    try:
        page.wait_for_selector("[data-player][data-ready]")
        page.wait_for_timeout(900)
        kinds = page.evaluate(
            "[...document.querySelectorAll('[data-viz]')].map(f => f.dataset.viz)"
        )
        assert {"flow", "scenario", "simulator"} <= set(kinds), kinds
        # Every figure was built into a drawing, and the plain-text copy is hidden from view.
        assert page.evaluate(
            "[...document.querySelectorAll('[data-viz]')].every(f => f.hasAttribute('data-ready'))"
        )
        n = slide_of(page, "flow")
        open_slide(page, live, n)
        first = page.evaluate("document.querySelector('.slide.is-active svg').innerHTML")
        assert "<g" in first or "<line" in first
        page.wait_for_timeout(1500)
        later = page.evaluate("document.querySelector('.slide.is-active svg').innerHTML")
        assert first != later, "the flow diagram did not animate"
        caption = page.locator(".slide.is-active [data-viz-cap]").first.inner_text()
        assert caption.strip()
        # Pause really stops it, and Play starts it again.
        page.locator(".slide.is-active [data-viz-toggle]").first.click()
        frozen = page.evaluate("document.querySelector('.slide.is-active svg').innerHTML")
        page.wait_for_timeout(900)
        assert frozen == page.evaluate("document.querySelector('.slide.is-active svg').innerHTML")
        # The simulator is drawn on a canvas, and it has pixels on it.
        open_slide(page, live, slide_of(page, "simulator"))
        page.wait_for_timeout(2500)
        inked = page.evaluate(
            "() => { const c = document.querySelector('.slide.is-active canvas');"
            " const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;"
            " let n = 0; for (let i = 3; i < d.length; i += 4) if (d[i] > 0) n++; return n }"
        )
        assert inked > 500, "the canvas is blank"
        assert problems == [], problems
    finally:
        ctx.close()


def test_the_simulator_slider_changes_the_picture_and_the_words(browser, live):
    ctx, page, problems = open_deck(browser, live, VIEWPORTS["desktop"])
    try:
        page.wait_for_selector("[data-player][data-ready]")
        open_slide(page, live, slide_of(page, "simulator"))
        slider = page.locator(".slide.is-active input[type=range]")
        assert slider.count() == 1
        page.wait_for_timeout(4800)  # the demonstration sweep ends and leaves the knob alone
        slider.fill("2")
        page.wait_for_timeout(500)
        low_text = page.locator(".slide.is-active [data-viz-cap]").first.inner_text()
        low_px = page.evaluate("document.querySelector('.slide.is-active canvas').toDataURL()")
        slider.fill("98")
        page.wait_for_timeout(900)
        high_text = page.locator(".slide.is-active [data-viz-cap]").first.inner_text()
        high_px = page.evaluate("document.querySelector('.slide.is-active canvas').toDataURL()")
        assert low_px != high_px, "moving the slider did not change the meters"
        assert low_text != high_text, "moving the slider did not change the sentence"
        assert problems == [], problems
    finally:
        ctx.close()


def test_reduced_motion_shows_the_finished_picture_and_holds_still(browser, live):
    ctx = browser.new_context(viewport=VIEWPORTS["desktop"], reduced_motion="reduce")
    page = ctx.new_page()
    try:
        page.goto(live["base"] + "/login")
        page.fill("form[action='/dev-login'] input[name=email]", EMAIL)
        page.click("form[action='/dev-login'] button")
        with live["factory"]() as s:
            user = s.query(User).filter(User.email == EMAIL).one()
            s.add(LibraryItem(user_id=user.id, paper_id=live["paper_id"]))
            s.commit()
        page.goto(f"{live['base']}/papers/{live['paper_id']}/slides")
        page.wait_for_selector("[data-player][data-ready]")
        open_slide(page, live, slide_of(page, "flow"))
        a = page.evaluate("document.querySelector('.slide.is-active svg').innerHTML")
        page.wait_for_timeout(1500)
        b = page.evaluate("document.querySelector('.slide.is-active svg').innerHTML")
        assert a == b, "an illustration moved although reduced motion is on"
        assert "<line" in a or "<path" in a, "the still picture is empty"
    finally:
        ctx.close()


def test_the_stage_is_one_screen_tall_and_the_site_header_scrolls_away(browser, live):
    ctx, page, problems = open_deck(browser, live, VIEWPORTS["mobile"])
    try:
        page.wait_for_selector("[data-player][data-ready]")
        page.wait_for_timeout(700)
        position = page.evaluate("getComputedStyle(document.querySelector('.header')).position")
        assert position != "sticky", "the site header would cover the top of a slide"
        stage = page.locator("[data-stage]").bounding_box()
        assert stage and stage["height"] >= 420
    finally:
        ctx.close()
