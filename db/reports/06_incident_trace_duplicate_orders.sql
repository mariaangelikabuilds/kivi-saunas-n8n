-- INC-001: trace the duplicate web orders through the integration log.
-- For each web order id that produced more than one order, list every log line in time order,
-- with the gap since the previous line, so the slow CRM lookup and the retry stand out.
WITH dup_refs AS (
    SELECT external_ref
    FROM orders
    WHERE source_system = 'webshop'
    GROUP BY external_ref
    HAVING count(*) > 1
)
SELECT l.ref,
       l.created_at AT TIME ZONE 'Australia/Sydney'                     AS at_sydney,
       l.execution_id,
       l.step,
       l.level,
       l.message,
       round(extract(epoch FROM l.created_at - lag(l.created_at) OVER w)::numeric, 1) AS seconds_since_previous
FROM integration_log l
JOIN dup_refs d ON d.external_ref = l.ref
WINDOW w AS (PARTITION BY l.ref ORDER BY l.created_at)
ORDER BY l.ref, l.created_at;
