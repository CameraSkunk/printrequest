"""Downloading MakerWorld 3MF files with the admin's own MakerWorld sign-in.

This is the same request the "Download 3MF" button on makerworld.com makes, sent with the
admin's session token. MakerWorld's own limits are respected, never worked around:
- a CAPTCHA pauses downloads for CAPTCHA_PAUSE (the block is per IP and retrying extends it);
- the account's daily download limit is reported;
- a rejected token is marked expired until the admin pastes a new one.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import timedelta

import httpx
from sqlalchemy.orm import Session

from . import crypto
from .config import settings
from .db import SessionLocal
from .models import MakerworldSettings, PrintRequest, RequestFile, utcnow
from .scraper import base
from .scraper.base import DownloadTooLarge
from .scraper.makerworld import API, api_headers, is_captcha
from .storage import clean_filename, extension, new_stored_name, request_dir

log = logging.getLogger("printrequest.makerworld")

VERIFY_URL = "https://api.bambulab.com/v1/design-user-service/my/preference"  # only answers a signed-in session
CAPTCHA_PAUSE = timedelta(hours=2)
TOKEN_PAIR = re.compile(r"(?:^|;\s*)token=([^;\s]+)")

CAPTCHA_MSG = ("MakerWorld asked for a CAPTCHA, which can't be solved automatically. Open any model on "
               "makerworld.com, choose Download 3MF and solve the puzzle there, then try again. "
               "Downloads from this app are paused for 2 hours so the block isn't extended.")
LIMIT_MSG = "Your MakerWorld account has reached its daily download limit. Try again tomorrow."
REJECTED_MSG = "MakerWorld rejected the saved sign-in (it has probably expired). Paste a new token under Admin → MakerWorld."


def get_settings(db: Session) -> MakerworldSettings:
    cfg = db.get(MakerworldSettings, 1)
    if cfg is None:
        cfg = MakerworldSettings(id=1)
        db.add(cfg)
        db.commit()
    return cfg


def extract_token(raw: str | None) -> str | None:
    """Accept a whole `Cookie:` header copied from the browser, or just the token value."""
    raw = (raw or "").strip()
    raw = re.sub(r"^cookie:\s*", "", raw, flags=re.I)
    m = TOKEN_PAIR.search(raw)
    if m:
        return m.group(1).strip().strip('"')
    if raw and not re.search(r"[\s;=]", raw):
        return raw
    return None


def verify_token(token: str, client: httpx.Client) -> str:
    """'ok' | 'invalid' | 'unverifiable' (MakerWorld didn't say either way)."""
    try:
        resp = client.get(VERIFY_URL, headers=api_headers(token))
    except httpx.HTTPError:
        return "unverifiable"
    if resp.status_code in (401, 403):
        return "invalid"
    return "ok" if resp.status_code == 200 else "unverifiable"


def can_download(cfg: MakerworldSettings) -> str | None:
    """None if a download may be attempted now, else the reason it can't."""
    if not cfg.connected:
        return "Connect your MakerWorld account under Admin → MakerWorld first."
    if cfg.rejected_at:
        return REJECTED_MSG
    if cfg.captcha_until and cfg.captcha_until > utcnow():
        return f"MakerWorld downloads are paused until {cfg.captcha_until:%H:%M} UTC after a CAPTCHA."
    return None


def _fail(db: Session, pr: PrintRequest, cfg: MakerworldSettings, message: str) -> None:
    cfg.last_error, cfg.last_error_at = message, utcnow()
    pr.scrape_status, pr.scrape_message = "partial", message[:500]
    db.commit()


def _request_link(client: httpx.Client, url: str, token: str) -> tuple[int, object]:
    for attempt in range(2):
        resp = client.get(url, headers=api_headers(token))
        try:
            data = resp.json()
        except ValueError:
            data = None
        # A single 418 is often a one-off flag rather than the real block: retry once.
        if resp.status_code == 418 and attempt == 0:
            time.sleep(1.5)
            continue
        return resp.status_code, data
    return resp.status_code, data


def download_profile(request_id: int, profile_id: int) -> None:
    """Background job: fetch one print profile's 3MF for a MakerWorld request."""
    with SessionLocal() as db:
        pr = db.get(PrintRequest, request_id)
        cfg = get_settings(db)
        if pr is None:
            return
        if reason := can_download(cfg):
            pr.scrape_status, pr.scrape_message = "partial", reason[:500]
            db.commit()
            return
        profile = next((p for p in pr.makerworld.get("profiles", []) if p.get("id") == profile_id), None)
        token = crypto.decrypt(cfg.token_enc)
        if profile is None or token is None:
            _fail(db, pr, cfg, "That print profile isn't on this request, or the saved token can't be read. Re-import or reconnect.")
            return

        with base.client_factory() as client:
            try:
                status, data = _request_link(client, f"{API}/instance/{profile_id}/f3mf?type=download&fileType=", token)
            except httpx.HTTPError as exc:
                _fail(db, pr, cfg, f"Couldn't reach MakerWorld ({type(exc).__name__}). Try again later.")
                return
            if status == 418 or is_captcha(data):
                cfg.captcha_until = utcnow() + CAPTCHA_PAUSE
                _fail(db, pr, cfg, CAPTCHA_MSG)
                return
            text = " ".join(str(data.get(k, "")) for k in ("error", "message", "msg")) if isinstance(data, dict) else ""
            if re.search(r"download limit", text, re.I):
                _fail(db, pr, cfg, LIMIT_MSG)
                return
            if status in (401, 403):
                cfg.rejected_at = utcnow()
                _fail(db, pr, cfg, REJECTED_MSG)
                return
            url = data.get("url") if isinstance(data, dict) else None
            if status != 200 or not isinstance(url, str) or not url:
                _fail(db, pr, cfg, f"MakerWorld didn't return a download link (HTTP {status}).")
                return

            name = clean_filename(str(data.get("name") or f"{pr.title} - {profile['title']}.3mf"))
            if extension(name) != ".3mf":
                name += ".3mf"
            stored = new_stored_name(name)
            try:
                size = base.download(client, url, request_dir(pr.id) / stored, settings.max_download_mb * 1024 * 1024)
            except DownloadTooLarge:
                _fail(db, pr, cfg, f"The 3MF is larger than {settings.max_download_mb} MB (MAX_DOWNLOAD_MB).")
                return
            except Exception as exc:  # noqa: BLE001 - blocked host, network, HTTP error
                log.warning("MakerWorld file download failed for request %s: %s", pr.id, exc)
                _fail(db, pr, cfg, "MakerWorld gave a link but the file download failed. Try again later.")
                return

        pr.files.append(RequestFile(original_name=name, stored_name=stored, size_bytes=size, origin="scraped",
                                    origin_url=pr.source_url))
        cfg.last_download_at, cfg.verified_at, cfg.last_error = utcnow(), utcnow(), None
        pr.scrape_status = "ok"
        pr.scrape_message = f"Downloaded “{name}” from MakerWorld (profile: {profile['title']})."[:500]
        db.commit()
