#!/usr/bin/env bash
# Apply the one-off data fixes in db/fixes, in order, then rerun the data checks.
set -euo pipefail
cd "$(dirname "$0")/.."
for f in db/fixes/*.sql; do
  echo "==> $f"
  docker compose exec -T postgres psql -U kivi -d kivi_ops -v ON_ERROR_STOP=1 -q < "$f"
done
echo "==> Data checks after the fixes"
docker compose exec -T postgres psql -U kivi -d kivi_ops -c "SELECT * FROM run_dq_checks() WHERE open_issues > 0 OR resolved_now > 0"
