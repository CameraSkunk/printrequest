"""The optional Venmo box: a link and QR code for requesters who'd like to chip in.

Only the admin's public Venmo username is stored (no password, token or account access). The QR
code is generated here and points at the public profile page, which opens in the Venmo app.
"""

from __future__ import annotations

import re
from functools import lru_cache

import segno

DEFAULT_MESSAGE = (
    "Printing is on me, but if you'd like to help cover the filament and electricity, "
    "you're welcome to chip in on Venmo. No pressure at all."
)
MAX_MESSAGE = 300
# Venmo usernames: letters, numbers, hyphens and underscores, 5–30 characters.
USERNAME_RE = re.compile(r"[A-Za-z0-9_-]{5,30}")


def clean_username(raw: str) -> str | None:
    """'@Jane-Doe ' -> 'Jane-Doe'; None if it can't be a Venmo username."""
    name = raw.strip().removeprefix("@").strip()
    return name if USERNAME_RE.fullmatch(name) else None


def profile_url(username: str) -> str:
    return f"https://venmo.com/u/{username}"


@lru_cache(maxsize=8)
def qr_svg(username: str) -> str:
    """An inline <svg> QR code for the profile link (dark on white, so it scans in dark mode too)."""
    qr = segno.make(profile_url(username), error="m")
    return qr.svg_inline(scale=5, border=4, dark="#000", light="#fff", title=f"Venmo QR code for @{username}")
