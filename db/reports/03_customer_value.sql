-- Customer value: lifetime spend, order count, days since last order, and rank within
-- retail and trade. Customers are grouped by normalised email so duplicates count once.
WITH by_customer AS (
    SELECT lower(trim(c.email))                       AS email,
           min(c.full_name)                           AS name,
           max(c.customer_type)                       AS customer_type,
           count(DISTINCT c.id)                       AS customer_records,
           count(o.id)                                AS orders,
           coalesce(sum(o.total), 0)                  AS spend_inc_gst,
           max(o.order_date)                          AS last_order
    FROM customers c
    LEFT JOIN orders o ON o.customer_id = c.id AND o.status <> 'cancelled'
    GROUP BY lower(trim(c.email))
)
SELECT name,
       email,
       customer_type,
       customer_records,
       orders,
       spend_inc_gst,
       (now()::date - (last_order AT TIME ZONE 'Australia/Sydney')::date) AS days_since_last_order,
       rank() OVER (PARTITION BY customer_type ORDER BY spend_inc_gst DESC)  AS rank_in_type,
       ntile(4) OVER (ORDER BY spend_inc_gst DESC)                            AS spend_quartile
FROM by_customer
WHERE orders > 0
ORDER BY spend_inc_gst DESC
LIMIT 20;
