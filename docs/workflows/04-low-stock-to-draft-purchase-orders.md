# 04 Low stock to draft purchase orders

**Purpose.** Work out what needs reordering and leave **draft** purchase orders for
purchasing to check and send. It never sends an order to a supplier itself.

**Trigger.** Every day at 7:00, or `POST /webhook/ops/run/low-stock`.

**Steps.**
1. *Reorder suggestions*: the `v_reorder_suggestions` view. For each product: stock on hand
   minus reserved, plus what is already on order (draft or sent POs), against the reorder
   point. Sales speed is the last 30 days. Suggested quantity covers the supplier's lead
   time plus the reorder point, and is never less than the product's reorder quantity.
2. *Group by supplier* (Code): one draft per supplier, with a plain-English reason per line
   ("1 available, 0 on order, selling 0.37/day (2.7 days of cover)").
3. *Create draft PO* (`kivi_create_draft_po`): PO number, lines at landed cost, expected
   date from the lead time, `created_by = 'n8n:04-low-stock'`.
4. *Tell purchasing* in chat, then *Log drafts*.

**Why drafts.** A wrong purchase order costs real money and a supplier relationship. The
workflow does the sums; a person decides.

**Writes.** `purchase_orders`, `po_lines`, `integration_log`, chat.

**Tested by.** "04 Low stock": drafts for the two low heaters, a chat message, and a second
run that creates nothing new (because the drafts now count as on order).
