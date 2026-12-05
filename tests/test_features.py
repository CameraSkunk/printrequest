"""Admin → Features: switching off cost estimates, filament choice and messages."""

from datetime import timedelta

from test_email import outbox  # noqa: F401  (fixture)
from test_estimate import _add_filament, stl_binary
from test_messages import _age_messages, _last, _send, _set_digest, email_on  # noqa: F401  (fixture)

from app import mailer, messaging
from app.db import SessionLocal
from app.models import Message, PrintRequest, utcnow

CUBE = ("files", ("cube.stl", stl_binary(), "model/stl"))


def _features(admin, estimates="everyone", filament_choice=True, messages=True):
    data = {"estimates": estimates}
    if filament_choice:
        data["filament_choice"] = "true"
    if messages:
        data["messages"] = "true"
    r = admin.post_form("/admin/features", data, page="/admin/features")
    assert r.status_code == 303, r.text


def _request(client, **fields) -> int:
    data = {"title": "Cube", "quantity": "1", "material": "PLA", "color": "", **fields}
    r = client.post_form("/requests/new", data, files=[CUBE], page="/requests/new")
    assert r.status_code == 303, r.text
    return int(r.headers["location"].rsplit("/", 1)[1])


# --- The page itself -------------------------------------------------------------------

def test_everything_is_on_by_default(admin):
    page = admin.get("/admin/features").text
    assert 'value="everyone" checked' in page
    assert 'name="filament_choice" value="true" checked' in page and 'name="messages" value="true" checked' in page
    assert 'href="/messages"' in admin.get("/requests").text
    assert 'class="filament-pick' in admin.get("/requests/new").text


def test_only_admins_can_change_features(invite_user):
    sam = invite_user()
    assert sam.get("/admin/features").status_code == 403
    r = sam.post_form("/admin/features", {"estimates": "off"}, page="/account")
    assert r.status_code == 403
    with SessionLocal() as db:
        from app.features import get_settings
        assert get_settings(db).estimates == "everyone"


def test_unknown_estimate_choice_is_refused(admin):
    admin.post_form("/admin/features", {"estimates": "sometimes", "messages": "true"}, page="/admin/features")
    assert 'value="everyone" checked' in admin.get("/admin/features").text


def test_filament_page_title_is_just_the_page_name(admin):
    assert "<title>Filament · " in admin.get("/admin/filament").text


# --- Messages --------------------------------------------------------------------------

def test_messages_off_hides_and_blocks_everything(admin, invite_user):
    sam = invite_user()
    cid = _send(sam, "Before", "sent while messages were on")
    rid = _request(sam)
    _features(admin, messages=False)

    for client in (admin, sam):
        nav = client.get("/requests").text
        assert 'href="/messages"' not in nav
        assert client.get("/messages").status_code == 404
        assert client.get("/messages/new").status_code == 404
        assert client.get(f"/messages/{cid}").status_code == 404
        assert "/messages/new?request_id=" not in client.get(f"/requests/{rid}").text
    r = sam.post_form("/messages/new", {"subject": "Sneaky", "body": "hi"}, page="/account")
    assert r.status_code == 404
    assert sam.post_form(f"/messages/{cid}/reply", {"body": "hi"}, page="/account").status_code == 404
    assert 'id="message-email"' not in admin.get("/account").text
    assert "/messages/new?to=" not in admin.get("/admin/users").text

    # Nothing was deleted: switching back on brings the conversation back.
    _features(admin, messages=True)
    assert "Before" in admin.get("/messages").text
    assert sam.get(f"/messages/{cid}").status_code == 200


def test_no_message_emails_or_digests_while_off(email_on, invite_user, outbox):  # noqa: F811
    sam = invite_user()
    cid = _send(sam, "Queued", "written just before the switch")
    _set_digest(email_on, "00:00", "UTC")
    _features(email_on, messages=False)
    before = len(outbox)

    with SessionLocal() as db:
        mid = db.query(Message).filter_by(conversation_id=cid).first().id
    mailer.notify_message(mid)  # e.g. a background email still queued when the switch was flipped
    _age_messages(5)
    _last(utcnow() - timedelta(days=1, minutes=1))
    assert messaging.run_due_digests() == 0
    assert len(outbox) == before


# --- Filament choice -------------------------------------------------------------------

def test_filament_choice_off_removes_the_form_section_and_ignores_values(admin, invite_user):
    sam = invite_user()
    old = _request(sam, material="PETG", color="Black")
    _features(admin, filament_choice=False)

    assert 'class="filament-pick' not in sam.get("/requests/new").text
    rid = _request(sam, material="PLA", color="__other__", color_other="Pink", filament_url="https://example.com/x")
    with SessionLocal() as db:
        pr = db.get(PrintRequest, rid)
        assert (pr.material, pr.color, pr.filament_url) == (None, None, None)
        assert db.get(PrintRequest, old).material == "PETG"  # earlier choices are kept

    assert "<dt>Material</dt>" not in sam.get(f"/requests/{rid}").text
    assert "<dt>Material</dt>" in sam.get(f"/requests/{old}").text  # and still shown
    assert admin.get("/admin/filament").status_code == 200  # the inventory stays


def test_without_filament_choice_the_estimate_is_by_type(admin, invite_user):
    _add_filament(admin, cost_per_kg="20")
    _features(admin, filament_choice=False)
    rid = _request(invite_user())
    page = admin.get(f"/requests/{rid}").text
    assert "By filament type:" in page
    assert "Cost estimate can't be provided" not in page


# --- Cost estimates --------------------------------------------------------------------

def test_estimates_for_everyone_by_default(admin, invite_user):
    sam = invite_user()
    rid = _request(sam)
    assert 'id="estimate"' in sam.get(f"/requests/{rid}").text
    assert 'id="estimate"' in admin.get(f"/requests/{rid}").text


def test_estimates_for_admins_only(admin, invite_user):
    sam = invite_user()
    rid = _request(sam)
    _features(admin, estimates="admins")
    assert 'id="estimate"' not in sam.get(f"/requests/{rid}").text
    page = admin.get(f"/requests/{rid}").text
    assert 'id="estimate"' in page and "Admins only" in page
    assert "shown to admins only" in admin.get("/admin/filament").text


def test_estimates_off(admin, invite_user):
    sam = invite_user()
    rid = _request(sam)
    _features(admin, estimates="off")
    assert 'id="estimate"' not in sam.get(f"/requests/{rid}").text
    assert 'id="estimate"' not in admin.get(f"/requests/{rid}").text
    assert "switched off" in admin.get("/admin/filament").text
