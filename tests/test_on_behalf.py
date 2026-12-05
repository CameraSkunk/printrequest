"""Admins entering a print request on someone else's behalf."""


import pytest

from app import mailer
from app.db import SessionLocal
from app.models import PrintRequest, User

STL = ("files", ("bracket.stl", b"solid b\nendsolid\n", "application/octet-stream"))
EMAIL_ON = {"smtp_host": "smtp.example.com", "smtp_port": "587", "smtp_security": "starttls",
            "from_address": "prints@example.com", "enabled": "true", "notify_admin_new": "true",
            "notify_requester": "true", "notify_statuses": ["planned", "printing", "completed", "rejected"]}


@pytest.fixture
def outbox(monkeypatch):
    sent = []

    def fake_deliver(cfg, messages):
        sent.extend(messages)

    monkeypatch.setattr(mailer, "deliver", fake_deliver)
    return sent


def _uid(email):
    with SessionLocal() as db:
        return db.query(User).filter_by(email=email).one().id


def _add_for(admin, requester_id, title="Shelf bracket", **extra):
    data = {"title": title, "quantity": "2", "requester_id": str(requester_id), **extra}
    r = admin.post_form("/requests/new", data, files=[STL], page="/requests/new")
    return r


def test_form_offers_users_to_admins_only(admin, invite_user):
    sam = invite_user()
    assert 'name="requester_id"' in admin.get("/requests/new").text
    assert "Sam (sam@example.com)" in admin.get("/requests/new").text
    assert 'name="requester_id"' not in sam.get("/requests/new").text


def test_request_belongs_to_the_chosen_user(admin, invite_user):
    sam = invite_user()
    r = _add_for(admin, _uid("sam@example.com"))
    assert r.status_code == 303
    rid = int(r.headers["location"].rsplit("/", 1)[1])
    assert "Request added for Sam" in admin.get(f"/requests/{rid}").text
    # Sam sees it as theirs; the admin's own list doesn't
    assert "Shelf bracket" in sam.get("/requests").text
    assert "Shelf bracket" not in admin.get("/requests").text
    page = sam.get(f"/requests/{rid}").text
    assert "Awaiting review" in page and "bracket.stl" in page
    # Sam can manage it like their own: cancel while pending
    sam.post_form(f"/requests/{rid}/cancel", page=f"/requests/{rid}")
    assert "This request was cancelled" in sam.get(f"/requests/{rid}").text


def test_history_records_who_entered_it(admin, invite_user):
    sam = invite_user()
    rid = int(_add_for(admin, _uid("sam@example.com")).headers["location"].rsplit("/", 1)[1])
    assert "Submitted by Admin for Sam" in admin.get(f"/requests/{rid}").text
    sam_page = sam.get(f"/requests/{rid}").text
    assert "Submitted by" not in sam_page  # requesters just see "Submitted"


def test_requesters_cannot_submit_for_others(invite_user):
    sam = invite_user()
    alex = invite_user("Alex", "alex@example.com", "alex-password-123")
    r = sam.post_form("/requests/new", {"title": "Sneaky", "quantity": "1", "requester_id": str(_uid("alex@example.com"))},
                      files=[STL], page="/requests/new")
    assert r.status_code == 303
    with SessionLocal() as db:
        assert db.query(PrintRequest).filter_by(title="Sneaky").one().requester.email == "sam@example.com"
    assert "Sneaky" not in alex.get("/requests").text


def test_disabled_or_unknown_user_refused(admin, invite_user):
    invite_user()
    sam_id = _uid("sam@example.com")
    admin.post_form(f"/admin/users/{sam_id}/toggle-active", page="/admin/users")
    assert "Sam (sam@example.com)" not in admin.get("/requests/new").text
    assert _add_for(admin, sam_id).status_code == 400
    assert _add_for(admin, 9999).status_code == 400


def test_myself_is_the_default(admin):
    r = admin.post_form("/requests/new", {"title": "Mine", "quantity": "1", "requester_id": ""}, files=[STL], page="/requests/new")
    assert r.status_code == 303 and "Mine" in admin.get("/requests").text


def test_emails_requester_and_not_admins(admin, invite_user, outbox):
    invite_user()
    admin.post_form("/admin/email", EMAIL_ON, page="/admin/email")
    _add_for(admin, _uid("sam@example.com"), notify_requester="true")
    assert [m["To"] for m in outbox] == ["sam@example.com"]
    assert "Admin added a print request for you: Shelf bracket" in outbox[0]["Subject"]


def test_no_email_when_box_unticked(admin, invite_user, outbox):
    invite_user()
    admin.post_form("/admin/email", EMAIL_ON, page="/admin/email")
    _add_for(admin, _uid("sam@example.com"))  # notify_requester not sent = unticked
    assert outbox == []


def test_requester_opt_out_respected(admin, invite_user, outbox):
    sam = invite_user()
    sam.post_form("/account/notifications", {}, page="/account")
    admin.post_form("/admin/email", EMAIL_ON, page="/admin/email")
    _add_for(admin, _uid("sam@example.com"), notify_requester="true")
    assert outbox == []


def test_requester_submissions_still_notify_admins(admin, invite_user, outbox):
    sam = invite_user()
    admin.post_form("/admin/email", EMAIL_ON, page="/admin/email")
    sam.post_form("/requests/new", {"title": "From Sam", "quantity": "1"}, files=[STL], page="/requests/new")
    assert [m["To"] for m in outbox] == ["admin@example.com"]
    assert "New request: From Sam from Sam" in outbox[0]["Subject"]
