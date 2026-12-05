"""Finished-print photos: upload, metadata stripping, the Completed email, and clean-up on archive/delete."""

import re
import struct

import pytest
from test_email import SETTINGS, outbox  # noqa: F401  (fixture)

from app import photos
from app.config import settings
from app.db import SessionLocal
from app.models import CompletionPhoto, PrintRequest

STL = ("files", ("part.stl", b"solid p\nendsolid\n", "application/octet-stream"))
GPS_MARK = b"GPS-SECRET-51.5N"


def _exif(orientation: int) -> bytes:
    """An APP1 Exif segment with Orientation and a GPS IFD pointer, plus a recognisable GPS payload."""
    entries = struct.pack(">HHIHH", 0x0112, 3, 1, orientation, 0) + struct.pack(">HHII", 0x8825, 4, 1, 38)
    tiff = b"MM\x00\x2a" + struct.pack(">I", 8) + struct.pack(">H", 2) + entries + struct.pack(">I", 0) + GPS_MARK
    payload = b"Exif\x00\x00" + tiff
    return b"\xff\xe1" + struct.pack(">H", len(payload) + 2) + payload


def _segment(marker: int, body: bytes) -> bytes:
    return bytes([0xFF, marker]) + struct.pack(">H", len(body) + 2) + body


def make_jpeg(orientation: int = 6) -> bytes:
    return (b"\xff\xd8" + _segment(0xE0, b"JFIF\x00\x01\x01") + _exif(orientation)
            + _segment(0xE1, b"http://ns.adobe.com/xap/1.0/\x00<x:xmp>" + GPS_MARK + b"</x:xmp>")
            + _segment(0xE2, b"ICC_PROFILE\x00colour") + _segment(0xFE, b"comment " + GPS_MARK)
            + _segment(0xDB, b"\x00" + bytes(64)) + _segment(0xDA, b"\x01\x01\x00\x00\x3f\x00")
            + b"scan-data\xff\x00more" + b"\xff\xd9")


def _png_chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + b"\x00\x00\x00\x00"


def make_png() -> bytes:
    return (b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", bytes(13)) + _png_chunk(b"eXIf", GPS_MARK)
            + _png_chunk(b"tEXt", b"Location\x00" + GPS_MARK) + _png_chunk(b"IDAT", b"pixels")
            + _png_chunk(b"IEND", b""))


def make_webp() -> bytes:
    def chunk(kind, body):
        return kind + struct.pack("<I", len(body)) + body + (b"\x00" if len(body) % 2 else b"")
    body = chunk(b"VP8X", bytes([0x0C]) + bytes(9)) + chunk(b"VP8 ", b"frame") + chunk(b"EXIF", GPS_MARK)
    body += chunk(b"XMP ", GPS_MARK)
    return b"RIFF" + struct.pack("<I", len(body) + 4) + b"WEBP" + body


# --- Cleaning ---------------------------------------------------------------------

def test_jpeg_loses_location_and_keeps_orientation():
    cleaned, kind = photos.clean_image(make_jpeg(6))
    assert kind == "image/jpeg"
    assert GPS_MARK not in cleaned and b"xmp" not in cleaned and b"comment" not in cleaned
    assert b"ICC_PROFILE" in cleaned and b"JFIF" in cleaned  # colour info stays
    assert cleaned.endswith(b"scan-data\xff\x00more\xff\xd9")
    assert photos._exif_orientation(cleaned[cleaned.index(b"Exif"):]) == 6


def test_jpeg_upright_needs_no_exif():
    cleaned, _ = photos.clean_image(make_jpeg(1))
    assert b"Exif" not in cleaned


def test_png_and_webp_lose_metadata():
    png, kind = photos.clean_image(make_png())
    assert kind == "image/png" and GPS_MARK not in png and b"IDAT" in png and png.endswith(b"IEND\x00\x00\x00\x00")
    webp, kind = photos.clean_image(make_webp())
    assert kind == "image/webp" and GPS_MARK not in webp and b"VP8 " in webp
    assert struct.unpack("<I", webp[4:8])[0] == len(webp) - 8
    assert webp[20] & 0x0C == 0  # VP8X EXIF/XMP flags cleared


@pytest.mark.parametrize("data", [b"<svg onload=alert(1)>", b"GIF89a....", make_jpeg()[:40], make_png()[:30]])
def test_rejects_non_images_and_damaged_files(data):
    with pytest.raises(photos.InvalidImage):
        photos.clean_image(data)


# --- Web flow -----------------------------------------------------------------------

def _new(client, title="Desk hook") -> int:
    r = client.post_form("/requests/new", {"title": title, "quantity": "1"}, files=[STL], page="/requests/new")
    return int(r.headers["location"].rsplit("/", 1)[1])


