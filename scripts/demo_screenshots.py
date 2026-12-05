"""Build a throwaway demo site full of made-up data and save its pages as HTML for screenshots.

Run from the repo root (needs the dev requirements plus Pillow), e.g.:

    docker run --rm -v "$PWD":/src:ro -v /tmp/shots:/out python:3.15-slim sh -c \\
      'pip install -q -r /src/requirements-dev.txt pillow && python /src/scripts/demo_screenshots.py /out'

then screenshot /out/*.html with any headless browser (the pages load ./static, ./thumbs and ./photos).
"""

import io
import math
import os
import re
import shutil
import struct
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Configure the app before importing it: a fresh, temporary data directory and demo-only credentials.
os.environ.update(
    DATA_DIR=tempfile.mkdtemp(), SECRET_KEY="demo-only", COOKIE_SECURE="false", BASE_URL="http://testserver",  # noqa: S106
    ADMIN_EMAIL="alex@example.com", ADMIN_PASSWORD="demo-admin-password", ADMIN_NAME="Alex",  # noqa: S106
)
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image, ImageDraw, ImageFilter  # noqa: E402

from app.__main__ import bootstrap_admin  # noqa: E402
from app.config import settings  # noqa: E402
from app.db import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app.migrate import upgrade  # noqa: E402
from app.models import PrintRequest, utcnow  # noqa: E402

PASSWORD = "pw-123456789"  # noqa: S105  (demo users only)
CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')


class Client(TestClient):
    """A test client that signs in and fills in each form's CSRF token."""

    def login(self, email: str, password: str):
        return self.post_form("/login", {"email": email, "password": password}, page="/login")

    def post_form(self, path: str, data: dict | None = None, files=None, page: str = "/account"):
        token = CSRF_RE.search(self.get(page).text).group(1)
        return self.post(path, data={**(data or {}), "csrf_token": token}, files=files)


def stl_cube(mm: float) -> bytes:
    """A binary STL of a cube with sides of `mm` millimetres."""
    v = [(x, y, z) for x in (0, mm) for y in (0, mm) for z in (0, mm)]
    faces = [(0, 1, 3), (0, 3, 2), (4, 6, 7), (4, 7, 5), (0, 4, 5), (0, 5, 1),
             (2, 3, 7), (2, 7, 6), (0, 2, 6), (0, 6, 4), (1, 5, 7), (1, 7, 3)]
    out = bytearray(b"\0" * 80 + struct.pack("<I", len(faces)))
    for f in faces:
        out += struct.pack("<12fH", 0, 0, 0, *[c for i in f for c in v[i]], 0)
    return bytes(out)


