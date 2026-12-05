"""Single source of truth for the app version is the VERSION file at the repo root.

Versioning scheme: MAJOR.MINOR.SECURITY
  MAJOR    - big changes, may need manual steps when upgrading (see CHANGELOG)
  MINOR    - new features, safe to upgrade
  SECURITY - security fixes and dependency patches only, always safe to upgrade
Bump with: python scripts/bump_version.py major|minor|security
"""

from pathlib import Path

_VERSION_FILE = Path(__file__).resolve().parent.parent / "VERSION"

try:
    __version__ = _VERSION_FILE.read_text().strip()
except OSError:  # pragma: no cover
    __version__ = "0.0.0"
