"""Notification emails over SMTP.

Notifications run as background tasks (after the HTTP response is sent) with
their own DB session, so a slow or broken mail server never blocks the site.
Failures are logged and shown on the admin Email page.
"""

from __future__ import annotations

import logging
import re
import smtplib
import ssl
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import crypto, filament, photos
from .config import settings
from .db import SessionLocal
from .features import get_settings as get_features
from .models import REQUESTER_LABELS, EmailSettings, Message, PrintRequest, Status, StatusEvent, User, utcnow

log = logging.getLogger("printrequest.mail")

SMTP_TIMEOUT = 20
SECURITY_MODES = ("starttls", "ssl", "none")
EMAIL_RE = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")

_env = Environment(
    loader=FileSystemLoader(str(Path(__file__).parent / "templates" / "email")),
    autoescape=select_autoescape(["html"]),
    trim_blocks=True,
    lstrip_blocks=True,
)


class MailNotConfigured(Exception):
    pass


def is_email(value: str) -> bool:
    return bool(EMAIL_RE.match(value.strip()))


def parse_addresses(raw: str | None) -> list[str]:
    return [a.strip() for a in re.split(r"[,;\s]+", raw or "") if a.strip()]


def get_settings(db: Session) -> EmailSettings:
    cfg = db.get(EmailSettings, 1)
    if cfg is None:
        cfg = EmailSettings(id=1)
        db.add(cfg)
        db.commit()
    return cfg


@dataclass
class Email:
    """Content for one notification; rendered into text + HTML by templates/email/."""

    subject: str
    heading: str
    paragraphs: list[str] = field(default_factory=list)
    details: list[tuple[str, str]] = field(default_factory=list)
    note: str | None = None
    note_label: str = "Note"
    button_text: str | None = None
    url: str | None = None
    footer: str = ""
    # (filename, media type, bytes)
    attachments: list[tuple[str, str, bytes]] = field(default_factory=list)


def _one_line(value: str) -> str:
    return re.sub(r"[\r\n]+", " ", value).strip()


def build_message(cfg: EmailSettings, to: str, email: Email) -> EmailMessage:
    ctx = {"e": email, "app_name": settings.app_name}
    msg = EmailMessage()
    msg["Subject"] = _one_line(email.subject)[:250]
    msg["From"] = formataddr((_one_line(cfg.from_name or settings.app_name), cfg.from_address or ""))
    msg["To"] = to
    if cfg.reply_to:
        msg["Reply-To"] = cfg.reply_to
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = make_msgid(domain=(cfg.from_address or "localhost").rsplit("@", 1)[-1])
    msg.set_content(_env.get_template("message.txt").render(ctx))
    msg.add_alternative(_env.get_template("message.html").render(ctx), subtype="html")
    for name, media_type, data in email.attachments:
        maintype, subtype = media_type.split("/", 1)
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
    return msg


def deliver(cfg: EmailSettings, messages: list[EmailMessage]) -> None:
    """Open one SMTP connection and send every message. Raises on failure."""
    if not cfg.is_configured:
        raise MailNotConfigured("Email isn't configured (SMTP server and From address are required).")
    password = crypto.decrypt(cfg.smtp_password_enc)
    if cfg.smtp_password_enc and password is None:
        raise MailNotConfigured("The saved SMTP password can't be decrypted (SECRET_KEY changed?). Re-enter it.")
    context = ssl.create_default_context()
    if cfg.smtp_security == "ssl":
        smtp = smtplib.SMTP_SSL(cfg.smtp_host, cfg.smtp_port, timeout=SMTP_TIMEOUT, context=context)
    else:
        smtp = smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=SMTP_TIMEOUT)
    try:
        smtp.ehlo()
        if cfg.smtp_security == "starttls":
            smtp.starttls(context=context)
            smtp.ehlo()
        if cfg.smtp_username:
            smtp.login(cfg.smtp_username, password or "")
        for msg in messages:
            smtp.send_message(msg)
    finally:
        try:
            smtp.quit()
        except smtplib.SMTPException:
            smtp.close()


