# 03 Invoice orders in Zoho Books

**Purpose.** Every paid or fulfilled order needs an invoice in Zoho Books. This finds the
ones without one, creates them, and records the Books invoice number against the order.

**Trigger.** Every hour, or `POST /webhook/ops/run/invoices`.

**Steps.**
1. *Get Zoho token* (workflow 90).
2. *Orders needing an invoice*: the `v_orders_to_invoice` view (paid or fulfilled, no
   invoice that isn't void), with its line items already shaped for Books. 25 at a time.
3. *Create invoice in Zoho Books* (HTTP Request): `POST /books/v3/invoices`, with the order
   number as `reference_number`. Retries on network errors; HTTP errors come back as data.
4. *Check Books response* (Code), per order:
   - 201: created.
   - "already exists" (code 1001 in the mock; check the real code in Zoho's docs): an earlier run created it but didn't record it, so
     look it up by `reference_number` and **link** the existing invoice instead of making a
     second one.
   - anything else: failed, with the reason.
   - Books total differs from ours by more than 1 cent: flagged as a mismatch.
5. *Record invoices and log*: inserts all the new invoice rows from one JSON array
   (`jsonb_to_recordset`) and writes one log row. If any call failed with a 401, it also
   drops the cached token so the next run gets a fresh one.
6. If anything failed or didn't match, *Tell finance* in chat.

**Writes.** Zoho Books (mock), `invoices`, `integration_log`, chat.

**If it breaks.** Failed orders are simply picked up again next hour, because they still
have no invoice. The chat message lists the order numbers.

**Tested by.** "03 Invoice orders in Zoho Books": invoices every waiting order, nothing left
afterwards, totals match, and when our invoice row is deleted the rerun links the existing
Books invoice (same number) instead of creating a duplicate.
