"""The Admin area: top-bar link, sidebar layout, overview, and admin-only access."""

import re

import pytest

from app.routes.admin import router as admin_router

ADMIN_PAGES = [
    "/admin/overview", "/admin/archive", "/admin/filament", "/admin/features", "/admin/users", "/admin/invites", "/admin/email",
    "/admin/makerworld",
]


def admin_get_paths() -> list[str]:
    """Every parameter-free GET page the admin router serves."""
    paths = []
    for route in admin_router.routes:
        path = getattr(route, "path", "")
        if path.startswith("/admin") and "GET" in getattr(route, "methods", set()) and "{" not in path:
            paths.append(path)
    return sorted(paths)


def test_every_admin_page_is_covered():
    """If a new admin page is added, it must be added to ADMIN_PAGES (and so get the access tests)."""
    found = set(admin_get_paths())
    assert found, "route discovery found nothing"
    assert set(ADMIN_PAGES) | {"/admin"} == found


@pytest.mark.parametrize("path", ["/admin", *ADMIN_PAGES])
def test_requesters_are_refused(invite_user, path):
    assert invite_user().get(path).status_code == 403


@pytest.mark.parametrize("path", ["/admin", *ADMIN_PAGES])
def test_signed_out_visitors_go_to_login(make_client, path):
    r = make_client().get(path)
    assert r.status_code == 303 and r.headers["location"].startswith("/login")


def test_requester_top_bar_has_no_admin_links(invite_user):
    nav = re.search(r"<nav>.*?</nav>", invite_user().get("/requests").text, re.S).group(0)
    assert 'href="/admin' not in nav
    assert "My requests" in nav and "New request" in nav


def test_admin_top_bar(admin):
    nav = re.search(r"<nav>.*?</nav>", admin.get("/requests").text, re.S).group(0)
    labels = re.findall(r">\s*([^<>]+?)\s*</a>", nav)
    assert labels[:5] == ["Board", "My requests", "Messages", "+ New request", "Admin"]
    for gone in ('href="/admin/users"', 'href="/admin/invites"', 'href="/admin/email"', 'href="/admin/makerworld"'):
        assert gone not in nav  # moved into the Admin sidebar


@pytest.mark.parametrize("path", ADMIN_PAGES)
def test_admin_pages_share_the_sidebar_with_the_current_page_marked(admin, path):
    page = admin.get(path).text
    sidebar = re.search(r'<aside class="admin-nav".*?</aside>', page, re.S).group(0)
    for p in ADMIN_PAGES:
        assert f'href="{p}"' in sidebar
    assert re.search(rf'href="{path}" class="active"', sidebar)
    assert sidebar.count('class="active"') == 1
    # The top bar marks "Admin" as the current section
    assert re.search(r'href="/admin/overview" class="active">Admin', page)


def test_overview_summarises_each_section(admin, invite_user):
    invite_user()
    page = admin.get("/admin/overview").text
    for section in ("Archive", "Users", "Invites", "Email", "MakerWorld"):
        assert f"<h2>{section}</h2>" in page
    assert "Not set up" in page and "Not connected" in page
    assert re.search(r'<p class="big">2</p>\s*<p class="muted small">active · 1 admin', page)


def test_board_is_not_inside_the_admin_layout(admin):
    page = admin.get("/admin").text
    assert "admin-nav" not in page
    assert re.search(r'href="/admin" class="active">Board', page)
