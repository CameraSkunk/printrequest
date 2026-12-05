"""Messages between users and the printer (the admins), plus the admins' daily digest.

Users only ever see their own conversations; admins share one "printer" inbox with every user's
conversations. Read and deleted marks are kept per side (user / printer).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from .db import SessionLocal
from .features import get_settings as get_features
from .models import Conversation, Message, PrintRequest, User, utcnow
from .security import RateLimiter

log = logging.getLogger("printrequest.messages")

MAX_SUBJECT = 200
MAX_BODY = 5000
PAGE_SIZE = 50
DIGEST_MAX_DAYS = 7  # a digest never reaches back further than this
DELIVERY_CHOICES = {"instant": "As each message arrives", "digest": "A daily digest", "off": "No emails"}
send_limiter = RateLimiter(max_attempts=30, window_seconds=60 * 60)  # per sender


def timezones() -> list[str]:
    return sorted(available_timezones() | {"UTC"})


def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


# --- Queries -------------------------------------------------------------------------

def _visible(user: User):
    """Conversations this user's side can see (not deleted since the last message)."""
    if user.is_admin:
        return or_(Conversation.admin_deleted_at.is_(None), Conversation.admin_deleted_at < Conversation.last_message_at)
    return and_(Conversation.user_id == user.id,
                or_(Conversation.user_deleted_at.is_(None), Conversation.user_deleted_at < Conversation.last_message_at))


def _unread(user: User):
    if user.is_admin:
        return and_(Conversation.last_from_user_at.is_not(None),
                    or_(Conversation.admin_read_at.is_(None), Conversation.last_from_user_at > Conversation.admin_read_at))
    return and_(Conversation.last_from_admin_at.is_not(None),
                or_(Conversation.user_read_at.is_(None), Conversation.last_from_admin_at > Conversation.user_read_at))


def unread_count(db: Session, user: User) -> int:
    return db.scalar(select(func.count()).select_from(Conversation).where(_visible(user), _unread(user))) or 0


def inbox(db: Session, user: User, page: int = 1) -> tuple[list[Conversation], int]:
    where = _visible(user)
    total = db.scalar(select(func.count()).select_from(Conversation).where(where)) or 0
    pages = max(1, -(-total // PAGE_SIZE))
    page = min(max(1, page), pages)
    rows = db.scalars(select(Conversation).where(where).order_by(Conversation.last_message_at.desc(), Conversation.id.desc())
                      .offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE)).all()
    return list(rows), pages


def get_for(db: Session, user: User, conversation_id: int) -> Conversation | None:
    """A conversation this user may open (owner or admin), else None."""
    conv = db.get(Conversation, conversation_id)
    if conv is None or (not user.is_admin and conv.user_id != user.id):
        return None
    return conv


def recipients_for_admin(db: Session) -> list[User]:
    """Users an admin can start a conversation with."""
    return list(db.scalars(select(User).where(User.is_active.is_(True), User.is_admin.is_(False))
                           .order_by(User.display_name)).all())


# --- Changes -------------------------------------------------------------------------

def post(db: Session, conv: Conversation, sender: User, body: str) -> Message:
    now = utcnow()
    msg = Message(conversation=conv, sender_id=sender.id, from_admin=sender.is_admin, body=body, created_at=now)
    db.add(msg)
    conv.last_message_at = now
    if sender.is_admin:
        conv.last_from_admin_at, conv.admin_read_at = now, now
    else:
        conv.last_from_user_at, conv.user_read_at = now, now
    return msg


def start(db: Session, sender: User, user: User, subject: str, body: str, request: PrintRequest | None) -> Message:
    conv = Conversation(user_id=user.id, subject=subject, request_id=request.id if request else None)
    db.add(conv)
    return post(db, conv, sender, body)


def mark(conv: Conversation, user: User, action: str) -> None:
    now = utcnow()
    side = "admin" if user.is_admin else "user"
    if action == "read":
        setattr(conv, f"{side}_read_at", now)
    elif action == "unread":
        setattr(conv, f"{side}_read_at", None)
    elif action == "delete":
        setattr(conv, f"{side}_deleted_at", now)
        setattr(conv, f"{side}_read_at", now)


# --- Daily digest --------------------------------------------------------------------

def digest_due_at(admin: User, now: datetime) -> datetime:
    """The most recent scheduled digest time (naive UTC) at or before `now` (naive UTC)."""
    tz = zone(admin.digest_tz)
    local_now = now.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz)
    try:
        hh, mm = (int(x) for x in admin.digest_time.split(":"))
        at = time(hh, mm)
    except ValueError:
        at = time(8, 0)
    scheduled = datetime.combine(local_now.date(), at, tzinfo=tz)
    if scheduled > local_now:
        scheduled -= timedelta(days=1)
    return scheduled.astimezone(ZoneInfo("UTC")).replace(tzinfo=None)


def run_due_digests(now: datetime | None = None) -> int:
    """Send every digest whose time has passed since it last went out. Returns how many were sent.

    Because it compares with the last send time, a digest missed while the server was down goes
    out at the next check. Nothing is sent while messages are switched off (no messages can be
    written then either).
    """
    from . import mailer  # avoid an import cycle

    now = now or utcnow()
    sent = 0
    with SessionLocal() as db:
        if not get_features(db).messages:
            return 0  # switched off under Admin → Features
        admins = db.scalars(select(User).where(User.is_admin.is_(True), User.is_active.is_(True),
                                               User.message_email == "digest")).all()
        for admin in admins:
            due = digest_due_at(admin, now)
            last = admin.digest_last_at
            if last is not None and last >= due:
                continue
            since = max(last or now - timedelta(days=1), now - timedelta(days=DIGEST_MAX_DAYS))
            messages = db.scalars(select(Message).join(Conversation)
                                  .where(Message.from_admin.is_(False), Message.created_at > since,
                                         Message.created_at <= now)
                                  .order_by(Message.conversation_id, Message.id)).all()
            if messages:
                error = mailer.send_digest(db, admin, list(messages))
                if error:
                    continue  # try again at the next check
                sent += 1
            admin.digest_last_at = now
            db.commit()
    return sent


async def digest_loop(interval: int = 60) -> None:
    """Background task started with the app: checks once a minute."""
    while True:
        try:
            await asyncio.to_thread(run_due_digests)
        except Exception:  # never let the loop die
            log.exception("Digest check failed")
        await asyncio.sleep(interval)