def send(db: Session, recipients: list[str], email: Email, *, force: bool = False) -> str | None:
    """Send `email` to each recipient separately. Returns an error message, or None on success.

    `force` sends even while notifications are switched off (test button, invites, resets).
    """
    cfg = get_settings(db)
    recipients = sorted({r for r in recipients if r and is_email(r)})
    if not recipients or (not cfg.enabled and not force):
        return None
    try:
        deliver(cfg, [build_message(cfg, to, email) for to in recipients])
    except (MailNotConfigured, smtplib.SMTPException, OSError, ValueError) as exc:
        error = f"{type(exc).__name__}: {exc}"[:1000]
        log.warning("Email to %s failed: %s", ", ".join(recipients), error)
        cfg.last_error, cfg.last_error_at = error, utcnow()
        db.commit()
        return error
    cfg.last_sent_at = utcnow()
    db.commit()
    log.info("Sent email %r to %s", email.subject, ", ".join(recipients))
    return None


def _url(path: str) -> str:
    return f"{settings.base_url}{path}"


def _subject(text: str) -> str:
    return f"[{settings.app_name}] {text}"


def _request_details(pr: PrintRequest, stock_status: str | None = None) -> list[tuple[str, str]]:
    colour = (pr.color or "Any") + {"available": " (in stock)", "order": " (needs ordering)"}.get(stock_status or "", "")
    rows = [("Requested by", f"{pr.requester.display_name} ({pr.requester.email})"),
            ("Quantity", str(pr.quantity)),
            ("Material", pr.material or "Any"),
            ("Colour", colour)]
    if pr.filament_url:
        rows.append(("Filament link", pr.filament_url))
    if pr.needed_by:
        rows.append(("Needed by", pr.needed_by.isoformat()))
    if pr.source_url:
        rows.append(("Source", pr.source_url))
    rows.append(("Files", str(len(pr.files))))
    return rows


def admin_recipients(db: Session, cfg: EmailSettings) -> list[str]:
    explicit = parse_addresses(cfg.admin_recipients)
    if explicit:
        return explicit
    admins = db.scalars(
        select(User).where(User.is_admin.is_(True), User.is_active.is_(True), User.email_notifications.is_(True))
    ).all()
    return [a.email for a in admins]


# --- Notifications (run as background tasks) -------------------------------

def notify_new_request(request_id: int) -> None:
    with SessionLocal() as db:
        cfg = get_settings(db)
        pr = db.get(PrintRequest, request_id)
        if pr is None or not (cfg.enabled and cfg.notify_admin_new):
            return
        if _entered_by_admin(pr):
            return  # an admin typed it in themselves; no need to tell the admins about it
        email = Email(
            subject=_subject(f"New request: {pr.title} from {pr.requester.display_name}"),
            heading="New print request",
            paragraphs=[f"{pr.requester.display_name} requested “{pr.title}”."],
            details=_request_details(pr, filament.load_stock(db).status(pr.material, pr.color)),
            note=pr.requester_notes,
            note_label="Notes from the requester",
            button_text="Open request",
            url=_url(f"/requests/{pr.id}"),
            footer="You're receiving this because you're an admin.",
        )
        send(db, admin_recipients(db, cfg), email)


def _entered_by_admin(pr: PrintRequest) -> User | None:
    """The admin who typed this request in (for themselves or someone else), from its first history event."""
    first = pr.events[0] if pr.events else None
    actor = first.actor if first else None
    return actor if actor is not None and actor.is_admin else None


def notify_added_for_you(request_id: int) -> None:
    """Tell a requester an admin added a request on their behalf (follows their notification opt-out)."""
    with SessionLocal() as db:
        cfg = get_settings(db)
        pr = db.get(PrintRequest, request_id)
        if pr is None or not (cfg.enabled and cfg.notify_requester):
            return
        user, admin = pr.requester, _entered_by_admin(pr)
        if admin is None or admin.id == user.id or not (user.is_active and user.email_notifications):
            return
        email = Email(
            subject=_subject(f"{admin.display_name} added a print request for you: {pr.title}"),
            heading="A print request was added for you",
            paragraphs=[f"{admin.display_name} added “{pr.title}” to your print requests.",
                        "You can follow it, add files or notes, and you'll hear when it moves along."],
            details=[(k, v) for k, v in _request_details(pr) if k != "Requested by"],
            button_text="View the request",
            url=_url(f"/requests/{pr.id}"),
            footer="You can turn these emails off on your Account page.",
        )
        send(db, [user.email], email)


