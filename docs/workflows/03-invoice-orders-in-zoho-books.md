# 03 Invoice orders in Zoho Books

**Purpose.** Every paid or fulfilled order needs an invoice in Zoho Books. This finds the
ones without one, creates them, and records the Books invoice number against the order.

**Trigger.** Every hour, or `POST /webhook/ops/run/invoices`.

**Steps.**
1. *Get Zoho token* (workflow 90).
2. *Orders needing an invoice*: the `v_orders_to_invoice` view (paid or fulfilled, no
   invoice that isn't void), with its line items already shaped for Books. 25 at a time.
3. *Create invoices in Zoho Books* (Code, JavaScript), Zoho Books API v3. Loads the Books
   items once (`GET /books/v3/items`, by SKU), then for each order:
   - `GET /books/v3/invoices?reference_number=<order number>`. If Books already has one, an
     earlier run created it but didn't record it, so **link** it instead of making a second.
     Books does not refuse two invoices with the same reference, so this check is the guard.
   - finds the customer with `GET /books/v3/contacts?email=`, or creates them
     (`POST /books/v3/contacts`), because an invoice needs a `customer_id`.
   - maps each SKU to its Books `item_id`; an order with a SKU Books doesn't have fails with
     that reason instead of creating a half-right invoice.
   - `POST /books/v3/invoices` with `customer_id`, `reference_number`, the date in Sydney time
     and the lines. Books applies the item's GST.
   - Books total differs from ours by more than 1 cent: flagged as a mismatch.
   - 429s are retried; any other error fails that order only, with the reason.
4. *Record invoices and log*: inserts all the new invoice rows from one JSON array
   (`jsonb_to_recordset`) and writes one log row. If any call failed with a 401, it also
   drops the cached token so the next run gets a fresh one.
5. If anything failed or didn't match, *Tell finance* in chat.

**Writes.** Zoho Books (customers and draft invoices), `invoices`, `integration_log`, chat.

**If it breaks.** Failed orders are simply picked up again next hour, because they still
have no invoice. The chat message lists the order numbers.

**Tested by.** "03 Invoice orders in Zoho Books": invoices every waiting order, nothing left
afterwards, totals match, one Books customer per customer, and when our invoice row is deleted the rerun links the existing
Books invoice (same number) instead of creating a duplicate.
