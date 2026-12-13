"""Command line entry point: `paperbrief serve | migrate | status-update`."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import typer
from rich.console import Console

from paperbrief.config import PROJECT_ROOT, get_settings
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