def notify_cancelled(request_id: int) -> None:
    with SessionLocal() as db:
        cfg = get_settings(db)
        pr = db.get(PrintRequest, request_id)
        if pr is None or not (cfg.enabled and cfg.notify_admin_cancelled):
            return
        email = Email(
            subject=_subject(f"Request cancelled: {pr.title}"),
            heading="Request cancelled",
            paragraphs=[f"{pr.requester.display_name} cancelled their request “{pr.title}”."],
            button_text="Open request",
            url=_url(f"/requests/{pr.id}"),
            footer="You're receiving this because you're an admin.",
        )
        send(db, admin_recipients(db, cfg), email)


STATUS_MESSAGES = {
    Status.PLANNED: "Good news! Your request “{title}” has been selected for printing.",
    Status.PRINTING: "Your request “{title}” is on the printer now.",
    Status.COMPLETED: "Your request “{title}” is finished and ready.",
    Status.REJECTED: "Sorry, your request “{title}” won't be printed.",
    Status.PENDING: "Your request “{title}” is back in the queue awaiting review.",
    Status.CANCELLED: "Your request “{title}” was cancelled.",
}


def notify_status_change(event_id: int) -> None:
    with SessionLocal() as db:
        cfg = get_settings(db)
        event = db.get(StatusEvent, event_id)
        if event is None or not (cfg.enabled and cfg.notify_requester):
            return
        pr = event.request
        user = pr.requester
        if event.actor_id == user.id or not (user.is_active and user.email_notifications):
            return
        status = Status(event.to_status)
        note_only = event.from_status == event.to_status
        if not note_only and status.value not in cfg.status_set:
            return
        label = REQUESTER_LABELS[status]
        if note_only:
            subject, heading = f"New note on “{pr.title}”", "There's a new note on your request"
            paragraphs = [f"Your request “{pr.title}” is still: {label}."]
        else:
            subject, heading = f"{pr.title}: {label}", label
            paragraphs = [STATUS_MESSAGES[status].format(title=pr.title)]
        attached: list[tuple[str, str, bytes]] = []
        if status == Status.COMPLETED and not note_only:
            attached, skipped = photos.attachments(pr)
            paragraphs += _photo_lines(len(attached), skipped)
        email = Email(
            subject=_subject(subject),
            heading=heading,
            paragraphs=paragraphs,
            note=event.note,
            note_label="Reason" if status == Status.REJECTED and not note_only else "Note from the printer",
            button_text="View your request",
            url=_url(f"/requests/{pr.id}"),
            footer="You can turn these emails off on your Account page.",
            attachments=attached,
        )
        send(db, [user.email], email)


def _photo_lines(attached: int, skipped: int) -> list[str]:
    lines = []
    if attached:
        lines.append(f"{attached} photo{'s' if attached != 1 else ''} of the finished print "
                     f"{'are' if attached != 1 else 'is'} attached.")
    if skipped:
        lines.append(f"{skipped} more photo{'s' if skipped != 1 else ''} didn't fit in this email; "
                     "you'll find them on the request page.")
    return lines


def send_photos(db: Session, pr: PrintRequest) -> str | None:
    """The admin's "Email photos to requester" button. Returns an error message, or None when sent."""
    user = pr.requester
    if not user.is_active:
        return "That account is deactivated."
    if not user.email_notifications:
        return f"{user.display_name} has turned off email notifications."
    attached, skipped = photos.attachments(pr)
    if not attached:
        return "There are no photos to send."
    email = Email(
        subject=_subject(f"Photos of your finished print: {pr.title}"),
        heading="Photos of your finished print",
        paragraphs=[f"Here's how “{pr.title}” turned out.", *_photo_lines(len(attached), skipped)],
        button_text="View your request",
        url=_url(f"/requests/{pr.id}"),
        footer="You can turn these emails off on your Account page.",
        attachments=attached,
    )
    return send(db, [user.email], email, force=True)


# --- Messages ------------------------------------------------------------------
# Users only get told a message is waiting (the text stays in the app). Admins get who it's from
# and the message itself: right away, in a daily digest, or not at all (their Account page).

