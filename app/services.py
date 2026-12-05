from __future__ import annotations

from sqlalchemy.orm import Session

from .models import OPEN_STATUSES, PrintRequest, Status, StatusEvent, User, utcnow


def change_status(
    db: Session, pr: PrintRequest, to: Status, actor: User, note: str | None = None
) -> StatusEvent | None:
    """Apply a status change / note. Returns the history event, or None if nothing changed."""
    note = (note or "").strip() or None
    previous = pr.status
    if previous != to:
        pr.status = to
        pr.status_changed_at = utcnow()
        if to in OPEN_STATUSES:
            pr.archived_at = None  # reopening (e.g. for a reprint) brings it back onto the board
            pr.requester_hidden_at = None  # ...and back into the requester's list
    if note:
        # Notes sent with a status change are visible to the requester.
        pr.admin_note = note
    elif to == Status.REJECTED and previous != to:
        pr.admin_note = None
    if previous != to or note:
        event = StatusEvent(request=pr, actor_id=actor.id, from_status=previous, to_status=to, note=note)
        db.add(event)
        return event
    return None


def describe_filament(material: str | None, color: str | None) -> str:
    return f"{material or 'Any type'}, {color or 'any colour'}"


def record_admin_change(db: Session, pr: PrintRequest, actor: User, what: str) -> None:
    """Log an admin's change to a request in its history, and flag it for the requester.

    The flag ("Changed" next to the status) stays until the requester opens the request. Changes an
    admin makes to their own request aren't flagged.
    """
    if not actor.is_admin:
        return
    db.add(StatusEvent(request=pr, actor_id=actor.id, from_status=pr.status, to_status=pr.status,
                       note=what, kind="change"))
    if actor.id != pr.requester_id:
        pr.admin_changed_at = utcnow()
