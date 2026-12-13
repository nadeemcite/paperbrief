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
