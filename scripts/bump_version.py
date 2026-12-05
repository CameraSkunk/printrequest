#!/usr/bin/env python3
"""Bump the app version (MAJOR.MINOR.SECURITY) and roll the changelog.

    python3 scripts/bump_version.py security   # 0.1.0 -> 0.1.1  security fixes / dependency patches
    python3 scripts/bump_version.py minor      # 0.1.1 -> 0.2.0  new features
    python3 scripts/bump_version.py major      # 0.2.0 -> 1.0.0  big / breaking changes

Moves everything under "## [Unreleased]" in CHANGELOG.md into a new dated
section, writes VERSION, then prints the git commands to commit, tag and push.
Pushing the tag triggers the release workflow, which builds and publishes the image.

Notes can also be added from the command line (used by the auto-release workflow):

    python3 scripts/bump_version.py security --section Security --note "Bump starlette (#12)"
"""

from __future__ import annotations

import argparse
import re
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION_FILE = ROOT / "VERSION"
CHANGELOG = ROOT / "CHANGELOG.md"
PARTS = ("major", "minor", "security")
UNRELEASED_RE = re.compile(r"## \[Unreleased\]\n(.*?)(?=\n## \[|\Z)", flags=re.S)


def bump(version: str, part: str) -> str:
    major, minor, sec = (int(x) for x in version.split("."))
    if part == "major":
        return f"{major + 1}.0.0"
    if part == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{sec + 1}"


def roll_changelog(text: str, new: str, today: str, notes: list[str], section: str) -> str:
    m = UNRELEASED_RE.search(text)
    if not m:
        sys.exit("CHANGELOG.md has no '## [Unreleased]' heading.")
    body = m.group(1).strip()
    if notes:
        added = "\n".join(f"- {n}" for n in notes)
        heading = f"### {section}"
        if heading in body:
            body = body.replace(heading, f"{heading}\n{added}", 1)
        else:
            body = f"{body}\n\n{heading}\n{added}".strip()
    if not body:
        sys.exit("CHANGELOG.md has nothing under '## [Unreleased]'. Describe the changes first (or pass --note).")
    section_text = f"## [Unreleased]\n\n## [{new}] - {today}\n\n{body}\n"
    return text[: m.start()] + section_text + text[m.end():]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("part", choices=PARTS)
    parser.add_argument("--note", action="append", default=[], help="changelog line to add (repeatable)")
    parser.add_argument("--section", default="Changed", help="changelog subsection for --note lines")
    args = parser.parse_args()

    old = VERSION_FILE.read_text().strip()
    new = bump(old, args.part)
    CHANGELOG.write_text(roll_changelog(CHANGELOG.read_text(), new, date.today().isoformat(), args.note, args.section))
    VERSION_FILE.write_text(new + "\n")
    print(f"Version {old} -> {new}\n\nNext:\n"
          f'  git commit -am "Release v{new}"\n'
          f"  git tag -a v{new} -m v{new}\n"
          f"  git push && git push origin v{new}")


if __name__ == "__main__":
    main()
