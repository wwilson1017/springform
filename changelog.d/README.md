# Pending changelog entries

A PR with a user-visible change adds one file here, `<issue>-<slug>.md`, instead of editing
`CHANGELOG.md`, so two open PRs never touch the same lines. The file holds exactly what will appear
under the release heading: one or more `### Added`, `### Changed`, `### Fixed`, `### Removed` or
`### Schema` sections, each with `- ` entries.

```markdown
### Fixed

- The CRM activity list refuses a page size above 200 with a clear error.
```

The release PR runs `scripts/changelog.py X.Y.Z`, which folds every file here into `CHANGELOG.md`
under `## [X.Y.Z] - <today>` and deletes them. `backend/tests/test_changelog.py` fails on a file it
cannot parse and on any entry written under `## [Unreleased]` in `CHANGELOG.md`.

A PR that merges while the release PR is open keeps its file here and is folded into the next release.
