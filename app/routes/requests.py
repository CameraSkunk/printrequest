from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse
from sqlalchemy import select

from .. import estimate, features, filament, mailer, makerworld_account, photos
from ..config import settings
from ..deps import DB, CurrentUser, OptionalUser, get_visible_request
from ..models import (
    OPEN_STATUSES,
    CompletionPhoto,
    PrintRequest,
    RequestFile,
    Status,
    StatusEvent,
    User,
    utcnow,
)
from ..scraper import SITE_LABELS, InvalidURL, detect_site, run_scrape
from ..security import csrf_protect
from ..services import change_status, describe_filament, record_admin_change
from ..storage import (
    IMAGE_MEDIA_TYPES,
    MODEL_EXTENSIONS,
    FileTooLarge,
    clean_filename,
    extension,
    file_path,
    is_model_file,
    new_stored_name,
    request_dir,
    save_upload,
    thumb_path,
)
from ..templating import flash, render, templates

router = APIRouter()
CSRF = Depends(csrf_protect)
ACCEPT = ",".join(sorted(MODEL_EXTENSIONS))
templates.env.globals.update(SITE_LABELS=SITE_LABELS, ACCEPT_FILES=ACCEPT, MAX_UPLOAD_MB=settings.max_upload_mb,
                             ACCEPT_PHOTOS=photos.ACCEPT_PHOTOS, MAX_PHOTOS=photos.MAX_PHOTOS,
                             MAX_PHOTO_MB=photos.MAX_PHOTO_MB)


def _real_uploads(files: list[UploadFile] | None) -> list[UploadFile]:
    return [f for f in files or [] if f.filename]


async def _store_uploads(db, pr: PrintRequest, uploads: list[UploadFile], user: User) -> list[str]:
    """Save uploaded model files to a request. Returns a list of error messages."""
    errors: list[str] = []
    max_bytes = settings.max_upload_mb * 1024 * 1024
    for up in uploads:
        name = clean_filename(up.filename or "file")
        if not is_model_file(name):
            errors.append(f"{name}: only {', '.join(sorted(MODEL_EXTENSIONS))} files are accepted.")
            continue
        stored = new_stored_name(name)
        try:
            size = await save_upload(up, request_dir(pr.id) / stored, max_bytes)
        except FileTooLarge:
            errors.append(f"{name} is larger than {settings.max_upload_mb} MB.")
            continue
        pr.files.append(RequestFile(original_name=name, stored_name=stored, size_bytes=size,
                                    origin="uploaded", uploaded_by_id=user.id))
    return errors


@router.get("/")
def home(user: OptionalUser):
    if user is None:
        return RedirectResponse("/login", status_code=303)
    return RedirectResponse("/admin" if user.is_admin else "/requests", status_code=303)


@router.get("/requests")
def my_requests(request: Request, db: DB, user: CurrentUser):
    rows = db.scalars(
        select(PrintRequest).where(PrintRequest.requester_id == user.id, PrintRequest.requester_hidden_at.is_(None))
        .order_by(PrintRequest.created_at.desc())
    ).all()
    active = [r for r in rows if r.status_enum in OPEN_STATUSES]
    past = [r for r in rows if r.status_enum not in OPEN_STATUSES]
    return render(request, "my_requests.html", user=user, active=active, past=past)


def _requester_choices(db, user: User) -> list[User]:
    """For admins: the other active accounts a request can be entered for."""
    if not user.is_admin:
        return []
    return list(db.scalars(select(User).where(User.is_active.is_(True), User.id != user.id)
                           .order_by(User.display_name)).all())


OTHER_COLOUR = "__other__"


def _parse_filament(material: str, color: str, color_other: str, filament_url: str) -> tuple:
    """Form values -> (material, colour, filament link), each possibly None. Raises ValueError with a message."""
    chosen_material = filament.canonical_material(material)
    if material.strip() and not chosen_material:
        raise ValueError("Choose a filament type from the list.")
    # "Another colour…" means a colour (and maybe a product link) that isn't in stock.
    chosen_color = (color_other if color == OTHER_COLOUR else color).strip()[:50] or None
    url = filament_url.strip() if color == OTHER_COLOUR else ""
    if url and not url.lower().startswith(("https://", "http://")):
        raise ValueError("The filament link must start with https:// or http://.")
    return chosen_material, chosen_color, url[:2000] or None


