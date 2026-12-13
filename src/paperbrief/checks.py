"""Release checks that can run on the CLI's output folders: G1 quotes, G10 secrets, G11 dry run."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from paperbrief.pipeline import quotes

SECRET_PATTERNS = {
    "private key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "bearer token": re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{20,}"),
    "api key": re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{20,}"),
    "google secret": re.compile(r"\bGOCSPX-[A-Za-z0-9_-]{10,}"),
    "database password": re.compile(r"\b(?:postgres(?:ql)?(?:\+\w+)?)://[^\s:@/]+:[^\s@/]+@"),
}


@dataclass
class CheckReport:
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def scan_secrets(text: str, known: list[str] | None = None) -> list[str]:
    """Names of the kinds of secret found in `text`. Never returns the secret itself."""
    found = [name for name, pat in SECRET_PATTERNS.items() if pat.search(text)]
    for value in known or []:
        if value and len(value) >= 8 and value in text:
            found.append("a configured secret")
    return found


def check_quotes(state: dict) -> tuple[int, list[str]]:
    """G1: every stored quote must still be found, verbatim, at its recorded place."""
    pages_list = state.get("pages_en") or state.get("pages") or []
    pages = {i + 1: p for i, p in enumerate(pages_list)}
    mem = state.get("memory") or {}
    problems: list[str] = []
    checked = 0
    for kind, items in (
        ("concept", mem.get("concepts", [])),
        ("relation", mem.get("relations", [])),
    ):
        for item in items:
            q = item.get("quote") or {}
            checked += 1
            label = item.get("name") or f"{item.get('source')}->{item.get('target')}"
            page = pages.get(q.get("page_no"), "")
            if page[q.get("start", 0) : q.get("end", 0)] != q.get("text") or not quotes.find_quote(
                page, q.get("text", "")
            ):
                problems.append(f"G1: the quote for {kind} '{label}' is not in the paper text")
    deck = state.get("slides") or {}
    for slide in deck.get("slides", []):
        for q in slide.get("quotes", []):
            checked += 1
            page = pages.get(q.get("page"), "")
            if not quotes.find_quote(page, q.get("text", "")):
                problems.append(f"G1: a quote on slide {slide.get('id')} is not in the paper text")
    return checked, problems


def check_folder(folder: Path, known_secrets: list[str] | None = None) -> CheckReport:
    report = CheckReport()
    state_file = folder / "state.json"
    if not state_file.exists():
        report.problems.append("state.json is missing")
        return report
    state = json.loads(state_file.read_text(encoding="utf-8"))
    checked, problems = check_quotes(state)
    report.problems += problems
    report.notes.append(f"G1: {checked} quotes checked")
    for f in sorted(folder.iterdir()):
        if f.is_file():
            hits = scan_secrets(f.read_text(encoding="utf-8", errors="replace"), known_secrets)
            for hit in hits:
                report.problems.append(f"G10: {f.name} contains {hit}")
    report.notes.append("G10: secrets scan done")
    progress = json.loads((folder / "progress.json").read_text(encoding="utf-8"))
    if progress.get("dry_run"):
        usage = json.loads((folder / "usage.json").read_text(encoding="utf-8"))
        calls = int(usage.get("calls", 0))
        if calls > 1:
            report.problems.append(f"G11: a dry run made {calls} model calls (the limit is 1)")
        report.notes.append(f"G11: dry run made {calls} model call(s)")
    return report
