# Releases

Versions are **MAJOR.MINOR.SECURITY**:

| Bump | Meaning | Upgrade |
|---|---|---|
| **MAJOR** `1.0.0 → 2.0.0` | big changes; may need manual steps, listed in the release notes | read the notes first |
| **MINOR** `1.2.0 → 1.3.0` | new features and improvements | safe |
| **SECURITY** `1.2.3 → 1.2.4` | security fixes, dependency and base-image patches | always safe |

Each release is pushed to `ghcr.io/cameraskunk/printrequest` as `X.Y.Z`, `X.Y`, `X` and `latest`, and gets a GitHub Release with the notes from [CHANGELOG.md](../CHANGELOG.md).

## Feature releases

Describe changes under `## [Unreleased]` in `CHANGELOG.md` as you work. To release:

```bash
git checkout main && git pull && \
python3 scripts/bump_version.py minor && \
git commit -am "Release vX.Y.Z" && \
git tag -a vX.Y.Z -m vX.Y.Z && \
git push && git push origin vX.Y.Z
```

(`major` or `security` instead of `minor` as appropriate.) Pushing the tag runs the **Release** workflow: it checks the tag matches `VERSION`, tests, builds and pushes the image, and creates the GitHub Release.

## Automatic security releases

1. **Dependabot** opens weekly PRs for Python packages and the pinned base image, and monthly PRs for GitHub Actions. Python minor/major upgrades are ignored; those are done deliberately.
2. **CI** runs on each PR, and weekly on `main` to catch newly disclosed vulnerabilities.
3. Merging a Dependabot PR triggers **Auto security release**, which bumps the SECURITY number, notes the updates in the changelog, tags, and runs the Release workflow.

It skips releasing (and says why in the run summary) when the update doesn't change the image, such as an Actions bump, or when other unreleased changes are waiting; those go out with the next deliberate release. Merging several Dependabot PRs in a row is fine.
