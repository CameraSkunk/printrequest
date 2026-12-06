from __future__ import annotations

import enum
from datetime import UTC, date, datetime

from sqlalchemy import Date, DateTime, Float, ForeignKey, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def utcnow() -> datetime:
    """Naive UTC timestamp (SQLite has no timezone support)."""
    return datetime.now(UTC).replace(tzinfo=None)


class Status(enum.StrEnum):
    PENDING = "pending"
    PLANNED = "planned"
    PRINTING = "printing"
    COMPLETED = "completed"
    REJECTED = "rejected"
    CANCELLED = "cancelled"


# How the admin sees each status
ADMIN_LABELS = {
    Status.PENDING: "Pending",
    Status.PLANNED: "Planned",
    Status.PRINTING: "Printing",
    Status.COMPLETED: "Completed",
    Status.REJECTED: "Rejected",
    Status.CANCELLED: "Cancelled",
}

# How the requester sees each status
REQUESTER_LABELS = {
    Status.PENDING: "Awaiting review",
    Status.PLANNED: "Selected",
    Status.PRINTING: "In progress",
    Status.COMPLETED: "Completed",
    Status.REJECTED: "Rejected",
    Status.CANCELLED: "Cancelled",
}

BOARD_COLUMNS = [Status.PENDING, Status.PLANNED, Status.PRINTING, Status.COMPLETED, Status.REJECTED]
OPEN_STATUSES = {Status.PENDING, Status.PLANNED, Status.PRINTING}
ARCHIVABLE_STATUSES = {Status.COMPLETED, Status.REJECTED}


class TokenKind(enum.StrEnum):
    INVITE = "invite"
    RESET = "reset"


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(100))
    password_hash: Mapped[str] = mapped_column(String(255))
    is_admin: Mapped[bool] = mapped_column(default=False)
    is_active: Mapped[bool] = mapped_column(default=True)
    # Bumped on password change / deactivation to invalidate existing sessions.
    session_version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Users can opt out of notification emails on their Account page.
    email_notifications: Mapped[bool] = mapped_column(default=True, server_default=text("1"))
    # Admins only: how new messages from users reach them by email ("instant", "digest" or "off"),
    # and when the daily digest goes out (local time in digest_tz).
    message_email: Mapped[str] = mapped_column(String(10), default="instant", server_default="instant")
    digest_time: Mapped[str] = mapped_column(String(5), default="08:00", server_default="08:00")
    digest_tz: Mapped[str] = mapped_column(String(64), default="UTC", server_default="UTC")
    digest_last_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    requests: Mapped[list[PrintRequest]] = relationship(back_populates="requester")


class Token(Base):
    """One-time tokens for invites and password resets. Only the SHA-256 hash is stored."""

    __tablename__ = "tokens"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(20), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    note: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # Invites: the address it was emailed to. The new account must use this address.
    email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # For resets: the account being reset. For invites: the account created from it.
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    user: Mapped[User | None] = relationship(foreign_keys=[user_id])

    @property
    def is_usable(self) -> bool:
        return self.used_at is None and self.revoked_at is None and self.expires_at > utcnow()