def art(kind: str, colour: tuple[int, int, int], size=(640, 480)) -> Image.Image:
    """A simple picture that looks like a model thumbnail (or, for "photo", a print on a desk)."""
    w, h = size
    cx, cy = w / 2, h / 2
    dark = tuple(int(v * 0.72) for v in colour)
    light = tuple(min(255, int(v * 1.18)) for v in colour)
    if kind == "photo":
        im = Image.new("RGB", size, (196, 170, 138))
        d = ImageDraw.Draw(im)
        for x in range(0, w, 9):
            d.line([(x, 0), (x + 40, h)], fill=(186, 160, 128), width=2)
        d.ellipse([w * 0.22, h * 0.7, w * 0.78, h * 0.86], fill=(150, 128, 100))
    else:
        bg = (236, 239, 243)
        im = Image.new("RGB", size, bg)
        d = ImageDraw.Draw(im)
        for y in range(h):
            d.line([(0, y), (w, y)], fill=tuple(int(c * (1 - 0.08 * y / h)) for c in bg))
        shadow = Image.new("L", size, 0)
        ImageDraw.Draw(shadow).ellipse([w * 0.25, h * 0.78, w * 0.75, h * 0.9], fill=90)
        im.paste((150, 155, 165), mask=shadow.filter(ImageFilter.GaussianBlur(14)))
        d = ImageDraw.Draw(im)

    if kind in ("cube", "photo"):
        s = h * (0.22 if kind == "photo" else 0.24)
        d.polygon([(cx, cy - s * 1.3), (cx + s * 1.15, cy - s * 0.65), (cx, cy), (cx - s * 1.15, cy - s * 0.65)], fill=light)
        d.polygon([(cx - s * 1.15, cy - s * 0.65), (cx, cy), (cx, cy + s * 1.3), (cx - s * 1.15, cy + s * 0.65)], fill=colour)
        d.polygon([(cx + s * 1.15, cy - s * 0.65), (cx, cy), (cx, cy + s * 1.3), (cx + s * 1.15, cy + s * 0.65)], fill=dark)
    elif kind == "cyl":
        rw, rh = w * 0.22, h * 0.42
        d.rectangle([cx - rw, cy - rh / 2, cx + rw, cy + rh / 2], fill=colour)
        d.ellipse([cx - rw, cy + rh / 2 - rw * 0.35, cx + rw, cy + rh / 2 + rw * 0.35], fill=colour)
        d.rectangle([cx, cy - rh / 2, cx + rw, cy + rh / 2], fill=dark)
        d.ellipse([cx - rw, cy - rh / 2 - rw * 0.35, cx + rw, cy - rh / 2 + rw * 0.35], fill=light)
    elif kind == "arch":
        d.rounded_rectangle([cx - w * 0.24, cy + h * 0.12, cx + w * 0.24, cy + h * 0.24], 10, fill=dark)
        d.rounded_rectangle([cx - w * 0.05, cy - h * 0.3, cx + w * 0.05, cy + h * 0.14], 10, fill=colour)
        d.arc([cx - w * 0.2, cy - h * 0.42, cx + w * 0.2, cy - h * 0.02], 180, 360, fill=light, width=26)
    elif kind == "hex":
        r = h * 0.3

        def ring(scale_x, scale_y, dy=0.0):
            return [(cx + r * scale_x * math.cos(math.radians(a)), cy + dy + r * scale_y * math.sin(math.radians(a)))
                    for a in range(0, 360, 60)]

        d.polygon(ring(1, 0.8, h * 0.1), fill=dark)
        d.polygon(ring(1, 0.8), fill=colour)
        d.polygon(ring(0.55, 0.44), fill=light)
    return im


