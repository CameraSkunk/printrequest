"""The Invites table: status dates and deleting finished invites."""

import re

from app.db import SessionLocal
from app.models import Token, TokenKind, User


def _invite(admin, note="Someone") -> int:
    admin.post_form("/admin/invites", {"note": note, "days": "7"}, page="/admin/invites")
    with SessionLocal() as db:
        return db.query(Token).filter_by(kind=TokenKind.INVITE, note=note).one().id


def _row(page: str, note: str) -> str:
    return re.search(rf"<tr>\s*<td>{note}</td>.*?</tr>", page, re.S).group(0)


def test_open_invite_shows_expiry_and_no_delete(admin):
    _invite(admin, "Open one")
    row = _row(admin.get("/admin/invites").text, "Open one")
    assert "expires" in row and "Revoke" in row and "/delete" not in row


def test_used_invite_shows_who_and_when_not_expiry(admin, invite_user):
    invite_user("Sam")  # conftest creates an invite labelled "Sam" and registers through it
    row = _row(admin.get("/admin/invites").text, "Sam")
    assert "Used" in row and "by Sam" in row
    assert "expires" not in row
    assert "/delete" in row


def test_delete_revoked_invite(admin):
    inv = _invite(admin, "Old")
    admin.post_form(f"/admin/invites/{inv}/revoke", page="/admin/invites")
    assert "/delete" in _row(admin.get("/admin/invites").text, "Old")
    r = admin.post_form(f"/admin/invites/{inv}/delete", page="/admin/invites")
    assert r.status_code == 303
    with SessionLocal() as db:
        assert db.get(Token, inv) is None
    assert "<td>Old</td>" not in admin.get("/admin/invites").text


def test_cannot_delete_open_invite(admin):
    inv = _invite(admin, "Live")
    r = admin.post_form(f"/admin/invites/{inv}/delete", page="/admin/invites")
    assert r.status_code == 400 and "Revoke it first" in r.text
    with SessionLocal() as db:
        assert db.get(Token, inv) is not None


def test_deleting_used_invite_keeps_the_account(admin, invite_user):
    sam = invite_user("Sam")
    with SessionLocal() as db:
        inv = db.query(Token).filter_by(kind=TokenKind.INVITE, note="Sam").one().id
    admin.post_form(f"/admin/invites/{inv}/delete", page="/admin/invites")
    with SessionLocal() as db:
        assert db.get(Token, inv) is None
        assert db.query(User).filter_by(email="sam@example.com").one().is_active
    assert sam.get("/requests").status_code == 200  # still signed in and working


def test_delete_is_admin_only_and_invites_only(admin, invite_user):
    inv = _invite(admin, "X")
    admin.post_form(f"/admin/invites/{inv}/revoke", page="/admin/invites")
    sam = invite_user("Sam")
    assert sam.post_form(f"/admin/invites/{inv}/delete", page="/requests").status_code == 403
    # a password-reset token id can't be deleted through this route
    admin.post_form("/admin/users/1/reset-link", page="/admin/users")
    with SessionLocal() as db:
        reset_id = db.query(Token).filter_by(kind=TokenKind.RESET).first().id
    assert admin.post_form(f"/admin/invites/{reset_id}/delete", page="/admin/invites").status_code == 404