def _filament_form(pr: PrintRequest, stock) -> dict:
    """The picker's values for a request's current filament."""
    in_stock = pr.color is not None and pr.color in stock.colours.get(pr.material or "", [])
    if pr.color and not in_stock:
        return {"material": pr.material, "color": OTHER_COLOUR, "color_other": pr.color,
                "filament_url": pr.filament_url}
    return {"material": pr.material, "color": pr.color or ""}


def _form_page(request: Request, db, user: User, form: dict, error: str | None = None, status_code: int = 200):
    stock = filament.load_stock(db)
    return render(request, "request_new.html", user=user, form=form, error=error, status_code=status_code,
                  requester_choices=_requester_choices(db, user), materials=list(filament.MATERIALS),
                  stock=stock, other_colour=OTHER_COLOUR)


@router.get("/requests/new")
def new_request_page(request: Request, db: DB, user: CurrentUser):
    return _form_page(request, db, user, {})


@router.post("/requests/new", dependencies=[CSRF])
async def new_request_submit(
    request: Request,
    db: DB,
    user: CurrentUser,
    background: BackgroundTasks,
    source_url: Annotated[str, Form()] = "",
    title: Annotated[str, Form()] = "",
    quantity: Annotated[int, Form()] = 1,
    material: Annotated[str, Form()] = "",
    color: Annotated[str, Form()] = "",
    color_other: Annotated[str, Form()] = "",
    filament_url: Annotated[str, Form()] = "",
    needed_by: Annotated[str, Form()] = "",
    notes: Annotated[str, Form()] = "",
    files: Annotated[list[UploadFile] | None, File()] = None,
    requester_id: Annotated[str, Form()] = "",
    notify_requester: Annotated[bool, Form()] = False,
):
    form = dict(source_url=source_url, title=title, quantity=quantity, material=material,
                color=color, color_other=color_other, filament_url=filament_url, needed_by=needed_by,
                notes=notes, requester_id=requester_id, notify_requester=notify_requester)
    uploads = _real_uploads(files)
    source_url = source_url.strip()
    title = title.strip()

    def fail(msg: str):
        return _form_page(request, db, user, form, error=msg, status_code=400)

    # Admins can enter a request on someone's behalf; the field is ignored for everyone else.
    owner = user
    if user.is_admin and requester_id.strip():
        owner = db.get(User, int(requester_id)) if requester_id.strip().isdigit() else None
        if owner is None or not owner.is_active:
            return fail("Choose an active user to request this for.")

    site = "upload"
    if source_url:
        try:
            site = detect_site(source_url)
        except InvalidURL as exc:
            return fail(str(exc))
    if not source_url and not uploads:
        return fail("Add a link to the model, upload a file, or both.")
    if not source_url and not title:
        title = clean_filename(uploads[0].filename or "").rsplit(".", 1)[0] or "Untitled"
    if not 1 <= quantity <= 100:
        return fail("Quantity must be between 1 and 100.")
    if not features.get_settings(db).filament_choice:
        material = color = color_other = filament_url = ""  # switched off under Admin → Features
    try:
        chosen_material, chosen_color, chosen_url = _parse_filament(material, color, color_other, filament_url)
    except ValueError as exc:
        return fail(str(exc))
    due: date | None = None
    if needed_by:
        try:
            due = date.fromisoformat(needed_by)
        except ValueError:
            return fail("Needed-by date is not valid.")

    pr = PrintRequest(
        requester_id=owner.id,
        source_url=source_url or None,
        source_site=site,
        # Placeholder title = the URL; the scraper replaces it with the real name.
        title=(title or source_url)[:300],
        quantity=quantity,
        material=chosen_material,
        color=chosen_color,
        filament_url=chosen_url,
        needed_by=due,
        requester_notes=notes.strip()[:5000] or None,
        status=Status.PENDING,
        scrape_status="queued" if source_url else "none",
    )
    db.add(pr)
    db.flush()
    db.add(StatusEvent(request=pr, actor_id=user.id, from_status=None, to_status=Status.PENDING))
    errors = await _store_uploads(db, pr, uploads, user)
    db.commit()

    if source_url:
        background.add_task(run_scrape, pr.id)
    # Queued after the import so the email has the real model name and files.
    background.add_task(mailer.notify_new_request, pr.id)
    on_behalf = owner.id != user.id
    if on_behalf and notify_requester:
        background.add_task(mailer.notify_added_for_you, pr.id)
    for e in errors:
        flash(request, e, "error")
    done = f"Request added for {owner.display_name}." if on_behalf else "Request submitted!"
    flash(request, done + (" Importing model details…" if source_url else ""), "success")
    return RedirectResponse(f"/requests/{pr.id}", status_code=303)


