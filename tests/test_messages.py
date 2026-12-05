"""Messages between users and the printer: mailbox, read/unread/delete, emails and the daily digest."""

import re
from datetime import datetime, timedelta

import pytest
from test_email import SETTINGS, outbox  # noqa: F401  (fixture)

from app import messaging
from app.db import SessionLocal
from app.models import Conversation, Message, User, utcnow

STL = ("files", ("part.stl", b"solid p\nendsolid\n", "application/octet-stream"))


@pytest.fixture
def email_on(admin):
    assert admin.post_form("/admin/email", SETTINGS, page="/admin/email").status_code == 303
    return admin


@pytest.fixture(autouse=True)
def _reset_limiter():
    messaging.send_limiter._hits.clear()


def _send(client, subject="Question", body="Hello there", **extra):
    r = client.post_form("/messages/new", {"subject": subject, "body": body, **extra}, page="/messages/new")
    assert r.status_code == 303, r.text
    return int(r.headers["location"].rsplit("/", 1)[1])


def _reply(client, cid, body):
    return client.post_form(f"/messages/{cid}/reply", {"body": body}, page=f"/messages/{cid}")


def _badge(client) -> str | None:
    m = re.search(r'href="/messages"[^>]*>Messages(?: <span class="badge"[^>]*>(\d+)</span>)?', client.get("/requests").text)
    return m.group(1) if m else "no-link"


def _user_id(email):
    with SessionLocal() as db:
        return db.query(User).filter_by(email=email).one().id


# --- Mailbox --------------------------------------------------------------------------

def test_user_writes_to_the_printer_and_admin_replies(admin, invite_user):
    sam = invite_user()
    assert _badge(sam) is None and _badge(admin) is None
    cid = _send(sam, "Can you print in red?", "I'd love it in red.")
    assert _badge(admin) == "1" and _badge(sam) is None  # your own message isn't unread

    inbox = admin.get("/messages").text
    assert "Can you print in red?" in inbox and "Sam" in inbox and 'class="unread"' in inbox
    page = admin.get(f"/messages/{cid}").text
    assert "I&#39;d love it in red." in page or "I'd love it in red." in page
    assert _badge(admin) is None  # opening it marks it read

    _reply(admin, cid, "Sure, red PLA it is.")
    assert _badge(sam) == "1"
    thread = sam.get(f"/messages/{cid}").text
    assert re.search(r"Printer \(Admin\).*Sure, red PLA it is\.", thread, re.S)
    assert _badge(sam) is None


def test_users_only_see_their_own_conversations(admin, invite_user):
    sam, kim = invite_user(), invite_user("Kim", "kim@example.com")
    cid = _send(sam, "Sam's secret")
    assert kim.get(f"/messages/{cid}").status_code == 404
    assert "Sam&#39;s secret" not in kim.get("/messages").text and "Sam's secret" not in kim.get("/messages").text
    assert kim.post_form(f"/messages/{cid}/reply", {"body": "sneaky"}, page="/messages").status_code == 404
    assert kim.post_form("/messages/bulk", {"action": "delete", "ids": str(cid)}, page="/messages").status_code == 303
    with SessionLocal() as db:
        assert db.get(Conversation, cid).user_deleted_at is None  # Kim's bulk action skipped it


def test_message_about_a_request(admin, invite_user):
    sam = invite_user()
    r = sam.post_form("/requests/new", {"title": "Phone stand", "quantity": "1"}, files=[STL], page="/requests/new")
    rid = r.headers["location"].rsplit("/", 1)[1]
    assert f'href="/messages/new?request_id={rid}"' in sam.get(f"/requests/{rid}").text
    form = sam.get(f"/messages/new?request_id={rid}").text
    assert 'value="Phone stand"' in form and f'name="request_id" value="{rid}"' in form
    cid = _send(sam, "Phone stand", "When will it be ready?", request_id=rid)
    assert f'href="/requests/{rid}">Phone stand</a>' in admin.get(f"/messages/{cid}").text

    kim = invite_user("Kim", "kim@example.com")
    r = kim.post_form("/messages/new", {"subject": "x", "body": "y", "request_id": rid}, page="/messages/new")
    assert r.status_code == 404  # can't attach someone else's request


