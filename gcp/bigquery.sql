-- BigQuery side of workflow 10. NOT run in this project (no BigQuery locally): these are the
-- statements to run in your own Google Cloud project once the export writes to a real bucket.
-- Replace my-project / kivi_ops / kivi-exports with your own names.

-- 1. A dataset for the reporting tables
CREATE SCHEMA IF NOT EXISTS `my-project.kivi_ops` OPTIONS (location = 'australia-southeast1');

-- 2. Read the files where they are (external table). The dt=YYYY-MM-DD folders become a
--    `dt` column, so a query for one week only reads that week's files.
CREATE OR REPLACE EXTERNAL TABLE `my-project.kivi_ops.order_lines_ext`
WITH PARTITION COLUMNS (dt DATE)
OPTIONS (
  format = 'NEWLINE_DELIMITED_JSON',
  uris = ['gs://kivi-exports/order_lines/*.ndjson'],
  hive_partition_uri_prefix = 'gs://kivi-exports/order_lines',
  require_hive_partition_filter = TRUE
);

-- 3. Or load into a native, partitioned table (faster and cheaper to query every day)
CREATE TABLE IF NOT EXISTS `my-project.kivi_ops.order_lines` (
  sale_date       DATE    NOT NULL,
  order_number    STRING  NOT NULL,
  channel         STRING,
  order_status    STRING,
  customer_state  STRING,
  customer_type   STRING,
  sku             STRING  NOT NULL,
  product_name    STRING,
  category        STRING,
  qty             INT64,
  unit_price      NUMERIC,
  line_total      NUMERIC,
  ordered_at      TIMESTAMP
)
PARTITION BY sale_date
CLUSTER BY category, sku;

-- Load one day, replacing that day only (re-running a day never doubles it):
--   bq load --source_format=NEWLINE_DELIMITED_JSON \
--     'my-project:kivi_ops.order_lines$20261219' \
--     'gs://kivi-exports/order_lines/dt=2026-12-19/*.ndjson'
-- (with --replace and the $YYYYMMDD partition decorator, only that day is overwritten)

-- 4. The same check workflow 10 makes against Postgres, now on the BigQuery side
SELECT sale_date, COUNT(*) AS lines, SUM(line_total) AS revenue_ex_gst
FROM `my-project.kivi_ops.order_lines`
WHERE sale_date BETWEEN '2026-12-13' AND '2026-12-19'
GROUP BY sale_date
ORDER BY sale_date;

-- 5. A reporting query: revenue by state and category, with each category's share of the week
SELECT customer_state, category,
       SUM(line_total) AS revenue_ex_gst,
       ROUND(SUM(line_total) / SUM(SUM(line_total)) OVER (PARTITION BY customer_state) * 100, 1) AS pct_of_state
FROM `my-project.kivi_ops.order_lines`
WHERE sale_date >= DATE_SUB(CURRENT_DATE('Australia/Sydney'), INTERVAL 7 DAY)
GROUP BY customer_state, category
ORDER BY customer_state, revenue_ex_gst DESC;
