-- Data quality checks for Kivi Saunas.
-- Each check returns rows shaped (check_name, entity, entity_id, severity, detail).
-- v_dq_findings unions them; run_dq_checks() records findings in dq_issues, marks the ones
-- that no longer appear as resolved, and returns a per-check summary. The nightly n8n
-- workflow "06 Nightly data checks" calls run_dq_checks().

SET TIME ZONE 'Australia/Sydney';

CREATE OR REPLACE VIEW v_dq_findings AS

-- 1. Order header total doesn't equal its lines plus 10% GST
SELECT 'order_total_mismatch'::text AS check_name, 'order'::text AS entity, o.order_number AS entity_id,
       'high'::text AS severity,
       format('Header total %s, lines + GST = %s (difference %s)', o.total, l.calc_total, o.total - l.calc_total) AS detail
FROM orders o
JOIN (SELECT order_id, round(sum(line_total) * 1.10, 2) AS calc_total
      FROM order_lines GROUP BY order_id) l ON l.order_id = o.id
WHERE o.total <> l.calc_total

UNION ALL
-- 2. Orders with no lines at all
SELECT 'order_without_lines', 'order', o.order_number, 'high',
       format('%s order from %s worth %s has no order lines', o.channel, o.source_system, o.total)
FROM orders o
WHERE NOT EXISTS (SELECT 1 FROM order_lines l WHERE l.order_id = o.id)

UNION ALL
-- 3. Same external order created more than once (the webhook retry incident)
SELECT 'duplicate_external_order', 'order', o.order_number, 'high',
       format('%s ref %s also used by %s', o.source_system, o.external_ref, d.first_number)
FROM orders o
JOIN (SELECT source_system, external_ref, min(id) AS first_id,
             (array_agg(order_number ORDER BY id))[1] AS first_number
      FROM orders WHERE external_ref IS NOT NULL
      GROUP BY source_system, external_ref HAVING count(*) > 1) d
  ON d.source_system = o.source_system AND d.external_ref = o.external_ref AND o.id <> d.first_id

UNION ALL
-- 4. Customers that are the same email written differently
SELECT 'duplicate_customer_email', 'customer', c.id::text, 'medium',
       format('"%s" duplicates customer %s', c.email, d.keep_id)
FROM customers c
JOIN (SELECT lower(trim(email)) AS norm, min(id) AS keep_id
      FROM customers GROUP BY lower(trim(email)) HAVING count(*) > 1) d
  ON lower(trim(c.email)) = d.norm AND c.id <> d.keep_id

UNION ALL
-- 5. Negative stock
SELECT 'negative_stock', 'stock', s.sku || '@' || s.warehouse, 'high',
       format('On hand is %s', s.on_hand)
FROM stock_levels s
WHERE s.on_hand < 0

UNION ALL
-- 6. Stock level doesn't match the sum of its movements
SELECT 'stock_drift', 'stock', s.sku || '@' || s.warehouse, 'medium',
       format('stock_levels says %s, movements add up to %s', s.on_hand, coalesce(m.qty, 0))
FROM stock_levels s
LEFT JOIN (SELECT sku, warehouse, sum(qty) AS qty FROM stock_movements GROUP BY sku, warehouse) m
       USING (sku, warehouse)
WHERE s.on_hand <> coalesce(m.qty, 0)

UNION ALL
-- 7. Fulfilled orders with no (non-void) invoice: goods left, nobody billed
SELECT 'fulfilled_without_invoice', 'order', o.order_number, 'high',
       format('Fulfilled %s, total %s, no invoice', to_char(o.order_date, 'YYYY-MM-DD'), o.total)
FROM orders o
WHERE o.status = 'fulfilled'
  AND NOT EXISTS (SELECT 1 FROM invoices i WHERE i.order_id = o.id AND i.status <> 'void')

UNION ALL
-- 8. Invoice total differs from its order total
SELECT 'invoice_amount_mismatch', 'invoice', i.invoice_number, 'high',
       format('Invoice %s vs order %s total %s', i.total, o.order_number, o.total)
