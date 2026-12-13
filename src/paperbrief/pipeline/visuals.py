"""The illustration library's data contract.

The model never writes HTML, CSS or JavaScript. For each slide it may pick up to two illustrations
from the fixed list below and fill them with short plain text and small numbers. Everything is
checked here, strictly: unknown types are dropped, text is cut to length, numbers are clamped,
icons come from a fixed list. The browser draws each illustration with its own vetted code
(static/js/viz.js) from this data, and sets every piece of text with textContent.

Types:
    flow       steps joined by arrows, a dot travels along them
    scenario   the old way against the new way, both playing out step by step
    chart      bars or a line drawn in from numbers that the paper states
    map        a concept map (made by the server from the paper's memory graph)
    anatomy    one thing with labelled parts that draw in
    simulator  a slider that changes meters, to feel how a setting matters
    timeline   events on a line
    scene      icons that act out an analogy, beat by beat
"""

from __future__ import annotations

import math
import re
from typing import Any

TYPES = ("flow", "scenario", "chart", "map", "anatomy", "simulator", "timeline", "scene")
# What the model may ask for; the concept map comes from the memory graph, not from the model.
MODEL_TYPES = tuple(t for t in TYPES if t != "map")
# Icons the browser can draw (the same names as ICONS in static/js/viz.js).
ICONS = (
    "person", "people", "idea", "book", "document", "gear", "chat", "chart", "database", "lock",
    "search", "check", "cross", "star", "clock", "cloud", "pill", "heart", "network", "megaphone",
    "scale", "coin", "layers", "chip", "question", "pencil", "flask", "target", "eye",
)  # fmt: skip
MAX_VISUALS = 2
LIMITS = {
    "nodes": 6,
    "steps": 4,
    "items": 8,
    "map_nodes": 8,
    "map_links": 10,
    "parts": 6,
    "meters": 3,
    "events": 6,
    "actors": 4,
    "beats": 5,
}


def _text(value: Any, limit: int) -> str:
    if not isinstance(value, str | int | float) or isinstance(value, bool):
        return ""
    text = " ".join(str(value).split())
    if len(text) <= limit:
        return text
    # cut at a word boundary when that keeps most of the text; never leave half a word
    cut = text[:limit]
    space = cut.rfind(" ")
    return (cut[:space] if space >= limit * 0.6 else cut).rstrip(" ,;:-")


def _int(value: Any, low: int, high: int, default: int | None = None) -> int | None:
    if isinstance(value, bool):
        return default
    if isinstance(value, str):
        value = value.strip()
        value = float(value) if re.fullmatch(r"-?\d+(\.\d+)?", value) else None
    if isinstance(value, int | float) and math.isfinite(value):
        return max(low, min(high, int(round(value))))
    return default


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        cleaned = value.strip().replace(",", "").rstrip("%")
        value = float(cleaned) if re.fullmatch(r"-?\d+(\.\d+)?", cleaned) else None
    if isinstance(value, int | float) and math.isfinite(value) and abs(value) <= 1e9:
        return round(float(value), 4)
    return None


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _icon(value: Any) -> str:
    return value if isinstance(value, str) and value in ICONS else ""


def _flow(raw: dict[str, Any]) -> dict[str, Any] | None:
    nodes = []
    for n in _list(raw.get("nodes")):
        n = n if isinstance(n, dict) else {"label": n}
        label = _text(n.get("label"), 28)
        if label:
            nodes.append(
                {
                    "label": label,
                    "detail": _text(n.get("detail"), 140),
                    "icon": _icon(n.get("icon")),
                }
            )
    if len(nodes) < 2:
        return None
    return {"nodes": nodes[: LIMITS["nodes"]], "loop": bool(raw.get("loop"))}


