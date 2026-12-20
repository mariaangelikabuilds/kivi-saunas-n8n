# 01 Web order intake

**Purpose.** Take each paid order from the web shop into the operations database exactly
once, reserve the stock in Nowra, and link the customer to their Zoho CRM contact.

**Trigger.** `POST /webhook/webshop/orders`, header `X-Kivi-Webshop-Key` (n8n Header Auth
credential "Webshop webhook key").

**Input.** `{ order_id, created_at, customer: {email, name, phone, state}, lines: [{sku, qty, unit_price}], subtotal, gst, total }`, prices ex GST.

**Steps.**
1. *Validate and normalise* (Code, JavaScript): required fields, whole-number quantities,
   a real-looking email (trimmed and lower-cased), and the web shop's total must equal
   lines + 10% GST. Money is worked out in whole cents so floating point can't cause a false
   mismatch.
2. *Save order* (Postgres, `kivi_ingest_webshop_order`): one transaction that claims the
   web shop order id in `webhook_events` (unique), finds or creates the customer by
   normalised email, checks every SKU exists, writes the order and lines, and reserves stock.
   A repeat of the same order id returns `duplicate` and writes nothing.
3. *Respond to web shop* straight away: 201 created, 200 duplicate (same order number),
   422 rejected with the reason. Invalid input also gets 422.
4. *Log result* in `integration_log`.
5. Only for new orders, after responding: get a Zoho token (workflow 90), search Zoho CRM
   contacts by email, and save the contact id on the customer. If the CRM is slow or down
   this logs a warning; the order is already saved.

**Writes.** `webhook_events`, `customers`, `orders`, `order_lines`, `stock_levels.reserved`,
`integration_log`.

**Why it is built this way.** Steps 2 and 3 are the fix for incident INC-001: the old flow
looked the customer up in the CRM *before* replying, so a slow CRM made the web shop time
out and retry, and each retry saved another copy of the order. See
[INC-001](../incidents/INC-001-duplicate-web-orders.md).

**If it breaks.**
- 403: wrong or missing `X-Kivi-Webshop-Key`.
- 422 `rejected` with `Unknown SKU`: the web shop is selling a product code that isn't in
  `products`. Add it or fix the web shop.
- "CRM lookup failed (order is saved)" warnings: Zoho CRM or the token. The order is fine;
  the contact link can be filled in later.

**Tested by.** "01 Web order intake" and "INC-001 regression" in `tests/test_e2e.py`
(including three simultaneous deliveries of one order with a 12-second CRM: exactly one
order, and the reply in about 0.1 s).
