-- Fix for INC-001 (docs/incidents/INC-001-duplicate-web-orders.md).
-- The web shop retried slow webhooks and the old workflow saved the same web order twice.
-- The customer was charged once and one parcel shipped, so the second copy of each order is
-- wrong everywhere: its invoice, its payment and its stock movements.
--
-- What this does, in one transaction:
--   1. Keeps the first order for each web shop order id and picks the later copies.
--   2. Saves a full JSON copy of every row it is about to remove in fix_audit.
--   3. Puts the stock back (the parcel only left once) and removes the copies.
--   4. Adds a unique index so the database itself refuses a second copy from now on.
-- Safe to run twice: the second run finds nothing to remove.

BEGIN;

CREATE TABLE IF NOT EXISTS fix_audit (
    id          bigserial PRIMARY KEY,
    fix         text NOT NULL,
    entity      text NOT NULL,
    entity_id   text NOT NULL,
    row_data    jsonb NOT NULL,
    removed_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TEMP TABLE dupes ON COMMIT DROP AS
SELECT o.id, o.order_number, o.external_ref, keep.order_number AS kept_order
FROM orders o
JOIN LATERAL (
    SELECT k.id, k.order_number FROM orders k
    WHERE k.source_system = o.source_system AND k.external_ref = o.external_ref
    ORDER BY k.created_at, k.id LIMIT 1
) keep ON keep.id <> o.id
WHERE o.source_system = 'webshop' AND o.external_ref IS NOT NULL;

-- Refuse to touch anything a person has already worked on.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM support_tickets t JOIN dupes d ON d.id = t.order_id) THEN
        RAISE EXCEPTION 'A support ticket points at a duplicate order: move it first, then rerun';
    END IF;
END $$;

INSERT INTO fix_audit (fix, entity, entity_id, row_data)
SELECT '001', 'orders', o.id::text, to_jsonb(o) || jsonb_build_object('kept_order', d.kept_order)
FROM orders o JOIN dupes d ON d.id = o.id
UNION ALL
SELECT '001', 'order_lines', l.id::text, to_jsonb(l) FROM order_lines l JOIN dupes d ON d.id = l.order_id
UNION ALL
SELECT '001', 'invoices', i.id::text, to_jsonb(i) FROM invoices i JOIN dupes d ON d.id = i.order_id
UNION ALL
SELECT '001', 'payments', p.id::text, to_jsonb(p)
FROM payments p JOIN invoices i ON i.id = p.invoice_id JOIN dupes d ON d.id = i.order_id
UNION ALL
SELECT '001', 'stock_movements', m.id::text, to_jsonb(m) FROM stock_movements m JOIN dupes d ON d.order_number = m.ref;

-- The movements were negative (stock out), so subtracting them adds the stock back.
UPDATE stock_levels s
SET on_hand = s.on_hand - m.qty
FROM (SELECT sku, warehouse, sum(qty) AS qty
      FROM stock_movements WHERE ref IN (SELECT order_number FROM dupes)
      GROUP BY sku, warehouse) m
WHERE s.sku = m.sku AND s.warehouse = m.warehouse;

DELETE FROM stock_movements WHERE ref IN (SELECT order_number FROM dupes);
DELETE FROM payments WHERE invoice_id IN (SELECT i.id FROM invoices i JOIN dupes d ON d.id = i.order_id);
DELETE FROM invoices WHERE order_id IN (SELECT id FROM dupes);
DELETE FROM orders WHERE id IN (SELECT id FROM dupes);          -- order_lines go with it (ON DELETE CASCADE)

INSERT INTO integration_log (workflow, step, level, message, payload)
SELECT 'db/fixes/001', 'dedupe', 'info',
       format('Removed %s duplicate web order(s): %s', count(*), string_agg(order_number || ' (copy of ' || kept_order || ')', ', ')),
       jsonb_agg(to_jsonb(dupes))
FROM dupes
HAVING count(*) > 0;

CREATE UNIQUE INDEX IF NOT EXISTS orders_source_external_ref_key
    ON orders (source_system, external_ref) WHERE external_ref IS NOT NULL;

COMMIT;
