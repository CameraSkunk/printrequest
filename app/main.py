from __future__ import annotations

import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from . import messaging
from .config import settings
from .deps import LoginRequired
from .proxy import TrustedProxyMiddleware
from .routes import admin, auth, messages, requests
from .templating import render
from .version import __version__

log = logging.getLogger("printrequest")

@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Daily message digests for admins (also catches up on any missed while the server was down).
    task = asyncio.create_task(messaging.digest_loop())
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


app = FastAPI(title=settings.app_name, version=__version__, docs_url=None, redoc_url=None, openapi_url=None,
              lifespan=lifespan)

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
        "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    for k, v in SECURITY_HEADERS.items():
        response.headers.setdefault(k, v)
    if settings.cookie_secure:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    return response


# Added after the headers middleware so it wraps it (sessions are available everywhere).
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.secret_key,
    session_cookie="pr_session",
    max_age=settings.session_days * 24 * 3600,
    same_site="lax",
    https_only=settings.cookie_secure,
)
# Outermost: resolve the real client IP / scheme before anything else sees the request.
app.add_middleware(TrustedProxyMiddleware, trusted=settings.forwarded_allow_ips)

app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")
app.include_router(auth.router)
app.include_router(requests.router)
app.include_router(admin.router)
app.include_router(messages.router)


@app.get("/healthz", include_in_schema=False)
def healthz():
    return {"status": "ok", "version": __version__}


@app.exception_handler(LoginRequired)
async def _login_required(request: Request, _exc: LoginRequired):
    nxt = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    return RedirectResponse(f"/login?next={nxt}" if nxt != "/" else "/login", status_code=303)


@app.exception_handler(HTTPException)
async def _http_error(request: Request, exc: HTTPException):
    if request.url.path.endswith("/scrape-status") or "application/json" in request.headers.get("accept", ""):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
    titles = {403: "Not allowed", 404: "Not found", 429: "Slow down"}
    return render(request, "message.html", status_code=exc.status_code,
                  title=titles.get(exc.status_code, "Something went wrong"),
                  message=exc.detail if isinstance(exc.detail, str) else "Request could not be completed.")
