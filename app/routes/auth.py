from __future__ import annotations

import re
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select

from .. import accounts, mailer, messaging
from ..deps import DB, CurrentUser, OptionalUser
from ..models import Token, TokenKind, User, utcnow
from ..security import (
    client_ip,
    csrf_protect,
    dummy_verify,
    forgot_email_limiter,
    forgot_ip_limiter,
    hash_password,
    hash_token,
    login_limiter,
    needs_rehash,
    validate_password,
    verify_password,
)
from ..templating import flash, render

router = APIRouter()
CSRF = Depends(csrf_protect)


def _safe_next(next_url: str | None) -> str:
    # Only allow local, absolute paths (prevents open redirects).
    if next_url and next_url.startswith("/") and not next_url.startswith("//") and "\\" not in next_url:
        return next_url
    return "/"


def _login(request: Request, user: User) -> None:
    request.session.clear()
    request.session["uid"] = user.id
    request.session["sv"] = user.session_version


def _find_token(db, raw: str, kind: TokenKind) -> Token | None:
    tok = db.scalar(select(Token).where(Token.token_hash == hash_token(raw), Token.kind == kind))
    return tok if tok and tok.is_usable else None


@router.get("/login")
def login_page(request: Request, user: OptionalUser, next: str = "/"):
    if user:
        return RedirectResponse(_safe_next(next), status_code=303)
    return render(request, "login.html", next=_safe_next(next))


@router.post("/login", dependencies=[CSRF])
def login_submit(
    request: Request,
    db: DB,
    email: Annotated[str, Form()],
    password: Annotated[str, Form()],
    next: Annotated[str, Form()] = "/",
):
    ip = client_ip(request)
    email = email.strip().lower()
    if login_limiter.is_blocked(ip) or login_limiter.is_blocked(f"email:{email}"):
        return render(request, "login.html", next=_safe_next(next), email=email, status_code=429,
                      error="Too many failed attempts. Please wait 15 minutes and try again.")

    user = db.scalar(select(User).where(User.email == email))
    if user is None:
        dummy_verify()
        ok = False
    else:
        ok = verify_password(user.password_hash, password) and user.is_active

    if not ok:
        login_limiter.hit(ip)
        login_limiter.hit(f"email:{email}")
        return render(request, "login.html", next=_safe_next(next), email=email, status_code=400,
                      error="Incorrect email or password.")

    login_limiter.reset(f"email:{email}")
    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
    user.last_login_at = utcnow()
    db.commit()
    _login(request, user)
    return RedirectResponse(_safe_next(next), status_code=303)


@router.post("/logout", dependencies=[CSRF])
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


# --- Invites ---------------------------------------------------------------

@router.get("/invite/{token}")
def invite_page(request: Request, db: DB, token: str, user: OptionalUser):
    tok = _find_token(db, token, TokenKind.INVITE)
    if tok is None:
        return render(request, "message.html", user=user, status_code=404, title="Invite not valid",
                      message="This invite link has expired, was revoked, or has already been used. Ask for a new one.")
    return render(request, "register.html", user=user, token=token, invite_email=tok.email)


@router.post("/invite/{token}", dependencies=[CSRF])
def invite_submit(
    request: Request,
    db: DB,
    token: str,
    display_name: Annotated[str, Form()],
    password: Annotated[str, Form()],
    password_confirm: Annotated[str, Form()],
    email: Annotated[str, Form()] = "",
):
    tok = _find_token(db, token, TokenKind.INVITE)
    if tok is None:
        return render(request, "message.html", status_code=404, title="Invite not valid",
                      message="This invite link has expired, was revoked, or has already been used.")

    # An emailed invite is bound to that address: receiving the link proves the person owns it.
    email = tok.email or email.strip().lower()
    display_name = display_name.strip()[:100]
    error = validate_password(password, password_confirm)
    if not error and (not display_name or "@" not in email or len(email) > 255):
        error = "Please enter your name and a valid email address."
    if not error and db.scalar(select(User).where(User.email == email)):
        error = "An account with that email already exists."
    if error:
        return render(request, "register.html", token=token, error=error, status_code=400,
                      display_name=display_name, email=email, invite_email=tok.email)

    user = User(email=email, display_name=display_name, password_hash=hash_password(password))
    db.add(user)
    db.flush()
    tok.used_at = utcnow()
    tok.user_id = user.id
    user.last_login_at = utcnow()
    db.commit()
    _login(request, user)
    flash(request, f"Welcome, {user.display_name}! Submit your first print request below.", "success")
    return RedirectResponse("/", status_code=303)


# --- Forgot password (self-service) -----------------------------------------

FORGOT_SENT = ("If an account exists for {email}, we've sent it a link to choose a new password. "
               "It expires in {hours} hour. Check your spam folder if it doesn't arrive in a few minutes.")


@router.get("/forgot")
def forgot_page(request: Request, db: DB, user: OptionalUser):
    return render(request, "forgot.html", user=user, can_email=mailer.can_send_account_email(db))


