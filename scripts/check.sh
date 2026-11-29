#!/usr/bin/env bash
# Run the CI checks locally (the Fork scope, Backend and Frontend jobs in .github/workflows/ci.yml).
# Agents run this before opening a PR, and scripts/update-from-upstream.sh runs it in a fork. Needs Node 22, as CI uses (test-railway-config.sh strips TS types).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

scripts/test-fork-scope.sh    # CI's Fork scope job runs this self-test first
scripts/check-fork-scope.sh   # reads committed HEAD, as CI does: commit first. A no-op upstream (no FORK.md)
uv run --locked ruff check .
uv run --locked ruff format --check backend scripts run.py conftest.py
uv run --locked pyright
DATA_DIR="$(mktemp -d)" uv run --locked python -c "from backend.main import create_app; create_app()"
uv run --locked pytest -q
scripts/gen-types.sh
git diff --exit-code -- frontend/src/core/api/types.gen.ts
scripts/test-railway-config.sh
scripts/test-new-app.sh
cd frontend
npm run lint
npm run format:check
npm run typecheck
npm test
npm run build -- --outDir "$(mktemp -d)"