def test_admin_starts_a_conversation(admin, invite_user):
    invite_user()
    sam_id = _user_id("sam@example.com")
    assert f'href="/messages/new?to={sam_id}"' in admin.get("/admin/users").text
    form = admin.get(f"/messages/new?to={sam_id}").text
    assert re.search(rf'<option value="{sam_id}" selected>Sam', form)
    assert "admin@example.com" not in re.search(r'<select name="to".*?</select>', form, re.S).group(0)
    r = admin.post_form("/messages/new", {"subject": "Hi", "body": "x", "to": str(_user_id("admin@example.com"))},
                        page="/messages/new")
    assert r.status_code == 400 and "Choose who to send it to" in r.text
    _send(admin, "Your print is ready", "Come and get it", to=str(sam_id))


def test_subject_and_body_required(invite_user):
    sam = invite_user()
    r = sam.post_form("/messages/new", {"subject": " ", "body": "x"}, page="/messages/new")
    assert r.status_code == 400 and "Add a subject and a message" in r.text


def test_mark_unread_read_and_delete_per_side(admin, invite_user):
    sam = invite_user()
    cid = _send(sam)
    admin.get(f"/messages/{cid}")
    admin.post_form(f"/messages/{cid}/unread", page=f"/messages/{cid}")
    assert _badge(admin) == "1"
    admin.post_form("/messages/bulk", {"action": "read", "ids": str(cid)}, page="/messages")
    assert _badge(admin) is None

    admin.post_form("/messages/bulk", {"action": "delete", "ids": str(cid)}, page="/messages")
    assert "Question" not in admin.get("/messages").text
    assert "Question" in sam.get("/messages").text  # only gone from the printer's side

    _reply(sam, cid, "Any news?")  # a new message brings it back
    assert "Question" in admin.get("/messages").text and _badge(admin) == "1"


def test_bulk_needs_a_selection(invite_user):
    sam = invite_user()
    _send(sam)
    sam.post_form("/messages/bulk", {"action": "read"}, page="/messages")
    assert "Tick at least one conversation" in sam.get("/messages").text


def test_disabled_user_cannot_be_replied_to(admin, invite_user):
    sam = invite_user()
    cid = _send(sam)
    admin.post_form(f"/admin/users/{_user_id('sam@example.com')}/toggle-active", page="/admin/users")
    _reply(admin, cid, "hello?")
    with SessionLocal() as db:
        assert len(db.get(Conversation, cid).messages) == 1
    assert "replies can't be sent" in admin.get(f"/messages/{cid}").text


def test_sending_is_rate_limited(invite_user, monkeypatch):
    monkeypatch.setattr(messaging.send_limiter, "max_attempts", 2)
    sam = invite_user()
    cid = _send(sam)
    _reply(sam, cid, "two")
    _reply(sam, cid, "three")
    with SessionLocal() as db:
        assert len(db.get(Conversation, cid).messages) == 2
    assert "sent a lot of messages" in sam.get(f"/messages/{cid}").text


def test_messages_need_sign_in(make_client):
    assert make_client().get("/messages").status_code == 303


# --- Emails ---------------------------------------------------------------------------

def test_admin_gets_sender_and_text_user_gets_a_nudge(email_on, invite_user, outbox):  # noqa: F811
    sam = invite_user()
    before = len(outbox)
    cid = _send(sam, "Colour question", "Is galaxy black in stock?")
    msg = outbox[-1]
    assert len(outbox) == before + 1 and msg["To"] == "admin@example.com"
    assert msg["Subject"].endswith("Message from Sam: Colour question")
    body = msg.get_body(("plain",)).get_content()
    assert "Sam (sam@example.com)" in body and "Is galaxy black in stock?" in body

    _reply(email_on, cid, "Yes, two spools.")
    msg = outbox[-1]
    assert msg["To"] == "sam@example.com" and msg["Subject"].endswith("You have a new message")
    body = msg.get_body(("plain",)).get_content()
    assert "Yes, two spools." not in body and f"/messages/{cid}" in body  # only a nudge to sign in


def test_user_opt_out_and_admin_off(email_on, invite_user, outbox):  # noqa: F811
    sam = invite_user()
    sam.post_form("/account/notifications", {})
    email_on.post_form("/account/message-email", {"message_email": "off", "digest_time": "08:00", "digest_tz": "UTC"},
                       page="/account")
    before = len(outbox)
    cid = _send(sam)
    _reply(email_on, cid, "hi")
    assert len(outbox) == before


# --- Digest ---------------------------------------------------------------------------

def _set_digest(admin, time="08:00", tz="UTC"):
    r = admin.post_form("/account/message-email", {"message_email": "digest", "digest_time": time, "digest_tz": tz},
                        page="/account")
    assert r.status_code == 303, r.text


