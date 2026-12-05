#!/usr/bin/env python3
"""Decide whether main has Dependabot changes that deserve an automatic security release.

Looks at every commit since the last v*.*.* tag, finds the PR each one came from,
and writes to $GITHUB_OUTPUT:
    release=true|false
plus dependabot-notes.txt (one changelog line per Dependabot PR) when release=true.
A human-readable reason goes to $GITHUB_STEP_SUMMARY.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPO = os.environ.get("GITHUB_REPOSITORY", "")
DEPENDABOT = "dependabot[bot]"


def git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout.strip()


def prs_for_commit(sha: str) -> list[dict]:
    out = subprocess.run(
        ["gh", "api", f"repos/{REPO}/commits/{sha}/pulls"], check=True, capture_output=True, text=True
    ).stdout
    return json.loads(out)


# Only these paths end up in the Docker image. Changes elsewhere (CI, tests,
# docs, scripts) don't change what runs on the server.
IMAGE_PATHS = ("app/", "migrations/", "Dockerfile", "requirements.txt", "alembic.ini", "VERSION")


def is_tooling_only(paths: list[str]) -> bool:
    return not any(p == ip or p.startswith(ip) for p in paths for ip in IMAGE_PATHS)


def finish(release: bool, reason: str) -> None:
    with open(os.environ.get("GITHUB_OUTPUT", os.devnull), "a") as fh:
        fh.write(f"release={'true' if release else 'false'}\n")
    with open(os.environ.get("GITHUB_STEP_SUMMARY", os.devnull), "a") as fh:
        fh.write(f"{'✅' if release else 'ℹ️'} {reason}\n\n")
    print(reason)
    sys.exit(0)


def main() -> None:
    try:
        last_tag = git("describe", "--tags", "--abbrev=0", "--match", "v*.*.*")
    except subprocess.CalledProcessError:
        finish(False, "No release tag yet; cut the first release manually.")

    commits = git("rev-list", f"{last_tag}..HEAD").split()
    if not commits:
        finish(False, f"Nothing new since {last_tag}.")

    dependabot_prs: dict[int, dict] = {}
    manual_app_changes: list[str] = []
    for sha in commits:
        prs = prs_for_commit(sha)
        bot = [p for p in prs if p["user"]["login"] == DEPENDABOT]
        if bot:
            for p in bot:
                dependabot_prs[p["number"]] = p
            continue
        files = git("diff-tree", "--no-commit-id", "--name-only", "-r", "--diff-merges=first-parent", sha).split()
        # Merge commits of Dependabot PRs are matched above; anything else changing the image is manual work.
        # Compare merges with their first parent only: against the other parent, a PR branched before a
        # Dependabot merge would seem to include that merge's changes.
        if files and not is_tooling_only(files):
            manual_app_changes.append(sha[:7])

    if not dependabot_prs:
        finish(False, f"No Dependabot changes since {last_tag}.")

    if manual_app_changes:
        finish(False, (
            f"Dependabot changes are waiting, but so are other app changes since {last_tag} "
            f"({', '.join(manual_app_changes)}). Release them together manually: "
            "`python3 scripts/bump_version.py minor` (or `security` if they're only fixes)."
        ))

    changed = git("diff", "--name-only", f"{last_tag}..HEAD").split()
    if is_tooling_only(changed):
        finish(False, "Dependabot only updated CI/dev tooling; nothing in the Docker image changed, so no release.")

    notes = [f"{p['title']} (#{p['number']})" for _, p in sorted(dependabot_prs.items())]
    Path("dependabot-notes.txt").write_text("\n".join(notes) + "\n")
    finish(True, f"{len(notes)} Dependabot update(s) since {last_tag}: " + "; ".join(notes))


if __name__ == "__main__":
    main()
