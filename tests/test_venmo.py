"""The optional Venmo box on requesters' request pages (Admin → Features)."""

import pytest
from test_features import _request, _status

from app import venmo
from app.db import SessionLocal
from app.features import get_settings


def _save(admin, on=True, username="@Jane-Doe", message="", **extra):
    data = {"estimates": "everyone", "filament_choice": "true", "messages": "true", **extra}
    if on:
        data.update(venmo="true", venmo_username=username, venmo_message=message)
    return admin.post_form("/admin/features", data, page="/admin/features")


def _box(client, rid) -> bool:
    return 'id="chip-in"' in client.get(f"/requests/{rid}").text


def test_off_by_default(admin, invite_user):
    page = admin.get("/admin/features").text
    assert 'id="venmo-on"' in page and 'id="venmo-on" checked' not in page
    sam = invite_user()
    assert not _box(sam, _request(sam))
    with SessionLocal() as db:
        cfg = get_settings(db)
        assert (cfg.venmo, cfg.venmo_username, cfg.venmo_message) == (False, None, None)


def test_switching_on_needs_a_valid_username(admin):
    for bad in ("", "ab", "jane doe", "x" * 31, "<script>"):
        r = _save(admin, username=bad)
        assert r.status_code == 400 and "Add your Venmo username" in r.text
        assert 'id="venmo-on" checked' in r.text  # the form keeps what was entered
    with SessionLocal() as db:
        assert get_settings(db).venmo is False


def test_requesters_see_it_on_their_request_pages_only(admin, invite_user):
    assert _save(admin).status_code == 303
    with SessionLocal() as db:
        cfg = get_settings(db)
        assert (cfg.venmo, cfg.venmo_username, cfg.venmo_message) == (True, "Jane-Doe", venmo.DEFAULT_MESSAGE)

    sam = invite_user()
    rid = _request(sam)
    page = sam.get(f"/requests/{rid}").text
    assert 'id="chip-in"' in page and "<svg" in page and 'href="https://venmo.com/u/Jane-Doe"' in page
    assert "@Jane-Doe" in page and "No pressure at all." in page
    assert "venmo" not in sam.get("/requests").text.lower()  # not on their landing page

    admin_view = admin.get(f"/requests/{rid}").text
    assert 'id="chip-in"' in admin_view and "Requester sees this" in admin_view
    assert "What requesters see" in admin.get("/admin/features").text


@pytest.mark.parametrize("status", ["rejected", "cancelled"])
def test_not_shown_on_rejected_or_cancelled_requests(admin, invite_user, status):
    _save(admin)
    sam = invite_user()
    rid = _request(sam)
    if status == "cancelled":
        sam.post_form(f"/requests/{rid}/cancel", page=f"/requests/{rid}")
    else:
        _status(admin, rid, "rejected")
    assert not _box(sam, rid)


def test_completed_requests_still_show_it(admin, invite_user):
    _save(admin)
    sam = invite_user()
    rid = _request(sam)
    _status(admin, rid, "completed")
    assert _box(sam, rid)


def test_custom_message_is_shown_as_text(admin, invite_user):
    _save(admin, message="Thanks!  <b>Any</b> amount helps.")
    sam = invite_user()
    page = sam.get(f"/requests/{_request(sam)}").text
    assert "Thanks! &lt;b&gt;Any&lt;/b&gt; amount helps." in page


def test_switching_off_deletes_the_details_everywhere(admin, invite_user):
    _save(admin, message="Custom words")
    sam = invite_user()
    rid = _request(sam)
    assert _box(sam, rid)

    assert _save(admin, on=False).status_code == 303
    with SessionLocal() as db:
        cfg = get_settings(db)
        assert (cfg.venmo, cfg.venmo_username, cfg.venmo_message) == (False, None, None)
    assert not _box(sam, rid) and not _box(admin, rid)
    page = admin.get("/admin/features").text
    assert 'value="Jane-Doe"' not in page and "Custom words" not in page  # asked for again if switched back on


def test_saving_other_features_while_on_keeps_venmo(admin):
    _save(admin)
    data = {"estimates": "everyone", "filament_choice": "true", "venmo": "true", "venmo_username": "Jane-Doe",
            "venmo_message": venmo.DEFAULT_MESSAGE}  # messages unticked, Venmo left on
    assert admin.post_form("/admin/features", data, page="/admin/features").status_code == 303
    with SessionLocal() as db:
        cfg = get_settings(db)
        assert cfg.venmo and cfg.venmo_username == "Jane-Doe" and cfg.messages is False


def test_username_cleaning():
    assert venmo.clean_username(" @Jane-Doe ") == "Jane-Doe"
    assert venmo.clean_username("jane_doe99") == "jane_doe99"
    assert venmo.clean_username("jane.doe") is None
    assert venmo.clean_username("https://venmo.com/u/x") is None
    assert venmo.profile_url("Jane-Doe") == "https://venmo.com/u/Jane-Doe"
    assert venmo.qr_svg("Jane-Doe").startswith("<svg") and "style=" not in venmo.qr_svg("Jane-Doe")
