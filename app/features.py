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
        cfg = FeatureSettings(id=1, estimates="everyone", filament_choice=True, messages=True)
        db.add(cfg)
        db.commit()
    return cfg


@dataclass(frozen=True)
class Features:
    """A plain snapshot of the switches, safe to use after its database session closes."""

    estimates: str = "everyone"
    filament_choice: bool = True
    messages: bool = True

    def show_estimate(self, user: User | None) -> bool:
        if user is None:
            return False
        return self.estimates == "everyone" or (self.estimates == "admins" and user.is_admin)


def snapshot(db: Session) -> Features:
    cfg = get_settings(db)
    return Features(estimates=cfg.estimates, filament_choice=cfg.filament_choice, messages=cfg.messages)


def current() -> Features:
    with SessionLocal() as db:
        return snapshot(db)