FROM invoices i JOIN orders o ON o.id = i.order_id
WHERE i.status <> 'void' AND i.total <> o.total

UNION ALL
-- 9. Live invoice on a cancelled order
SELECT 'invoice_on_cancelled_order', 'invoice', i.invoice_number, 'high',
       format('Order %s is cancelled but the invoice is %s', o.order_number, i.status)
FROM invoices i JOIN orders o ON o.id = i.order_id
WHERE o.status = 'cancelled' AND i.status <> 'void'

UNION ALL
-- 10. Paid more than the invoice is worth
SELECT 'invoice_overpaid', 'invoice', i.invoice_number, 'high',
       format('Invoice %s, payments %s from %s payment(s)', i.total, p.paid, p.n)
FROM invoices i
JOIN (SELECT invoice_id, sum(amount) AS paid, count(*) AS n FROM payments GROUP BY invoice_id) p
  ON p.invoice_id = i.id
WHERE p.paid > i.total

UNION ALL
-- 11. Below reorder point (all warehouses together) with no open purchase order
SELECT 'below_reorder_no_po', 'product', p.sku, 'medium',
       format('Stock %s, reorder point %s, no open PO', st.on_hand, p.reorder_point)
FROM products p
JOIN (SELECT sku, sum(on_hand) AS on_hand FROM stock_levels GROUP BY sku) st USING (sku)
WHERE p.active
  AND st.on_hand <= p.reorder_point
  AND NOT EXISTS (SELECT 1 FROM po_lines pl JOIN purchase_orders po ON po.id = pl.po_id
                  WHERE pl.sku = p.sku AND po.status IN ('draft', 'sent'))

UNION ALL
-- 12. Support ticket that mentions an order number we don't have
SELECT 'ticket_unknown_order', 'ticket', t.ticket_ref, 'low',
       format('Mentions %s, which is not in orders', (regexp_match(t.subject || ' ' || t.body, 'KS-\d{6}'))[1])
FROM support_tickets t
WHERE t.order_id IS NULL
  AND (t.subject || ' ' || t.body) ~ 'KS-\d{6}'
  AND NOT EXISTS (SELECT 1 FROM orders o
                  WHERE o.order_number = (regexp_match(t.subject || ' ' || t.body, 'KS-\d{6}'))[1]);


-- Record findings and return a summary per check.
CREATE OR REPLACE FUNCTION run_dq_checks()
RETURNS TABLE (check_name text, severity text, open_issues bigint, new_issues bigint, resolved_now bigint)
LANGUAGE plpgsql AS $$
DECLARE
    run_started timestamptz := clock_timestamp();
BEGIN
    -- upsert current findings
    INSERT INTO dq_issues AS d (check_name, entity, entity_id, severity, detail, first_seen, last_seen)
    SELECT f.check_name, f.entity, f.entity_id, f.severity, f.detail, run_started, run_started
    FROM v_dq_findings f
    ON CONFLICT ON CONSTRAINT dq_issues_check_name_entity_entity_id_key
    DO UPDATE SET last_seen = run_started, detail = EXCLUDED.detail, resolved_at = NULL;

    -- anything open that wasn't seen this run has been fixed. Issues found from Zoho Books
    -- events (books_*, workflow 13) aren't re-checked here, so they stay open until a person
    -- or a later event resolves them.
    UPDATE dq_issues d SET resolved_at = run_started
    WHERE d.resolved_at IS NULL AND d.last_seen < run_started
      AND d.check_name NOT LIKE 'books\_%';

    RETURN QUERY
    SELECT d.check_name, max(d.severity),
           count(*) FILTER (WHERE d.resolved_at IS NULL),
           count(*) FILTER (WHERE d.resolved_at IS NULL AND d.first_seen = run_started),
           count(*) FILTER (WHERE d.resolved_at = run_started)
    FROM dq_issues d
    WHERE d.resolved_at IS NULL OR d.resolved_at = run_started
    GROUP BY d.check_name
    ORDER BY 3 DESC, 1;
END $$;
