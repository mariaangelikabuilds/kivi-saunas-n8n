-- Gross margin by product over the last 90 days, from what was actually charged (order_lines),
-- not the list price. Lines priced below cost are counted separately: they are usually typos.
SELECT p.category,
       p.sku,
       p.name,
       sum(l.qty)                                             AS units,
       sum(l.line_total)                                      AS revenue_ex_gst,
       sum(l.qty * p.unit_cost)                               AS cost,
       sum(l.line_total) - sum(l.qty * p.unit_cost)           AS gross_margin,
       round(100.0 * (sum(l.line_total) - sum(l.qty * p.unit_cost)) / nullif(sum(l.line_total), 0), 1) AS margin_pct,
       count(*) FILTER (WHERE l.unit_price < p.unit_cost)      AS lines_below_cost
FROM order_lines l
JOIN orders   o ON o.id = l.order_id AND o.status <> 'cancelled'
JOIN products p ON p.sku = l.sku
WHERE o.order_date >= now() - interval '90 days'
GROUP BY p.category, p.sku, p.name
ORDER BY gross_margin DESC;
