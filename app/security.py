"""Password hashing, one-time tokens, CSRF and login rate limiting."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from collections import defaultdict, deque

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Form, HTTPException, Request

PASSWORD_MIN_LENGTH = 10

_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    return _hasher.check_needs_rehash(password_hash)


def validate_password(password: str, confirm: str | None = None) -> str | None:
    """Return an error message, or None if the password is acceptable."""
    if len(password) < PASSWORD_MIN_LENGTH:
        return f"Password must be at least {PASSWORD_MIN_LENGTH} characters."
    if len(password) > 256:
        return "Password is too long."
    if confirm is not None and password != confirm:
        return "Passwords do not match."
    return None


# Constant-time dummy verify so login timing doesn't reveal which emails exist.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(16))


def dummy_verify() -> None:
    verify_password(_DUMMY_HASH, "not-the-password")


def new_token() -> tuple[str, str]:
    """Return (raw_token_for_the_link, sha256_hash_to_store)."""
    raw = secrets.token_urlsafe(32)
    return raw, hash_token(raw)


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


# --- CSRF -----------------------------------------------------------------

def csrf_token(request: Request) -> str:
    token = request.session.get("csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        request.session["csrf"] = token
    return token


async def csrf_protect(request: Request, csrf_token: str = Form("")) -> None:
    """Dependency for every state-changing POST route."""
    expected = request.session.get("csrf")
    if not expected or not csrf_token or not hmac.compare_digest(expected, csrf_token):
        raise HTTPException(status_code=403, detail="Invalid or missing CSRF token. Reload the page and try again.")


# --- Rate limiting ---------------------------------------------------------

class RateLimiter:
    """Simple in-memory sliding-window limiter (single process is fine for this app)."""

    def __init__(self, max_attempts: int, window_seconds: int) -> None:
        self.max_attempts = max_attempts
        self.window = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _prune(self, key: str, now: float) -> deque[float]:
        q = self._hits[key]
        while q and q[0] < now - self.window:
            q.popleft()
        return q

    def is_blocked(self, key: str) -> bool:
        with self._lock:
            return len(self._prune(key, time.monotonic())) >= self.max_attempts

    def hit(self, key: str) -> None:
        with self._lock:
            now = time.monotonic()
            self._prune(key, now).append(now)

    def reset(self, key: str) -> None:
        with self._lock:
            self._hits.pop(key, None)


login_limiter = RateLimiter(max_attempts=10, window_seconds=15 * 60)
# "Forgot password" requests: per visitor IP, and per address asked about.
forgot_ip_limiter = RateLimiter(max_attempts=10, window_seconds=60 * 60)
forgot_email_limiter = RateLimiter(max_attempts=3, window_seconds=60 * 60)


def client_ip(request: Request) -> str:
    # Already resolved by TrustedProxyMiddleware: the real visitor IP when the request
    # came through a trusted proxy (CF-Connecting-IP / X-Forwarded-For), else the TCP peer.
    return request.client.host if request.client else "unknown"
