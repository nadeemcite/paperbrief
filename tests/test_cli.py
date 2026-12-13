"""The DB-free CLI: make, --dry-run, --resume and check."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from conftest import make_settings
from fakes import EN_SECTIONS, ES_SECTIONS, FakeLLM, paper_pdf, write_pdf
from paperbrief import cli
from paperbrief.checks import check_folder, scan_secrets

runner = CliRunner()


@pytest.fixture
def env(tmp_path, monkeypatch):
    fake = FakeLLM()
    monkeypatch.setattr(cli, "get_settings", lambda: make_settings())
    state = {"llm": fake}
    monkeypatch.setattr(cli, "_make_llm", lambda settings: state["llm"])
    pdfs = tmp_path / "pdfs"
    pdfs.mkdir()
    write_pdf(pdfs / "gentle.pdf", paper_pdf("Gentle Tuning of Large Models", EN_SECTIONS))
    return tmp_path, pdfs, state


def test_make_writes_a_result_folder_and_check_passes(env):
    tmp, pdfs, state = env
    out = tmp / "out"
    r = runner.invoke(cli.app, ["make", str(pdfs / "gentle.pdf"), "-o", str(out)])
    assert r.exit_code == 0, r.output
    folder = out / "gentle"
    for name in ("state.json", "outline.json", "concepts.json", "gate.json", "usage.json", "DONE"):
        assert (folder / name).exists(), name
    outline = json.loads((folder / "outline.json").read_text())
    assert [p["part"] for p in outline["arc"]] == [
        "problem",
        "background",
        "before",
        "story",
        "technique",
    ]
    gate = json.loads((folder / "gate.json").read_text())
    assert gate["checked"] > 0 and gate["passed"] == gate["checked"]
    r = runner.invoke(cli.app, ["check", str(folder)])
    assert r.exit_code == 0, r.output
    assert "G1:" in r.output and "G10:" in r.output


def test_make_accepts_a_folder(env):
    tmp, pdfs, _ = env
    write_pdf(pdfs / "second.pdf", paper_pdf("Another Paper", EN_SECTIONS))
    out = tmp / "out"
    r = runner.invoke(cli.app, ["make", str(pdfs), "-o", str(out)])
    assert r.exit_code == 0, r.output
    assert (out / "gentle" / "DONE").exists() and (out / "second" / "DONE").exists()


def test_dry_run_makes_at_most_one_model_call_and_skips_the_graph(env):
    tmp, pdfs, state = env
    out = tmp / "out"
    r = runner.invoke(cli.app, ["make", str(pdfs / "gentle.pdf"), "-o", str(out), "--dry-run"])
    assert r.exit_code == 0, r.output
    assert len(state["llm"].calls) == 1
    folder = out / "gentle"
    assert (folder / "DRY_RUN").exists() and not (folder / "concepts.json").exists()
    assert json.loads((folder / "usage.json").read_text())["calls"] == 1
    assert runner.invoke(cli.app, ["check", str(folder)]).exit_code == 0


def test_dry_run_on_a_non_english_paper_still_makes_one_call(env):
    tmp, pdfs, state = env
    write_pdf(pdfs / "es.pdf", paper_pdf("Ajuste suave de modelos grandes", ES_SECTIONS))
    r = runner.invoke(cli.app, ["make", str(pdfs / "es.pdf"), "-o", str(tmp / "o"), "--dry-run"])
    assert r.exit_code == 0, r.output
    assert len(state["llm"].calls) == 1 and state["llm"].calls[0]["stage"] == "outline"


def test_the_dry_run_gate_fails_if_a_dry_run_used_more_calls(env):
    tmp, pdfs, _ = env
    out = tmp / "out"
    runner.invoke(cli.app, ["make", str(pdfs / "gentle.pdf"), "-o", str(out), "--dry-run"])
    usage_file = out / "gentle" / "usage.json"
    usage = json.loads(usage_file.read_text())
    usage["calls"] = 3
    usage_file.write_text(json.dumps(usage))
    report = check_folder(out / "gentle")
    assert not report.ok and any("G11" in p for p in report.problems)


def test_resume_continues_after_a_failed_stage_without_repeating_finished_ones(env):
    tmp, pdfs, state = env
    out = tmp / "out"
    state["llm"] = FakeLLM(fail_stage="memory")
    first = runner.invoke(cli.app, ["make", str(pdfs / "gentle.pdf"), "-o", str(out)])
    assert first.exit_code == 1
    progress = json.loads((out / "gentle" / "progress.json").read_text())
    assert "outline" in progress["stages_done"] and "memory" not in progress["stages_done"]
    assert not (out / "gentle" / "DONE").exists()
    state["llm"] = FakeLLM()
    second = runner.invoke(cli.app, ["make", str(pdfs / "gentle.pdf"), "-o", str(out), "--resume"])
    assert second.exit_code == 0, second.output
    stages = {c["stage"] for c in state["llm"].calls}
    assert "outline" not in stages and "memory" in stages
    assert (out / "gentle" / "DONE").exists()
    assert runner.invoke(cli.app, ["check", str(out / "gentle")]).exit_code == 0


def test_resume_on_a_finished_folder_does_nothing(env):
    tmp, pdfs, state = env
    out = tmp / "out"
    runner.invoke(cli.app, ["make", str(pdfs / "gentle.pdf"), "-o", str(out)])
    n = len(state["llm"].calls)
    r = runner.invoke(cli.app, ["make", str(pdfs / "gentle.pdf"), "-o", str(out), "--resume"])
    assert r.exit_code == 0 and "already done" in r.output
    assert len(state["llm"].calls) == n


def test_scanned_pdf_is_refused_with_a_clear_message(env):
    tmp, pdfs, _ = env
    from fakes import make_pdf

    write_pdf(pdfs / "scan.pdf", make_pdf([[], []]))
    r = runner.invoke(cli.app, ["make", str(pdfs / "scan.pdf"), "-o", str(tmp / "o")])
    assert r.exit_code == 1 and "looks like a scan" in r.output.lower()


def test_check_catches_an_altered_quote(env):
    tmp, pdfs, _ = env
    out = tmp / "out"
    runner.invoke(cli.app, ["make", str(pdfs / "gentle.pdf"), "-o", str(out)])
    f = out / "gentle" / "state.json"
    data = json.loads(f.read_text())
    data["memory"]["concepts"][0]["quote"]["text"] = "a sentence the paper never contained at all"
    f.write_text(json.dumps(data))
    r = runner.invoke(cli.app, ["check", str(out / "gentle")])
    assert r.exit_code == 1 and "G1" in r.output


def test_check_catches_a_secret_without_printing_it(env):
    tmp, pdfs, _ = env
    out = tmp / "out"
    runner.invoke(cli.app, ["make", str(pdfs / "gentle.pdf"), "-o", str(out)])
    leaked = "sk-" + "A1b2C3d4" * 4
    (out / "gentle" / "notes.txt").write_text(f"key {leaked}")
    r = runner.invoke(cli.app, ["check", str(out / "gentle")])
    assert r.exit_code == 1 and "G10" in r.output and leaked not in r.output


def test_scan_secrets_finds_the_usual_shapes_and_clean_text_passes():
    assert scan_secrets("-----BEGIN PRIVATE KEY-----")
    assert scan_secrets("postgresql://user:hunter2pw@db.example.com:5432/x")
    assert scan_secrets("the configured value is abcdef123456", ["abcdef123456"])
    assert not scan_secrets("Plain text about low-rank adapters, nothing secret.")
