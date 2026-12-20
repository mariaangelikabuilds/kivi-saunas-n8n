-- Sales by channel and month, in Sydney time (orders are stored as timestamptz).
-- Cancelled orders are left out. Shows each channel's share of the month and growth on last month.
WITH monthly AS (
    SELECT date_trunc('month', order_date AT TIME ZONE 'Australia/Sydney')::date AS month,
           channel,
           count(*)          AS orders,
           sum(subtotal)     AS revenue_ex_gst
    FROM orders
    WHERE status <> 'cancelled'
    GROUP BY 1, 2
)
SELECT month,
       channel,
       orders,
       revenue_ex_gst,
       round(100.0 * revenue_ex_gst / sum(revenue_ex_gst) OVER (PARTITION BY month), 1) AS pct_of_month,
       round(100.0 * (revenue_ex_gst - lag(revenue_ex_gst) OVER w)
                   / nullif(lag(revenue_ex_gst) OVER w, 0), 1)                      AS pct_change_vs_last_month
FROM monthly
WINDOW w AS (PARTITION BY channel ORDER BY month)
ORDER BY month, revenue_ex_gst DESC;
