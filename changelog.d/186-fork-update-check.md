### Changed

- `scripts/update-from-upstream.sh` runs `scripts/check.sh` instead of its own shorter list, so a
  fork's update also checks formatting and types as CI does; `scripts/check.sh` now runs the fork
  scope check first.
