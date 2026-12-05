"""The "Changed" flag: requesters see when the printer has changed their request."""

import re

from test_estimate import stl_binary
from test_features import _request, _set_filament, _status

from app.db import SessionLocal
from app.models import PrintRequest


def _list_has_changed(client) -> bool:
    return "pill-changed" in client.get("/requests").text


def test_admin_filament_change_is_flagged_until_the_requester_looks(admin, invite_user):
    sam = invite_user()
    rid = _request(sam)
    assert not _list_has_changed(sam)

    assert _set_filament(admin, rid, material="PETG").status_code == 303
    assert _list_has_changed(sam)
    assert "hasn't opened it since your changes" in admin.get(f"/requests/{rid}").text

    page = sam.get(f"/requests/{rid}").text
    assert 'class="pill pill-changed">Changed' in page and "The printer changed this request" in page
    history = page[page.index('id="history"'):]
    assert "Changed by the printer" in history and "Filament: PLA, any colour → PETG, any colour" in history

    # Seen: the flag is gone, the history stays.
    assert not _list_has_changed(sam)
    page = sam.get(f"/requests/{rid}").text
    assert "pill-changed" not in page and "Changed by the printer" in page
    assert "hasn't opened it" not in admin.get(f"/requests/{rid}").text


def test_requesters_own_changes_are_not_flagged(admin, invite_user):
    sam = invite_user()
    rid = _request(sam)
    _set_filament(sam, rid, material="PETG")
    assert not _list_has_changed(sam)
    assert "Changed by the printer" not in sam.get(f"/requests/{rid}").text


def test_saving_the_same_filament_is_not_a_change(admin, invite_user):
    sam = invite_user()
    rid = _request(sam)
    _set_filament(admin, rid, material="PLA")
    assert not _list_has_changed(sam)


def test_admin_file_changes_are_flagged(admin, invite_user):
    sam = invite_user()
    rid = _request(sam)
    _status(admin, rid, "planned")
    r = admin.post_form(f"/requests/{rid}/files", files=[("files", ("scaled.stl", stl_binary(0.5), "model/stl"))],
                        page=f"/requests/{rid}")
    assert r.status_code == 303
    assert _list_has_changed(sam)
    page = sam.get(f"/requests/{rid}").text
    assert "Files added: scaled.stl" in page

    with SessionLocal() as db:
        fid = next(f.id for f in db.get(PrintRequest, rid).files if f.original_name == "cube.stl")
    admin.post_form(f"/requests/{rid}/files/{fid}/delete", page=f"/requests/{rid}")
    assert _list_has_changed(sam)
    assert "File removed: cube.stl" in sam.get(f"/requests/{rid}").text


def test_status_changes_are_not_flagged(admin, invite_user):
    sam = invite_user()
    rid = _request(sam)
    _status(admin, rid, "planned")
    assert not _list_has_changed(sam)


def test_an_admins_own_request_is_logged_but_not_flagged(admin):
    rid = _request(admin)
    _set_filament(admin, rid, material="PETG")
    page = admin.get(f"/requests/{rid}").text
    assert "Changed by the printer" in page and "pill-changed" not in page
    assert not re.search(r"hasn't opened it", page)


def test_upload_of_nothing_is_not_a_change(admin, invite_user):
    sam = invite_user()
    rid = _request(sam)
    r = admin.post_form(f"/requests/{rid}/files", files=[("files", ("notes.txt", b"hi", "text/plain"))],
                        page=f"/requests/{rid}")
    assert r.status_code == 303  # refused file type: nothing added
    assert not _list_has_changed(sam)
