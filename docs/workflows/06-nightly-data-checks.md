# 06 Nightly data checks

**Purpose.** Find data problems before customers or the accountant do, and track each one
until it is fixed.

**Trigger.** Every night at 2:00, or `POST /webhook/ops/run/data-checks`.

**Steps.**
1. *Run data checks*: `run_dq_checks()` in `db/checks/data_quality.sql`. Twelve SQL checks:
   order total vs lines + GST, orders with no lines, duplicate web orders, duplicate
   customers by email, negative stock, stock level vs movement history, fulfilled orders
   with no invoice, invoice vs order total, invoices on cancelled orders, overpaid
   invoices, low stock with no purchase order, tickets naming an order that doesn't exist.
   Each finding is upserted into `dq_issues` (first seen, last seen); anything no longer
   found is marked resolved.
2. *Details of new issues* and *Write the digest*: open count, new, fixed since last run,
   by check.
3. *Post digest* to chat and *Log run*.

**Writes.** `dq_issues`, `integration_log`, chat.

**Tested by.** "06 Nightly data checks" (baseline): finds exactly the mistakes planted in
the seed data ([answer key](../seeded-issues.md)). After the other workflows run, the two
uninvoiced orders show as resolved; after `db/fixes`, the duplicates do too.
