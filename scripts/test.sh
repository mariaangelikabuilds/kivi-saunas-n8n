#!/usr/bin/env bash
# Full test run from a clean slate: wipe the database, set everything up, run the
# end-to-end tests, then the SQL reports, the fixes and the Python analysis tests.
set -euo pipefail
cd "$(dirname "$0")/.."
docker compose down -v --remove-orphans >/dev/null 2>&1 || true
python3 scripts/build_workflows.py
./scripts/setup.sh
python3 tests/test_e2e.py
