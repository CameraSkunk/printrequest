"""Database migrations (Alembic), with an automatic backup before any schema change."""

from __future__ import annotations

import logging
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory

from .config import settings
from .db import engine
from .version import __version__

log = logging.getLogger("printrequest.migrate")
ROOT = Path(__file__).resolve().parent.parent
KEEP_BACKUPS = 10


def _config() -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    return cfg


def _backup() -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    dest = settings.backups_dir / f"printrequest-{stamp}-before-v{__version__}.db"
    src = sqlite3.connect(settings.db_path)
    dst = sqlite3.connect(dest)
    with dst:
        src.backup(dst)
    src.close()
    dst.close()
    backups = sorted(settings.backups_dir.glob("printrequest-*.db"))
    for old in backups[:-KEEP_BACKUPS]:
        old.unlink(missing_ok=True)
    return dest


def _restore(backup: Path) -> None:
    """Put the pre-migration copy back so a failed upgrade never leaves a half-migrated DB."""
    engine.dispose()
    src = sqlite3.connect(backup)
    dst = sqlite3.connect(settings.db_path)
    with dst:
        src.backup(dst)
    src.close()
    dst.close()


def upgrade() -> None:
    cfg = _config()
    head = ScriptDirectory.from_config(cfg).get_current_head()
    with engine.connect() as conn:
        current = MigrationContext.configure(conn).get_current_revision()
    if current == head:
        return
    backup = None
    if current is not None and settings.db_path.exists():
        backup = _backup()
        log.info("Backed up database to %s before migrating", backup)
    log.info("Migrating database %s -> %s", current, head)
    try:
        command.upgrade(cfg, "head")
    except Exception:
        if backup is not None:
            log.error("Migration failed; restoring the database from %s. "
                      "The previous app version will still work with it.", backup)
            _restore(backup)
        raise
    finally:
        engine.dispose()  # don't reuse connections opened during migration
