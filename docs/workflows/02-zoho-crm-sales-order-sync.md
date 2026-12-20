# 02 Zoho CRM sales order sync

**Purpose.** Showroom, phone and trade sales are entered in Zoho CRM as Sales Orders. This
copies new and changed ones into the operations database so stock, invoicing and reports
see every channel.

**Trigger.** Every 15 minutes, or `POST /webhook/ops/run/crm-sync` (header `X-Kivi-Ops-Key`).

**Steps.**
1. *Read sync cursor*: `sync_state['zoho_crm.sales_orders.modified_since']`, the newest
   `Modified_Time` already synced.
2. *Get Zoho token* (workflow 90).
3. *Fetch changed sales orders* (Code, JavaScript), Zoho CRM API v8:
   - `GET /crm/v8/Sales_Orders?fields=...` with `If-Modified-Since`, page by page until
     `more_records` is false. v8 requires `fields`, and list calls never include line items.
   - `GET /crm/v8/Sales_Orders/{id}` for each changed order, to get its `Ordered_Items`
     (product lookup, `Quantity`, `List_Price`).
   - `GET /crm/v8/Contacts?ids=...` for the customers' emails and
     `GET /crm/v8/Products?ids=...` for each line's `Product_Code` (our SKU), 100 ids a call.

   Every one of those calls handles:
   - **429 rate limit**: waits 0.5 s, 1 s, 2 s, 4 s (exponential backoff), then gives up.
   - **401**: refreshes the token once and retries, and hands the new token back so the
     shared cache is updated for the other workflows.
   - **204**: nothing changed.
   - anything else: throws, so the error handler (00) logs and alerts.
4. *Map to Kivi orders*: CRM field names to ours; `Delivered` → fulfilled, `Approved` → paid.
   `Sales_Channel` is a custom picklist you add in the CRM (see [Zoho setup](../zoho-setup.md));
   without it the channel defaults to phone.
5. *Upsert order* (`kivi_upsert_crm_order`): created / updated / unchanged / rejected.
   Unknown product codes, CRM products with no code and orders with no lines are rejected,
   not guessed. A fulfilled order takes stock off;
   others reserve it. A CRM subtotal that doesn't match its lines is kept but warned about.
6. *Summarise sync* and *Save cursor and log*: moves the cursor to the newest
   `Modified_Time` seen and writes one log row, in one statement. The cursor only moves if
   everything before it worked, so a failed run is simply retried next time.
7. If anything was rejected, *Tell the sales team* in chat which record and why.

**Writes.** `orders`, `order_lines`, `customers`, `stock_levels`, `stock_movements`,
`sync_state`, `integration_log`, chat.

**If it breaks.** Look at the latest `02` rows in `integration_log`: `payload.events` lists
each retry and token refresh. A 503 or repeated 429 fails the run and comes through 00.

**Tested by.** "02 Zoho CRM sales order sync" and "Token handling" in `tests/test_e2e.py`:
3 pages of 2, a forced 429, line items read per order and product codes looked up, 4 created
and 1 rejected, a second run that fetches nothing, a revoked token that is refreshed once, and
a re-sync that leaves all 4 orders unchanged. The bootstrap section adds an order whose CRM
product has no code, which is rejected and named.