@router.get("/requests/{request_id}")
def request_detail(request: Request, db: DB, user: CurrentUser, request_id: int):
    pr = get_visible_request(db, request_id, user)
    mw_block = None
    if user.is_admin and pr.source_site == "makerworld":
        mw_block = makerworld_account.can_download(makerworld_account.get_settings(db))
    show = features.snapshot(db).show_estimate(user)
    est = estimate.for_request(db, pr) if show and pr.scrape_status != "queued" else None
    stock = filament.load_stock(db)
    # The requester has now seen the printer's changes: show the flag this once, then clear it.
    changed = bool(pr.admin_changed_at) and user.id == pr.requester_id
    if changed:
        pr.admin_changed_at = None
        db.commit()
        flash(request, "The printer changed this request. The History section at the bottom shows what changed.", "info")
    return render(request, "request_detail.html", user=user, pr=pr, mw_block=mw_block, est=est, changed=changed,
                  filament_status=stock.status(pr.material, pr.color), stock=stock,
                  materials=list(filament.MATERIALS), other_colour=OTHER_COLOUR, form=_filament_form(pr, stock))


@router.post("/requests/{request_id}/filament", dependencies=[CSRF])
def change_filament(request: Request, db: DB, user: CurrentUser, request_id: int,
                    material: Annotated[str, Form()] = "", color: Annotated[str, Form()] = "",
                    color_other: Annotated[str, Form()] = "", filament_url: Annotated[str, Form()] = ""):
    """The requester (while the request is awaiting review) or an admin picks the filament."""
    pr = get_visible_request(db, request_id, user)
    if not features.get_settings(db).filament_choice:
        raise HTTPException(status_code=404, detail="Not found.")
    if not user.is_admin and pr.status_enum != Status.PENDING:
        raise HTTPException(status_code=400, detail="The filament can't be changed at this stage.")
    before = describe_filament(pr.material, pr.color)
    try:
        pr.material, pr.color, pr.filament_url = _parse_filament(material, color, color_other, filament_url)
    except ValueError as exc:
        flash(request, str(exc), "error")
        return RedirectResponse(f"/requests/{pr.id}#change-filament", status_code=303)
    after = describe_filament(pr.material, pr.color)
    if after != before:
        record_admin_change(db, pr, user, f"Filament: {before} → {after}")
    db.commit()
    flash(request, "Filament updated.", "success")
    return RedirectResponse(f"/requests/{pr.id}", status_code=303)


@router.get("/requests/{request_id}/scrape-status")
def scrape_status(db: DB, user: CurrentUser, request_id: int):
    """Polled by the detail page while an import is running."""
    pr = get_visible_request(db, request_id, user)
    return {"scrape_status": pr.scrape_status}


@router.post("/requests/{request_id}/files", dependencies=[CSRF])
async def add_files(
    request: Request,
    db: DB,
    user: CurrentUser,
    request_id: int,
    files: Annotated[list[UploadFile] | None, File()] = None,
):
    pr = get_visible_request(db, request_id, user)
    # Once the printer has selected a request, only admins change it.
    if not user.is_admin and pr.status_enum != Status.PENDING:
        raise HTTPException(status_code=400, detail="Files can't be added at this stage.")
    uploads = _real_uploads(files)
    count = len(pr.files)
    errors = await _store_uploads(db, pr, uploads, user)
    added = [f.original_name for f in pr.files[count:]]
    if added:
        record_admin_change(db, pr, user, "Files added: " + ", ".join(added))
    db.commit()
    for e in errors:
        flash(request, e, "error")
    if len(uploads) > len(errors):
        flash(request, "File(s) added.", "success")
    return RedirectResponse(f"/requests/{pr.id}", status_code=303)


