"""MakerWorld via the Bambu cloud API: public details, plus 3MF downloads with the admin's token."""

import json
from datetime import timedelta

import httpx
import pytest

from app import crypto, makerworld_account
from app.db import SessionLocal
from app.models import MakerworldSettings, PrintRequest, utcnow
from app.scraper import base

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64
TOKEN = "eyJhbGciOiJSUzI1NiJ9.test-token"
DESIGN = {
    "id": 3525645, "title": "Christmas Tree Bauble", "summary": "<p>Bring a little <b>magic</b></p>",
    "designCreator": {"name": "kamilp14a"}, "license": "BY-NC-SA", "defaultInstanceId": 4030540,
    "coverUrl": "https://makerworld.bblmw.com/makerworld/model/x/design/cover.jpg",
    "designExtension": {"design_pictures": [{"url": "https://makerworld.bblmw.com/makerworld/model/x/design/p1.jpeg"}]},
    "instances": [{"id": 4030540, "title": "0.16mm layer, 2 walls", "cover": "https://makerworld.bblmw.com/i1.jpg",
                   "weight": 43, "prediction": 14794},
                  {"id": 4072613, "title": "0.2mm layer, fast gyroid", "cover": None}],
}
URL = "https://makerworld.com/en/models/3525645-christmas-tree-bauble"


class FakeMakerWorld:
    """Stands in for api.bambulab.com and the bblmw.com CDN; records what was asked."""

    def __init__(self):
        self.calls = []
        self.download_reply = (200, {"name": "Christmas Tree Bauble.3mf", "url": "https://makerworld.bblmw.com/f/signed.3mf"})
        self.verify_status = 200
        self.design_status = 200

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((request.url.host, request.url.path, request.headers.get("authorization")))
        path = request.url.path
        if path.endswith("/design/3525645"):
            return httpx.Response(self.design_status, json=DESIGN if self.design_status == 200 else {"code": 404})
        if "/instance/" in path and path.endswith("/f3mf"):
            status, body = self.download_reply
            return httpx.Response(status, json=body)
        if path.endswith("/my/preference"):
            return httpx.Response(self.verify_status, json={})
        if request.url.host == "makerworld.bblmw.com":
            return httpx.Response(200, content=b"PK\x03\x04 fake 3mf" if path.endswith(".3mf") else PNG)
        return httpx.Response(404)


@pytest.fixture
def mw(monkeypatch):
    fake = FakeMakerWorld()
    monkeypatch.setattr(base, "client_factory", lambda: base.make_client(httpx.MockTransport(fake)))
    return fake


def _submit(client, url=URL) -> int:
    r = client.post_form("/requests/new", {"source_url": url, "quantity": "1"}, page="/requests/new")
    assert r.status_code == 303, r.text
    return int(r.headers["location"].rsplit("/", 1)[1])


def _get(rid) -> PrintRequest:
    with SessionLocal() as db:
        pr = db.get(PrintRequest, rid)
        _ = pr.files  # load before the session closes
        return pr


def _connect(admin, mw):
    r = admin.post_form("/admin/makerworld", {"token": f"Cookie: _ga=1; token={TOKEN}; other=x"}, page="/admin/makerworld")
    assert r.status_code == 303, r.text


# --- Stage 1: public details --------------------------------------------------

def test_details_imported_without_any_account(invite_user, mw):
    rid = _submit(invite_user())
    pr = _get(rid)
    assert pr.title == "Christmas Tree Bauble"
    assert pr.author == "kamilp14a"
    assert pr.summary == "Bring a little magic"
    assert pr.thumbnail and pr.thumbnail.endswith(".webp")  # the CDN's resized copy, not the original
    assert pr.makerworld["license"] == "BY-NC-SA"
    assert [p["title"] for p in pr.makerworld["profiles"]] == ["0.16mm layer, 2 walls", "0.2mm layer, fast gyroid"]
    assert pr.makerworld["default_profile_id"] == 4030540
    assert pr.scrape_status == "partial" and "Details imported" in pr.scrape_message
    # Only the API and CDN were contacted, never the Cloudflare-protected website, and no credentials sent
    assert {h for h, _, _ in mw.calls} <= {"api.bambulab.com", "makerworld.bblmw.com"}
    assert all(auth is None for _, _, auth in mw.calls)


