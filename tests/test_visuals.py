"""The slide illustrations: what the model may ask for, what the server keeps, what is drawn."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from paperbrief.pipeline import slides
from paperbrief.pipeline import visuals as viz
from paperbrief.pipeline.memory import ConceptItem, Memory, QuoteRef, RelationItem

STATIC = Path(__file__).resolve().parent.parent / "src" / "paperbrief" / "static"


def flow(**over):
    base = {
        "type": "flow",
        "caption": "c",
        "nodes": [{"label": "One", "detail": "d"}, {"label": "Two", "detail": "d"}],
    }
    return {**base, **over}


# ------------------------------------------------------------------ validation


def test_the_model_can_ask_for_seven_kinds_and_the_map_is_the_servers_own():
    assert set(viz.TYPES) == {
        "flow", "scenario", "chart", "map", "anatomy", "simulator", "timeline", "scene",
    }  # fmt: skip
    assert "map" not in viz.MODEL_TYPES and len(viz.MODEL_TYPES) == 7
    map_raw = {
        "type": "map",
        "nodes": [{"label": "A"}, {"label": "B"}, {"label": "C"}],
        "links": [{"from": 0, "to": 1, "label": "uses"}],
    }
    assert viz.clean_visual(map_raw, viz.MODEL_TYPES) is None
    assert viz.clean_visual(map_raw)["type"] == "map"


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "flow",
        [],
        {"type": "script", "nodes": []},
        {"type": "flow"},
        flow(nodes=[{"label": "only one"}]),
        flow(nodes="nope"),
        {"type": "chart", "items": [{"label": "a", "value": 1}]},
        {"type": "timeline", "events": [{"when": "1", "label": "x"}]},
        {"type": "simulator", "knob": {"label": "k"}, "meters": []},
    ],
)
def test_unusable_illustrations_are_dropped(raw):
    assert viz.clean_visual(raw) is None


def test_text_is_trimmed_and_counts_are_clamped():
    long = "x" * 500
    nodes = [{"label": long, "detail": long, "icon": "idea"} for _ in range(12)]
    v = viz.clean_visual(flow(caption=long, nodes=nodes))
    assert len(v["nodes"]) == viz.LIMITS["nodes"]
    assert len(v["caption"]) <= 140
    assert all(len(n["label"]) <= 28 and len(n["detail"]) <= 140 for n in v["nodes"])
    s = viz.clean_visual(
        {
            "type": "scenario",
            "before": {"label": "a", "steps": ["1", "2", "3", "4", "5", "6"], "level": 900},
            "after": {"label": "b", "steps": ["1", "2"], "level": -5},
        }
    )
    assert len(s["before"]["steps"]) <= viz.LIMITS["steps"]
    assert s["before"]["level"] == 100 and s["after"]["level"] == 0


def test_icons_are_a_fixed_list_and_unknown_names_are_dropped():
    v = viz.clean_visual(
        flow(nodes=[{"label": "a", "icon": "idea"}, {"label": "b", "icon": "<img onerror=x>"}])
    )
    assert v["nodes"][0]["icon"] == "idea"
    assert v["nodes"][1]["icon"] in ("", None)


def test_unknown_fields_never_survive():
    v = viz.clean_visual(flow(onclick="alert(1)", html="<b>x</b>", style="color:red"))
    assert set(v) == {"type", "caption", "nodes", "loop"} or "onclick" not in v
    assert "html" not in v and "style" not in v and "onclick" not in v


def test_at_most_two_pictures_and_never_two_of_a_kind():
    anat = {
        "type": "anatomy",
        "center": "Core",
        "parts": [{"label": "a", "note": "n"}, {"label": "b", "note": "n"}],
    }
    got = viz.clean_visuals([flow(), flow(), anat, flow(caption="third")], viz.MODEL_TYPES)
    assert [v["type"] for v in got] == ["flow", "anatomy"]


def test_a_chart_needs_two_points_and_bars_cannot_go_negative():
    v = viz.clean_visual(
        {
            "type": "chart",
            "shape": "bars",
            "items": [{"label": "a", "value": -4}, {"label": "b", "value": 9}],
        }
    )
    assert v and v["items"][0]["value"] == 0


def test_a_simulator_needs_meters_that_actually_change():
    flat = {
        "type": "simulator",
        "knob": {"label": "k", "low": "lo", "high": "hi"},
        "meters": [{"label": "m", "at_low": 40, "at_high": 40}],
    }
    assert viz.clean_visual(flat) is None
    live = {**flat, "meters": [{"label": "m", "at_low": 10, "at_high": 90}]}
    assert viz.clean_visual(live)["type"] == "simulator"


# ------------------------------------------------------------------ numbers come from the paper

CHART = {
    "type": "chart",
    "shape": "bars",
    "items": [
        {"label": "Full tuning", "value": 100},
        {"label": "Adapters", "value": 10},
        {"label": "Invented", "value": 77},
    ],
}


def test_a_chart_keeps_only_the_numbers_the_paper_states():
    chart = viz.clean_visual(CHART)
    kept = viz.keep_stated_numbers(chart, "Full tuning used 100 units; adapters needed only 10.")
    assert [i["label"] for i in kept["items"]] == ["Full tuning", "Adapters"]


def test_a_chart_with_too_few_stated_numbers_is_dropped():
    assert viz.keep_stated_numbers(viz.clean_visual(CHART), "Only 100 is mentioned.") is None


def test_thousands_separators_and_decimals_match():
    chart = viz.clean_visual(
        {
            "type": "chart",
            "items": [{"label": "a", "value": 1200}, {"label": "b", "value": 0.5}],
        }
    )
    assert viz.keep_stated_numbers(chart, "We saw 1,200 cases and a rate of 0.50.") is not None


def test_only_grounded_slides_keep_a_chart():
    text = "It was 100 against 10."
    quote = [{"claim": "c", "text": "t", "page": 1, "translated": False}]
    cases = (
        ("grounded", quote, False, True),
        ("background", [], True, False),
        ("ungrounded", [], False, False),
    )
    for status, quotes, background, kept in cases:
        s = {
            "kind": "text",
            "heading": "h",
            "body": "b",
            "background": background,
            "quotes": quotes,
            "unsure": [],
            "visuals": [viz.clean_visual(CHART)],
        }
        slides.finish_slide(s, text)
        assert s["status"] == status
        assert any(v["type"] == "chart" for v in s["visuals"]) is kept, status


# ------------------------------------------------------------------ old decks still show


def test_old_decks_are_converted_when_shown_and_left_alone_in_storage():
    old = {
        "version": 1,
        "slides": [
            {
                "id": 1,
                "kind": "steps",
                "heading": "h",
                "body": "b",
                "tokens": ["a", "b"],
                "steps": [
                    {"label": "Freeze", "detail": "Keep it", "highlight": [0]},
                    {"label": "Add", "detail": "Small parts", "highlight": [1]},
                ],
            },
            {
                "id": 2,
                "kind": "compare",
                "heading": "h",
                "body": "b",
                "before": {"label": "Old", "points": ["Slow", "Costly"]},
                "after": {"label": "New", "points": ["Fast", "Cheap"]},
            },
            {"id": 3, "kind": "text", "heading": "h", "body": "b"},
        ],
    }
    snapshot = json.dumps(old, sort_keys=True)
    shown = slides.present(old)
    assert json.dumps(old, sort_keys=True) == snapshot
    kinds = [s["kind"] for s in shown["slides"]]
    assert kinds == ["text", "text", "text"]
    assert [v["type"] for v in shown["slides"][0]["visuals"]] == ["flow"]
    assert [v["type"] for v in shown["slides"][1]["visuals"]] == ["scenario"]
    assert shown["slides"][2]["visuals"] == [] and shown["slides"][2]["hook"] == ""
    assert shown["slides"][0]["visuals"][0]["summary"]  # plain-text version


def test_a_broken_old_slide_is_shown_without_a_picture_rather_than_failing():
    shown = slides.present(
        {"slides": [{"id": 1, "kind": "compare", "before": 3, "after": None, "heading": "h"}]}
    )
    assert shown["slides"][0]["visuals"] == [] and shown["slides"][0]["kind"] == "text"


# ------------------------------------------------------------------ the concept map slide


def _concept(name: str, importance: int = 3) -> ConceptItem:
    q = QuoteRef(page_no=1, start=0, end=5, text=f"{name} is described here.")
    return ConceptItem(name, "method", f"{name} def", importance, [], q)


def _relation(a: str, b: str, rel: str = "builds_on") -> RelationItem:
    q = QuoteRef(page_no=2, start=0, end=5, text=f"{a} {rel} {b}.")
    return RelationItem(a, b, rel, f"{a} and {b}", q)


def test_the_map_slide_comes_from_the_memory_graph_with_its_quotes():
    mem = Memory(
        concepts=[_concept("Adapters"), _concept("Frozen weights"), _concept("Merging")],
        relations=[
            _relation("Adapters", "Frozen weights", "builds_on"),
            _relation("Merging", "Adapters", "uses"),
        ],
    )
    got = slides._map_slide(mem, "technique")
    assert len(got) == 1
    s = got[0]
    assert s["status"] == "grounded" and s["part"] == "technique"
    v = s["visuals"][0]
    assert v["type"] == "map" and len(v["nodes"]) == 3 and len(v["links"]) == 2
    assert {k["label"] for k in v["links"]} == {"builds on", "uses"}
    assert s["quotes"] and all(q["text"] and q["page"] for q in s["quotes"])


def test_a_graph_too_small_to_draw_gives_no_map_slide():
    assert slides._map_slide(Memory(), "technique") == []
    one = Memory(concepts=[_concept("Only")], relations=[])
    assert slides._map_slide(one, "technique") == []


# ------------------------------------------------------------------ the drawing code


def test_the_icon_names_match_between_python_and_the_browser_code():
    js = (STATIC / "js" / "viz.js").read_text(encoding="utf-8")
    block = js.split("var ICONS = {", 1)[1].split("\n  };", 1)[0]
    in_js = set(re.findall(r"^\s{4}([a-z]+):", block, flags=re.M))
    assert in_js == set(viz.ICONS)


def test_the_drawing_code_has_one_builder_for_every_kind_and_no_unsafe_calls():
    js = (STATIC / "js" / "viz.js").read_text(encoding="utf-8")
    for kind in viz.TYPES:
        assert re.search(rf"\b{kind}:\s*build", js), kind
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "eval(", "document.write"):
        assert banned not in js, banned
    assert "new Function" not in js and 'setAttribute("style"' not in js
    assert "prefers-reduced-motion" in js and "requestAnimationFrame" in js
    assert "ResizeObserver" in js  # redrawn when the window changes size


def test_every_kind_has_a_plain_text_version():
    samples = [
        flow(),
        {
            "type": "anatomy",
            "center": "Core",
            "parts": [{"label": "a", "note": "n"}, {"label": "b", "note": "m"}],
        },
        {
            "type": "timeline",
            "events": [{"when": str(i), "label": f"e{i}", "detail": "d"} for i in range(3)],
        },
        CHART,
    ]
    for raw in samples:
        v = viz.clean_visual(raw)
        assert v and viz.summary(v) and all(isinstance(x, str) and x for x in viz.summary(v))