def _upload(admin, rid, *items):
    files = [("files", (name, data, "image/jpeg")) for name, data in items]
    return admin.post_form(f"/admin/requests/{rid}/photos", files=files, page=f"/requests/{rid}")


def _status(admin, rid, status):
    return admin.post_form(f"/admin/requests/{rid}/status", {"status": status}, page="/admin")


def _photo_ids(rid) -> list[int]:
    with SessionLocal() as db:
        return [p.id for p in db.get(PrintRequest, rid).photos]


def test_admin_adds_photos_and_requester_sees_them(admin, invite_user, make_client):
    sam = invite_user()
    rid = _new(sam)
    r = _upload(admin, rid, ("front.jpg", make_jpeg()), ("side.png", make_png()))
    assert r.status_code == 303 and r.headers["location"].endswith("#photos")
    ids = _photo_ids(rid)
    assert len(ids) == 2
    stored = list((settings.photos_dir / str(rid)).iterdir())
    assert len(stored) == 2 and all(GPS_MARK not in p.read_bytes() for p in stored)

    page = sam.get(f"/requests/{rid}").text
    assert "Photos of your finished print" in page and f'src="/photos/{ids[0]}"' in page
    assert "/photos/send" not in page and "Add photos" not in page
    img = sam.get(f"/photos/{ids[1]}")
    assert img.status_code == 200 and img.headers["content-type"] == "image/png"
    assert img.headers["content-disposition"].startswith("inline")

    other = invite_user("Kim", "kim@example.com")
    assert other.get(f"/photos/{ids[0]}").status_code == 404
    assert make_client().get(f"/photos/{ids[0]}").status_code in (302, 303)


def test_requester_without_photos_sees_no_section(admin, invite_user):
    sam = invite_user()
    rid = _new(sam)
    assert "Photos of your finished print" not in sam.get(f"/requests/{rid}").text
    assert "Finished photos" in admin.get(f"/requests/{rid}").text


def test_only_admins_upload_or_remove(admin, invite_user):
    sam = invite_user()
    rid = _new(sam)
    files = [("files", ("a.jpg", make_jpeg(), "image/jpeg"))]
    assert sam.post_form(f"/admin/requests/{rid}/photos", files=files, page="/requests").status_code == 403
    _upload(admin, rid, ("a.jpg", make_jpeg()))
    pid = _photo_ids(rid)[0]
    assert sam.post_form(f"/admin/requests/{rid}/photos/{pid}/delete", page="/requests").status_code == 403
    assert sam.post_form(f"/admin/requests/{rid}/photos/send", page="/requests").status_code == 403


def test_bad_files_are_rejected_with_a_message(admin, invite_user):
    rid = _new(invite_user())
    _upload(admin, rid, ("evil.jpg", b"<html>not a photo</html>"), ("ok.jpg", make_jpeg()))
    page = admin.get(f"/requests/{rid}").text
    assert "evil.jpg: only JPEG, PNG or WebP" in page and "Added 1 photo." in page
    assert len(_photo_ids(rid)) == 1


def test_size_and_count_limits(admin, invite_user, monkeypatch):
    rid = _new(invite_user())
    monkeypatch.setattr(photos, "MAX_PHOTO_MB", 0)
    _upload(admin, rid, ("big.jpg", make_jpeg()))
    assert "big.jpg is larger than 0 MB" in admin.get(f"/requests/{rid}").text
    monkeypatch.setattr(photos, "MAX_PHOTO_MB", 15)
    monkeypatch.setattr(photos, "MAX_PHOTOS", 2)
    _upload(admin, rid, *[(f"p{i}.jpg", make_jpeg()) for i in range(3)])
    assert len(_photo_ids(rid)) == 2
    assert "at most 2 photos" in admin.get(f"/requests/{rid}").text


def test_remove_one_photo(admin, invite_user):
    rid = _new(invite_user())
    _upload(admin, rid, ("a.jpg", make_jpeg()), ("b.jpg", make_jpeg()))
    first, second = _photo_ids(rid)
    admin.post_form(f"/admin/requests/{rid}/photos/{first}/delete", page=f"/requests/{rid}")
    assert _photo_ids(rid) == [second]
    assert len(list((settings.photos_dir / str(rid)).iterdir())) == 1


# --- Email --------------------------------------------------------------------------

@pytest.fixture
def email_on(admin):
    assert admin.post_form("/admin/email", SETTINGS, page="/admin/email").status_code == 303
    return admin


def _attachments(msg):
    return [(p.get_filename(), p.get_content_type(), p.get_content()) for p in msg.iter_attachments()]


