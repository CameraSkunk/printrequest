from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse
from sqlalchemy import func, or_, select
from sqlalchemy.orm import selectinload

from .. import accounts, crypto, estimate, features, filament, mailer, makerworld_account, photos, venmo
from ..config import settings
from ..deps import DB, AdminUser, require_admin
from ..models import (
    ARCHIVABLE_STATUSES,
    BOARD_COLUMNS,
    NOTIFIABLE_STATUSES,
    CompletionPhoto,
    Filament,
    PrintRequest,
    Status,
    Token,
    TokenKind,
    User,
    utcnow,
)
from ..scraper import base as scraper_base
from ..scraper import run_scrape
from ..security import csrf_protect
from ..services import change_status
from ..storage import CHUNK, clean_filename, delete_request_storage
from ..templating import flash, render

# Every /admin route requires an admin, at the router level, so a new page can't be left open by
# accident. (Each route still takes `admin: AdminUser` to get the current user.)
router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])
CSRF = Depends(csrf_protect)


def _back(return_to: str, fallback: str) -> RedirectResponse:
    target = return_to if return_to.startswith("/admin") or return_to.startswith("/requests/") else fallback
    return RedirectResponse(target, status_code=303)


ARCHIVE_PAGE_SIZE = 50


def _request_query(q: str):
    stmt = select(PrintRequest).options(selectinload(PrintRequest.requester), selectinload(PrintRequest.files),
                                        selectinload(PrintRequest.photos))
    if q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.join(User, PrintRequest.requester_id == User.id).where(
            or_(PrintRequest.title.ilike(like), User.display_name.ilike(like), User.email.ilike(like))
        )
    return stmt


@router.get("")
def board(request: Request, db: DB, admin: AdminUser, q: str = "", view: str = "board", show: str = ""):
    # Finished requests stay on the board until archived (no automatic hiding); archived ones
    # live on Admin → Archive.
    rows = db.scalars(_request_query(q).where(PrintRequest.archived_at.is_(None)).order_by(PrintRequest.created_at)).all()
    columns = {s: [r for r in rows if r.status == s] for s in BOARD_COLUMNS}
    columns[Status.COMPLETED].reverse()
    columns[Status.REJECTED].reverse()
    list_rows = list(rows)
    if view == "list" and show == "all":
        list_rows += db.scalars(_request_query(q).where(PrintRequest.archived_at.is_not(None))
                                .order_by(PrintRequest.created_at)).all()
    counts = dict(db.execute(select(PrintRequest.status, func.count())
                             .where(PrintRequest.archived_at.is_(None)).group_by(PrintRequest.status)).all())
    archive_total = db.scalar(select(func.count()).select_from(PrintRequest).where(PrintRequest.archived_at.is_not(None)))
    return render(request, "admin/board.html", user=admin, columns=columns, rows=list_rows, q=q, view=view,
                  show=show, counts=counts, archive_total=archive_total, stock=filament.load_stock(db),
                  return_to=str(request.url.path) + ("?" + request.url.query if request.url.query else ""))