def png(im: Image.Image) -> bytes:
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def main(out: Path) -> None:
    upgrade()
    bootstrap_admin()
    admin = Client(app, follow_redirects=False)
    admin.login("alex@example.com", "demo-admin-password")

    def user(name: str, email: str) -> Client:
        page = admin.post_form("/admin/invites", {"note": name, "days": "7"}, page="/admin/invites")
        link = re.search(r'value="http://testserver(/invite/[^"]+)"', page.text).group(1)
        c = Client(app, follow_redirects=False)
        c.post_form(link, {"display_name": name, "email": email, "password": PASSWORD,
                           "password_confirm": PASSWORD}, page=link)
        return c

    sam, priya, jordan = user("Sam", "sam@example.com"), user("Priya", "priya@example.com"), user("Jordan", "jordan@example.com")

    for brand, material, colour, spools, cost in [
        ("Bambu Lab", "PLA", "Black", "3", "22.99"), ("Bambu Lab", "PLA", "Jade White", "2", "22.99"),
        ("Polymaker", "PETG", "Galaxy Black", "1", "27.50"), ("eSun", "PLA Silk", "Gold", "1", "25.00"),
        ("Sunlu", "TPU", "Clear", "1", "29.00"), ("Elegoo", "ASA", "Grey", "0", "31.00"),
    ]:
        admin.post_form("/admin/filament", {"brand": brand, "material": material, "color": colour, "spools": spools,
                                            "cost_per_kg": cost}, page="/admin/filament")

    jobs = [  # who, title, material, colour, quantity, status, picture, picture colour, days ago
        (sam, "Cable organiser", "PLA", "Black", 3, "completed", "cube", (70, 74, 82), 9),
        (priya, "Self-watering planter", "PETG", "Galaxy Black", 1, "printing", "cyl", (46, 140, 112), 4),
        (jordan, "Headphone stand", "PLA", "Jade White", 1, "planned", "arch", (226, 228, 222), 3),
        (sam, "Gridfinity bins (set of 6)", "PLA", "Black", 6, "planned", "hex", (232, 89, 12), 3),
        (priya, "Lithophane night light", "PLA", "Jade White", 1, "pending", "cyl", (244, 236, 214), 1),
        (jordan, "Bike light mount", "ASA", "Grey", 2, "pending", "arch", (120, 126, 136), 0),
        (sam, "Phone stand", "PLA Silk", "Gold", 1, "pending", "cube", (212, 170, 60), 0),
        (priya, "Giant dragon (40 cm)", "PLA", "__other__", 1, "rejected", "hex", (150, 60, 160), 6),
    ]
    ids = {}
    for who, title, material, colour, qty, status, kind, rgb, days in jobs:
        data = {"title": title, "quantity": str(qty), "material": material, "color": colour}
        if colour == "__other__":
            data.update(color_other="Rainbow silk", filament_url="https://example.com/rainbow-silk")
        model = ("files", (title.lower().replace(" ", "-")[:20] + ".stl", stl_cube(30 + qty * 2.5), "model/stl"))
        r = who.post_form("/requests/new", data, files=[model], page="/requests/new")
        rid = int(r.headers["location"].rsplit("/", 1)[1])
        ids[title] = rid
        thumb = f"demo-{rid}.png"
        art(kind, rgb, (320, 320)).save(settings.thumbs_dir / thumb)
        with SessionLocal() as db:
            pr = db.get(PrintRequest, rid)
            pr.thumbnail = thumb
            pr.created_at = utcnow() - timedelta(days=days, hours=rid)
            db.commit()
        if status != "pending":
            note = "Too big for my printer, sorry! Happy to do a 20 cm version." if status == "rejected" else ""
            first = "planned" if status == "completed" else status
            admin.post_form(f"/admin/requests/{rid}/status", {"status": first, "note": note}, page="/admin")

    done = ids["Cable organiser"]
    photos = [("files", (f"photo{i}.png", png(art("photo", (70, 74, 82))), "image/png")) for i in range(3)]
    admin.post_form(f"/admin/requests/{done}/photos", files=photos, page=f"/requests/{done}")
    admin.post_form(f"/admin/requests/{done}/status",
                    {"status": "completed", "note": "All three are done. They're on the shelf by the door."}, page="/admin")

    first = {"subject": "Gridfinity bins", "body": "Could the bins be 2 units deep instead of 1? No rush at all.",
             "request_id": str(ids["Gridfinity bins (set of 6)"])}
    thread = sam.post_form("/messages/new", first, page="/messages/new").headers["location"]
    admin.get(thread)
    admin.post_form(thread + "/reply", {"body": "Sure. I'll switch them to 2-deep before printing. It adds about 40 minutes."},
                    page=thread)
    sam.post_form(thread + "/reply", {"body": "Perfect, thank you!"}, page=thread)
    priya.post_form("/messages/new", {"subject": "Planter colour", "body": "Is the galaxy black the sparkly one? Love it."},
                    page="/messages/new")

    for c in (admin, sam, priya):
        c.get("/requests")  # clear the "sent" banners

    def save(name: str, html: str) -> None:
        for prefix in ("/static/", "/thumbs/", "/photos/"):
            html = html.replace(f'"{prefix}', f'"{prefix[1:]}')
        (out / f"{name}.html").write_text(html)

    save("board", admin.get("/admin").text)
    save("request", sam.get(f"/requests/{done}").text)
    save("new", priya.get("/requests/new").text)
    save("messages", sam.get(thread).text)
    save("filament", admin.get("/admin/filament").text)

    (out / "thumbs").mkdir(exist_ok=True)
    (out / "photos").mkdir(exist_ok=True)
    for rid in ids.values():
        (out / "thumbs" / str(rid)).write_bytes(admin.get(f"/thumbs/{rid}").content)
    with SessionLocal() as db:
        for p in db.get(PrintRequest, done).photos:
            (out / "photos" / str(p.id)).write_bytes(admin.get(f"/photos/{p.id}").content)
    shutil.copytree(ROOT / "app" / "static", out / "static", dirs_exist_ok=True)


if __name__ == "__main__":
    target = Path(sys.argv[1] if len(sys.argv) > 1 else "demo-out")
    target.mkdir(parents=True, exist_ok=True)
    main(target)
