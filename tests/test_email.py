import smtplib

import pytest

from app import crypto, mailer
from app.db import SessionLocal
from app.models import EmailSettings, User

STL = ("files", ("cube.stl", b"solid x\nendsolid\n", "application/octet-stream"))

SETTINGS = {
    "smtp_host": "smtp.example.com", "smtp_port": "587", "smtp_security": "starttls",
    "smtp_username": "mailer@example.com", "smtp_password": "smtp-secret-pw",
    "from_address": "prints@example.com", "from_name": "Prints",
    "enabled": "true", "notify_admin_new": "true", "notify_admin_cancelled": "true",
    "notify_requester": "true", "notify_statuses": ["planned", "printing", "completed", "rejected"],
}


@pytest.fixture
def outbox(monkeypatch):
    """Capture outgoing messages instead of talking to a real SMTP server."""

    class Outbox(list):
        pass

    sent = Outbox()

    def fake_deliver(cfg, messages):
        if getattr(fake_deliver, "fail", None):
            raise smtplib.SMTPAuthenticationError(535, b"bad credentials")
        sent.extend(messages)

    monkeypatch.setattr(mailer, "deliver", fake_deliver)
    sent.deliver = fake_deliver
    return sent


@pytest.fixture
def email_on(admin):
    r = admin.post_form("/admin/email", SETTINGS, page="/admin/email")
    assert r.status_code == 303, r.text
    return admin


def _new_request(client, title="Phone stand"):
    r = client.post_form("/requests/new", {"title": title, "quantity": "1"}, files=[STL], page="/requests/new")
    assert r.status_code == 303, r.text
    return int(r.headers["location"].rsplit("/", 1)[1])


def _body(msg) -> str:
    return msg.get_body(("plain",)).get_content()


def test_email_page_admin_only(admin, invite_user):
    assert admin.get("/admin/email").status_code == 200
    assert invite_user().get("/admin/email").status_code == 403


def test_password_encrypted_and_never_shown(email_on):
    with SessionLocal() as db:
        cfg = db.get(EmailSettings, 1)
        assert cfg.smtp_password_enc and "smtp-secret-pw" not in cfg.smtp_password_enc
        assert crypto.decrypt(cfg.smtp_password_enc) == "smtp-secret-pw"
    page = email_on.get("/admin/email").text
    assert "smtp-secret-pw" not in page
    assert "saved, leave blank to keep" in page


def test_blank_password_keeps_existing(email_on):
    email_on.post_form("/admin/email", {**SETTINGS, "smtp_password": ""}, page="/admin/email")
    with SessionLocal() as db:
        assert crypto.decrypt(db.get(EmailSettings, 1).smtp_password_enc) == "smtp-secret-pw"


def test_cannot_enable_without_server(admin):
    r = admin.post_form("/admin/email", {"enabled": "true"}, page="/admin/email")
    assert r.status_code == 400
    assert "fill in at least the SMTP server" in r.text


def test_admin_emailed_on_new_request(email_on, invite_user, outbox):
    sam = invite_user()
    _new_request(sam, "Phone stand")
    assert [m["To"] for m in outbox] == ["admin@example.com"]
    msg = outbox[0]
    assert "New request: Phone stand from Sam" in msg["Subject"]
    assert "http://testserver/requests/" in _body(msg)
    assert msg["From"] == "Prints <prints@example.com>"


def test_no_email_when_disabled(admin, invite_user, outbox):
    admin.post_form("/admin/email", {**SETTINGS, "enabled": ""}, page="/admin/email")
    _new_request(invite_user())
    assert outbox == []


def test_requester_emailed_through_stages(email_on, invite_user, outbox):
    sam = invite_user()
    rid = _new_request(sam)
    outbox.clear()
    for status in ("planned", "printing", "completed"):
        email_on.post_form(f"/admin/requests/{rid}/status", {"status": status}, page="/admin")
    assert [m["To"] for m in outbox] == ["sam@example.com"] * 3
    assert [m["Subject"].split(": ")[-1] for m in outbox] == ["Selected", "In progress", "Completed"]


