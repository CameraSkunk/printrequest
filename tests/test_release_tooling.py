import importlib.util
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


bump_version = _load("bump_version", ROOT / "scripts" / "bump_version.py")
dependabot_changes = _load("dependabot_changes", ROOT / ".github" / "scripts" / "dependabot_changes.py")

LOG = "# Changelog\n\nintro\n\n## [Unreleased]\n{body}\n## [0.2.0] - 2026-11-23\n\n- old\n"


def test_bump():
    assert bump_version.bump("0.2.0", "security") == "0.2.1"
    assert bump_version.bump("0.2.5", "minor") == "0.3.0"
    assert bump_version.bump("0.3.1", "major") == "1.0.0"


def test_roll_with_notes_only():
    out = bump_version.roll_changelog(LOG.format(body=""), "0.2.1", "2026-12-01", ["Bump x (#4)"], "Security")
    assert "## [Unreleased]\n\n## [0.2.1] - 2026-12-01\n\n### Security\n- Bump x (#4)\n" in out
    assert "## [0.2.0] - 2026-11-23" in out


def test_roll_merges_into_existing_section():
    body = "\n### Security\n- Manual fix\n"
    out = bump_version.roll_changelog(LOG.format(body=body), "0.2.1", "2026-12-01", ["Bump y (#5)"], "Security")
    assert "### Security\n- Bump y (#5)\n- Manual fix" in out


def test_roll_requires_content():
    with pytest.raises(SystemExit):
        bump_version.roll_changelog(LOG.format(body=""), "0.2.1", "2026-12-01", [], "Security")


@pytest.mark.parametrize(("paths", "tooling_only"), [
    ([".github/workflows/ci.yml"], True),
    (["README.md", "tests/test_app.py", "scripts/bump_version.py"], True),
    (["requirements.txt"], False),
    (["Dockerfile"], False),
    ([".github/dependabot.yml", "app/main.py"], False),
])
def test_image_path_detection(paths, tooling_only):
    assert dependabot_changes.is_tooling_only(paths) is tooling_only


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_pr_merged_after_dependabot_is_not_an_app_change(tmp_path, monkeypatch):
    """A docs PR branched before a Dependabot merge, merged after it, must not block the security release."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out"))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary"))
    monkeypatch.setenv("GIT_AUTHOR_NAME", "t")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "t@example.com")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "t")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "t@example.com")
    git = dependabot_changes.git

    def commit(path: str, text: str, message: str) -> str:
        (tmp_path / path).write_text(text)
        git("add", path)
        git("commit", "-q", "-m", message)
        return git("rev-parse", "HEAD")

    git("init", "-q", "-b", "main")
    commit("requirements.txt", "cryptography==1\n", "start")
    commit("README.md", "hello\n", "readme")
    git("tag", "v0.1.0")
    git("checkout", "-q", "-b", "docs")
    commit("README.md", "hello, with a note\n", "docs")
    git("checkout", "-q", "-b", "bump", "main")
    bot = {commit("requirements.txt", "cryptography==2\n", "Bump cryptography")}
    git("checkout", "-q", "main")
    git("merge", "-q", "--no-ff", "-m", "Merge bump", "bump")
    bot.add(git("rev-parse", "HEAD"))
    git("merge", "-q", "--no-ff", "-m", "Merge docs", "docs")

    pr = {"number": 1, "title": "Bump cryptography from 1 to 2", "user": {"login": dependabot_changes.DEPENDABOT}}
    monkeypatch.setattr(dependabot_changes, "prs_for_commit", lambda sha: [pr] if sha in bot else [])
    with pytest.raises(SystemExit):
        dependabot_changes.main()
    assert "release=true" in (tmp_path / "out").read_text()