@router.get("/archive")
def archive_page(request: Request, db: DB, admin: AdminUser, q: str = "", page: int = 1):
    stmt = _request_query(q).where(PrintRequest.archived_at.is_not(None))
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    pages = max(1, -(-total // ARCHIVE_PAGE_SIZE))
    page = min(max(1, page), pages)
    rows = db.scalars(stmt.order_by(PrintRequest.archived_at.desc(), PrintRequest.id.desc())
                      .offset((page - 1) * ARCHIVE_PAGE_SIZE).limit(ARCHIVE_PAGE_SIZE)).all()
    return render(request, "admin/archive.html", user=admin, rows=rows, q=q, page=page, pages=pages, total=total,
                  return_to=str(request.url.path) + ("?" + request.url.query if request.url.query else ""))


def _set_archived(request: Request, db, pr: PrintRequest, archived: bool):
    if archived and pr.status_enum not in ARCHIVABLE_STATUSES:
        raise HTTPException(status_code=400, detail="Only completed or rejected requests can be archived.")
    removed = photos.clear(db, pr) if archived else 0
    pr.archived_at = utcnow() if archived else None
    db.commit()
    extra = f" Its {removed} finished photo{'s were' if removed != 1 else ' was'} removed." if removed else ""
    flash(request, f"“{pr.title}” {'archived (see Admin → Archive)' if archived else 'moved back to the board'}.{extra}",
          "success")


@router.post("/requests/{request_id}/archive", dependencies=[CSRF])
def archive_request(request: Request, db: DB, admin: AdminUser, request_id: int,
                    return_to: Annotated[str, Form()] = ""):
    pr = db.get(PrintRequest, request_id)
    if pr is None:
        raise HTTPException(status_code=404)
    _set_archived(request, db, pr, True)
    return _back(return_to, f"/requests/{pr.id}")


@router.post("/requests/{request_id}/unarchive", dependencies=[CSRF])
def unarchive_request(request: Request, db: DB, admin: AdminUser, request_id: int,
                      return_to: Annotated[str, Form()] = ""):
    pr = db.get(PrintRequest, request_id)
    if pr is None:
        raise HTTPException(status_code=404)
    _set_archived(request, db, pr, False)
    return _back(return_to, f"/requests/{pr.id}")


@router.post("/archive-completed", dependencies=[CSRF])
def archive_all_completed(request: Request, db: DB, admin: AdminUser, return_to: Annotated[str, Form()] = ""):
    now = utcnow()
    done = db.scalars(select(PrintRequest).where(PrintRequest.status == Status.COMPLETED,
                                                 PrintRequest.archived_at.is_(None))).all()
    for pr in done:
        photos.clear(db, pr)
        pr.archived_at = now
    db.commit()
    flash(request, f"Archived {len(done)} completed request{'s' if len(done) != 1 else ''} (see Admin → Archive).", "success")
    return _back(return_to, "/admin")


@router.post("/requests/{request_id}/status", dependencies=[CSRF])
def set_status(
    request: Request,
    db: DB,
    admin: AdminUser,
    background: BackgroundTasks,
    request_id: int,
    status: Annotated[str, Form()],
    note: Annotated[str, Form()] = "",
    return_to: Annotated[str, Form()] = "",
):
    pr = db.get(PrintRequest, request_id)
    if pr is None:
        raise HTTPException(status_code=404)
    try:
        new = Status(status)
    except ValueError:
        raise HTTPException(status_code=400, detail="Unknown status.") from None
    event = change_status(db, pr, new, admin, note[:5000])
    db.commit()
    if event is not None:
        background.add_task(mailer.notify_status_change, event.id)
    flash(request, f"“{pr.title}” → {pr.admin_label}.", "success")
    return _back(return_to, f"/requests/{pr.id}")


@router.post("/requests/{request_id}/note", dependencies=[CSRF])
def set_note(request: Request, db: DB, admin: AdminUser, request_id: int, admin_note: Annotated[str, Form()] = ""):
    pr = db.get(PrintRequest, request_id)
    if pr is None:
        raise HTTPException(status_code=404)
    pr.admin_note = admin_note.strip()[:5000] or None
    db.commit()
    flash(request, "Note saved (visible to the requester).", "success")
    return RedirectResponse(f"/requests/{pr.id}", status_code=303)


@router.post("/requests/{request_id}/rescrape", dependencies=[CSRF])
def rescrape(request: Request, db: DB, admin: AdminUser, background: BackgroundTasks, request_id: int):
    pr = db.get(PrintRequest, request_id)
    if pr is None or not pr.source_url:
        raise HTTPException(status_code=404)
    pr.scrape_status = "queued"
    db.commit()
    background.add_task(run_scrape, pr.id)
    flash(request, "Re-importing from source…", "info")
    return RedirectResponse(f"/requests/{pr.id}", status_code=303)


@router.post("/requests/{request_id}/delete", dependencies=[CSRF])
def delete_request(request: Request, db: DB, admin: AdminUser, request_id: int):
    pr = db.get(PrintRequest, request_id)
    if pr is None:
        raise HTTPException(status_code=404)
    title, rid, thumb = pr.title, pr.id, pr.thumbnail
    db.delete(pr)
    db.commit()
    delete_request_storage(rid, thumb)
    flash(request, f"Deleted “{title}”.", "success")
    return RedirectResponse("/admin", status_code=303)


# --- Finished-print photos -------------------------------------------------------

def _photo_request(db, request_id: int) -> PrintRequest:
    pr = db.get(PrintRequest, request_id)
    if pr is None:
        raise HTTPException(status_code=404)
    return pr


async def _read_capped(upload: UploadFile, max_bytes: int) -> bytes | None:
    data = bytearray()
    while chunk := await upload.read(CHUNK):
        data += chunk
        if len(data) > max_bytes:
            return None
    return bytes(data)


@router.post("/requests/{request_id}/photos", dependencies=[CSRF])
async def add_photos(request: Request, db: DB, admin: AdminUser, request_id: int,
                     files: Annotated[list[UploadFile] | None, File()] = None):
    pr = _photo_request(db, request_id)
    back = RedirectResponse(f"/requests/{pr.id}#photos", status_code=303)
    if pr.archived_at:
        flash(request, "Archived requests don't keep photos. Unarchive it first.", "error")
        return back
    uploads = [f for f in files or [] if f.filename]
    errors, added = [], 0
    for up in uploads:
        name = clean_filename(up.filename or "photo")
        if len(pr.photos) >= photos.MAX_PHOTOS:
            errors.append(f"{name}: a request can have at most {photos.MAX_PHOTOS} photos.")
            continue
        data = await _read_capped(up, photos.MAX_PHOTO_MB * 1024 * 1024)
        if data is None:
            errors.append(f"{name} is larger than {photos.MAX_PHOTO_MB} MB.")
            continue
        try:
            photos.store(pr, name, data, admin.id)
        except photos.InvalidImage:
            errors.append(f"{name}: only JPEG, PNG or WebP photos are accepted.")
            continue
        added += 1
    db.commit()
    for e in errors:
        flash(request, e, "error")
    if added:
        hint = (" Use “Email photos to requester” to send them." if pr.status == Status.COMPLETED
                else " They'll be attached to the email sent when you mark it Completed.")
        flash(request, f"Added {added} photo{'s' if added != 1 else ''}.{hint}", "success")
    elif not uploads:
        flash(request, "Choose at least one photo.", "error")
    return back


@router.post("/requests/{request_id}/photos/{photo_id}/delete", dependencies=[CSRF])
def delete_photo(request: Request, db: DB, admin: AdminUser, request_id: int, photo_id: int):
    pr = _photo_request(db, request_id)
    photo = db.get(CompletionPhoto, photo_id)
    if photo is None or photo.request_id != pr.id:
        raise HTTPException(status_code=404)
    photos.photo_path(pr.id, photo.stored_name).unlink(missing_ok=True)
    db.delete(photo)
    db.commit()
    flash(request, "Photo removed.", "success")
    return RedirectResponse(f"/requests/{pr.id}#photos", status_code=303)


@router.post("/requests/{request_id}/photos/send", dependencies=[CSRF])
def send_photos(request: Request, db: DB, admin: AdminUser, request_id: int):
    pr = _photo_request(db, request_id)
    error = mailer.send_photos(db, pr)
    if error:
        flash(request, f"Photos not sent: {error}", "error")
    else:
        flash(request, f"Emailed the photos to {pr.requester.display_name}.", "success")
    return RedirectResponse(f"/requests/{pr.id}#photos", status_code=303)


# --- Features ------------------------------------------------------------------------

def _features_page(request: Request, db, admin: User, form: dict | None = None, error: str | None = None,
                   status_code: int = 200):
    cfg = features.get_settings(db)
    if form is None:
        form = {"estimates": cfg.estimates, "filament_choice": cfg.filament_choice, "messages": cfg.messages,
                "venmo": cfg.venmo, "venmo_username": cfg.venmo_username or "",
                "venmo_message": cfg.venmo_message or venmo.DEFAULT_MESSAGE}
    return render(request, "admin/features.html", user=admin, cfg=cfg, form=form, error=error,
                  estimate_choices=features.ESTIMATE_CHOICES, status_code=status_code)


@router.get("/features")
def features_page(request: Request, db: DB, admin: AdminUser):
    return _features_page(request, db, admin)


@router.post("/features", dependencies=[CSRF])
def features_save(request: Request, db: DB, admin: AdminUser, estimates: Annotated[str, Form()] = "",
                  filament_choice: Annotated[bool, Form()] = False, messages: Annotated[bool, Form()] = False,
                  venmo_on: Annotated[bool, Form(alias="venmo")] = False,
                  venmo_username: Annotated[str, Form()] = "", venmo_message: Annotated[str, Form()] = ""):
    form = {"estimates": estimates, "filament_choice": filament_choice, "messages": messages, "venmo": venmo_on,
            "venmo_username": venmo_username, "venmo_message": venmo_message}

    def fail(msg: str):
        return _features_page(request, db, admin, form, msg, 400)

    if estimates not in features.ESTIMATE_CHOICES:
        return fail("Choose who sees cost estimates.")
    username = message = None
    if venmo_on:
        username = venmo.clean_username(venmo_username)
        if username is None:
            return fail("Add your Venmo username: 5–30 letters, numbers, hyphens or underscores, like @Jane-Doe.")
        message = " ".join(venmo_message.split())[:venmo.MAX_MESSAGE] or venmo.DEFAULT_MESSAGE
    cfg = features.get_settings(db)
    cfg.estimates, cfg.filament_choice, cfg.messages = estimates, filament_choice, messages
    # Switching the Venmo box off deletes the details, so they're gone from every request page.
    cfg.venmo, cfg.venmo_username, cfg.venmo_message = venmo_on, username, message
    db.commit()
    flash(request, "Features saved.", "success")
    return RedirectResponse("/admin/features", status_code=303)


# --- Filament inventory -------------------------------------------------------------

def _filament_page(request: Request, db, admin: User, status_code: int = 200, **extra):
    rows = db.scalars(select(Filament).order_by(Filament.material, Filament.color, Filament.brand)).all()
    return render(request, "admin/filament.html", user=admin, rows=rows, materials=list(filament.MATERIALS),
                  est_cfg=estimate.get_settings(db), status_code=status_code, **extra)


def _parse_money(raw: str) -> int | None:
    """'24.99', '24,99' or '$24.99' -> 2499 cents. Blank -> None. Raises ValueError."""
    text = raw.strip().lstrip("$£€").strip().replace(",", ".")
    if not text:
        return None
    value = round(float(text) * 100)
    if not 0 <= value <= 10_000_000:
        raise ValueError
    return value


def _filament_form(brand: str, material: str, color: str, spools: str, cost_per_kg: str) -> tuple[dict, str | None]:
    """Validate the add/edit form. Returns (clean fields, error)."""
    fields = {"brand": brand.strip()[:100], "material": filament.canonical_material(material),
              "color": color.strip()[:50] or None}
    if not fields["brand"]:
        return fields, "Brand is required."
    if not fields["material"]:
        return fields, "Choose a filament type."
    try:
        fields["spools"] = int(spools) if spools.strip() else None
        if fields["spools"] is not None and not 0 <= fields["spools"] <= 9999:
            raise ValueError
    except ValueError:
        return fields, "Spools must be a whole number (0 or more), or blank."
    try:
        fields["cost_per_kg_cents"] = _parse_money(cost_per_kg)
    except (ValueError, OverflowError):
        return fields, "Cost per kg must be a number like 24.99, or blank."
    return fields, None


@router.get("/filament")
def filament_list(request: Request, db: DB, admin: AdminUser, edit: int = 0):
    editing = db.get(Filament, edit) if edit else None
    return _filament_page(request, db, admin, editing=editing)


@router.post("/filament", dependencies=[CSRF])
def filament_add(request: Request, db: DB, admin: AdminUser, brand: Annotated[str, Form()] = "",
                 material: Annotated[str, Form()] = "", color: Annotated[str, Form()] = "",
                 spools: Annotated[str, Form()] = "", cost_per_kg: Annotated[str, Form()] = ""):
    fields, error = _filament_form(brand, material, color, spools, cost_per_kg)
    if error:
        form = dict(brand=brand, material=material, color=color, spools=spools, cost_per_kg=cost_per_kg)
        return _filament_page(request, db, admin, status_code=400, error=error, form=form)
    db.add(Filament(**fields))
    db.commit()
    flash(request, f"Added {fields['brand']} {fields['material']}{' ' + fields['color'] if fields['color'] else ''}.", "success")
    return RedirectResponse("/admin/filament", status_code=303)


def _get_filament(db, filament_id: int) -> Filament:
    f = db.get(Filament, filament_id)
    if f is None:
        raise HTTPException(status_code=404)
    return f


@router.post("/filament/estimates", dependencies=[CSRF])
def estimate_settings(request: Request, db: DB, admin: AdminUser, currency: Annotated[str, Form()] = "",
                      infill_percent: Annotated[str, Form()] = "", wall_mm: Annotated[str, Form()] = ""):
    cfg = estimate.get_settings(db)
    try:
        infill = int(infill_percent)
        wall = float(wall_mm.replace(",", "."))
        if not (0 <= infill <= 100 and 0 <= wall <= 10):
            raise ValueError
    except ValueError:
        return _filament_page(request, db, admin, status_code=400,
                              est_error="Infill must be 0–100 % and wall thickness 0–10 mm.")
    cfg.currency = currency.strip()[:5]
    cfg.infill_percent, cfg.wall_mm = infill, round(wall, 2)
    db.commit()
    flash(request, "Estimate settings saved.", "success")
    return RedirectResponse("/admin/filament#estimates", status_code=303)


@router.post("/filament/{filament_id}", dependencies=[CSRF])
def filament_save(request: Request, db: DB, admin: AdminUser, filament_id: int, brand: Annotated[str, Form()] = "",
                  material: Annotated[str, Form()] = "", color: Annotated[str, Form()] = "",
                  spools: Annotated[str, Form()] = "", cost_per_kg: Annotated[str, Form()] = ""):
    f = _get_filament(db, filament_id)
    fields, error = _filament_form(brand, material, color, spools, cost_per_kg)
    if error:
        return _filament_page(request, db, admin, status_code=400, error=error, editing=f,
                              edit_form=dict(brand=brand, material=material, color=color, spools=spools,
                                             cost_per_kg=cost_per_kg))
    for k, v in fields.items():
        setattr(f, k, v)
    db.commit()
    flash(request, "Filament saved.", "success")
    return RedirectResponse("/admin/filament", status_code=303)


@router.post("/filament/{filament_id}/spools", dependencies=[CSRF])
def filament_spools(request: Request, db: DB, admin: AdminUser, filament_id: int, change: Annotated[int, Form()] = 0):
    f = _get_filament(db, filament_id)
    if change in (-1, 1):
        f.spools = max(0, (f.spools or 0) + change)
        db.commit()
    return RedirectResponse(f"/admin/filament#f{f.id}", status_code=303)


@router.post("/filament/{filament_id}/delete", dependencies=[CSRF])
def filament_delete(request: Request, db: DB, admin: AdminUser, filament_id: int):
    f = _get_filament(db, filament_id)
    db.delete(f)
    db.commit()
    flash(request, "Filament removed.", "success")
    return RedirectResponse("/admin/filament", status_code=303)


# --- Overview ------------------------------------------------------------------

@router.get("/overview")
def overview(request: Request, db: DB, admin: AdminUser):
    users = db.scalars(select(User)).all()
    invites = db.scalars(select(Token).where(Token.kind == TokenKind.INVITE)).all()
    email_cfg = mailer.get_settings(db)
    mw_cfg = makerworld_account.get_settings(db)
    open_requests = db.scalar(select(func.count()).select_from(PrintRequest).where(
        PrintRequest.status.in_([Status.PENDING, Status.PLANNED, Status.PRINTING])))
    return render(
        request, "admin/overview.html", user=admin, now=utcnow(),
        stats={
            "users": sum(u.is_active for u in users), "admins": sum(u.is_admin and u.is_active for u in users),
            "disabled": sum(not u.is_active for u in users),
            "open_invites": sum(i.is_usable for i in invites),
            "finished_invites": sum(not i.is_usable for i in invites),
            "open_requests": open_requests,
            "archived": db.scalar(select(func.count()).select_from(PrintRequest).where(PrintRequest.archived_at.is_not(None))),
        },
        email_cfg=email_cfg, mw_cfg=mw_cfg,
    )


# --- Users -----------------------------------------------------------------

def _users_page(request: Request, db, admin: User, **extra):
    users = db.scalars(select(User).order_by(User.created_at)).all()
    counts = dict(db.execute(select(PrintRequest.requester_id, func.count()).group_by(PrintRequest.requester_id)).all())
    return render(request, "admin/users.html", user=admin, users=users, counts=counts,
                  can_email=mailer.can_send_account_email(db), **extra)


@router.get("/users")
def users(request: Request, db: DB, admin: AdminUser):
    return _users_page(request, db, admin)


def _other_user(db, admin: User, user_id: int) -> User:
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=404)
    if target.id == admin.id:
        raise HTTPException(status_code=400, detail="You can't change your own admin/active status here.")
    return target


@router.post("/users/{user_id}/toggle-active", dependencies=[CSRF])
def toggle_active(request: Request, db: DB, admin: AdminUser, user_id: int):
    target = _other_user(db, admin, user_id)
    target.is_active = not target.is_active
    target.session_version += 1
    db.commit()
    flash(request, f"{target.display_name} {'enabled' if target.is_active else 'disabled'}.", "success")
    return RedirectResponse("/admin/users", status_code=303)


@router.post("/users/{user_id}/toggle-admin", dependencies=[CSRF])
def toggle_admin(request: Request, db: DB, admin: AdminUser, user_id: int):
    target = _other_user(db, admin, user_id)
    target.is_admin = not target.is_admin
    db.commit()
    flash(request, f"{target.display_name} is {'now' if target.is_admin else 'no longer'} an admin.", "success")
    return RedirectResponse("/admin/users", status_code=303)


@router.post("/users/{user_id}/reset-link", dependencies=[CSRF])
def reset_link(request: Request, db: DB, admin: AdminUser, user_id: int):
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=404)
    raw = accounts.issue_reset(db, target, admin, accounts.ADMIN_RESET_HOURS)
    db.commit()
    url = accounts.reset_url(raw)
    if not mailer.can_send_account_email(db):
        return _users_page(request, db, admin, reset_for=target, reset_url=url,
                           mail_note="Email isn't set up (Admin → Email), so send this link yourself.")
    error = mailer.send_reset(db, target.email, url, accounts.ADMIN_RESET_HOURS, by_admin=True)
    if error:
        return _users_page(request, db, admin, reset_for=target, reset_url=url,
                           mail_note=f"Emailing it to {target.email} failed ({error}), so send this link yourself.")
    flash(request, f"Password reset link emailed to {target.email} (valid {accounts.ADMIN_RESET_HOURS} hours).", "success")
    return RedirectResponse("/admin/users", status_code=303)