class PrintRequest(Base):
    __tablename__ = "print_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    requester_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)

    source_url: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    source_site: Mapped[str] = mapped_column(String(30), default="upload")
    title: Mapped[str] = mapped_column(String(300))
    author: Mapped[str | None] = mapped_column(String(200), nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    thumbnail: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # none | queued | ok | partial | failed
    scrape_status: Mapped[str] = mapped_column(String(20), default="none")
    scrape_message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # JSON with site-specific facts, e.g. {"makerworld": {"design_id", "license", "profiles": [...]}}
    source_meta: Mapped[str | None] = mapped_column(Text, nullable=True)

    quantity: Mapped[int] = mapped_column(Integer, default=1)
    material: Mapped[str | None] = mapped_column(String(50), nullable=True)
    color: Mapped[str | None] = mapped_column(String(50), nullable=True)
    # Where to buy the filament, when the requester asks for one that isn't in stock.
    filament_url: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    needed_by: Mapped[date | None] = mapped_column(Date, nullable=True)
    requester_notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    status: Mapped[str] = mapped_column(String(20), default=Status.PENDING, index=True)
    # Shown to the requester (e.g. the reason a request was rejected).
    admin_note: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    status_changed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # Admin-only tidying: finished requests moved off the board into the compact Archive column.
    archived_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    # Set when an admin changes the request (filament, files); cleared when the requester opens it.
    admin_changed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Set when the requester removes a finished request from their own list; admins still see it.
    requester_hidden_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    requester: Mapped[User] = relationship(back_populates="requests")
    files: Mapped[list[RequestFile]] = relationship(
        back_populates="request", cascade="all, delete-orphan", order_by="RequestFile.id"
    )
    events: Mapped[list[StatusEvent]] = relationship(
        back_populates="request", cascade="all, delete-orphan", order_by="StatusEvent.id"
    )
    photos: Mapped[list[CompletionPhoto]] = relationship(
        back_populates="request", cascade="all, delete-orphan", order_by="CompletionPhoto.id"
    )

    @property
    def meta(self) -> dict:
        import json

        try:
            return json.loads(self.source_meta) if self.source_meta else {}
        except ValueError:
            return {}

    @property
    def makerworld(self) -> dict:
        return self.meta.get("makerworld") or {}

    @property
    def status_enum(self) -> Status:
        return Status(self.status)

    @property
    def admin_label(self) -> str:
        return ADMIN_LABELS[self.status_enum]

    @property
    def requester_label(self) -> str:
        return REQUESTER_LABELS[self.status_enum]


class RequestFile(Base):
    __tablename__ = "request_files"

    id: Mapped[int] = mapped_column(primary_key=True)
    request_id: Mapped[int] = mapped_column(
        ForeignKey("print_requests.id", ondelete="CASCADE"), index=True
    )
    original_name: Mapped[str] = mapped_column(String(255))
    stored_name: Mapped[str] = mapped_column(String(100))
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    origin: Mapped[str] = mapped_column(String(20))  # scraped | uploaded
    origin_url: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    uploaded_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # Cost-estimate measurements, filled in the first time they're needed (see app/estimate.py).
    # measure_status: None = not measured yet, "ok", or "unreadable".
    measure_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    volume_cm3: Mapped[float | None] = mapped_column(Float, nullable=True)
    area_cm2: Mapped[float | None] = mapped_column(Float, nullable=True)
    sliced_grams: Mapped[float | None] = mapped_column(Float, nullable=True)

    request: Mapped[PrintRequest] = relationship(back_populates="files")


class CompletionPhoto(Base):
    """A photo of the finished print, sent with the "Completed" email. Removed when the request is archived."""

    __tablename__ = "completion_photos"

    id: Mapped[int] = mapped_column(primary_key=True)
    request_id: Mapped[int] = mapped_column(
        ForeignKey("print_requests.id", ondelete="CASCADE"), index=True
    )
    original_name: Mapped[str] = mapped_column(String(255))
    stored_name: Mapped[str] = mapped_column(String(100))
    media_type: Mapped[str] = mapped_column(String(30))
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    uploaded_by_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    request: Mapped[PrintRequest] = relationship(back_populates="photos")


class Filament(Base):
    """A filament the admin has on hand (Admin → Filament)."""

    __tablename__ = "filaments"

    id: Mapped[int] = mapped_column(primary_key=True)
    brand: Mapped[str] = mapped_column(String(100))
    material: Mapped[str] = mapped_column(String(30), index=True)  # one of filament.MATERIALS
    color: Mapped[str | None] = mapped_column(String(50), nullable=True)
    spools: Mapped[int | None] = mapped_column(Integer, nullable=True)  # blank = not counted
    cost_per_kg_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    @property
    def cost_per_kg(self) -> str:
        return f"{self.cost_per_kg_cents / 100:.2f}" if self.cost_per_kg_cents is not None else ""


class EstimateSettings(Base):
    """Single row (id=1): assumptions behind cost estimates (Admin → Filament)."""

    __tablename__ = "estimate_settings"

    id: Mapped[int] = mapped_column(primary_key=True)
    currency: Mapped[str] = mapped_column(String(5), default="$")
    infill_percent: Mapped[int] = mapped_column(Integer, default=15)
    wall_mm: Mapped[float] = mapped_column(Float, default=1.0)


class FeatureSettings(Base):
    """Single row (id=1): optional features the admin can switch off (Admin → Features)."""

    __tablename__ = "feature_settings"

    id: Mapped[int] = mapped_column(primary_key=True)
    # everyone | admins | off
    estimates: Mapped[str] = mapped_column(String(10), default="everyone", server_default="everyone")
    filament_choice: Mapped[bool] = mapped_column(default=True, server_default=text("1"))
    messages: Mapped[bool] = mapped_column(default=True, server_default=text("1"))
    # Optional Venmo box on requesters' request pages. Off by default; switching it off clears the details.
    venmo: Mapped[bool] = mapped_column(default=False, server_default=text("0"))
    venmo_username: Mapped[str | None] = mapped_column(String(30), nullable=True)
    venmo_message: Mapped[str | None] = mapped_column(String(300), nullable=True)


class Conversation(Base):
    """A message thread between one user and the printer (all admins share the printer's side).

    Each side has its own read and deleted marks: deleting hides the thread for that side only,
    until a newer message arrives.
    """

    __tablename__ = "conversations"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    request_id: Mapped[int | None] = mapped_column(
        ForeignKey("print_requests.id", ondelete="SET NULL"), nullable=True, index=True
    )
    subject: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_message_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    last_from_user_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_from_admin_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    user_read_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    admin_read_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    user_deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    admin_deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    user: Mapped[User] = relationship()
    request: Mapped[PrintRequest | None] = relationship()
    messages: Mapped[list[Message]] = relationship(
        back_populates="conversation", cascade="all, delete-orphan", order_by="Message.id"
    )

    def unread_for(self, admin_side: bool) -> bool:
        incoming = self.last_from_user_at if admin_side else self.last_from_admin_at
        read = self.admin_read_at if admin_side else self.user_read_at
        return incoming is not None and (read is None or incoming > read)

    def hidden_for(self, admin_side: bool) -> bool:
        deleted = self.admin_deleted_at if admin_side else self.user_deleted_at
        return deleted is not None and deleted >= self.last_message_at


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"), index=True)
    sender_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    from_admin: Mapped[bool] = mapped_column(default=False)
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)

    conversation: Mapped[Conversation] = relationship(back_populates="messages")
    sender: Mapped[User | None] = relationship()