def _side(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    steps = [s for s in (_text(x, 44) for x in _list(raw.get("steps"))) if s][: LIMITS["steps"]]
    if len(steps) < 2:
        return None
    problem = _int(raw.get("problem_at"), 0, len(steps) - 1)
    return {
        "label": _text(raw.get("label"), 32),
        "steps": steps,
        "outcome": _text(raw.get("outcome"), 80),
        "level": _int(raw.get("level"), 0, 100, 50),
        "problem_at": problem,
    }


def _scenario(raw: dict[str, Any]) -> dict[str, Any] | None:
    before, after = _side(raw.get("before")), _side(raw.get("after"))
    if not (before and after):
        return None
    return {"before": before, "after": after, "metric": _text(raw.get("metric"), 40)}


def _chart(raw: dict[str, Any]) -> dict[str, Any] | None:
    items = []
    for it in _list(raw.get("items")):
        if not isinstance(it, dict):
            continue
        label, value = _text(it.get("label"), 30), _number(it.get("value"))
        if label and value is not None:
            items.append({"label": label, "value": value})
    items = items[: LIMITS["items"]]
    shape = raw.get("shape") if raw.get("shape") in ("bars", "line") else "bars"
    if shape == "bars":
        items = [{"label": i["label"], "value": max(0.0, i["value"])} for i in items]
    if len(items) < 2:
        return None
    return {
        "shape": shape,
        "title": _text(raw.get("title"), 70),
        "unit": _text(raw.get("unit"), 12),
        "items": items,
        "highlight": _int(raw.get("highlight"), 0, len(items) - 1),
    }


def _map(raw: dict[str, Any]) -> dict[str, Any] | None:
    nodes = [
        n
        for n in (
            _text(x.get("label") if isinstance(x, dict) else x, 36) for x in _list(raw.get("nodes"))
        )
        if n
    ]
    nodes = nodes[: LIMITS["map_nodes"]]
    if len(nodes) < 3:
        return None
    links, seen = [], set()
    for ln in _list(raw.get("links")):
        if not isinstance(ln, dict):
            continue
        a, b = _int(ln.get("from"), 0, 99), _int(ln.get("to"), 0, 99)
        if a is None or b is None or a == b or a >= len(nodes) or b >= len(nodes):
            continue
        if (a, b) in seen:
            continue
        seen.add((a, b))
        links.append({"from": a, "to": b, "label": _text(ln.get("label"), 26)})
    links = links[: LIMITS["map_links"]]
    return {"nodes": [{"label": n} for n in nodes], "links": links} if links else None


def _anatomy(raw: dict[str, Any]) -> dict[str, Any] | None:
    parts = []
    for p in _list(raw.get("parts")):
        p = p if isinstance(p, dict) else {"label": p}
        label = _text(p.get("label"), 26)
        if label:
            parts.append({"label": label, "note": _text(p.get("note"), 140)})
    center = _text(raw.get("center"), 32)
    if len(parts) < 2 or not center:
        return None
    return {"center": center, "parts": parts[: LIMITS["parts"]]}


def _simulator(raw: dict[str, Any]) -> dict[str, Any] | None:
    knob = raw.get("knob") if isinstance(raw.get("knob"), dict) else {}
    meters = []
    for m in _list(raw.get("meters")):
        if not isinstance(m, dict):
            continue
        label = _text(m.get("label"), 30)
        low, high = _int(m.get("at_low"), 0, 100), _int(m.get("at_high"), 0, 100)
        if label and low is not None and high is not None and low != high:
            meters.append({"label": label, "at_low": low, "at_high": high})
    label = _text(knob.get("label"), 48)
    if not (label and meters):
        return None
    readout = [t for t in (_text(x, 120) for x in _list(raw.get("readout"))) if t][:3]
    return {
        "knob": {
            "label": label,
            "low": _text(knob.get("low"), 24) or "less",
            "high": _text(knob.get("high"), 24) or "more",
        },
        "meters": meters[: LIMITS["meters"]],
        "readout": readout,
    }


def _timeline(raw: dict[str, Any]) -> dict[str, Any] | None:
    events = []
    for e in _list(raw.get("events")):
        if not isinstance(e, dict):
            continue
        label = _text(e.get("label"), 48)
        if label:
            events.append(
                {
                    "when": _text(e.get("when"), 16),
                    "label": label,
                    "detail": _text(e.get("detail"), 140),
                }
            )
    return {"events": events[: LIMITS["events"]]} if len(events) >= 3 else None


def _scene(raw: dict[str, Any]) -> dict[str, Any] | None:
    actors = []
    for a in _list(raw.get("actors")):
        a = a if isinstance(a, dict) else {"label": a}
        label = _text(a.get("label"), 22)
        if label:
            actors.append({"icon": _icon(a.get("icon")) or "person", "label": label})
    actors = actors[: LIMITS["actors"]]
    if len(actors) < 2:
        return None
    beats = []
    for b in _list(raw.get("beats")):
        if not isinstance(b, dict):
            continue
        text = _text(b.get("text"), 140)
        if not text:
            continue
        focus = sorted(
            {
                i
                for i in (_int(x, 0, 99) for x in _list(b.get("focus")))
                if i is not None and i < len(actors)
            }
        )
        arrow = _list(b.get("arrow"))
        pair = [_int(x, 0, 99) for x in arrow[:2]]
        valid = (
            len(pair) == 2
            and all(p is not None and p < len(actors) for p in pair)
            and pair[0] != pair[1]
        )
        beats.append({"text": text, "focus": focus, "arrow": pair if valid else None})
    beats = beats[: LIMITS["beats"]]
    if len(beats) < 2:
        return None
    return {"actors": actors, "beats": beats}


_CLEANERS = {
    "flow": _flow,
    "scenario": _scenario,
    "chart": _chart,
    "map": _map,
    "anatomy": _anatomy,
    "simulator": _simulator,
    "timeline": _timeline,
    "scene": _scene,
}


def clean_visual(raw: Any, allowed: tuple[str, ...] = TYPES) -> dict[str, Any] | None:
    """One illustration, reduced to the known fields for its type, or None if it is unusable."""
    if not isinstance(raw, dict) or raw.get("type") not in allowed:
        return None
    kind = raw["type"]
    body = _CLEANERS[kind](raw)
    if body is None:
        return None
    return {"type": kind, "caption": _text(raw.get("caption"), 140), **body}


def clean_visuals(raw: Any, allowed: tuple[str, ...] = TYPES) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in _list(raw):
        v = clean_visual(item, allowed)
        if v and all(v["type"] != o["type"] for o in out):
            out.append(v)
    return out[:MAX_VISUALS]


# ------------------------------------------------------------ numbers must come from the paper

_NUMBER = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?")


def numbers_in(text: str) -> set[str]:
    """Every number written in the text, without thousands separators ("1,200" becomes "1200")."""
    found = set()
    for m in _NUMBER.finditer(text):
        s = m.group(0).replace(",", "").lstrip("-")
        found.add(s)
        if "." in s:
            found.add(s.rstrip("0").rstrip("."))
    return found


def _forms(value: float) -> set[str]:
    out = {f"{abs(value):g}", f"{abs(value):.1f}", f"{abs(value):.2f}"}
    if float(value).is_integer():
        out.add(str(int(abs(value))))
    return out


def keep_stated_numbers(visual: dict[str, Any], text: str) -> dict[str, Any] | None:
    """A chart may only show numbers that the paper's own text states; others are dropped.

    Returns the chart without the unstated points, or None when fewer than two points remain."""
    if visual.get("type") != "chart":
        return visual
    stated = numbers_in(text)
    items = [i for i in visual["items"] if _forms(i["value"]) & stated]
    if len(items) < 2:
        return None
    hl = visual.get("highlight")
    if hl is not None:
        label = visual["items"][hl]["label"]
        hl = next((n for n, i in enumerate(items) if i["label"] == label), None)
    return {**visual, "items": items, "highlight": hl}


# ------------------------------------------------------------------ plain-text version

SUMMARY_LABEL = {
    "flow": "Steps",
    "scenario": "Old way and new way",
    "chart": "Numbers from the paper",
    "map": "How the ideas connect",
    "anatomy": "The parts",
    "simulator": "Try it",
    "timeline": "In order",
    "scene": "The picture in words",
}


def summary(v: dict[str, Any]) -> list[str]:
    """The illustration in plain sentences: shown without JavaScript and read by screen readers."""
    kind = v["type"]
    if kind == "flow":
        return [
            f"{i}. {n['label']}" + (f": {n['detail']}" if n["detail"] else "")
            for i, n in enumerate(v["nodes"], 1)
        ]
    if kind == "scenario":
        out = []
        for key, name in (("before", "Before"), ("after", "After")):
            s = v[key]
            out.append(
                f"{s['label'] or name}: "
                + " → ".join(s["steps"])
                + (f". {s['outcome']}" if s["outcome"] else "")
            )
        return out
    if kind == "chart":
        unit = v["unit"]
        return [f"{i['label']}: {i['value']:g}{(' ' + unit) if unit else ''}" for i in v["items"]]
    if kind == "map":
        names = [n["label"] for n in v["nodes"]]
        return [
            f"{names[ln['from']]} → {names[ln['to']]}"
            + (f" ({ln['label']})" if ln["label"] else "")
            for ln in v["links"]
        ]
    if kind == "anatomy":
        return [
            f"{v['center']}: {p['label']}" + (f" — {p['note']}" if p["note"] else "")
            for p in v["parts"]
        ]
    if kind == "simulator":
        low, high = v["knob"]["low"], v["knob"]["high"]
        return (
            [f"{v['knob']['label']} ({low} to {high})"]
            + [f"{m['label']}: {m['at_low']} to {m['at_high']} out of 100" for m in v["meters"]]
            + list(v["readout"])
        )
    if kind == "timeline":
        return [f"{e['when']}: {e['label']}".strip(": ") for e in v["events"]]
    if kind == "scene":
        return [b["text"] for b in v["beats"]]
    return []