def test_licence_and_profiles_shown_on_request(invite_user, mw):
    sam = invite_user()
    page = sam.get(f"/requests/{_submit(sam)}").text
    assert "BY-NC-SA" in page and "non-commercial" in page and "2 on MakerWorld" in page


def test_missing_model_reported(invite_user, mw):
    mw.design_status = 404
    pr = _get(_submit(invite_user()))
    assert pr.scrape_status == "failed" and "wasn't found" in pr.scrape_message
    assert pr.title == "Christmas Tree Bauble"  # from the URL slug


def test_captcha_on_details_is_reported_not_retried(invite_user, monkeypatch):
    calls = []

    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(418, json={"captchaId": "abc"})

    monkeypatch.setattr(base, "client_factory", lambda: base.make_client(httpx.MockTransport(handler)))
    pr = _get(_submit(invite_user()))
    assert pr.scrape_status == "partial" and "limiting lookups" in pr.scrape_message
    assert len(calls) == 1


def test_bad_link(invite_user, mw):
    pr = _get(_submit(invite_user(), "https://makerworld.com/en/collections/123"))
    assert pr.scrape_status == "failed" and "model number" in pr.scrape_message


# --- Stage 2: connecting the admin's account ---------------------------------

@pytest.mark.parametrize(("raw", "expected"), [
    (TOKEN, TOKEN),
    (f"Cookie: a=1; token={TOKEN}; b=2", TOKEN),
    (f"token={TOKEN}", TOKEN),
    ("a=1; b=2", None),
    ("", None),
])
def test_extract_token(raw, expected):
    assert makerworld_account.extract_token(raw) == expected


def test_connect_stores_token_encrypted_and_never_shows_it(admin, mw):
    _connect(admin, mw)
    with SessionLocal() as db:
        cfg = db.get(MakerworldSettings, 1)
        assert TOKEN not in cfg.token_enc and crypto.decrypt(cfg.token_enc) == TOKEN and cfg.verified_at
    page = admin.get("/admin/makerworld").text
    assert "Connected" in page and TOKEN not in page


def test_rejected_token_not_saved(admin, mw):
    mw.verify_status = 401
    r = admin.post_form("/admin/makerworld", {"token": TOKEN}, page="/admin/makerworld")
    assert r.status_code == 400 and "rejected" in r.text
    with SessionLocal() as db:
        assert not (db.get(MakerworldSettings, 1) or MakerworldSettings()).connected


def test_makerworld_settings_admin_only(invite_user):
    assert invite_user().get("/admin/makerworld").status_code == 403


def test_disconnect_deletes_token(admin, mw):
    _connect(admin, mw)
    admin.post_form("/admin/makerworld/disconnect", page="/admin/makerworld")
    with SessionLocal() as db:
        assert db.get(MakerworldSettings, 1).token_enc is None


# --- Stage 2: downloading ------------------------------------------------------

def _download(admin, rid, profile_id=4072613):
    return admin.post_form(f"/admin/requests/{rid}/makerworld-download", {"profile_id": str(profile_id)}, page=f"/requests/{rid}")


def test_download_button_needs_connection(admin, invite_user, mw):
    rid = _submit(invite_user())
    page = admin.get(f"/requests/{rid}").text
    assert "Connect your MakerWorld account" in page and "makerworld-download" not in page


def test_download_chosen_profile_with_admin_token(admin, invite_user, mw):
    rid = _submit(invite_user())
    _connect(admin, mw)
    assert 'name="profile_id"' in admin.get(f"/requests/{rid}").text
    r = _download(admin, rid)
    assert r.status_code == 303
    pr = _get(rid)
    assert [f.original_name for f in pr.files] == ["Christmas Tree Bauble.3mf"]
    assert pr.scrape_status == "ok" and "fast gyroid" in pr.scrape_message
    link_calls = [c for c in mw.calls if "/f3mf" in c[1]]
    assert link_calls == [("api.bambulab.com", "/v1/design-service/instance/4072613/f3mf", f"Bearer {TOKEN}")]
    # The token goes only to the API, never to the file CDN
    assert all(auth is None for host, _, auth in mw.calls if host == "makerworld.bblmw.com")


