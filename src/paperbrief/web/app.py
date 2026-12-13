"""FastAPI application factory."""

from __future__ import annotations

import hashlib
import logging
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from authlib.integrations.starlette_client import OAuth
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import Engine
from starlette.middleware.sessions import SessionMiddleware

from paperbrief import __version__
from paperbrief.config import Settings, get_settings
from paperbrief.db import make_engine, make_session_factory
from paperbrief.pipeline.lang import language_name
from paperbrief.web.deps import NeedLogin, redirect, render
from paperbrief.web.lessons import router as lessons_router
from paperbrief.web.routes import router
from paperbrief.web.security import SecurityHeadersMiddleware, UploadSizeMiddleware

PKG = Path(__file__).resolve().parent.parent
SESSION_DAYS = 14

GOOGLE = {
    "authorize_url": "https://accounts.google.com/o/oauth2/v2/auth",
    "access_token_url": "https://oauth2.googleapis.com/token",
    "jwks_uri": "https://www.googleapis.com/oauth2/v3/certs",
    "issuer": "https://accounts.google.com",
}


def build_oauth(settings: Settings) -> OAuth:
    oauth = OAuth()
    oauth.register(
        name="google",
        client_id=settings.google_client_id or "",
        client_secret=settings.google_client_secret.get_secret_value()
        if settings.google_client_secret
        else "",
        client_kwargs={"scope": "openid email profile", "code_challenge_method": "S256"},
        **GOOGLE,
    )
    return oauth


def asset_version() -> str:
    """The `?v=` on static URLs. It changes whenever any static file does, so a browser or CDN
    holding an old copy (static files are cached for hours) fetches the new one after a deploy."""
    root = PKG / "static"
    digest = hashlib.sha256()
    for f in sorted(p for p in root.rglob("*") if p.is_file()):
        digest.update(f.relative_to(root).as_posix().encode())
        digest.update(f.read_bytes())
    return f"{__version__}-{digest.hexdigest()[:10]}"


def create_app(
    settings: Settings | None = None, engine: Engine | None = None, oauth=None
) -> FastAPI:
    settings = settings or get_settings()
    secret = settings.secret_key.get_secret_value()
    if not secret:
        raise RuntimeError("PAPERBRIEF_SECRET_KEY is not set (run scripts/deploy_env.sh)")
    engine = engine or make_engine(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        stop = threading.Event()
        thread = None
        if settings.run_worker:
            from paperbrief.worker import Worker

            worker = Worker(settings, app.state.session_factory)
            app.state.worker_wake = worker.wake
            try:
                worker.recover()
                worker.enqueue_samples()
                worker.enqueue_missing_slides()
            except Exception:
                logging.getLogger("paperbrief").error("worker start-up check failed")
            thread = threading.Thread(
                target=worker.run_forever, args=(stop,), name="paperbrief-worker", daemon=True
            )
            thread.start()
        try:
            yield
        finally:
            stop.set()
            if thread is not None:
                thread.join(timeout=5)

    app = FastAPI(
        title="Paperbrief",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = make_session_factory(engine)
    app.state.oauth = oauth or build_oauth(settings)
    templates = Jinja2Templates(directory=str(PKG / "templates"))
    templates.env.globals["version"] = asset_version()
    templates.env.globals["language_name"] = language_name
    app.state.templates = templates

    # Added last = outermost. Sessions must wrap everything that reads request.session.
    app.add_middleware(
        UploadSizeMiddleware,
        path="/add/upload",
        max_bytes=settings.max_upload_mb * 1024 * 1024 + 64 * 1024,  # file plus form fields
    )
    app.add_middleware(SecurityHeadersMiddleware, hsts=settings.cookie_secure)
    app.add_middleware(
        SessionMiddleware,
        secret_key=secret,
        session_cookie="pb_session",
        max_age=SESSION_DAYS * 86400,
        same_site="lax",
        https_only=settings.cookie_secure,
    )
    app.mount("/static", StaticFiles(directory=str(PKG / "static")), name="static")
    app.include_router(router)
    app.include_router(lessons_router)

    @app.exception_handler(NeedLogin)
    async def _need_login(request: Request, exc: NeedLogin):
        from urllib.parse import quote

        return redirect("/login?next=" + quote(exc.next_path, safe="/?=&"), 303)

    @app.exception_handler(404)
    async def _not_found(request: Request, exc):
        return render(request, "404.html", status_code=404)

    @app.exception_handler(HTTPException)
    async def _http_error(request: Request, exc: HTTPException):
        if exc.status_code == 404:
            return render(request, "404.html", status_code=404)
        if exc.status_code == 403:
            return render(request, "error.html", status_code=403, message=str(exc.detail))
        return HTMLResponse(str(exc.detail), status_code=exc.status_code)

    return app
