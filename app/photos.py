"""Finished-print photos: the admin attaches them to a request, the requester sees them on the request
page and gets them with the "Completed" email. They are temporary: archiving or deleting the request
removes them.

Uploads are checked by their content (JPEG, PNG or WebP only) and stripped of metadata before they are
stored, because phone photos carry the GPS position where they were taken. A JPEG keeps only its
orientation, so portrait shots still display the right way up.
"""

from __future__ import annotations

import shutil
import struct
import uuid
from pathlib import Path

from sqlalchemy.orm import Session

from .config import settings
from .models import CompletionPhoto, PrintRequest

MAX_PHOTOS = 10  # per request
MAX_PHOTO_MB = 15  # per photo
# Raw bytes attached to one email. Base64 adds a third, so this stays under the common 25 MB limit.
EMAIL_BUDGET_BYTES = 15 * 1024 * 1024
ACCEPT_PHOTOS = "image/jpeg,image/png,image/webp"  # iPhones convert HEIC to JPEG for this list
EXTENSIONS = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}


class InvalidImage(ValueError):
    pass


# --- Content checks and metadata stripping -----------------------------------

def sniff(data: bytes) -> str | None:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def clean_image(data: bytes) -> tuple[bytes, str]:
    """Return (image without metadata, media type). Raises InvalidImage for anything else."""
    kind = sniff(data)
    if kind == "image/jpeg":
        return _clean_jpeg(data), kind
    if kind == "image/png":
        return _clean_png(data), kind
    if kind == "image/webp":
        return _clean_webp(data), kind
    raise InvalidImage("not a JPEG, PNG or WebP image")


def _exif_orientation(exif: bytes) -> int | None:
    """Read the Orientation tag (0x0112) from an APP1 'Exif' payload."""
    tiff = exif[6:]
    if len(tiff) < 8 or tiff[:2] not in (b"II", b"MM"):
        return None
    end = "<" if tiff[:2] == b"II" else ">"
    (ifd,) = struct.unpack(end + "I", tiff[4:8])
    if ifd + 2 > len(tiff):
        return None
    (count,) = struct.unpack(end + "H", tiff[ifd:ifd + 2])
    for i in range(count):
        entry = tiff[ifd + 2 + 12 * i: ifd + 14 + 12 * i]
        if len(entry) < 12:
            return None
        tag, typ = struct.unpack(end + "HH", entry[:4])
        if tag == 0x0112 and typ == 3:
            (value,) = struct.unpack(end + "H", entry[8:10])
            return value if 1 <= value <= 8 else None
    return None


def _orientation_app1(orientation: int) -> bytes:
    """A minimal EXIF block holding only the orientation."""
    tiff = b"MM\x00\x2a" + struct.pack(">I", 8) + struct.pack(">H", 1)
    tiff += struct.pack(">HHIHH", 0x0112, 3, 1, orientation, 0) + struct.pack(">I", 0)
    payload = b"Exif\x00\x00" + tiff
    return b"\xff\xe1" + struct.pack(">H", len(payload) + 2) + payload


# APP0 (JFIF), APP2 (ICC colour profile) and APP14 (Adobe colour transform) affect how the image looks.
_JPEG_KEEP_APP = {0xE0, 0xE2, 0xEE}


def _clean_jpeg(data: bytes) -> bytes:
    out = bytearray(b"\xff\xd8")
    orientation = None
    i = 2
    while True:
        if i + 4 > len(data) or data[i] != 0xFF:
            raise InvalidImage("damaged JPEG")
        marker = data[i + 1]
        if marker == 0xFF:  # fill byte
            i += 1
            continue
        if marker == 0xDA:  # start of scan: the rest is image data
            if orientation and orientation != 1:
                out[2:2] = _orientation_app1(orientation)
            out += data[i:]
            return bytes(out)
        if 0xD0 <= marker <= 0xD7 or marker == 0x01:
            out += data[i:i + 2]
            i += 2
            continue
        (length,) = struct.unpack(">H", data[i + 2:i + 4])
        if length < 2 or i + 2 + length > len(data):
            raise InvalidImage("damaged JPEG")
        segment = data[i:i + 2 + length]
        if marker == 0xE1 and segment[4:10] == b"Exif\x00\x00":
            orientation = orientation or _exif_orientation(segment[4:])
        elif (0xE0 <= marker <= 0xEF and marker not in _JPEG_KEEP_APP) or marker == 0xFE:
            pass  # other APPn (XMP, IPTC, maker data) and comments are dropped
        else:
            out += segment
        i += 2 + length


