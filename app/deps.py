from __future__ import annotations

from typing import Annotated

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from .db import get_db
from .models import PrintRequest, User


class LoginRequired(Exception):
    """Raised by require_user; handled in main.py by redirecting to /login."""


DB = Annotated[Session, Depends(get_db)]


def current_user_optional(request: Request, db: DB) -> User | None:
    uid = request.session.get("uid")
    if not uid:
        return None
    user = db.get(User, uid)
    if user is None or not user.is_active or user.session_version != request.session.get("sv"):
        request.session.clear()
        return None
    return user


def require_user(user: Annotated[User | None, Depends(current_user_optional)]) -> User:
    if user is None:
        raise LoginRequired()
    return user


def require_admin(user: Annotated[User, Depends(require_user)]) -> User:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Admins only.")
    return user


OptionalUser = Annotated[User | None, Depends(current_user_optional)]
CurrentUser = Annotated[User, Depends(require_user)]
AdminUser = Annotated[User, Depends(require_admin)]


def get_visible_request(db: Session, request_id: int, user: User) -> PrintRequest:
    """Fetch a request the user is allowed to see (owner or admin), else 404."""
    pr = db.get(PrintRequest, request_id)
    if pr is None or (not user.is_admin and pr.requester_id != user.id):
        raise HTTPException(status_code=404, detail="Request not found.")
    return pr
