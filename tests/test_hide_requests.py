"""Requesters can remove finished requests from their own list; admins keep them."""

from test_features import _request, _status

from app.db import SessionLocal
from app.models import PrintRequest


def _hide(client, rid, page="/requests"):
    return client.post_form(f"/requests/{rid}/hide", page=page)


def _listed(client, rid) -> bool:
    return f'class="req-row" href="/requests/{rid}"' in client.get("/requests").text


def test_finished_requests_can_be_removed_from_the_users_list(admin, invite_user):
    sam = invite_user()
    rid = _request(sam)
    _status(admin, rid, "completed")
    page = sam.get("/requests").text
    assert f'action="/requests/{rid}/hide"' in page
    assert "Remove from my history" in sam.get(f"/requests/{rid}").text

    r = _hide(sam, rid)
    assert r.status_code == 303 and r.headers["location"] == "/requests"
    assert not _listed(sam, rid)
    with SessionLocal() as db:
        assert db.get(PrintRequest, rid) is not None  # nothing deleted

    # The admin still has it, and can see it was removed from the user's list.
    assert "Sam removed it from their list" in admin.get(f"/requests/{rid}").text


def test_rejected_and_cancelled_can_be_removed_too(admin, invite_user):
    sam = invite_user()
    rejected = _request(sam, title="Rejected one")
    _status(admin, rejected, "rejected")
    cancelled = _request(sam, title="Cancelled one")
    sam.post_form(f"/requests/{cancelled}/cancel", page=f"/requests/{cancelled}")
    for rid in (rejected, cancelled):
        assert _hide(sam, rid).status_code == 303
    assert not _listed(sam, rejected) and not _listed(sam, cancelled)


def test_open_requests_cant_be_removed(admin, invite_user):
    sam = invite_user()
    rid = _request(sam)
    assert f'action="/requests/{rid}/hide"' not in sam.get("/requests").text
    assert _hide(sam, rid, page=f"/requests/{rid}").status_code == 400
    _status(admin, rid, "printing")
    assert _hide(sam, rid, page=f"/requests/{rid}").status_code == 400
    assert _listed(sam, rid)


def test_only_the_requester_can_remove_it(admin, invite_user):
    sam = invite_user()
    kim = invite_user("Kim", "kim@example.com")
    rid = _request(sam)
    _status(admin, rid, "completed")
    assert kim.post_form(f"/requests/{rid}/hide", page="/account").status_code == 404
    assert _hide(admin, rid, page=f"/requests/{rid}").status_code == 400  # admins archive instead
    assert _listed(sam, rid)


def test_reopening_brings_it_back(admin, invite_user):
    sam = invite_user()
    rid = _request(sam)
    _status(admin, rid, "completed")
    _hide(sam, rid)
    _status(admin, rid, "planned")  # e.g. a reprint
    assert _listed(sam, rid)
