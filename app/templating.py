from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.templating import Jinja2Templates

from .config import settings
from .models import ADMIN_LABELS, BOARD_COLUMNS, REQUESTER_LABELS, Status, User
from .security import csrf_token
from .venmo import profile_url as venmo_url
from .venmo import qr_svg as venmo_qr
from .version import __version__

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def _dt(value: datetime | None) -> str:
    """Render as a <time> element; static/app.js converts it to the viewer's local time."""
    if value is None:
        return ""
    iso = value.strftime("%Y-%m-%dT%H:%M:%SZ")
    return f'<time datetime="{iso}">{value:%Y-%m-%d %H:%M} UTC</time>'


def _filesize(n: int | None) -> str:
    n = n or 0
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"


def _d(value: date | None) -> str:
    return value.strftime("%Y-%m-%d") if value else ""


templates.env.filters["dt"] = _dt
templates.env.filters["filesize"] = _filesize
templates.env.filters["d"] = _d


def _dshort(value: datetime | date | None) -> str:
    """Compact date for tight spaces: '1 Dec', or '1 Dec 2025' outside the current year."""
    if value is None:
        return ""
    text = f"{value.day} {value:%b}"
    return text if value.year == datetime.now().year else f"{text} {value.year}"


templates.env.filters["dshort"] = _dshort
templates.env.globals.update(
    app_name=settings.app_name,
    version=__version__,
    Status=Status,
    ADMIN_LABELS=ADMIN_LABELS,
    REQUESTER_LABELS=REQUESTER_LABELS,
    BOARD_COLUMNS=BOARD_COLUMNS,
    venmo_qr=venmo_qr,
    venmo_url=venmo_url,
)


def _page_state(user: User | None):
    """The feature switches, and the unread count for the Messages badge in the top bar."""
    from .db import SessionLocal
    from .features import snapshot
    from .messaging import unread_count

    with SessionLocal() as db:
        features = snapshot(db)
        unread = unread_count(db, user) if user is not None and features.messages else 0
    return features, unread


def flash(request: Request, message: str, kind: str = "info") -> None:
    request.session.setdefault("flash", []).append({"msg": message, "kind": kind})
    # Re-assign so the session middleware sees the change.
    request.session["flash"] = request.session["flash"]


def render(
    request: Request,
    template: str,
    user: User | None = None,
    status_code: int = 200,
    **context: Any,
):
    flashes = request.session.pop("flash", [])
    features, unread = _page_state(user)
    ctx = {"user": user, "csrf_token": csrf_token(request), "flashes": flashes,
           "features": features, "unread_messages": unread, **context}
    return templates.TemplateResponse(request, template, ctx, status_code=status_code)
