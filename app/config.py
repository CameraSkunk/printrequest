"""Runtime configuration, read from environment variables."""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    return int(raw) if raw else default


@dataclass(frozen=True)
class Settings:
    app_name: str
    data_dir: Path
    secret_key: str
    base_url: str
    admin_email: str | None
    admin_password: str | None
    admin_name: str
    cookie_secure: bool
    session_days: int
    invite_days: int
    max_upload_mb: int
    max_download_mb: int
    max_scrape_files: int
    scrape_timeout: float
    forwarded_allow_ips: str
    log_level: str

    @property
    def db_path(self) -> Path:
        return self.data_dir / "printrequest.db"

    @property
    def files_dir(self) -> Path:
        return self.data_dir / "files"

    @property
    def thumbs_dir(self) -> Path:
        return self.data_dir / "thumbs"

    @property
    def photos_dir(self) -> Path:
        return self.data_dir / "photos"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"


def _secret_key(data_dir: Path) -> str:
    """Use SECRET_KEY if given, otherwise generate one and persist it in the data dir."""
    env = os.environ.get("SECRET_KEY", "").strip()
    if env:
        return env
    key_file = data_dir / ".secret_key"
    if key_file.exists():
        return key_file.read_text().strip()
    key = secrets.token_urlsafe(48)
    key_file.write_text(key)
    key_file.chmod(0o600)
    return key


def load_settings() -> Settings:
    data_dir = Path(os.environ.get("DATA_DIR", "/data")).resolve()
    try:
        data_dir.mkdir(parents=True, exist_ok=True)
        for sub in ("files", "thumbs", "photos", "backups"):
            (data_dir / sub).mkdir(exist_ok=True)
        probe = data_dir / ".write_test"
        probe.touch()
        probe.unlink()
    except PermissionError:
        raise SystemExit(
            f"Data directory {data_dir} is not writable by UID {os.getuid()} / GID {os.getgid()}. "
            f"On the host, run: chown -R {os.getuid()}:{os.getgid()} <your data directory>"
        ) from None

    return Settings(
        app_name=os.environ.get("APP_NAME", "Print Requests"),
        data_dir=data_dir,
        secret_key=_secret_key(data_dir),
        base_url=os.environ.get("BASE_URL", "http://localhost:8000").rstrip("/"),
        admin_email=(os.environ.get("ADMIN_EMAIL") or "").strip().lower() or None,
        admin_password=os.environ.get("ADMIN_PASSWORD") or None,
        admin_name=os.environ.get("ADMIN_NAME", "Admin"),
        cookie_secure=_bool("COOKIE_SECURE", True),
        session_days=_int("SESSION_DAYS", 14),
        invite_days=_int("INVITE_DAYS", 7),
        # Cloudflare's free plan rejects request bodies over 100 MB.
        max_upload_mb=_int("MAX_UPLOAD_MB", 95),
        max_download_mb=_int("MAX_DOWNLOAD_MB", 200),
        max_scrape_files=_int("MAX_SCRAPE_FILES", 20),
        scrape_timeout=float(os.environ.get("SCRAPE_TIMEOUT", "30")),
        forwarded_allow_ips=os.environ.get("FORWARDED_ALLOW_IPS", "*"),
        log_level=os.environ.get("LOG_LEVEL", "info").lower(),
    )


settings = load_settings()