@router.post("/forgot", dependencies=[CSRF])
def forgot_submit(request: Request, db: DB, background: BackgroundTasks, email: Annotated[str, Form()] = ""):
    email = email.strip().lower()
    if not mailer.can_send_account_email(db):
        return render(request, "forgot.html", can_email=False, status_code=503)
    if not mailer.is_email(email):
        return render(request, "forgot.html", can_email=True, email=email, status_code=400,
                      error="Please enter the email address you sign in with.")

    # Same answer whether or not the account exists, and the email is sent after the
    # response, so neither the message nor its timing reveals who has an account.
    message = FORGOT_SENT.format(email=email, hours=accounts.SELF_RESET_HOURS)
    ip = client_ip(request)
    limited = forgot_ip_limiter.is_blocked(ip) or forgot_email_limiter.is_blocked(email)
    forgot_ip_limiter.hit(ip)
    forgot_email_limiter.hit(email)
    user = None if limited else db.scalar(select(User).where(User.email == email, User.is_active.is_(True)))
    if user is not None:
        raw = accounts.issue_reset(db, user, None, accounts.SELF_RESET_HOURS)
        db.commit()
        background.add_task(mailer.send_reset_background, user.id, accounts.reset_url(raw), accounts.SELF_RESET_HOURS)
    return render(request, "message.html", title="Check your email", message=message)


# --- Password reset (links from the admin or the forgot form) ----------------

@router.get("/reset/{token}")
def reset_page(request: Request, db: DB, token: str):
    tok = _find_token(db, token, TokenKind.RESET)
    if tok is None or tok.user is None:
        return render(request, "message.html", status_code=404, title="Reset link not valid",
                      message="This password reset link has expired or has already been used.")
    return render(request, "reset.html", token=token, email=tok.user.email)


@router.post("/reset/{token}", dependencies=[CSRF])
def reset_submit(
    request: Request,
    db: DB,
    token: str,
    password: Annotated[str, Form()],
    password_confirm: Annotated[str, Form()],
):
    tok = _find_token(db, token, TokenKind.RESET)
    if tok is None or tok.user is None:
        return render(request, "message.html", status_code=404, title="Reset link not valid",
                      message="This password reset link has expired or has already been used.")
    error = validate_password(password, password_confirm)
    if error:
        return render(request, "reset.html", token=token, email=tok.user.email, error=error, status_code=400)
    user = tok.user
    user.password_hash = hash_password(password)
    user.session_version += 1
    tok.used_at = utcnow()
    db.commit()
    request.session.clear()
    flash(request, "Password updated. Please sign in.", "success")
    return RedirectResponse("/login", status_code=303)


# --- Account ---------------------------------------------------------------

def _account_page(request: Request, user, status_code: int = 200, **extra):
    return render(request, "account.html", user=user, status_code=status_code,
                  delivery_choices=messaging.DELIVERY_CHOICES, timezones=messaging.timezones(), **extra)


@router.get("/account")
def account_page(request: Request, user: CurrentUser):
    return _account_page(request, user)


@router.post("/account/message-email", dependencies=[CSRF])
def account_message_email(request: Request, db: DB, user: CurrentUser, message_email: Annotated[str, Form()] = "",
                          digest_time: Annotated[str, Form()] = "", digest_tz: Annotated[str, Form()] = ""):
    """Admins: how messages from users reach them by email."""
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Admins only.")
    if message_email not in messaging.DELIVERY_CHOICES:
        return _account_page(request, user, 400, error="Choose how to get message emails.")
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", digest_time.strip()):
        return _account_page(request, user, 400, error="Digest time must look like 08:00.")
    if digest_tz not in messaging.timezones():
        return _account_page(request, user, 400, error="Choose a time zone from the list.")
    if message_email == "digest" and user.message_email != "digest":
        user.digest_last_at = utcnow()  # the first digest covers messages from now on
    user.message_email, user.digest_time, user.digest_tz = message_email, digest_time.strip(), digest_tz
    db.commit()
    flash(request, "Message email settings saved.", "success")
    return RedirectResponse("/account", status_code=303)


@router.post("/account/profile", dependencies=[CSRF])
def account_profile(request: Request, db: DB, user: CurrentUser, display_name: Annotated[str, Form()]):
    display_name = display_name.strip()[:100]
    if display_name:
        user.display_name = display_name
        db.commit()
        flash(request, "Profile updated.", "success")
    return RedirectResponse("/account", status_code=303)


@router.post("/account/notifications", dependencies=[CSRF])
def account_notifications(
    request: Request, db: DB, user: CurrentUser, email_notifications: Annotated[bool, Form()] = False
):
    user.email_notifications = email_notifications
    db.commit()
    flash(request, "Email notifications " + ("on." if email_notifications else "off."), "success")
    return RedirectResponse("/account", status_code=303)


@router.post("/account/password", dependencies=[CSRF])
def account_password(
    request: Request,
    db: DB,
    user: CurrentUser,
    current_password: Annotated[str, Form()],
    password: Annotated[str, Form()],
    password_confirm: Annotated[str, Form()],
):
    if not verify_password(user.password_hash, current_password):
        return _account_page(request, user, 400, error="Your current password is incorrect.")
    error = validate_password(password, password_confirm)
    if error:
        return _account_page(request, user, 400, error=error)
    user.password_hash = hash_password(password)
    user.session_version += 1  # signs out other devices
    db.commit()
    _login(request, user)
    flash(request, "Password changed. Other devices have been signed out.", "success")
    return RedirectResponse("/account", status_code=303)
