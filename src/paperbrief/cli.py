"""Command line entry point: serve, migrate, make, check, worker, process-samples, status-update."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from pathlib import Path

import typer
from rich.console import Console

from paperbrief.config import PROJECT_ROOT, Settings, get_settings
from paperbrief.pipeline import core
from paperbrief.pipeline.llm import LLM, LLMError, OpenAIChat
from paperbrief.pipeline.pdfx import PdfError
from paperbrief.status import write_status_file

app = typer.Typer(help="Paperbrief: research papers to story lessons.", no_args_is_help=True)
console = Console()


@app.command()
def serve(
    host: str = typer.Option("127.0.0.1", help="Bind address. Keep it on localhost."),
    port: int = typer.Option(8400),
) -> None:
    """Run the web app (behind the Cloudflare tunnel)."""
    import uvicorn

    uvicorn.run(
        "paperbrief.web.app:create_app",
        factory=True,
        host=host,
        port=port,
        proxy_headers=True,
        forwarded_allow_ips="127.0.0.1",
        server_header=False,
    )


@app.command()
def migrate() -> None:
    """Apply database migrations (only ever to the `paperbrief` database)."""
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    command.upgrade(cfg, "head")
    console.print("[green]database is up to date[/green]")


def _make_llm(settings: Settings) -> LLM:
    """The model client. Tests replace this with a fake."""
    return OpenAIChat(settings)


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug[:60] or "paper"


def _write_json(path: Path, data: object) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _save_outputs(folder: Path, state: core.PaperState, stages_done: list[str], meta: dict) -> None:
    """Write everything the folder holds. `state.json` is the full resume state."""
    _write_json(folder / "state.json", core.state_to_dict(state))
    _write_json(folder / "progress.json", {**meta, "stages_done": stages_done})
    if state.outline is not None:
        _write_json(folder / "outline.json", state.outline)
    if state.slides is not None:
        _write_json(folder / "slides.json", state.slides)
    mem = state.memory
    if "memory" in stages_done:
        _write_json(
            folder / "concepts.json",
            {
                "concepts": core.state_to_dict(state)["memory"]["concepts"],
                "relations": core.state_to_dict(state)["memory"]["relations"],
            },
        )
        _write_json(folder / "gate.json", mem.gate.to_dict())


def make_one(pdf: Path, out: Path, settings: Settings, *, dry_run: bool, resume: bool) -> dict:
    """Process one PDF into `out/<slug>/`. Returns a small result dict for the summary table."""
    folder = out / slugify(pdf.stem)
    folder.mkdir(parents=True, exist_ok=True)
    progress_file = folder / "progress.json"
    done: list[str] = []
    state = core.PaperState()
    if resume and progress_file.exists() and (folder / "state.json").exists():
        meta = json.loads(progress_file.read_text(encoding="utf-8"))
        if bool(meta.get("dry_run")) != dry_run:
            raise typer.BadParameter(
                f"{folder.name} was started with a different --dry-run setting. "
                "Run without --resume to start again."
            )
        done = list(meta.get("stages_done", []))
        state = core.state_from_dict(json.loads((folder / "state.json").read_text("utf-8")))
    else:
        for old in folder.iterdir():
            if old.is_file():
                old.unlink()
    meta = {"source_file": pdf.name, "dry_run": dry_run}
    needed = core.stages_for(dry_run)
    if all(s in done for s in needed):
        return {
            "name": folder.name,
            "status": "already done",
            "calls": 0,
            "tokens": 0,
            "seconds": 0,
        }
    llm = _make_llm(settings)
    ctx = core.Context(settings=settings, llm=llm, pdf_path=pdf, dry_run=dry_run)
    stages_done = list(done)

    def on_done(stage: str, st: core.PaperState) -> None:
        stages_done.append(stage)
        _save_outputs(folder, st, stages_done, meta)
        _write_json(folder / "usage.json", llm.usage.to_dict() | {"timings": ctx.timings})

    ctx.on_stage_done = on_done
    started = time.monotonic()
    core.run_pipeline(state, ctx, set(done))
    usage = llm.usage.to_dict()
    _write_json(folder / "usage.json", usage | {"timings": ctx.timings})
    if dry_run:
        (folder / "DRY_RUN").write_text("no memory graph was built\n", encoding="utf-8")
    (folder / "DONE").write_text("ok\n", encoding="utf-8")
    return {
        "name": folder.name,
        "status": "dry run" if dry_run else "done",
        "calls": usage["calls"],
        "tokens": usage["prompt_tokens"] + usage["completion_tokens"],
        "seconds": round(time.monotonic() - started, 1),
    }


@app.command()
def make(
    source: Path = typer.Argument(..., exists=True, help="A PDF file, or a folder of PDFs."),
    out: Path = typer.Option(Path("out"), "-o", "--out", help="Where to write the results."),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Extract, detect language and outline only (one model call)."
    ),
    resume: bool = typer.Option(False, "--resume", help="Continue from the stages already saved."),
) -> None:
    """Turn PDFs into outlines and a checked memory graph, with no database involved."""
    settings = get_settings()
    pdfs = sorted(source.glob("*.pdf")) if source.is_dir() else [source]
    if not pdfs:
        console.print("[red]No PDF files found.[/red]")
        raise typer.Exit(1)
    out.mkdir(parents=True, exist_ok=True)
    failed = 0
    for pdf in pdfs:
        try:
            r = make_one(pdf, out, settings, dry_run=dry_run, resume=resume)
        except (PdfError, LLMError) as exc:
            failed += 1
            console.print(f"[red]{pdf.name}: {exc}[/red]")
            continue
        console.print(
            f"[green]{r['name']}[/green]: {r['status']}, {r['calls']} model calls, "
            f"{r['tokens']:,} tokens, {r['seconds']}s"
        )
    raise typer.Exit(1 if failed else 0)


@app.command()
def check(folder: Path = typer.Argument(..., exists=True, file_okay=False)) -> None:
    """Re-check a result folder: quotes are verbatim (G1), no secrets (G10), dry run limit (G11)."""
    from paperbrief.checks import check_folder

    settings = get_settings()
    known = [settings.api_key.get_secret_value()] if settings.api_key else []
    folders = (
        [folder]
        if (folder / "state.json").exists()
        else [f for f in sorted(folder.iterdir()) if f.is_dir()]
    )
    bad = 0
    for f in folders:
        rep = check_folder(f, known)
        for n in rep.notes:
            console.print(f"{f.name}: {n}")
        for p in rep.problems:
            console.print(f"[red]{f.name}: {p}[/red]")
        bad += len(rep.problems)
    raise typer.Exit(1 if bad else 0)


@app.command()
def worker(
    once: bool = typer.Option(False, "--once", help="Work until the queue is empty, then stop."),
) -> None:
    """Run the job worker in this terminal (the web app also runs one when told to)."""
    import threading

    from paperbrief.db import make_engine, make_session_factory
    from paperbrief.worker import Worker

    settings = get_settings()
    w = Worker(settings, make_session_factory(make_engine(settings)))
    w.recover()
    if once:
        console.print(f"processed {w.run_until_empty()} job(s)")
        return
    w.run_forever(threading.Event())


@app.command("process-samples")
def process_samples(
    redo_slides: bool = typer.Option(
        False,
        "--redo-slides",
        help="Drop the sample papers' story slides and make them again (after a slide redesign).",
    ),
    redo_cards: bool = typer.Option(
        False,
        "--redo-cards",
        help="Drop the sample papers' flash cards (every language) and make them again.",
    ),
    translate: str = typer.Option(
        "",
        "--translate",
        help="Also translate the samples' slides, flash cards and quiz into this language code.",
    ),
) -> None:
    """Run the three sample papers through the real pipeline and print time and tokens."""
    from sqlalchemy import delete, select

    from paperbrief.db import make_engine, make_session_factory, session_scope
    from paperbrief.models import Artifact, Job, Paper
    from paperbrief.worker import Worker

    settings = get_settings()
    factory = make_session_factory(make_engine(settings))
    if redo_slides:
        with session_scope(factory) as db:
            ids = list(db.scalars(select(Paper.id).where(Paper.owner_user_id.is_(None))))
            gone = db.execute(
                delete(Artifact).where(Artifact.kind == "slides", Artifact.paper_id.in_(ids))
            ).rowcount
        console.print(f"dropped {gone} old sample slide deck(s)")
    if redo_cards:
        with session_scope(factory) as db:
            ids = list(db.scalars(select(Paper.id).where(Paper.owner_user_id.is_(None))))
            gone = db.execute(
                delete(Artifact).where(Artifact.kind == "flashcards", Artifact.paper_id.in_(ids))
            ).rowcount
        console.print(f"dropped {gone} old sample flash card deck(s)")
    w = Worker(settings, factory)
    w.recover()
    console.print(f"queued {w.enqueue_samples()} sample job(s)")
    console.print(f"queued {w.enqueue_missing_lessons()} lesson job(s)")
    started = time.monotonic()
    console.print(f"processed {w.run_until_empty()} job(s) in {time.monotonic() - started:.0f}s")
    if translate:
        from paperbrief import ingest

        with session_scope(factory) as db:
            queued = 0
            for paper in db.scalars(select(Paper).where(Paper.owner_user_id.is_(None))):
                queued += ingest.queue_translation(db, paper, translate, user_id=None) is not None
        console.print(f"queued {queued} translation job(s) into {translate!r}")
        started = time.monotonic()
        console.print(
            f"processed {w.run_until_empty()} job(s) in {time.monotonic() - started:.0f}s"
        )
    with session_scope(factory) as db:
        from paperbrief import store

        for paper in db.scalars(select(Paper).where(Paper.owner_user_id.is_(None))):
            parts = []
            for kind in ("slides", "flashcards", "quiz"):
                state = store.lesson_state(db, paper, kind)
                langs = store.available_languages(db, paper.id, kind)
                parts.append(f"{kind}: {state['state']} {state['count']} {'/'.join(langs)}")
            console.print(f"paper {paper.id} {paper.title[:40]!r}: " + "; ".join(parts))
        for job, title in db.execute(
            select(Job, Paper.title)
            .join(Paper, Paper.id == Job.paper_id)
            .where(Job.user_id.is_(None))
            .order_by(Job.id)
        ):
            u = job.usage or {}
            console.print(
                f"#{job.id} {job.kind} {job.status} {title[:50]!r}: {u.get('calls', 0)} calls, "
                f"{int(u.get('prompt_tokens', 0)) + int(u.get('completion_tokens', 0)):,} tokens, "
                f"{u.get('wall_seconds', u.get('seconds'))}s {job.error or ''}"
            )


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603
        cmd, cwd=PROJECT_ROOT, capture_output=True, text=True, check=False, timeout=900
    )


@app.command("status-update")
def status_update(
    phase: int = typer.Option(..., help="Highest phase number that is finished."),
    run_checks: bool = typer.Option(True, help="Run pytest and ruff to fill in the results."),
) -> None:
    """Write var/status.json for the admin status page (no secrets, ever)."""
    settings = get_settings()
    tests = None
    ruff_clean = None
    if run_checks:
        py = [sys.executable, "-m"]
        res = _run([*py, "pytest", "-p", "no:cacheprovider", "--no-header"])
        tail = (res.stdout or "").strip().splitlines()[-1:] or [""]
        passed = failed = 0
        for token, label in ((" passed", "passed"), (" failed", "failed")):
            if token in tail[0]:
                part = tail[0].split(token)[0].split()[-1]
                if part.isdigit():
                    if label == "passed":
                        passed = int(part)
                    else:
                        failed = int(part)
        tests = {"passed": passed, "failed": failed}
        ruff_clean = _run([*py, "ruff", "check", "."]).returncode == 0
    commit = _run(["git", "rev-parse", "--short", "HEAD"]).stdout.strip() or None
    data = write_status_file(
        settings, through_phase=phase, commit=commit, tests=tests, ruff_clean=ruff_clean
    )
    console.print_json(json.dumps({k: data[k] for k in ("current_phase", "commit", "tests")}))
    console.print(f"wrote {Path(settings.status_file).name}")


if __name__ == "__main__":  # pragma: no cover
    app()
