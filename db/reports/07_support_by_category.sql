-- Support load by category, with how many tickets could be matched to an order,
-- and the share of high-priority tickets.
SELECT coalesce(category, 'unclassified')                       AS category,
       count(*)                                                 AS tickets,
       count(*) FILTER (WHERE priority = 'high')                AS high_priority,
       count(*) FILTER (WHERE order_id IS NOT NULL)             AS matched_to_order,
       round(100.0 * count(*) FILTER (WHERE order_id IS NOT NULL) / count(*), 0) AS pct_matched,
       count(*) FILTER (WHERE status = 'open')                  AS still_open
FROM support_tickets
GROUP BY 1
ORDER BY tickets DESC;
