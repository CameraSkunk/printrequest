"""Optional features the admin can switch off under Admin → Features.

Everything is on by default. Switching a feature off hides it and blocks its routes; nothing is
deleted, so switching it back on brings back what was there.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from .db import SessionLocal
from .models import FeatureSettings, User

ESTIMATE_CHOICES = {
    "everyone": "Requesters and admins",
    "admins": "Admins only",
    "off": "Off",
}


def get_settings(db: Session) -> FeatureSettings:
    cfg = db.get(FeatureSettings, 1)
    if cfg is None:
        cfg = FeatureSettings(id=1, estimates="everyone", filament_choice=True, messages=True, venmo=False)
        db.add(cfg)
        db.commit()
    return cfg


@dataclass(frozen=True)
class Features:
    """A plain snapshot of the switches, safe to use after its database session closes."""

    estimates: str = "everyone"
    filament_choice: bool = True
    messages: bool = True
    venmo_username: str | None = None  # set only while the Venmo box is switched on
    venmo_message: str | None = None

    def show_estimate(self, user: User | None) -> bool:
        if user is None:
            return False
        return self.estimates == "everyone" or (self.estimates == "admins" and user.is_admin)

    def show_venmo(self, pr, user: User | None) -> bool:
        """The Venmo box: on the requester's own request pages (admins see it too, labelled), never on
        rejected or cancelled requests."""
        if user is None or not self.venmo_username or pr.status in ("rejected", "cancelled"):
            return False
        return user.id == pr.requester_id or user.is_admin


def snapshot(db: Session) -> Features:
    cfg = get_settings(db)
    return Features(estimates=cfg.estimates, filament_choice=cfg.filament_choice, messages=cfg.messages,
                    venmo_username=cfg.venmo_username if cfg.venmo else None,
                    venmo_message=cfg.venmo_message if cfg.venmo else None)


def current() -> Features:
    with SessionLocal() as db:
        return snapshot(db)
