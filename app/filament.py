"""Filament on hand (Admin → Filament) and whether a request's material/colour is in stock.

Availability is worked out live from the inventory, so a request that needed ordering shows as
available as soon as the admin adds that filament.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Filament

# Filament types offered in the pulldowns, with a typical density in g/cm³ (for cost estimates).
MATERIALS: dict[str, float] = {
    "PLA": 1.24,
    "PLA+": 1.24,
    "PLA Matte": 1.32,
    "PLA Silk": 1.32,
    "PLA-CF": 1.22,
    "PETG": 1.27,
    "PETG-CF": 1.30,
    "ABS": 1.04,
    "ASA": 1.07,
    "TPU": 1.21,
    "PC": 1.20,
    "PA (Nylon)": 1.14,
    "PA-CF": 1.20,
    "HIPS": 1.04,
    "PVA": 1.23,
    "PP": 0.90,
}


def canonical_material(value: str | None) -> str | None:
    """The MATERIALS spelling of a value (case-insensitive), or None if it isn't one."""
    if not value:
        return None
    wanted = value.strip().lower()
    return next((m for m in MATERIALS if m.lower() == wanted), None)


def norm(value: str | None) -> str:
    return " ".join((value or "").lower().split())


def in_stock(f: Filament) -> bool:
    """A blank spool count means "not counted", which still counts as on hand."""
    return f.spools is None or f.spools > 0


@dataclass
class Stock:
    """In-stock colours per material, for the request form and availability badges."""

    colours: dict[str, list[str]] = field(default_factory=dict)  # material -> display colours
    _pairs: set[tuple[str, str]] = field(default_factory=set)
    _materials: set[str] = field(default_factory=set)

    def status(self, material: str | None, color: str | None) -> str | None:
        """'available', 'order' (not in stock), or None when the requester left the material open."""
        if not material:
            return None
        m = norm(material)
        if not color:
            return "available" if m in self._materials else "order"
        return "available" if (m, norm(color)) in self._pairs else "order"


def load_stock(db: Session) -> Stock:
    stock = Stock()
    rows = db.scalars(select(Filament).order_by(Filament.material, Filament.color)).all()
    for f in rows:
        if not in_stock(f):
            continue
        stock._materials.add(norm(f.material))
        if f.color:
            pair = (norm(f.material), norm(f.color))
            if pair not in stock._pairs:
                stock._pairs.add(pair)
                stock.colours.setdefault(f.material, []).append(f.color.strip())
    return stock