def notify_message(message_id: int) -> None:
    with SessionLocal() as db:
        cfg = get_settings(db)
        msg = db.get(Message, message_id)
        if msg is None or not cfg.enabled or not get_features(db).messages:
            return
        conv = msg.conversation
        url = _url(f"/messages/{conv.id}")
        if msg.from_admin:
            user = conv.user
            if not (user.is_active and user.email_notifications):
                return
            email = Email(
                subject=_subject("You have a new message"),
                heading="You have a new message",
                paragraphs=[f"There's a new message for you about “{conv.subject}”.",
                            "Sign in to read it and reply."],
                button_text="Read the message",
                url=url,
                footer="You can turn these emails off on your Account page.",
            )
            send(db, [user.email], email)
            return
        admins = db.scalars(select(User).where(User.is_admin.is_(True), User.is_active.is_(True),
                                               User.message_email == "instant")).all()
        sender = msg.sender.display_name if msg.sender else "A user"
        email = Email(
            subject=_subject(f"Message from {sender}: {conv.subject}"),
            heading=f"New message from {sender}",
            paragraphs=[f"{sender} ({conv.user.email}) wrote about “{conv.subject}”:"],
            details=[("Request", conv.request.title)] if conv.request else [],
            note=msg.body,
            note_label="Message",
            button_text="Reply",
            url=url,
            footer="Change how you get message emails on your Account page.",
        )
        send(db, [a.email for a in admins], email)


def send_digest(db: Session, admin: User, messages: list[Message]) -> str | None:
    """One email listing every message from users since the last digest. Returns an error, or None."""
    threads: dict[int, list[Message]] = {}
    for m in messages:
        threads.setdefault(m.conversation_id, []).append(m)
    lines = []
    for msgs in threads.values():
        conv = msgs[0].conversation
        lines.append(f"“{conv.subject}” from {conv.user.display_name}: {_url(f'/messages/{conv.id}')}")
        for m in msgs:
            when = m.created_at.strftime("%d %b %H:%M UTC")
            lines.append(f"  {when}: {m.body}")
        lines.append("")
    count = len(messages)
    email = Email(
        subject=_subject(f"Daily messages: {count} new message{'s' if count != 1 else ''}"),
        heading="Your daily message digest",
        paragraphs=[f"{count} new message{'s' if count != 1 else ''} from users in "
                    f"{len(threads)} conversation{'s' if len(threads) != 1 else ''}."],
        note="\n".join(lines).strip(),
        note_label="Messages",
        button_text="Open your messages",
        url=_url("/messages"),
        footer="Change how you get message emails on your Account page.",
    )
    return send(db, [admin.email], email)


# --- Account emails ----------------------------------------------------------
# Invites and resets are sent whenever SMTP is configured, even while status
# notifications are switched off (otherwise turning notifications off would
# silently break password resets).

def can_send_account_email(db: Session) -> bool:
    return get_settings(db).is_configured


def send_invite(db: Session, to: str, url: str, inviter: User, expires_at) -> str | None:
    email = Email(
        subject=_subject(f"{inviter.display_name} invited you to request 3D prints"),
        heading="You're invited",
        paragraphs=[f"{inviter.display_name} has invited you to {settings.app_name}, where you can request "
                    "3D prints and follow them from submitted to finished.",
                    f"Create your account with this address ({to}). The link works once and expires "
                    f"on {expires_at:%d %b %Y}."],
        button_text="Create your account",
        url=url,
        footer="If you weren't expecting this, you can ignore it.",
    )
    return send(db, [to], email, force=True)


def send_reset(db: Session, to: str, url: str, hours: int, by_admin: bool) -> str | None:
    who = "An admin started a password reset" if by_admin else "Someone asked to reset the password"
    email = Email(
        subject=_subject("Reset your password"),
        heading="Reset your password",
        paragraphs=[f"{who} for your {settings.app_name} account ({to}).",
                    f"The link works once and expires in {hours} hour{'s' if hours != 1 else ''}. "
                    "Your current password keeps working until you choose a new one."],
        button_text="Choose a new password",
        url=url,
        footer="If you didn't ask for this, ignore this email. Your password won't change.",
    )
    return send(db, [to], email, force=True)


def send_reset_background(user_id: int, url: str, hours: int) -> None:
    """For the public 'forgot password' form: sent after the response, so timing reveals nothing."""
    with SessionLocal() as db:
        user = db.get(User, user_id)
        if user is not None and user.is_active:
            send_reset(db, user.email, url, hours, by_admin=False)


def send_test(db: Session, to: str) -> str | None:
    email = Email(
        subject=_subject("Test email"),
        heading="Email is working",
        paragraphs=["This is a test message from your print request site. If you can read this, "
                    "notifications are set up correctly."],
        button_text="Open the site",
        url=_url("/"),
    )
    return send(db, [to], email, force=True)
