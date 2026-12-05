"""Upgrade an existing, populated database the way a real server update does.

Each test runs in a subprocess with its own DATA_DIR, because the app's engine is
bound to one database file per process.
"""

import os
import sqlite3
import subprocess
import sys
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SEED_AT_0001 = """
from alembic import command
from app.migrate import _config
command.upgrade(_config(), "0001")
import sqlite3
from app.config import settings
db = sqlite3.connect(settings.db_path)
db.execute("INSERT INTO users (id, email, display_name, password_hash, is_admin, is_active, session_version, created_at)"
           " VALUES (1, 'a@x.com', 'A', 'h', 1, 1, 1, '2026-01-01'), (2, 's@x.com', 'S', 'h', 0, 1, 1, '2026-01-01')")
db.execute("INSERT INTO print_requests (id, requester_id, source_site, title, scrape_status, quantity, status,"
           " created_at, updated_at, status_changed_at)"
           " VALUES (1, 2, 'upload', 'Thing', 'none', 1, 'pending', '2026-01-01', '2026-01-01', '2026-01-01')")
db.execute("INSERT INTO status_events (request_id, actor_id, to_status, created_at) VALUES (1, 2, 'pending', '2026-01-01')")
db.execute("INSERT INTO tokens (kind, token_hash, user_id, created_by_id, created_at, expires_at)"
           " VALUES ('invite', 'abc', 2, 1, '2026-01-01', '2026-02-01')")
db.commit()
"""


def _run(data_dir: Path, code: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "DATA_DIR": str(data_dir), "SECRET_KEY": "k", "ADMIN_EMAIL": "", "ADMIN_PASSWORD": ""}
    return subprocess.run([sys.executable, "-c", textwrap.dedent(code)], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=120)


def test_upgrade_populated_database_from_first_release(tmp_path):
    seed = _run(tmp_path, SEED_AT_0001)
    assert seed.returncode == 0, seed.stderr
    up = _run(tmp_path, "from app.migrate import upgrade; upgrade()")
    assert up.returncode == 0, up.stderr

    db = sqlite3.connect(tmp_path / "printrequest.db")
    assert db.execute("SELECT version_num FROM alembic_version").fetchone()[0] != "0001"
    assert db.execute("SELECT email, email_notifications FROM users ORDER BY id").fetchall() == [
        ("a@x.com", 1), ("s@x.com", 1)]
    assert db.execute("SELECT title, requester_id FROM print_requests").fetchall() == [("Thing", 2)]
    assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert not [t for (t,) in db.execute("SELECT name FROM sqlite_master WHERE name LIKE '_alembic_tmp%'")]
    assert list((tmp_path / "backups").glob("printrequest-*.db")), "pre-migration backup missing"


def test_failed_migration_restores_backup(tmp_path):
    assert _run(tmp_path, SEED_AT_0001).returncode == 0
    broken = _run(tmp_path, """
        import alembic.command, sqlite3
        from app.config import settings
        def boom(cfg, rev):
            db = sqlite3.connect(settings.db_path)
            db.execute("CREATE TABLE half_done (x)")
            db.execute("DELETE FROM status_events")
            db.commit()
            raise RuntimeError("migration exploded")
        alembic.command.upgrade = boom
        from app.migrate import upgrade
        try:
            upgrade()
        except RuntimeError:
            print("raised")
    """)
    assert "raised" in broken.stdout, broken.stderr
    db = sqlite3.connect(tmp_path / "printrequest.db")
    assert db.execute("SELECT version_num FROM alembic_version").fetchone()[0] == "0001"
    assert not db.execute("SELECT name FROM sqlite_master WHERE name='half_done'").fetchall()
    assert db.execute("SELECT count(*) FROM status_events").fetchone()[0] == 1