@router.post("/requests/{request_id}/files/{file_id}/delete", dependencies=[CSRF])
def delete_file(request: Request, db: DB, user: CurrentUser, request_id: int, file_id: int):
    pr = get_visible_request(db, request_id, user)
    rf = db.get(RequestFile, file_id)
    if rf is None or rf.request_id != pr.id:
        raise HTTPException(status_code=404)
    if not user.is_admin and (pr.status_enum != Status.PENDING or rf.uploaded_by_id != user.id):
        raise HTTPException(status_code=403, detail="You can only remove your own uploads while the request is pending.")
    file_path(pr.id, rf.stored_name).unlink(missing_ok=True)
    record_admin_change(db, pr, user, f"File removed: {rf.original_name}")
    db.delete(rf)
    db.commit()
    flash(request, "File removed.", "success")
    return RedirectResponse(f"/requests/{pr.id}", status_code=303)


@router.post("/requests/{request_id}/hide", dependencies=[CSRF])
def hide_request(request: Request, db: DB, user: CurrentUser, request_id: int):
    """The requester removes a finished request from their own list. Admins keep it."""
    pr = get_visible_request(db, request_id, user)
    if pr.requester_id != user.id or pr.status_enum in OPEN_STATUSES:
        raise HTTPException(status_code=400, detail="Only your own finished requests can be removed from your list.")
    pr.requester_hidden_at = utcnow()
    db.commit()
    flash(request, f"Removed “{pr.title}” from your history.", "success")
    return RedirectResponse("/requests", status_code=303)


@router.post("/requests/{request_id}/cancel", dependencies=[CSRF])
def cancel_request(request: Request, db: DB, user: CurrentUser, background: BackgroundTasks, request_id: int):
    pr = get_visible_request(db, request_id, user)
    if pr.requester_id != user.id or pr.status_enum != Status.PENDING:
        raise HTTPException(status_code=400, detail="Only pending requests can be cancelled.")
    change_status(db, pr, Status.CANCELLED, user)
    db.commit()
    background.add_task(mailer.notify_cancelled, pr.id)
    flash(request, "Request cancelled.", "success")
    return RedirectResponse(f"/requests/{pr.id}", status_code=303)


@router.get("/files/{file_id}")
def download_file(db: DB, user: CurrentUser, file_id: int):
    rf = db.get(RequestFile, file_id)
    if rf is None:
        raise HTTPException(status_code=404)
    get_visible_request(db, rf.request_id, user)
    path = file_path(rf.request_id, rf.stored_name)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="File is missing from storage.")
    return FileResponse(path, filename=rf.original_name, media_type="application/octet-stream")


@router.get("/thumbs/{request_id}")
def thumbnail(db: DB, user: CurrentUser, request_id: int):
    pr = get_visible_request(db, request_id, user)
    if not pr.thumbnail:
        raise HTTPException(status_code=404)
    path = thumb_path(pr.thumbnail)
    media_type = IMAGE_MEDIA_TYPES.get(extension(pr.thumbnail))
    if not path.is_file() or not media_type:
        raise HTTPException(status_code=404)
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": "private, max-age=86400"})


@router.get("/photos/{photo_id}")
def photo(db: DB, user: CurrentUser, photo_id: int):
    p = db.get(CompletionPhoto, photo_id)
    if p is None:
        raise HTTPException(status_code=404)
    get_visible_request(db, p.request_id, user)
    path = photos.photo_path(p.request_id, p.stored_name)
    if not path.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(path, media_type=p.media_type, content_disposition_type="inline",
                        filename=p.original_name, headers={"Cache-Control": "private, max-age=86400"})