def test_completed_email_carries_the_photos(email_on, invite_user, outbox):  # noqa: F811
    sam = invite_user()
    rid = _new(sam, "Desk Hook v2")
    _upload(email_on, rid, ("IMG_001.jpg", make_jpeg()), ("IMG_002.png", make_png()))
    _status(email_on, rid, "printing")
    assert _attachments(outbox[-1]) == []  # only the Completed email gets them
    _status(email_on, rid, "completed")
    msg = outbox[-1]
    assert msg["To"] == "sam@example.com"
    got = _attachments(msg)
    assert [(n, t) for n, t, _ in got] == [("desk-hook-v2-1.jpg", "image/jpeg"), ("desk-hook-v2-2.png", "image/png")]
    assert all(GPS_MARK not in data for _, _, data in got)
    assert "2 photos of the finished print are attached." in msg.get_body(("plain",)).get_content()


def test_photos_over_the_email_budget_are_left_on_the_site(email_on, invite_user, outbox, monkeypatch):  # noqa: F811
    rid = _new(invite_user())
    _upload(email_on, rid, ("a.jpg", make_jpeg()), ("b.jpg", make_jpeg()))
    monkeypatch.setattr(photos, "EMAIL_BUDGET_BYTES", len(photos.clean_image(make_jpeg())[0]) + 10)
    _status(email_on, rid, "completed")
    assert len(_attachments(outbox[-1])) == 1
    assert "1 more photo didn't fit" in outbox[-1].get_body(("plain",)).get_content()


def test_email_photos_button_after_completion(email_on, invite_user, outbox):  # noqa: F811
    rid = _new(invite_user())
    _status(email_on, rid, "completed")
    page = email_on.get(f"/requests/{rid}").text
    assert "Email photos to requester" not in page  # nothing to send yet
    _upload(email_on, rid, ("late.jpg", make_jpeg()))
    assert "Email photos to requester" in email_on.get(f"/requests/{rid}").text
    before = len(outbox)
    r = email_on.post_form(f"/admin/requests/{rid}/photos/send", page=f"/requests/{rid}")
    assert r.status_code == 303 and len(outbox) == before + 1
    assert outbox[-1]["Subject"].endswith("Photos of your finished print: Desk hook")
    assert len(_attachments(outbox[-1])) == 1
    assert "Emailed the photos to Sam" in email_on.get(f"/requests/{rid}").text


def test_email_photos_respects_opt_out(email_on, invite_user, outbox):  # noqa: F811
    sam = invite_user()
    rid = _new(sam)
    _status(email_on, rid, "completed")
    _upload(email_on, rid, ("a.jpg", make_jpeg()))
    sam.post_form("/account/notifications", {})  # unticked = off
    before = len(outbox)
    email_on.post_form(f"/admin/requests/{rid}/photos/send", page=f"/requests/{rid}")
    assert len(outbox) == before
    assert "turned off email notifications" in email_on.get(f"/requests/{rid}").text


# --- Clean-up -----------------------------------------------------------------------

def _gone(rid):
    with SessionLocal() as db:
        assert db.query(CompletionPhoto).filter_by(request_id=rid).count() == 0
    assert not (settings.photos_dir / str(rid)).exists()


def test_archiving_removes_photos(admin, invite_user):
    rid = _new(invite_user())
    _upload(admin, rid, ("a.jpg", make_jpeg()), ("b.jpg", make_jpeg()))
    _status(admin, rid, "completed")
    page = admin.get(f"/requests/{rid}").text
    assert re.search(r'archive" class="inline" data-confirm="Archiving removes the 2 finished photo', page)
    admin.post_form(f"/admin/requests/{rid}/archive", {"return_to": f"/requests/{rid}"}, page="/admin")
    _gone(rid)
    page = admin.get(f"/requests/{rid}").text
    assert "2 finished photos were removed" in page and "Archived requests don't keep photos" in page
    r = _upload(admin, rid, ("c.jpg", make_jpeg()))
    assert r.status_code == 303
    _gone(rid)


def test_archive_all_completed_removes_photos(admin, invite_user):
    sam = invite_user()
    a, b = _new(sam, "A"), _new(sam, "B")
    for rid in (a, b):
        _upload(admin, rid, ("a.jpg", make_jpeg()))
    _status(admin, a, "completed")
    admin.post_form("/admin/archive-completed", {"return_to": "/admin"}, page="/admin")
    _gone(a)
    assert len(_photo_ids(b)) == 1  # not completed, not archived


def test_deleting_the_request_removes_photos(admin, invite_user):
    rid = _new(invite_user())
    _upload(admin, rid, ("a.jpg", make_jpeg()))
    admin.post_form(f"/admin/requests/{rid}/delete", page=f"/requests/{rid}")
    _gone(rid)
