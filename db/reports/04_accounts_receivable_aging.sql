-- What customers still owe, by age of the invoice. Payments are summed per invoice first
-- (a subquery) so an invoice with two payments is not counted twice.
WITH paid AS (
    SELECT invoice_id, sum(amount) AS paid
    FROM payments
    GROUP BY invoice_id
), open_invoices AS (
    SELECT i.invoice_number,
           o.order_number,
           c.full_name,
           i.total,
           coalesce(p.paid, 0)                      AS paid,
           i.total - coalesce(p.paid, 0)            AS outstanding,
           now()::date - i.issued_at::date          AS age_days
    FROM invoices i
    JOIN orders o     ON o.id = i.order_id
    JOIN customers c  ON c.id = o.customer_id
    LEFT JOIN paid p  ON p.invoice_id = i.id
    WHERE i.status <> 'void'
)
SELECT CASE WHEN outstanding < 0  THEN 'overpaid (refund?)'
            WHEN age_days <= 30   THEN '0-30 days'
            WHEN age_days <= 60   THEN '31-60 days'
            WHEN age_days <= 90   THEN '61-90 days'
            ELSE '90+ days' END                      AS bucket,
       count(*)                                     AS invoices,
       sum(outstanding)                             AS outstanding
FROM open_invoices
WHERE outstanding <> 0
GROUP BY 1
ORDER BY min(CASE WHEN outstanding < 0 THEN -1 ELSE age_days END);