# --- Invites ---------------------------------------------------------------

def _invites_page(request: Request, db, admin: User, status_code: int = 200, **extra):
    invites = db.scalars(
        select(Token).where(Token.kind == TokenKind.INVITE).order_by(Token.created_at.desc()).limit(100)
    ).all()
    return render(request, "admin/invites.html", user=admin, invites=invites, now=utcnow(), status_code=status_code,
                  invite_days=settings.invite_days, can_email=mailer.can_send_account_email(db), **extra)


@router.get("/invites")
def invites(request: Request, db: DB, admin: AdminUser):
    return _invites_page(request, db, admin)


def _deliver_invite(request: Request, db, admin: User, tok: Token, raw: str, verb: str):
    """Email the invite if possible; otherwise show the link (once) so the admin can pass it on."""
    url = accounts.invite_url(raw)
    label = tok.note or tok.email or ""
    if not tok.email:
        return _invites_page(request, db, admin, new_url=url, new_note=label)
    if not mailer.can_send_account_email(db):
        return _invites_page(request, db, admin, new_url=url, new_note=label,
                             mail_note="Email isn't set up (Admin → Email), so send this link yourself.")
    error = mailer.send_invite(db, tok.email, url, admin, tok.expires_at)
    if error:
        return _invites_page(request, db, admin, new_url=url, new_note=label,
                             mail_note=f"Emailing it to {tok.email} failed ({error}), so send this link yourself.")
    flash(request, f"Invite {verb} to {tok.email}.", "success")
    return RedirectResponse("/admin/invites", status_code=303)