def _age_messages(minutes):
    with SessionLocal() as db:
        for m in db.query(Message):
            m.created_at = utcnow() - timedelta(minutes=minutes)
        db.commit()


def _last(when):
    with SessionLocal() as db:
        a = db.query(User).filter_by(email="admin@example.com").one()
        a.digest_last_at = when
        db.commit()


def test_digest_replaces_instant_emails_and_goes_out_once(email_on, invite_user, outbox):  # noqa: F811
    _set_digest(email_on, "00:00", "UTC")
    sam = invite_user()
    kim = invite_user("Kim", "kim@example.com")
    before = len(outbox)
    a = _send(sam, "First", "message one")
    _reply(sam, a, "message two")
    _send(kim, "Second", "from kim")
    assert len(outbox) == before  # nothing right away
    _age_messages(5)
    _last(utcnow() - timedelta(days=1, minutes=1))

    assert messaging.run_due_digests() == 1
    msg = outbox[-1]
    assert msg["To"] == "admin@example.com" and "3 new messages" in msg["Subject"]
    body = msg.get_body(("plain",)).get_content()
    assert "“First” from Sam" in body and "message one" in body and "message two" in body
    assert "“Second” from Kim" in body and "from kim" in body
    assert messaging.run_due_digests() == 0  # not twice


def test_missed_digest_is_sent_when_the_server_comes_back(email_on, invite_user, outbox):  # noqa: F811
    _set_digest(email_on, "08:00", "UTC")
    _send(invite_user(), "While you were out", "hello")
    _age_messages(60 * 30)  # 30 hours ago
    _last(utcnow() - timedelta(days=3))  # the server was off for days
    assert messaging.run_due_digests() == 1
    assert "While you were out" in outbox[-1].get_body(("plain",)).get_content()


def test_no_digest_email_without_messages(email_on, outbox):  # noqa: F811
    _set_digest(email_on, "00:00", "UTC")
    _last(utcnow() - timedelta(days=2))
    before = len(outbox)
    assert messaging.run_due_digests() == 0 and len(outbox) == before
    with SessionLocal() as db:  # still counts as done for today
        assert db.query(User).filter_by(email="admin@example.com").one().digest_last_at > utcnow() - timedelta(minutes=1)


def test_switching_to_digest_starts_from_now(email_on, invite_user, outbox):  # noqa: F811
    sam = invite_user()
    _send(sam, "Before the switch")  # already emailed instantly
    _age_messages(10)
    _set_digest(email_on, "00:00", "UTC")
    _send(sam, "After the switch")
    # The next digest is tomorrow; force it due by moving "now" forward a day.
    assert messaging.run_due_digests(now=utcnow() + timedelta(days=1)) == 1
    body = outbox[-1].get_body(("plain",)).get_content()
    assert "After the switch" in body and "Before the switch" not in body


def test_digest_time_follows_the_time_zone_and_dst():
    admin = User(digest_time="08:00", digest_tz="America/New_York")
    # 08:00 in New York is 13:00 UTC in winter (EST) and 12:00 UTC in summer (EDT).
    assert messaging.digest_due_at(admin, datetime(2026, 1, 15, 14, 0)) == datetime(2026, 1, 15, 13, 0)
    assert messaging.digest_due_at(admin, datetime(2026, 7, 15, 12, 30)) == datetime(2026, 7, 15, 12, 0)
    # Before today's time: the due one is yesterday's.
    assert messaging.digest_due_at(admin, datetime(2026, 1, 15, 12, 0)) == datetime(2026, 1, 14, 13, 0)


def test_message_email_settings_validation_and_admin_only(admin, invite_user):
    page = admin.get("/account").text
    assert "Message emails" in page and 'value="digest"' in page and "America/New_York" in page
    for fields, err in [({"message_email": "carrier pigeon"}, "Choose how"), ({"digest_time": "25:00"}, "Digest time"),
                        ({"digest_tz": "Mars/Olympus"}, "time zone")]:
        data = {"message_email": "digest", "digest_time": "08:00", "digest_tz": "UTC", **fields}
        r = admin.post_form("/account/message-email", data, page="/account")
        assert r.status_code == 400 and err in r.text
    sam = invite_user()
    assert "Message emails" not in sam.get("/account").text
    r = sam.post_form("/account/message-email", {"message_email": "off", "digest_time": "08:00", "digest_tz": "UTC"},
                      page="/account")
    assert r.status_code == 403
