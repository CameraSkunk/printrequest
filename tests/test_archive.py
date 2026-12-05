"""Archiving finished requests: buttons on the board, the list on Admin → Archive."""

import re
from datetime import timedelta

from app.db import SessionLocal
from app.models import PrintRequest, utcnow

STL = ("files", ("part.stl", b"solid p\nendsolid\n", "application/octet-stream"))


def _new(client, title) -> int:
    r = client.post_form("/requests/new", {"title": title, "quantity": "1"}, files=[STL], page="/requests/new")
    return int(r.headers["location"].rsplit("/", 1)[1])


def _status(admin, rid, status, note=""):
    admin.post_form(f"/admin/requests/{rid}/status", {"status": status, "note": note}, page="/admin")


def _column(page: str, css: str) -> str:
    return re.search(rf'<section class="column {css}">.*?</section>', page, re.S).group(0)


def _archive(admin, rid):
    return admin.post_form(f"/admin/requests/{rid}/archive", {"return_to": "/admin"}, page="/admin")


def _archive_rows(page: str) -> list[str]:
    body = re.search(r'<table class="table archive-table">.*?</table>', page, re.S)
    return re.findall(r"<tr>\s*<td class=\"mark.*?</tr>", body.group(0), re.S) if body else []


def test_board_has_no_archive_column(admin):
    page = admin.get("/admin").text
    assert "col-archive" not in page and "<h2>Archive" not in page


def test_archive_moves_a_completed_request_to_the_admin_archive_page(admin, invite_user):
    sam = invite_user()
    rid = _new(sam, "Cable clip")
    _status(admin, rid, "completed")
    assert f'/admin/requests/{rid}/archive' in _column(admin.get("/admin").text, "col-completed")

    assert _archive(admin, rid).status_code == 303
    board = admin.get("/admin").text
    assert "see Admin → Archive" in board
    assert "Cable clip" not in _column(board, "col-completed")
    assert '1 archived job</a>' in board

    rows = _archive_rows(admin.get("/admin/archive").text)
    assert len(rows) == 1
    assert "Cable clip" in rows[0] and "Sam" in rows[0] and "Unarchive" in rows[0] and "✓" in rows[0]
    table = re.search(r'<table class="table archive-table">.*?</table>', admin.get("/admin/archive").text, re.S).group(0)
    assert "<img" not in table and "thumb" not in table  # minimal: no pictures


def test_archive_is_under_overview_in_the_sidebar(admin):
    sidebar = re.search(r'<aside class="admin-nav".*?</aside>', admin.get("/admin/archive").text, re.S).group(0)
    labels = re.findall(r'>([A-Za-z]+)</a>', sidebar)
    assert labels[:2] == ["Overview", "Archive"]
    assert 'href="/admin/archive" class="active"' in sidebar


def test_only_finished_requests_can_be_archived(admin, invite_user):
    rid = _new(invite_user(), "Still pending")
    r = _archive(admin, rid)
    assert r.status_code == 400 and "Only completed or rejected" in r.text


def test_rejected_requests_show_a_cross(admin, invite_user):
    rid = _new(invite_user(), "Too big")
    _status(admin, rid, "rejected", "Won't fit")
    _archive(admin, rid)
    assert "✕" in _archive_rows(admin.get("/admin/archive").text)[0]


def test_unarchive_and_reopen(admin, invite_user):
    rid = _new(invite_user(), "Bracket")
    _status(admin, rid, "completed")
    _archive(admin, rid)
    admin.post_form(f"/admin/requests/{rid}/unarchive", {"return_to": "/admin/archive"}, page="/admin/archive")
    assert "Bracket" in _column(admin.get("/admin").text, "col-completed")
    assert _archive_rows(admin.get("/admin/archive").text) == []

    _archive(admin, rid)
    _status(admin, rid, "pending")  # reopened for a reprint: leaves the archive automatically
    assert "Bracket" in _column(admin.get("/admin").text, "col-pending")
    assert _archive_rows(admin.get("/admin/archive").text) == []


def test_archive_all_completed(admin, invite_user):
    sam = invite_user()
    a, b, c = (_new(sam, t) for t in ("Alpha", "Bravo", "Charlie"))
    _status(admin, a, "completed")
    _status(admin, b, "completed")
    _status(admin, c, "rejected")
    admin.post_form("/admin/archive-completed", {"return_to": "/admin"}, page="/admin")
    titles = " ".join(_archive_rows(admin.get("/admin/archive").text))
    assert "Alpha" in titles and "Bravo" in titles and "Charlie" not in titles
    assert "Charlie" in _column(admin.get("/admin").text, "col-rejected")


def test_finished_requests_no_longer_vanish_after_30_days(admin, invite_user):
    rid = _new(invite_user(), "Old job")
    _status(admin, rid, "completed")
    with SessionLocal() as db:
        db.get(PrintRequest, rid).status_changed_at = utcnow() - timedelta(days=90)
        db.commit()
    assert "Old job" in _column(admin.get("/admin").text, "col-completed")


def test_archive_page_paginates_newest_first_and_searches(admin, invite_user):
    sam = invite_user()
    ids = [_new(sam, f"Job {i:02d}") for i in range(60)]
    with SessionLocal() as db:
        for i, rid in enumerate(ids):
            pr = db.get(PrintRequest, rid)
            pr.status, pr.archived_at = "completed", utcnow() - timedelta(minutes=100 - i)
        db.commit()
    first = admin.get("/admin/archive").text
    rows = _archive_rows(first)
    assert len(rows) == 50 and "Job 59" in rows[0] and "Page 1 of 2" in first and "Older" in first
    second = _archive_rows(admin.get("/admin/archive?page=2").text)
    assert len(second) == 10 and "Job 09" in second[0] and "Job 00" in second[-1]
    found = _archive_rows(admin.get("/admin/archive?q=Job+07").text)
    assert len(found) == 1 and "Job 07" in found[0]
    assert "No archived jobs match" in admin.get("/admin/archive?q=nothing-like-this").text


def test_overview_counts_archived(admin, invite_user):
    rid = _new(invite_user(), "Done")
    _status(admin, rid, "completed")
    _archive(admin, rid)
    page = admin.get("/admin/overview").text
    assert re.search(r'<h2>Archive</h2>\s*<p class="big">1</p>', page)


def test_requester_view_is_unchanged(admin, invite_user):
    sam = invite_user()
    rid = _new(sam, "Lamp shade")
    _status(admin, rid, "completed")
    _archive(admin, rid)
    assert "Lamp shade" in sam.get("/requests").text
    page = sam.get(f"/requests/{rid}").text
    assert "Completed" in page and "Archived" not in page and "/archive" not in page


def test_list_view_hides_archived_unless_asked(admin, invite_user):
    rid = _new(invite_user(), "Hidden gem")
    _status(admin, rid, "completed")
    _archive(admin, rid)
    admin.get("/admin")  # shows (and clears) the "archived" confirmation message
    assert "Hidden gem" not in admin.get("/admin?view=list").text
    page = admin.get("/admin?view=list&show=all").text
    assert "Hidden gem" in page and "Archived" in page


def test_archive_is_admin_only(admin, invite_user):
    sam = invite_user()
    rid = _new(sam, "Mine")
    _status(admin, rid, "completed")
    assert sam.get("/admin/archive").status_code == 403
    assert sam.post_form(f"/admin/requests/{rid}/archive", page="/requests").status_code == 403
    assert sam.post_form("/admin/archive-completed", page="/requests").status_code == 403