@router.post("/invites", dependencies=[CSRF])
def create_invite(
    request: Request,
    db: DB,
    admin: AdminUser,
    email: Annotated[str, Form()] = "",
    note: Annotated[str, Form()] = "",
    days: Annotated[int, Form()] = 7,
):
    days = max(1, min(days, 90))
    email = email.strip().lower()
    if email and not mailer.is_email(email):
        return _invites_page(request, db, admin, status_code=400, error=f"“{email}” isn't a valid email address.",
                             form={"email": email, "note": note, "days": days})
    if email and db.scalar(select(User).where(User.email == email)):
        return _invites_page(request, db, admin, status_code=400,
                             error=f"{email} already has an account. Use a reset link on the Users page instead.",
                             form={"email": email, "note": note, "days": days})
    tok, raw = accounts.issue_invite(db, admin, email or None, note.strip()[:200] or None, days)
    db.commit()
    return _deliver_invite(request, db, admin, tok, raw, "emailed")


@router.post("/invites/{invite_id}/resend", dependencies=[CSRF])
def resend_invite(request: Request, db: DB, admin: AdminUser, invite_id: int):
    old = db.get(Token, invite_id)
    if old is None or old.kind != TokenKind.INVITE or not old.is_usable or not old.email:
        raise HTTPException(status_code=404, detail="That invite can't be resent (used, revoked, expired or has no email).")
    # The raw link isn't stored, so issue a fresh one (this also revokes the old link).
    tok, raw = accounts.issue_invite(db, admin, old.email, old.note, settings.invite_days)
    db.commit()
    return _deliver_invite(request, db, admin, tok, raw, "re-sent")


