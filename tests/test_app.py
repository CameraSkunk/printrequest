import re

from alembic import command
from conftest import csrf_from

from app.migrate import _config
from app.version import __version__

STL = b"solid cube\nendsolid cube\n"


def _new_request(client, **data):
    files = data.pop("files", [("files", ("cube.stl", STL, "application/octet-stream"))])
    r = client.post_form("/requests/new", {"quantity": "1", **data}, files=files, page="/requests/new")
    assert r.status_code == 303, r.text
    return int(r.headers["location"].rsplit("/", 1)[1])


def test_migrations_match_models():
    command.check(_config())  # raises if models have changes without a migration


def test_healthz(make_client):
    r = make_client().get("/healthz")
    assert r.json() == {"status": "ok", "version": __version__}


def test_security_headers(make_client):
    r = make_client().get("/login")
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"


def test_pages_require_login(make_client):
    c = make_client()
    for path in ["/", "/requests", "/requests/new", "/admin"]:
        r = c.get(path)
        assert r.status_code == 303
        assert r.headers["location"].startswith("/login")


def test_wrong_password_rejected(make_client):
    r = make_client().login("admin@example.com", "nope-nope-nope")
    assert r.status_code == 400
    assert "Incorrect email or password" in r.text


def test_login_rate_limited(make_client):
    c = make_client()
    for _ in range(10):
        c.login("admin@example.com", "wrong-password")
    r = c.login("admin@example.com", "admin-password-123")
    assert r.status_code == 429


def test_csrf_required(admin):
    r = admin.post("/admin/invites", data={"note": "x"})
    assert r.status_code == 403


def test_open_redirect_blocked(make_client):
    c = make_client()
    token = c.csrf("/login")
    r = c.post("/login", data={"email": "admin@example.com", "password": "admin-password-123",
                               "next": "//evil.example", "csrf_token": token})
    assert r.headers["location"] == "/"


def test_invite_flow_single_use(invite_user, make_client):
    sam = invite_user()
    assert "My requests" in sam.get("/requests").text
    # The same link can't be used twice
    r = make_client().get(sam.invite_link)
    assert r.status_code == 404


def test_non_admin_cannot_reach_admin(invite_user):
    sam = invite_user()
    assert sam.get("/admin").status_code == 403
    assert sam.get("/admin/users").status_code == 403


def test_request_lifecycle_visible_to_requester(admin, invite_user):
    sam = invite_user()
    rid = _new_request(sam, title="Cable clip", material="PETG", notes="Black please")

    page = sam.get(f"/requests/{rid}").text
    assert "Cable clip" in page and "Awaiting review" in page and "cube.stl" in page

    board = admin.get("/admin").text
    assert "Cable clip" in board

    admin.post_form(f"/admin/requests/{rid}/status", {"status": "planned"}, page="/admin")
    assert "Selected" in sam.get("/requests").text

    admin.post_form(f"/admin/requests/{rid}/status", {"status": "printing"}, page="/admin")
    assert "In progress" in sam.get("/requests").text

    admin.post_form(f"/admin/requests/{rid}/status", {"status": "completed"}, page="/admin")
    assert "Completed" in sam.get(f"/requests/{rid}").text

    # Requester can download their file
    files = re.findall(r'href="(/files/\d+)"', sam.get(f"/requests/{rid}").text)
    assert sam.get(files[0]).content == STL


def test_reject_with_note(admin, invite_user):
    sam = invite_user()
    rid = _new_request(sam, title="Giant statue")
    admin.post_form(f"/admin/requests/{rid}/status",
                    {"status": "rejected", "note": "Too big for my printer bed, sorry!"}, page="/admin")
    page = sam.get(f"/requests/{rid}").text
    assert "This request was rejected" in page
    assert "Too big for my printer bed, sorry!" in page
    assert "Too big for my printer bed" in sam.get("/requests").text


def test_requests_private_between_users(invite_user):
    sam = invite_user()
    alex = invite_user("Alex", "alex@example.com", "alex-password-123")
    rid = _new_request(sam, title="Secret thing")
    assert alex.get(f"/requests/{rid}").status_code == 404
    file_id = re.findall(r'href="/files/(\d+)"', sam.get(f"/requests/{rid}").text)[0]
    assert alex.get(f"/files/{file_id}").status_code == 404
    assert "Secret thing" not in alex.get("/requests").text


def test_rejects_bad_file_types(invite_user):
    sam = invite_user()
    rid = _new_request(sam, title="x", source_url="https://example.com/model",
                       files=[("files", ("evil.exe", b"MZ", "application/octet-stream"))])
    page = sam.get(f"/requests/{rid}").text
    assert "only .3mf" in page  # error flashed
    assert "No files yet." in page


def test_requester_can_cancel_pending(invite_user):
    sam = invite_user()
    rid = _new_request(sam, title="Oops")
    sam.post_form(f"/requests/{rid}/cancel", page=f"/requests/{rid}")
    assert "This request was cancelled" in sam.get(f"/requests/{rid}").text


def test_disabling_user_ends_session(admin, invite_user, make_client):
    sam = invite_user()
    users_page = admin.get("/admin/users").text
    uid = re.search(r'/admin/users/(\d+)/toggle-active', users_page.split("sam@example.com")[1]).group(1)
    admin.post_form(f"/admin/users/{uid}/toggle-active", page="/admin/users")
    assert sam.get("/requests").status_code == 303  # bounced to login
    assert make_client().login("sam@example.com", "sam-password-123").status_code == 400


def test_password_reset_link(admin, invite_user, make_client):
    invite_user()
    users_page = admin.get("/admin/users").text
    uid = re.search(r'/admin/users/(\d+)/reset-link', users_page.split("sam@example.com")[1]).group(1)
    page = admin.post_form(f"/admin/users/{uid}/reset-link", page="/admin/users").text
    link = re.search(r'value="http://testserver(/reset/[^"]+)"', page).group(1)
    c = make_client()
    token = csrf_from(c.get(link).text)
    c.post(link, data={"password": "brand-new-pass-1", "password_confirm": "brand-new-pass-1", "csrf_token": token})
    assert make_client().login("sam@example.com", "brand-new-pass-1").status_code == 303
    assert make_client().get(link).status_code == 404  # single use
