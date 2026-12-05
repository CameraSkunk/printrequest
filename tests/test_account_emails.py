"""Invites and password resets delivered by email."""

import re
import smtplib
from datetime import timedelta

import pytest
from conftest import csrf_from

from app import mailer
from app.db import SessionLocal
from app.models import Token, TokenKind, User, utcnow
from app.security import forgot_email_limiter, forgot_ip_limiter

SMTP = {"smtp_host": "smtp.example.com", "smtp_port": "587", "smtp_security": "starttls",
        "from_address": "prints@example.com", "from_name": "Prints"}
LINK_RE = re.compile(r"http://testserver(/(?:invite|reset)/[A-Za-z0-9_\-]+)")


@pytest.fixture
def outbox(monkeypatch):
    class Outbox(list):
        fail = False

    sent = Outbox()

    def fake_deliver(cfg, messages):
        if sent.fail:
            raise smtplib.SMTPAuthenticationError(535, b"bad credentials")
        sent.extend(messages)

    monkeypatch.setattr(mailer, "deliver", fake_deliver)
    forgot_ip_limiter._hits.clear()
    forgot_email_limiter._hits.clear()
    return sent


@pytest.fixture
def smtp_on(admin):
    """SMTP configured, but status notifications deliberately OFF: account emails must still go out."""
    r = admin.post_form("/admin/email", SMTP, page="/admin/email")
    assert r.status_code == 303, r.text
    return admin


def body(msg) -> str:
    return msg.get_body(("plain",)).get_content()


def link_in(msg) -> str:
    return LINK_RE.search(body(msg)).group(1)


def register(make_client, link, name="Sam", email="ignored@example.com", password="sam-password-123"):
    c = make_client()
    token = csrf_from(c.get(link).text)
    r = c.post(link, data={"display_name": name, "email": email, "password": password,
                           "password_confirm": password, "csrf_token": token})
    return c, r


# --- Invites ---------------------------------------------------------------

def test_invite_is_emailed_and_link_not_shown(smtp_on, outbox):
    r = smtp_on.post_form("/admin/invites", {"email": "Sam@Example.com", "note": "Sam", "days": "7"},
                          page="/admin/invites")
    assert r.status_code == 303
    assert [m["To"] for m in outbox] == ["sam@example.com"]
    assert "invited you" in outbox[0]["Subject"]
    page = smtp_on.get("/admin/invites").text
    assert "Invite emailed to sam@example.com" in page
    assert "/invite/" not in page  # the link only goes to the inbox


def test_emailed_invite_binds_account_to_that_address(smtp_on, outbox, make_client):
    smtp_on.post_form("/admin/invites", {"email": "sam@example.com"}, page="/admin/invites")
    link = link_in(outbox[0])
    assert 'value="sam@example.com" readonly' in make_client().get(link).text
    _, r = register(make_client, link, email="someone-else@example.com")
    assert r.status_code == 303
    with SessionLocal() as db:
        assert db.query(User).filter_by(email="sam@example.com").count() == 1
        assert db.query(User).filter_by(email="someone-else@example.com").count() == 0


def test_invite_to_existing_account_refused(smtp_on, outbox):
    r = smtp_on.post_form("/admin/invites", {"email": "admin@example.com"}, page="/admin/invites")
    assert r.status_code == 400 and "already has an account" in r.text
    assert outbox == []


def test_invite_without_smtp_shows_link(admin, outbox):
    r = admin.post_form("/admin/invites", {"email": "sam@example.com"}, page="/admin/invites")
    assert r.status_code == 200
    assert "Email isn't set up" in r.text and LINK_RE.search(r.text)
    assert outbox == []


def test_invite_send_failure_falls_back_to_link(smtp_on, outbox):
    outbox.fail = True
    r = smtp_on.post_form("/admin/invites", {"email": "sam@example.com"}, page="/admin/invites")
    assert "failed" in r.text and "bad credentials" in r.text
    assert LINK_RE.search(r.text), "admin must still get a usable link"


def test_resend_replaces_the_old_link(smtp_on, outbox, make_client):
    smtp_on.post_form("/admin/invites", {"email": "sam@example.com", "note": "Sam"}, page="/admin/invites")
    first = link_in(outbox[0])
    with SessionLocal() as db:
        inv_id = db.query(Token).filter_by(kind=TokenKind.INVITE, revoked_at=None).one().id
    smtp_on.post_form(f"/admin/invites/{inv_id}/resend", page="/admin/invites")
    assert len(outbox) == 2
    second = link_in(outbox[1])
    assert first != second
    assert make_client().get(first).status_code == 404
    assert make_client().get(second).status_code == 200