@router.post("/invites/{invite_id}/delete", dependencies=[CSRF])
def delete_invite(request: Request, db: DB, admin: AdminUser, invite_id: int):
    tok = db.get(Token, invite_id)
    if tok is None or tok.kind != TokenKind.INVITE:
        raise HTTPException(status_code=404)
    if tok.is_usable:
        raise HTTPException(status_code=400, detail="That invite is still open. Revoke it first, then delete it.")
    db.delete(tok)  # an account created from it is unaffected: users don't reference their invite
    db.commit()
    flash(request, "Invite record deleted.", "success")
    return RedirectResponse("/admin/invites", status_code=303)


@router.post("/invites/{invite_id}/revoke", dependencies=[CSRF])
def revoke_invite(request: Request, db: DB, admin: AdminUser, invite_id: int):
    tok = db.get(Token, invite_id)
    if tok is None or tok.kind != TokenKind.INVITE:
        raise HTTPException(status_code=404)
    if tok.used_at is None:
        tok.revoked_at = utcnow()
        db.commit()
        flash(request, "Invite revoked.", "success")
    return RedirectResponse("/admin/invites", status_code=303)


# --- Email -----------------------------------------------------------------

def _email_page(request: Request, db, admin: User, status_code: int = 200, **extra):
    cfg = mailer.get_settings(db)
    return render(
        request, "admin/email.html", user=admin, cfg=cfg, status_code=status_code,
        notifiable=NOTIFIABLE_STATUSES, security_modes=mailer.SECURITY_MODES,
        has_password=bool(cfg.smtp_password_enc),
        password_broken=bool(cfg.smtp_password_enc) and crypto.decrypt(cfg.smtp_password_enc) is None,
        default_admins=mailer.admin_recipients(db, cfg) if not cfg.admin_recipients else [],
        **extra,
    )


