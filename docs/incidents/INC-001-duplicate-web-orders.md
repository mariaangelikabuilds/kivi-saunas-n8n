# INC-001: duplicate web orders

*A simulated incident, built into the demo data so the investigation can be followed and
repeated. The log lines, orders and invoices are in `db/seed.sql`.*

## Summary

Three web shop orders were saved twice in September 2026 (Sydney time). Each pair had the
same web shop order id, the same lines and its own invoice and payment, so revenue was
overstated by $33,360.80 inc GST, the stock count was one unit short for every item in
those orders, and three customers looked as if they had paid twice.

| Web shop order | First copy | Second copy |
|---|---|---|
| WS-58023 | KS-100023 | KS-100250 |
| WS-58024 | KS-100024 | KS-100251 |
| WS-58025 | KS-100025 | KS-100252 |

## How it was found

The nightly data check `duplicate_external_order` (workflow 06) reported three orders
sharing a web shop id with another order.

## Investigation

1. **Confirm the duplicates are real**, not a reporting error. Same `external_ref`, same
   customer, same lines, created 1.8 s apart. Both copies had invoices.
2. **Read the integration log for one of them.** `db/reports/06_incident_trace_duplicate_orders.sql`
   puts every log line for each duplicated web shop id in time order, with the gap since the
   previous line:

   ```
   WS-58023  12:44:33.2  exec-4123    webhook       Order webhook received
   WS-58023  12:44:42.9  exec-4123    crm_lookup    Zoho CRM contact lookup slow: 9.6 s
   WS-58023  12:44:43.0  exec-4123    insert_order  Order KS-100023 created
   WS-58023  12:44:43.4  exec-4123-r  webhook       Order webhook received
   WS-58023  12:44:43.6  exec-4123    respond       Responded 200 after 10.4 s
   WS-58023  12:44:44.6  exec-4123-r  crm_lookup    Zoho CRM contact lookup: 1.2 s
   WS-58023  12:44:44.8  exec-4123-r  insert_order  Order KS-100250 created
   WS-58023  12:44:44.9  exec-4123-r  respond       Responded 200 after 1.5 s
   ```
3. **Two executions for one order.** The second delivery arrived 10.2 s after the first,
   while the first was still running. In this scenario the web shop waits 10 s for a reply
   and then retries, so it gave up on the first call and sent it again.
4. **Why the first call was slow.** The old workflow looked the customer up in Zoho CRM
   *before* saving the order and replying. That lookup took 9.6 s. Saving and replying took
   the total to 10.4 s, just past the timeout.
5. **Why the retry made a second order.** Nothing in the workflow or the database checked
   whether that web shop order id had already been saved.
6. **Same pattern in all three.** The other two web shop ids show the same sequence.

## Root cause

Two things together:

- The workflow did slow, non-essential work (the CRM lookup) before replying to the web shop.
- Saving an order was not idempotent: the same delivery could be saved any number of times.

The CRM being slow was the trigger, not the cause. Any slow step, or a network blip on the
reply, would have done the same.

## Fix

- **Workflow 01 now replies first.** It validates, saves and replies (about 0.1 s in tests),
  and only then does the CRM lookup. A slow CRM can no longer make the web shop retry.
- **Saving is idempotent.** `kivi_ingest_webshop_order` claims the web shop order id in
  `webhook_events` (unique on source and id) in the same transaction as the order. A second
  delivery gets `200 duplicate` with the original order number and saves nothing. This holds
  even when several deliveries arrive at the same moment, because the unique constraint, not
  a "check then insert", decides.
- **The database refuses a second copy** too: `db/fixes/001` adds a unique index on
  `orders (source_system, external_ref)`.
- **Clean-up.** `db/fixes/001` removes the three second copies with their invoices and
  payments, puts the stock back, and keeps a JSON copy of every removed row in `fix_audit`.
  In a live business the matching invoices would also be voided in Zoho Books; here that is
  noted rather than done, because Books is a mock.

## How we know it's fixed

`tests/test_e2e.py`, "INC-001 regression":

- With the mock CRM set to take 12 s, workflow 01 still replies in about 0.1 s.
- Three deliveries of the same order at the same moment produce one `created`, two
  `duplicate`, and one order row.
- After `db/fixes/001`, inserting a second copy directly into the database fails on the new
  unique index.

## What would catch it sooner

The data check runs nightly. Workflow 01 now logs every `duplicate` delivery as a warning, so
a rise in retries shows on the status page the same day.