def test_requester_cannot_trigger_download(admin, invite_user, mw):
    sam = invite_user()
    rid = _submit(sam)
    _connect(admin, mw)
    r = sam.post_form(f"/admin/requests/{rid}/makerworld-download", {"profile_id": "4030540"}, page=f"/requests/{rid}")
    assert r.status_code == 403


def test_profile_must_belong_to_the_model(admin, invite_user, mw):
    rid = _submit(invite_user())
    _connect(admin, mw)
    assert _download(admin, rid, profile_id=999).status_code == 400


def test_captcha_pauses_downloads(admin, invite_user, mw):
    rid = _submit(invite_user())
    _connect(admin, mw)
    mw.download_reply = (418, {"captchaId": "x"})
    _download(admin, rid)
    pr = _get(rid)
    assert pr.files == [] and "CAPTCHA" in pr.scrape_message
    with SessionLocal() as db:
        assert db.get(MakerworldSettings, 1).captcha_until > utcnow() + timedelta(hours=1)
    before = len(mw.calls)
    _download(admin, rid)  # refused locally during the pause: MakerWorld isn't contacted again
    assert len(mw.calls) == before
    assert "Paused (CAPTCHA)" in admin.get("/admin/makerworld").text


def test_daily_limit_reported(admin, invite_user, mw):
    rid = _submit(invite_user())
    _connect(admin, mw)
    mw.download_reply = (400, {"code": -1, "error": "You've reached your daily download limit."})
    _download(admin, rid)
    assert "daily download limit" in _get(rid).scrape_message


def test_expired_token_marked(admin, invite_user, mw):
    rid = _submit(invite_user())
    _connect(admin, mw)
    mw.download_reply = (401, {"error": "unauthorized"})
    _download(admin, rid)
    assert "rejected the saved sign-in" in _get(rid).scrape_message
    assert "Sign-in expired" in admin.get("/admin/makerworld").text
    assert "Paste a new token" in admin.get(f"/requests/{rid}").text


def test_reimport_keeps_profiles_json_valid(admin, invite_user, mw):
    rid = _submit(invite_user())
    admin.post_form(f"/admin/requests/{rid}/rescrape", page=f"/requests/{rid}")
    with SessionLocal() as db:
        assert json.loads(db.get(PrintRequest, rid).source_meta)["makerworld"]["design_id"] == 3525645


# --- Cost estimate from the profile (no download) -------------------------------

def _price_pla(admin, cents="20"):
    admin.post_form("/admin/filament", {"brand": "Bambu Lab", "material": "PLA", "cost_per_kg": cents}, page="/admin/filament")


def test_estimate_uses_the_default_profile_weight_without_downloading(admin, invite_user, mw):
    _price_pla(admin)
    sam = invite_user()
    r = sam.post_form("/requests/new", {"source_url": URL, "quantity": "2", "material": "PLA"}, page="/requests/new")
    rid = int(r.headers["location"].rsplit("/", 1)[1])
    assert _get(rid).makerworld["profiles"][0]["weight_g"] == 43
    page = sam.get(f"/requests/{rid}").text
    # 43 g × 2 × $20/kg = $1.72
    assert "≈ $1.72" in page and "about 86 g" in page
    assert "0.16mm layer, 2 walls" in page and "about 4 h 7 min per copy" in page
    assert "from the slicer" in page and "infill" not in page.split('id="estimate"')[1].split("</section>")[0]
    assert not [c for c in mw.calls if "/f3mf" in c[1]]  # nothing was downloaded


def test_profile_weight_is_used_when_downloaded_file_cannot_be_read(admin, invite_user, mw):
    _price_pla(admin)
    _connect(admin, mw)
    sam = invite_user()
    r = sam.post_form("/requests/new", {"source_url": URL, "quantity": "1", "material": "PLA"}, page="/requests/new")
    rid = int(r.headers["location"].rsplit("/", 1)[1])
    admin.post_form(f"/admin/requests/{rid}/makerworld-download", {"profile_id": "4030540"}, page=f"/requests/{rid}")
    assert len(_get(rid).files) == 1  # the fake 3MF isn't a real model
    assert "≈ $0.86" in sam.get(f"/requests/{rid}").text