@router.get("/email")
def email_settings(request: Request, db: DB, admin: AdminUser):
    return _email_page(request, db, admin)


@router.post("/email", dependencies=[CSRF])
def save_email_settings(
    request: Request,
    db: DB,
    admin: AdminUser,
    smtp_host: Annotated[str, Form()] = "",
    smtp_port: Annotated[str, Form()] = "587",
    smtp_security: Annotated[str, Form()] = "starttls",
    smtp_username: Annotated[str, Form()] = "",
    smtp_password: Annotated[str, Form()] = "",
    clear_password: Annotated[bool, Form()] = False,
    from_address: Annotated[str, Form()] = "",
    from_name: Annotated[str, Form()] = "",
    reply_to: Annotated[str, Form()] = "",
    admin_recipients: Annotated[str, Form()] = "",
    enabled: Annotated[bool, Form()] = False,
    notify_admin_new: Annotated[bool, Form()] = False,
    notify_admin_cancelled: Annotated[bool, Form()] = False,
    notify_requester: Annotated[bool, Form()] = False,
    notify_statuses: Annotated[list[str] | None, Form()] = None,
):
    cfg = mailer.get_settings(db)
    smtp_host, from_address, reply_to = smtp_host.strip(), from_address.strip(), reply_to.strip()
    recipients = mailer.parse_addresses(admin_recipients)

    errors = []
    try:
        port = int(smtp_port)
        if not 1 <= port <= 65535:
            raise ValueError
    except ValueError:
        errors.append("Port must be a number between 1 and 65535.")
        port = cfg.smtp_port
    if smtp_security not in mailer.SECURITY_MODES:
        errors.append("Unknown connection security option.")
    if from_address and not mailer.is_email(from_address):
        errors.append("“From address” isn't a valid email address.")
    if reply_to and not mailer.is_email(reply_to):
        errors.append("“Reply-to” isn't a valid email address.")
    bad = [r for r in recipients if not mailer.is_email(r)]
    if bad:
        errors.append(f"Not valid email address(es): {', '.join(bad)}")
    if enabled and not (smtp_host and from_address):
        errors.append("To turn email on, fill in at least the SMTP server and From address.")
    if any(ch in smtp_host for ch in "/ \\") or len(smtp_host) > 255:
        errors.append("SMTP server should be a host name only, e.g. smtp.gmail.com.")
    if errors:
        return _email_page(request, db, admin, status_code=400, errors=errors)

    cfg.smtp_host = smtp_host or None
    cfg.smtp_port = port
    cfg.smtp_security = smtp_security
    cfg.smtp_username = smtp_username.strip() or None
    if clear_password:
        cfg.smtp_password_enc = None
    elif smtp_password:
        cfg.smtp_password_enc = crypto.encrypt(smtp_password)
    cfg.from_address = from_address or None
    cfg.from_name = from_name.strip()[:100] or None
    cfg.reply_to = reply_to or None
    cfg.admin_recipients = ", ".join(recipients) or None
    cfg.enabled = enabled
    cfg.notify_admin_new = notify_admin_new
    cfg.notify_admin_cancelled = notify_admin_cancelled
    cfg.notify_requester = notify_requester
    allowed = {s.value for s in NOTIFIABLE_STATUSES}
    cfg.notify_statuses = ",".join(s for s in (notify_statuses or []) if s in allowed)
    db.commit()
    flash(request, "Email settings saved." + ("" if enabled else " Notifications are currently OFF."), "success")
    return RedirectResponse("/admin/email", status_code=303)


