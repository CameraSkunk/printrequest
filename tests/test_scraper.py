import json

import httpx
import pytest

from app.config import settings
from app.db import SessionLocal
from app.models import PrintRequest
from app.scraper import InvalidURL, base, detect_site

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


def _printables_handler(request: httpx.Request) -> httpx.Response:
    if request.url.host == "api.printables.com":
        body = json.loads(request.content)
        if "PrintProfile" in body["query"]:
            return httpx.Response(200, json={"data": {"print": {
                "id": "3161", "name": "3D BENCHY", "summary": "The jolly torture test",
                "user": {"publicUsername": "Prusa Research"},
                "images": [{"filePath": "media/prints/3161/images/benchy.jpg"}],
                "stls": [{"id": "49068", "name": "3dbenchy.stl", "fileSize": 30},
                         {"id": "49069", "name": "readme.pdf", "fileSize": 10}],
            }}})
        return httpx.Response(200, json={"data": {"getDownloadLink": {
            "ok": True, "output": {"link": "https://files.printables.com/media/prints/3161/stls/3dbenchy.stl"}}}})
    if request.url.host == "media.printables.com":
        return httpx.Response(200, content=PNG)
    if request.url.host == "files.printables.com":
        return httpx.Response(200, content=b"solid benchy\nendsolid\n")
    return httpx.Response(404)


@pytest.fixture
def mock_http(monkeypatch):
    def install(handler):
        monkeypatch.setattr(base, "client_factory", lambda: base.make_client(httpx.MockTransport(handler)))
    return install


def _submit(client, url):
    r = client.post_form("/requests/new", {"source_url": url, "quantity": "1"}, page="/requests/new")
    assert r.status_code == 303, r.text
    rid = int(r.headers["location"].rsplit("/", 1)[1])
    with SessionLocal() as db:
        return db.get(PrintRequest, rid), rid


def test_detect_site():
    assert detect_site("https://www.printables.com/model/3161-3d-benchy") == "printables"
    assert detect_site("https://makerworld.com/en/models/123-thing") == "makerworld"
    assert detect_site("https://www.thingiverse.com/thing:1") == "thingiverse"
    assert detect_site("https://example.com/x") == "link"
    for bad in ["javascript:alert(1)", "ftp://x.com/a", "not a url"]:
        with pytest.raises(InvalidURL):
            detect_site(bad)


def test_client_blocks_non_allowlisted_hosts():
    calls = []
    client = base.make_client(httpx.MockTransport(lambda r: calls.append(r) or httpx.Response(200)))
    for url in ["https://127.0.0.1/", "https://evil-printables.com/", "http://www.printables.com/", "https://192.168.1.1/"]:
        with pytest.raises(base.BlockedURL):
            client.get(url)
    assert calls == []


def test_client_blocks_redirect_to_internal_host():
    def handler(request):
        if request.url.host == "www.printables.com":
            return httpx.Response(302, headers={"location": "https://10.0.0.5/admin"})
        return httpx.Response(200)
    client = base.make_client(httpx.MockTransport(handler))
    with pytest.raises(base.BlockedURL):
        client.get("https://www.printables.com/model/1")


def test_printables_import(invite_user, mock_http):
    mock_http(_printables_handler)
    sam = invite_user()
    _, rid = _submit(sam, "https://www.printables.com/model/3161-3d-benchy")
    with SessionLocal() as db:
        pr = db.get(PrintRequest, rid)
        assert pr.scrape_status == "ok", pr.scrape_message
        assert pr.title == "3D BENCHY"
        assert pr.author == "Prusa Research"
        assert [f.original_name for f in pr.files] == ["3dbenchy.stl"]  # pdf ignored
        assert pr.thumbnail and (settings.thumbs_dir / pr.thumbnail).exists()
    page = sam.get(f"/requests/{rid}").text
    assert "3D BENCHY" in page and "3dbenchy.stl" in page
    assert sam.get(f"/thumbs/{rid}").content == PNG


def test_printables_api_down(invite_user, mock_http):
    mock_http(lambda r: httpx.Response(503))
    sam = invite_user()
    _, rid = _submit(sam, "https://www.printables.com/model/3161-3d-benchy")
    with SessionLocal() as db:
        pr = db.get(PrintRequest, rid)
        assert pr.scrape_status == "failed"
        assert pr.title.startswith("https://www.printables.com")
