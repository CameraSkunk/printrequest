from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from .. import features, mailer, messaging
from ..deps import DB, CurrentUser, get_visible_request
from ..models import PrintRequest, User
from ..security import csrf_protect
from ..templating import flash, render


def messages_enabled(db: DB) -> None:
    """Admin → Features can switch messages off: then every page here is "not found"."""
    if not features.get_settings(db).messages:
        raise HTTPException(status_code=404, detail="Not found.")


router = APIRouter(dependencies=[Depends(messages_enabled)])
CSRF = Depends(csrf_protect)


def _conversation(db, user: User, conversation_id: int):
    conv = messaging.get_for(db, user, conversation_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    return conv


def _rate_limited(request: Request, user: User) -> bool:
    key = f"user:{user.id}"
    if messaging.send_limiter.is_blocked(key):
        flash(request, "You've sent a lot of messages in the last hour. Please wait a little.", "error")
        return True
    messaging.send_limiter.hit(key)
    return False


@router.get("/messages")
def inbox(request: Request, db: DB, user: CurrentUser, page: int = 1):
    rows, pages = messaging.inbox(db, user, page)
    return render(request, "messages/inbox.html", user=user, rows=rows, page=min(max(1, page), pages), pages=pages)


def _new_page(request: Request, db, user: User, form: dict, error: str | None = None, status_code: int = 200):
    req = None
    if str(form.get("request_id") or "").isdigit():
        req = db.get(PrintRequest, int(form["request_id"]))
        if req is not None and not user.is_admin and req.requester_id != user.id:
            req = None
    return render(request, "messages/new.html", user=user, form=form, error=error, status_code=status_code,
                  linked=req, recipients=messaging.recipients_for_admin(db) if user.is_admin else [])


@router.get("/messages/new")
def new_message_page(request: Request, db: DB, user: CurrentUser, request_id: str = "", to: str = ""):
    form = {"request_id": request_id, "to": to, "subject": ""}
    if request_id.isdigit():
        pr = db.get(PrintRequest, int(request_id))
        if pr is not None and (user.is_admin or pr.requester_id == user.id):
            form["subject"] = pr.title[:messaging.MAX_SUBJECT]
            if user.is_admin and not to:
                form["to"] = str(pr.requester_id)
    return _new_page(request, db, user, form)


@router.post("/messages/new", dependencies=[CSRF])
def new_message(request: Request, db: DB, user: CurrentUser, background: BackgroundTasks,
                subject: Annotated[str, Form()] = "", body: Annotated[str, Form()] = "",
                request_id: Annotated[str, Form()] = "", to: Annotated[str, Form()] = ""):
    form = {"subject": subject, "body": body, "request_id": request_id, "to": to}
    subject, body = " ".join(subject.split())[:messaging.MAX_SUBJECT], body.strip()[:messaging.MAX_BODY]
    if not subject or not body:
        return _new_page(request, db, user, form, "Add a subject and a message.", 400)

    pr = None
    if request_id.strip():
        pr = get_visible_request(db, int(request_id), user) if request_id.strip().isdigit() else None
        if pr is None:
            return _new_page(request, db, user, form, "That request can't be linked.", 400)

    if user.is_admin:
        other = db.get(User, int(to)) if to.strip().isdigit() else None
        if other is None or not other.is_active or other.is_admin:
            return _new_page(request, db, user, form, "Choose who to send it to.", 400)
        if pr is not None and pr.requester_id != other.id:
            return _new_page(request, db, user, form, "That request belongs to someone else.", 400)
    else:
        other = user  # users always write to the printer, in their own conversation

    if _rate_limited(request, user):
        return _new_page(request, db, user, form, status_code=429)
    msg = messaging.start(db, user, other, subject, body, pr)
    db.commit()
    background.add_task(mailer.notify_message, msg.id)
    flash(request, "Message sent.", "success")
    return RedirectResponse(f"/messages/{msg.conversation_id}", status_code=303)


@router.get("/messages/{conversation_id}")
def conversation(request: Request, db: DB, user: CurrentUser, conversation_id: int):
    conv = _conversation(db, user, conversation_id)
    if conv.unread_for(user.is_admin):
        messaging.mark(conv, user, "read")
        db.commit()
    return render(request, "messages/conversation.html", user=user, conv=conv)


@router.post("/messages/{conversation_id}/reply", dependencies=[CSRF])
def reply(request: Request, db: DB, user: CurrentUser, background: BackgroundTasks, conversation_id: int,
          body: Annotated[str, Form()] = ""):
    conv = _conversation(db, user, conversation_id)
    body = body.strip()[:messaging.MAX_BODY]
    if not body:
        flash(request, "Write a message first.", "error")
    elif conv.user.is_active and not _rate_limited(request, user):
        msg = messaging.post(db, conv, user, body)
        db.commit()
        background.add_task(mailer.notify_message, msg.id)
        flash(request, "Reply sent.", "success")
    elif not conv.user.is_active:
        flash(request, "That account is disabled, so it can't receive messages.", "error")
    return RedirectResponse(f"/messages/{conv.id}#latest", status_code=303)


@router.post("/messages/bulk", dependencies=[CSRF])
async def bulk(request: Request, db: DB, user: CurrentUser):
    form = await request.form()
    action = str(form.get("action") or "")
    ids = [int(v) for v in form.getlist("ids") if str(v).isdigit()]
    if action not in ("read", "unread", "delete") or not ids:
        flash(request, "Tick at least one conversation first.", "error")
        return RedirectResponse("/messages", status_code=303)
    done = 0
    for cid in ids[:500]:
        conv = messaging.get_for(db, user, cid)
        if conv is not None:
            messaging.mark(conv, user, action)
            done += 1
    db.commit()
    verb = {"read": "marked as read", "unread": "marked as unread", "delete": "deleted"}[action]
    flash(request, f"{done} conversation{'s' if done != 1 else ''} {verb}.", "success")
    return RedirectResponse("/messages", status_code=303)


@router.post("/messages/{conversation_id}/{action}", dependencies=[CSRF])
def mark(request: Request, db: DB, user: CurrentUser, conversation_id: int, action: str):
    if action not in ("unread", "delete"):
        raise HTTPException(status_code=404)
    conv = _conversation(db, user, conversation_id)
    messaging.mark(conv, user, action)
    db.commit()
    flash(request, "Conversation deleted." if action == "delete" else "Marked as unread.", "success")
    return RedirectResponse("/messages", status_code=303)