def test_rejection_email_includes_note(email_on, invite_user, outbox):
    sam = invite_user()
    rid = _new_request(sam)
    outbox.clear()
    email_on.post_form(f"/admin/requests/{rid}/status",
                       {"status": "rejected", "note": "Needs supports I can't remove"}, page="/admin")
    body = _body(outbox[0])
    assert "Reason:" in body and "Needs supports I can't remove" in body


def test_status_not_selected_is_not_emailed(admin, invite_user, outbox):
    admin.post_form("/admin/email", {**SETTINGS, "notify_statuses": ["completed"]}, page="/admin/email")
    rid = _new_request(invite_user())
    outbox.clear()
    admin.post_form(f"/admin/requests/{rid}/status", {"status": "planned"}, page="/admin")
    assert outbox == []
    admin.post_form(f"/admin/requests/{rid}/status", {"status": "completed"}, page="/admin")
    assert len(outbox) == 1


def test_requester_can_opt_out(email_on, invite_user, outbox):
    sam = invite_user()
    sam.post_form("/account/notifications", {}, page="/account")  # unchecked box = off
    with SessionLocal() as db:
        assert db.query(User).filter_by(email="sam@example.com").one().email_notifications is False
    rid = _new_request(sam)
    outbox.clear()
    email_on.post_form(f"/admin/requests/{rid}/status", {"status": "planned"}, page="/admin")
    assert outbox == []


def test_admin_emailed_on_cancel(email_on, invite_user, outbox):
    sam = invite_user()
    rid = _new_request(sam, "Oops")
    outbox.clear()
    sam.post_form(f"/requests/{rid}/cancel", page=f"/requests/{rid}")
    assert len(outbox) == 1 and "Request cancelled: Oops" in outbox[0]["Subject"]


def test_explicit_admin_recipients(admin, invite_user, outbox):
    admin.post_form("/admin/email", {**SETTINGS, "admin_recipients": "a@example.com, b@example.com"}, page="/admin/email")
    _new_request(invite_user())
    assert sorted(m["To"] for m in outbox) == ["a@example.com", "b@example.com"]


def test_failure_is_recorded_and_doesnt_break_site(email_on, invite_user, outbox):
    outbox.deliver.fail = True
    sam = invite_user()
    rid = _new_request(sam)  # still succeeds
    assert sam.get(f"/requests/{rid}").status_code == 200
    page = email_on.get("/admin/email").text
    assert "Last email failed" in page and "bad credentials" in page


def test_test_email(email_on, outbox):
    r = email_on.post_form("/admin/email/test", {"to": "me@example.com"}, page="/admin/email")
    assert r.status_code == 303
    assert outbox[0]["To"] == "me@example.com"
    outbox.deliver.fail = True
    r = email_on.post_form("/admin/email/test", {"to": "me@example.com"}, page="/admin/email")
    assert r.status_code == 502 and "bad credentials" in r.text


def test_subject_cannot_inject_headers(email_on, invite_user, outbox):
    _new_request(invite_user(), "Evil\r\nBcc: victim@example.com")
    msg = outbox[0]
    assert msg["Bcc"] is None
    assert "\n" not in msg["Subject"]


def test_deliver_uses_starttls_and_login(monkeypatch):
    calls = []

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            calls.append(("connect", host, port))

        def ehlo(self):
            pass

        def starttls(self, context):
            calls.append(("starttls",))

        def login(self, user, pw):
            calls.append(("login", user, pw))

        def send_message(self, msg):
            calls.append(("send", msg["To"]))

        def quit(self):
            calls.append(("quit",))

    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    cfg = EmailSettings(smtp_host="smtp.example.com", smtp_port=587, smtp_security="starttls",
                        smtp_username="u", smtp_password_enc=crypto.encrypt("pw"), from_address="f@example.com")
    msg = mailer.build_message(cfg, "to@example.com", mailer.Email(subject="s", heading="h"))
    mailer.deliver(cfg, [msg])
    assert calls == [("connect", "smtp.example.com", 587), ("starttls",), ("login", "u", "pw"),
                     ("send", "to@example.com"), ("quit",)]