@router.post("/email/test", dependencies=[CSRF])
def send_test_email(request: Request, db: DB, admin: AdminUser, to: Annotated[str, Form()] = ""):
    to = to.strip() or admin.email
    if not mailer.is_email(to):
        return _email_page(request, db, admin, status_code=400, errors=["Enter a valid address to send the test to."])
    error = mailer.send_test(db, to)
    if error:
        return _email_page(request, db, admin, status_code=502, test_error=error, test_to=to)
    flash(request, f"Test email sent to {to}. Check the inbox (and spam folder).", "success")
    return RedirectResponse("/admin/email", status_code=303)


# --- MakerWorld account (optional, for 3MF downloads) -------------------------

def _makerworld_page(request: Request, db, admin: User, status_code: int = 200, **extra):
    cfg = makerworld_account.get_settings(db)
    return render(request, "admin/makerworld.html", user=admin, cfg=cfg, now=utcnow(), status_code=status_code,
                  token_unreadable=cfg.connected and crypto.decrypt(cfg.token_enc) is None, **extra)


@router.get("/makerworld")
def makerworld_settings(request: Request, db: DB, admin: AdminUser):
    return _makerworld_page(request, db, admin)


@router.post("/makerworld", dependencies=[CSRF])
def save_makerworld_token(request: Request, db: DB, admin: AdminUser, token: Annotated[str, Form()] = ""):
    value = makerworld_account.extract_token(token)
    if not value:
        return _makerworld_page(request, db, admin, status_code=400,
                                error="Paste the value of the `token` cookie, or the whole Cookie header "
                                      "from a signed-in makerworld.com tab.")
    with scraper_base.client_factory() as client:
        check = makerworld_account.verify_token(value, client)
    if check == "invalid":
        return _makerworld_page(request, db, admin, status_code=400,
                                error="MakerWorld rejected that token. It may be expired: copy a fresh one from a signed-in tab.")
    cfg = makerworld_account.get_settings(db)
    cfg.token_enc = crypto.encrypt(value)
    cfg.connected_at = utcnow()
    cfg.verified_at = utcnow() if check == "ok" else None
    cfg.rejected_at = None
    cfg.last_error = None
    db.commit()
    flash(request, "MakerWorld account connected." if check == "ok" else
          "Token saved, but MakerWorld didn't confirm it right now. It will be checked on the first download.",
          "success" if check == "ok" else "info")
    return RedirectResponse("/admin/makerworld", status_code=303)


