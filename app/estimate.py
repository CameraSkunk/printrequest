"""Rough cost estimates for a request: filament weight from each file × cost per kg × quantity.

Weight comes from the slicer's own figure when a sliced 3MF has one; otherwise from the model's
shape: walls (surface area × wall thickness) are solid and the inside is filled at the infill
percentage. Supports, brims and purge aren't counted, so this is a guide, not a quote.

Cost per kg comes from Admin → Filament: the matching type and colour if listed with a price,
otherwise the average price of that type.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import geometry
from .filament import MATERIALS, canonical_material, in_stock, norm
from .models import EstimateSettings, Filament, PrintRequest, RequestFile
from .storage import file_path

log = logging.getLogger("printrequest.estimate")

CANT = "Cost estimate can't be provided"


def get_settings(db: Session) -> EstimateSettings:
    cfg = db.get(EstimateSettings, 1)
    if cfg is None:
        cfg = EstimateSettings(id=1, currency="$", infill_percent=15, wall_mm=1.0)
        db.add(cfg)
        db.commit()
    return cfg


def ensure_measured(db: Session, pr: PrintRequest) -> None:
    """Measure files that haven't been measured yet (once; the result is stored)."""
    changed = False
    for f in pr.files:
        if f.measure_status is not None:
            continue
        try:
            m = geometry.measure_file(file_path(pr.id, f.stored_name), f.original_name)
            f.measure_status, f.volume_cm3, f.area_cm2, f.sliced_grams = "ok", m.volume_cm3, m.area_cm2, m.sliced_grams
        except geometry.Unreadable as exc:
            log.info("Can't measure %s (request %s): %s", f.original_name, pr.id, exc)
            f.measure_status = "unreadable"
        changed = True
    if changed:
        db.commit()


def grams(f: RequestFile, material: str, cfg: EstimateSettings) -> float | None:
    """Estimated filament for one copy of a file, in grams."""
    if f.measure_status != "ok":
        return None
    if f.sliced_grams:
        return f.sliced_grams
    density = MATERIALS.get(material)
    if density is None or not f.volume_cm3:
        return None
    shell = min(f.volume_cm3, (f.area_cm2 or 0) * cfg.wall_mm / 10)
    return density * (shell + (f.volume_cm3 - shell) * cfg.infill_percent / 100)


def price_per_kg(rows: list[Filament], material: str, color: str | None) -> int | None:
    """Cents per kg: the listed price for this type and colour, else the average for the type.

    When several brands have the same type and colour, the highest price wins (the printer picks
    which spool to use), looking at what's on hand first.
    """
    typed = [f for f in rows if norm(f.material) == norm(material) and f.cost_per_kg_cents is not None]
    if color:
        exact = [f for f in typed if norm(f.color) == norm(color)]
        on_hand = [f for f in exact if in_stock(f)]
        if exact:
            return max(f.cost_per_kg_cents for f in (on_hand or exact))
    if not typed:
        return None
    return round(sum(f.cost_per_kg_cents for f in typed) / len(typed))


@dataclass
class FileLine:
    name: str
    grams: float | None  # per copy
    cents: int | None  # for the whole quantity
    from_slicer: bool = False


@dataclass
class Estimate:
    material: str | None
    quantity: int
    currency: str
    infill_percent: int
    wall_mm: float
    lines: list[FileLine] = field(default_factory=list)
    total_cents: int | None = None
    total_grams: float | None = None
    reason: str | None = None  # why there's no total
    alternatives: list[tuple[str, int]] = field(default_factory=list)  # (material, cents) for other types
    from_profile: str | None = None  # MakerWorld profile title, when its weight was used
    print_seconds: int | None = None  # MakerWorld's print time for the default profile

    @property
    def uses_shape(self) -> bool:
        """True when some weight was worked out from a model's shape (not a slicer's figure)."""
        return any(line.grams is not None and not line.from_slicer for line in self.lines)

    @property
    def print_time(self) -> str:
        if not self.print_seconds:
            return ""
        hours, minutes = divmod(round(self.print_seconds / 60), 60)
        return f"{hours} h {minutes} min" if hours else f"{minutes} min"

    def money(self, cents: int | None) -> str:
        return f"{self.currency}{cents / 100:,.2f}" if cents is not None else ""


def _default_profile(pr: PrintRequest) -> dict | None:
    mw = pr.makerworld
    profiles = mw.get("profiles") or []
    chosen = next((p for p in profiles if p.get("id") == mw.get("default_profile_id")), profiles[0] if profiles else None)
    return chosen if isinstance(chosen, dict) else None


def for_request(db: Session, pr: PrintRequest) -> Estimate:
    ensure_measured(db, pr)
    cfg = get_settings(db)
    rows = list(db.scalars(select(Filament)).all())
    material = canonical_material(pr.material)
    est = Estimate(material=material, quantity=pr.quantity, currency=cfg.currency,
                   infill_percent=cfg.infill_percent, wall_mm=cfg.wall_mm)

    # What to weigh: the request's files when any can be measured; otherwise, for MakerWorld models, the
    # default print profile's weight from MakerWorld (worked out by the creator's slicer, no download needed).
    profile = _default_profile(pr)
    if profile and profile.get("print_seconds"):
        est.print_seconds = int(profile["print_seconds"])
    sources: list[tuple[str, object, bool]] = []  # (label, grams for a material, from a slicer)
    if any(f.measure_status == "ok" for f in pr.files):
        sources = [(f.original_name, (lambda mat, f=f: grams(f, mat, cfg)), bool(f.sliced_grams)) for f in pr.files]
    elif profile and profile.get("weight_g"):
        est.from_profile = profile.get("title") or "default profile"
        sources = [(f"MakerWorld profile: {est.from_profile}", (lambda mat: float(profile["weight_g"])), True)]
    else:
        sources = [(f.original_name, (lambda mat: None), False) for f in pr.files]

    def cost_for(mat: str, color: str | None) -> tuple[list[FileLine], int | None, float | None]:
        per_kg = price_per_kg(rows, mat, color)
        lines = []
        for label, weigh, sliced in sources:
            g = weigh(mat)
            cents = round(g * pr.quantity * per_kg / 1000) if g is not None and per_kg is not None else None
            lines.append(FileLine(label, g, cents, from_slicer=sliced and g is not None))
        usable = [line for line in lines if line.grams is not None]
        weight = sum(line.grams for line in usable) * pr.quantity if usable else None
        total = sum(line.cents for line in usable) if usable and per_kg is not None else None
        return lines, total, weight

    if not sources:
        est.reason = "there are no files yet"
    elif material is None:
        est.reason = "no filament type was chosen"
        est.lines = [FileLine(label, None, None) for label, _, _ in sources]
    else:
        est.lines, est.total_cents, est.total_grams = cost_for(material, pr.color)
        if all(line.grams is None for line in est.lines):
            est.reason = "the files can't be read" if len(est.lines) > 1 else "the file can't be read"
        elif est.total_cents is None:
            est.reason = f"there's no price per kg for {material}"

    if any(weigh("PLA") is not None for _, weigh, _ in sources):  # something could be weighed
        priced = sorted({f.material for f in rows if f.cost_per_kg_cents is not None and f.material in MATERIALS})
        for mat in priced:
            if mat == material:
                continue
            _, total, _ = cost_for(mat, None)
            if total is not None:
                est.alternatives.append((mat, total))
    return est
