"""Issuing invite and password-reset links (one-time tokens; only their hashes are stored)."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import settings
from .models import Token, TokenKind, User, utcnow
from .security import new_token

ADMIN_RESET_HOURS = 24
SELF_RESET_HOURS = 1


def invite_url(raw: str) -> str:
    return f"{settings.base_url}/invite/{raw}"


def reset_url(raw: str) -> str:
    return f"{settings.base_url}/reset/{raw}"


def _revoke_open(db: Session, *conditions) -> None:
    now = utcnow()
    for tok in db.scalars(select(Token).where(*conditions, Token.used_at.is_(None), Token.revoked_at.is_(None))):
        tok.revoked_at = now


def issue_invite(db: Session, admin: User, email: str | None, note: str | None, days: int) -> tuple[Token, str]:
    """Create an invite. An earlier open invite to the same address is revoked, so only the newest link works."""
    if email:
        _revoke_open(db, Token.kind == TokenKind.INVITE, Token.email == email)
    raw, hashed = new_token()
    tok = Token(kind=TokenKind.INVITE, token_hash=hashed, email=email, note=note, created_by_id=admin.id,
                expires_at=utcnow() + timedelta(days=days))
    db.add(tok)
    db.flush()
    return tok, raw


def issue_reset(db: Session, user: User, created_by: User | None, hours: int) -> str:
    """Create a reset link for `user`, revoking any earlier unused one."""
    _revoke_open(db, Token.kind == TokenKind.RESET, Token.user_id == user.id)
    raw, hashed = new_token()
    db.add(Token(kind=TokenKind.RESET, token_hash=hashed, user_id=user.id,
                 created_by_id=created_by.id if created_by else None,
                 expires_at=utcnow() + timedelta(hours=hours)))
    db.flush()
    return raw