@router.post("/makerworld/disconnect", dependencies=[CSRF])
def disconnect_makerworld(request: Request, db: DB, admin: AdminUser):
    cfg = makerworld_account.get_settings(db)
    cfg.token_enc = None
    cfg.verified_at = cfg.rejected_at = None
    db.commit()
    flash(request, "MakerWorld account disconnected and the token deleted.", "success")
    return RedirectResponse("/admin/makerworld", status_code=303)


@router.post("/requests/{request_id}/makerworld-download", dependencies=[CSRF])
def makerworld_download(
    request: Request, db: DB, admin: AdminUser, background: BackgroundTasks, request_id: int,
    profile_id: Annotated[int, Form()],
):
    pr = db.get(PrintRequest, request_id)
    if pr is None or pr.source_site != "makerworld":
        raise HTTPException(status_code=404)
    if not any(p.get("id") == profile_id for p in pr.makerworld.get("profiles", [])):
        raise HTTPException(status_code=400, detail="That print profile isn't part of this model. Try Re-import from source.")
    if reason := makerworld_account.can_download(makerworld_account.get_settings(db)):
        flash(request, reason, "error")
        return RedirectResponse(f"/requests/{pr.id}", status_code=303)
    pr.scrape_status, pr.scrape_message = "queued", None
    db.commit()
    background.add_task(makerworld_account.download_profile, pr.id, profile_id)
    flash(request, "Downloading the 3MF from MakerWorld…", "info")
    return RedirectResponse(f"/requests/{pr.id}", status_code=303)
