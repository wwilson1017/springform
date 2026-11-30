### Changed

- Changelog entries go in their own file in `changelog.d/` (one per PR) instead of under Unreleased
  in `CHANGELOG.md`, and `scripts/changelog.py X.Y.Z` folds them in at release, so open PRs no
  longer conflict over the changelog. `CHANGELOG.md` at a release tag reads as before.