class StatusEvent(Base):
    __tablename__ = "status_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    request_id: Mapped[int] = mapped_column(
        ForeignKey("print_requests.id", ondelete="CASCADE"), index=True
    )
    actor_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    from_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    to_status: Mapped[str] = mapped_column(String(20))
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # None for status changes and notes; "change" when an admin changed the request itself.
    kind: Mapped[str | None] = mapped_column(String(20), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    request: Mapped[PrintRequest] = relationship(back_populates="events")
    actor: Mapped[User | None] = relationship()


# Statuses a requester can be emailed about (admin picks which on the Email page).
NOTIFIABLE_STATUSES = [Status.PLANNED, Status.PRINTING, Status.COMPLETED, Status.REJECTED, Status.PENDING]
DEFAULT_NOTIFY_STATUSES = "planned,printing,completed,rejected"


class EmailSettings(Base):
    """SMTP configuration + notification rules. Single row (id=1), edited at /admin/email."""

    __tablename__ = "email_settings"

    id: Mapped[int] = mapped_column(primary_key=True)
    enabled: Mapped[bool] = mapped_column(default=False)

    smtp_host: Mapped[str | None] = mapped_column(String(255), nullable=True)
    smtp_port: Mapped[int] = mapped_column(Integer, default=587)
    # starttls | ssl | none
    smtp_security: Mapped[str] = mapped_column(String(10), default="starttls")
    smtp_username: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Encrypted with a key derived from SECRET_KEY (see app/crypto.py). Never sent back to the browser.
    smtp_password_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    from_address: Mapped[str | None] = mapped_column(String(255), nullable=True)
    from_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    reply_to: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # Comma-separated; empty = every active admin.
    admin_recipients: Mapped[str | None] = mapped_column(Text, nullable=True)
    notify_admin_new: Mapped[bool] = mapped_column(default=True)
    notify_admin_cancelled: Mapped[bool] = mapped_column(default=True)
    notify_requester: Mapped[bool] = mapped_column(default=True)
    notify_statuses: Mapped[str] = mapped_column(String(200), default=DEFAULT_NOTIFY_STATUSES)

    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_error_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    @property
    def status_set(self) -> set[str]:
        return {s.strip() for s in (self.notify_statuses or "").split(",") if s.strip()}

    @property
    def is_configured(self) -> bool:
        return bool(self.smtp_host and self.from_address)


class MakerworldSettings(Base):
    """The admin's MakerWorld sign-in, used only to download 3MF files on request. Single row (id=1)."""

    __tablename__ = "makerworld_settings"

    id: Mapped[int] = mapped_column(primary_key=True)
    # The session token from the makerworld.com `token` cookie, encrypted with app/crypto.py.
    token_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    connected_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # MakerWorld's CAPTCHA block is per IP and clears by itself; retrying into it extends it.
    captcha_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_download_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_error_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    @property
    def connected(self) -> bool:
        return bool(self.token_enc)