_PNG_DROP = {b"eXIf", b"tEXt", b"iTXt", b"zTXt", b"tIME"}


def _clean_png(data: bytes) -> bytes:
    out = bytearray(data[:8])
    i = 8
    while i < len(data):
        if i + 12 > len(data):
            raise InvalidImage("damaged PNG")
        (length,) = struct.unpack(">I", data[i:i + 4])
        kind = data[i + 4:i + 8]
        end = i + 12 + length
        if end > len(data):
            raise InvalidImage("damaged PNG")
        if kind not in _PNG_DROP:
            out += data[i:end]
        i = end
        if kind == b"IEND":
            return bytes(out)
    raise InvalidImage("damaged PNG")


def _clean_webp(data: bytes) -> bytes:
    chunks = bytearray()
    i = 12
    while i < len(data):
        if i + 8 > len(data):
            raise InvalidImage("damaged WebP")
        kind = data[i:i + 4]
        (size,) = struct.unpack("<I", data[i + 4:i + 8])
        end = i + 8 + size + (size & 1)
        if i + 8 + size > len(data):
            raise InvalidImage("damaged WebP")
        chunk = bytearray(data[i:min(end, len(data))])
        if kind == b"VP8X" and size >= 1:
            chunk[8] &= ~0x0C & 0xFF  # clear the EXIF and XMP flags
        if kind not in (b"EXIF", b"XMP "):
            chunks += chunk
        i = end
    if not chunks:
        raise InvalidImage("damaged WebP")
    return b"RIFF" + struct.pack("<I", len(chunks) + 4) + b"WEBP" + bytes(chunks)


# --- Storage -----------------------------------------------------------------

def photo_dir(request_id: int) -> Path:
    return settings.photos_dir / str(int(request_id))


def photo_path(request_id: int, stored_name: str) -> Path:
    return photo_dir(request_id) / Path(stored_name).name


def store(pr: PrintRequest, original_name: str, data: bytes, uploader_id: int) -> CompletionPhoto:
    """Clean and save one photo. Raises InvalidImage."""
    cleaned, media_type = clean_image(data)
    stored = uuid.uuid4().hex + EXTENSIONS[media_type]
    d = photo_dir(pr.id)
    d.mkdir(parents=True, exist_ok=True)
    (d / stored).write_bytes(cleaned)
    photo = CompletionPhoto(original_name=original_name, stored_name=stored, media_type=media_type,
                            size_bytes=len(cleaned), uploaded_by_id=uploader_id)
    pr.photos.append(photo)
    return photo


def clear(db: Session, pr: PrintRequest) -> int:
    """Remove every photo of a request (rows and files). Returns how many there were."""
    count = len(pr.photos)
    pr.photos.clear()
    db.flush()
    remove_dir(pr.id)
    return count


def remove_dir(request_id: int) -> None:
    shutil.rmtree(photo_dir(request_id), ignore_errors=True)


def attachments(pr: PrintRequest) -> tuple[list[tuple[str, str, bytes]], int]:
    """(name, media type, bytes) for the email, within the size budget; plus how many didn't fit."""
    picked, used, skipped = [], 0, 0
    for n, photo in enumerate(pr.photos, 1):
        path = photo_path(pr.id, photo.stored_name)
        if not path.is_file():
            continue  # removed meanwhile (e.g. archived straight after completing)
        if used + photo.size_bytes > EMAIL_BUDGET_BYTES:
            skipped += 1
            continue
        used += photo.size_bytes
        name = f"{_slug(pr.title)}-{n}{EXTENSIONS.get(photo.media_type, '')}"
        picked.append((name, photo.media_type, path.read_bytes()))
    return picked, skipped


def _slug(title: str) -> str:
    keep = "".join(c if c.isalnum() else "-" for c in title.lower())
    return "-".join(filter(None, keep.split("-")))[:40] or "photo"
