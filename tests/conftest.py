import os
import re
import shutil
import tempfile

# Configure the app *before* it is imported.
_DATA = tempfile.mkdtemp(prefix="printrequest-test-")
os.environ.update(
    DATA_DIR=_DATA,
    SECRET_KEY="test-secret-key",
    COOKIE_SECURE="false",
    BASE_URL="http://testserver",
    ADMIN_EMAIL="admin@example.com",
    ADMIN_PASSWORD="admin-password-123",
    ADMIN_NAME="Admin",
)

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.__main__ import bootstrap_admin  # noqa: E402
from app.db import Base, engine  # noqa: E402
from app.migrate import upgrade  # noqa: E402
from app.security import login_limiter  # noqa: E402

upgrade()

CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')


def csrf_from(html: str) -> str:
    m = CSRF_RE.search(html)
    assert m, "no csrf token on page"
    return m.group(1)


class Client(TestClient):
    def csrf(self, path: str = "/login") -> str:
        r = self.get(path)
        m = CSRF_RE.search(r.text)
        assert m, (f"no csrf token on {path}: HTTP {r.status_code}, location={r.headers.get('location')!r}, "
                   f"cookies={sorted(self.cookies.keys())}, body={r.text[:300]!r}")
        return m.group(1)

    def login(self, email: str, password: str):
        token = self.csrf("/login")
        return self.post("/login", data={"email": email, "password": password, "csrf_token": token})

    def post_form(self, path: str, data: dict | None = None, files=None, page: str | None = None):
        token = self.csrf(page or "/account")
        return self.post(path, data={**(data or {}), "csrf_token": token}, files=files)


@pytest.fixture(autouse=True)
def clean_db():
    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())
    login_limiter._hits.clear()
    # Request ids are reused after the tables are emptied, so stale photos must go too.
    shutil.rmtree(os.path.join(_DATA, "photos"), ignore_errors=True)
    os.makedirs(os.path.join(_DATA, "photos"))
    bootstrap_admin()
    yield


@pytest.fixture
def make_client():
    from app.main import app

    clients = []

    def factory() -> Client:
        c = Client(app, follow_redirects=False)
        clients.append(c)
        return c

    yield factory
    for c in clients:
        c.close()


@pytest.fixture
def admin(make_client) -> Client:
    c = make_client()
    r = c.login("admin@example.com", "admin-password-123")
    assert r.status_code == 303, r.text
    return c


@pytest.fixture
def invite_user(admin, make_client):
    """Create a user through the real invite flow; returns a logged-in client."""

    def _make(name="Sam", email="sam@example.com", password="sam-password-123") -> Client:
        page = admin.post_form("/admin/invites", {"note": name, "days": "7"}, page="/admin/invites")
        link = re.search(r'value="http://testserver(/invite/[^"]+)"', page.text).group(1)
        c = make_client()
        token = csrf_from(c.get(link).text)
        r = c.post(link, data={"display_name": name, "email": email, "password": password,
                               "password_confirm": password, "csrf_token": token})
        assert r.status_code == 303, r.text
        c.invite_link = link
        return c

    return _make
