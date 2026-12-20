#!/usr/bin/env bash
# Export the order lines the analysis needs to analysis/data/order_lines.csv.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p analysis/data
docker compose exec -T postgres psql -U kivi -d kivi_ops -v ON_ERROR_STOP=1 -c "\copy (
  SELECT l.id AS line_id, o.order_number, o.channel, o.status,
         to_char(o.order_date AT TIME ZONE 'Australia/Sydney', 'YYYY-MM-DD') AS order_day,
         l.sku, p.category, l.qty, l.unit_price, p.unit_price AS list_price, p.unit_cost, l.line_total
  FROM order_lines l
  JOIN orders o   ON o.id = l.order_id
  JOIN products p ON p.sku = l.sku
  ORDER BY l.id
) TO STDOUT WITH (FORMAT csv, HEADER true)" > analysis/data/order_lines.csv
echo "Wrote analysis/data/order_lines.csv ($(($(wc -l < analysis/data/order_lines.csv) - 1)) lines)"