def test_new_invite_to_same_address_revokes_previous(smtp_on, outbox, make_client):
    smtp_on.post_form("/admin/invites", {"email": "sam@example.com"}, page="/admin/invites")
    smtp_on.post_form("/admin/invites", {"email": "sam@example.com"}, page="/admin/invites")
    assert make_client().get(link_in(outbox[0])).status_code == 404
    assert make_client().get(link_in(outbox[1])).status_code == 200


def test_invite_without_email_still_gives_link(smtp_on, outbox, invite_user):
    sam = invite_user()  # conftest flow: no email entered, link copied from the page
    assert sam.get("/requests").status_code == 200
    assert outbox == []


# --- Admin-triggered resets --------------------------------------------------

def _user_id(email):
    with SessionLocal() as db:
        return db.query(User).filter_by(email=email).one().id


def test_admin_reset_is_emailed_to_account_address(smtp_on, outbox, invite_user, make_client):
    invite_user()
    r = smtp_on.post_form(f"/admin/users/{_user_id('sam@example.com')}/reset-link", page="/admin/users")
    assert r.status_code == 303
    assert [m["To"] for m in outbox] == ["sam@example.com"]
    assert "24 hours" in body(outbox[0]) and "An admin" in body(outbox[0])
    assert "/reset/" not in smtp_on.get("/admin/users").text
    c = make_client()
    link = link_in(outbox[0])
    c.post(link, data={"password": "new-password-456", "password_confirm": "new-password-456",
                       "csrf_token": csrf_from(c.get(link).text)})
    assert make_client().login("sam@example.com", "new-password-456").status_code == 303


def test_admin_reset_without_smtp_shows_link(admin, outbox, invite_user):
    invite_user()
    r = admin.post_form(f"/admin/users/{_user_id('sam@example.com')}/reset-link", page="/admin/users")
    assert r.status_code == 200 and LINK_RE.search(r.text) and "Email isn&#39;t set up" in r.text


# --- Forgot password ---------------------------------------------------------

def forgot(client, email):
    return client.post_form("/forgot", {"email": email}, page="/forgot")


def test_forgot_sends_link_to_account(smtp_on, outbox, invite_user, make_client):
    invite_user()
    r = forgot(make_client(), "Sam@Example.com")
    assert r.status_code == 200 and "If an account exists" in r.text
    assert [m["To"] for m in outbox] == ["sam@example.com"]
    assert "1 hour" in body(outbox[0]) and "Someone asked" in body(outbox[0])
    with SessionLocal() as db:
        tok = db.query(Token).filter_by(kind=TokenKind.RESET).one()
        assert tok.expires_at - utcnow() <= timedelta(hours=1)


def test_forgot_works_for_admin(smtp_on, outbox, make_client):
    forgot(make_client(), "admin@example.com")
    assert [m["To"] for m in outbox] == ["admin@example.com"]


def test_forgot_does_not_reveal_unknown_or_disabled_accounts(smtp_on, outbox, invite_user, make_client):
    invite_user()
    smtp_on.post_form(f"/admin/users/{_user_id('sam@example.com')}/toggle-active", page="/admin/users")
    known = forgot(make_client(), "sam@example.com")
    unknown = forgot(make_client(), "nobody@example.com")
    assert outbox == []
    strip = lambda html: re.sub(r"name=\"csrf_token\" value=\"[^\"]+\"|\S+@example\.com", "", html)  # noqa: E731
    assert strip(known.text) == strip(unknown.text)


def test_new_forgot_request_cancels_previous_link(smtp_on, outbox, invite_user, make_client):
    invite_user()
    forgot(make_client(), "sam@example.com")
    forgot(make_client(), "sam@example.com")
    assert make_client().get(link_in(outbox[0])).status_code == 404
    assert make_client().get(link_in(outbox[1])).status_code == 200


def test_forgot_is_rate_limited_per_address(smtp_on, outbox, invite_user, make_client):
    invite_user()
    for _ in range(5):
        r = forgot(make_client(), "sam@example.com")
        assert "If an account exists" in r.text  # same answer even when limited
    assert len(outbox) == 3


def test_forgot_without_smtp_says_ask_admin(admin, outbox, make_client):
    c = make_client()
    assert "Ask the admin" in c.get("/forgot").text
    r = c.post_form("/forgot", {"email": "admin@example.com"}, page="/login")  # no form here, so take a token from /login
    assert r.status_code == 503 and outbox == []


def test_login_page_links_to_forgot(make_client):
    assert 'href="/forgot"' in make_client().get("/login").text
