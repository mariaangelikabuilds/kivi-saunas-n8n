-- Read-only reporting views for "Ask the database" (workflow 11).
--
-- The AI writes SQL against these views only. Three layers keep that safe:
--   1. workflow 11 checks the SQL before running it (one SELECT, allowed views and functions only)
--   2. it runs as kivi_reader, a login that can only read these views, in read-only
--      transactions, with a statement timeout
--   3. analytics.run_readonly() refuses to run on any connection that is not read-only,
--      estimates the cost with EXPLAIN first, and caps the rows returned
-- The views leave out names, email addresses, phone numbers and free-text messages, so a
-- question can't pull customer details out, however it is worded.

CREATE SCHEMA analytics;
COMMENT ON SCHEMA analytics IS 'Read-only reporting views with no personal details. The only schema the AI may query.';

CREATE VIEW analytics.orders AS
SELECT o.id                                              AS order_id,
       o.order_number,
       o.channel,
       o.status,
       o.order_date,
       (o.order_date AT TIME ZONE 'Australia/Sydney')::date AS order_day,
       c.state                                           AS customer_state,
       c.customer_type,
       o.subtotal                                        AS subtotal_ex_gst,
       o.gst,
       o.total                                           AS total_inc_gst
FROM orders o
JOIN customers c ON c.id = o.customer_id;
COMMENT ON VIEW analytics.orders IS 'One row per order. Revenue questions should leave out status = cancelled. order_day is the Sydney date.';
COMMENT ON COLUMN analytics.orders.channel IS 'web, showroom, phone or trade';
COMMENT ON COLUMN analytics.orders.status IS 'pending, paid, fulfilled or cancelled';
COMMENT ON COLUMN analytics.orders.customer_state IS 'Australian state of the customer (NSW, VIC, QLD, ...); can be null';
COMMENT ON COLUMN analytics.orders.customer_type IS 'retail or trade';
COMMENT ON COLUMN analytics.orders.subtotal_ex_gst IS 'AUD, before GST: use this for revenue';

CREATE VIEW analytics.order_lines AS
SELECT ol.order_id, ol.sku, ol.qty, ol.unit_price AS unit_price_ex_gst, ol.line_total AS line_total_ex_gst
FROM order_lines ol;
COMMENT ON VIEW analytics.order_lines IS 'One row per product on an order. Join to analytics.orders on order_id and to analytics.products on sku.';

CREATE VIEW analytics.products AS
SELECT p.sku, p.name, p.category, p.unit_cost AS unit_cost_ex_gst, p.unit_price AS list_price_ex_gst,
       p.reorder_point, p.reorder_qty, p.active, s.name AS supplier, s.country AS supplier_country,
       s.lead_time_days AS supplier_lead_time_days
FROM products p
JOIN suppliers s ON s.id = p.supplier_id;
COMMENT ON VIEW analytics.products IS 'The catalogue. category is sauna, heater or accessory.';

CREATE VIEW analytics.stock AS
SELECT sl.sku, sl.warehouse, sl.on_hand, sl.reserved, sl.on_hand - sl.reserved AS available
FROM stock_levels sl;
COMMENT ON VIEW analytics.stock IS 'Stock per product per warehouse (NOWRA or SYDNEY_SHOWROOM). Compare available with analytics.products.reorder_point.';

CREATE VIEW analytics.invoices AS
SELECT i.id AS invoice_id, i.order_id, i.invoice_number, i.status, i.issued_at,
       (i.issued_at AT TIME ZONE 'Australia/Sydney')::date AS issued_day,
       i.total AS total_inc_gst,
       coalesce(p.paid, 0)           AS paid,
       i.total - coalesce(p.paid, 0) AS balance_due
FROM invoices i
LEFT JOIN (SELECT invoice_id, sum(amount) AS paid FROM payments GROUP BY invoice_id) p ON p.invoice_id = i.id;
COMMENT ON VIEW analytics.invoices IS 'One row per invoice with what has been paid. Unpaid money is balance_due > 0 on invoices that are not void or draft.';

CREATE VIEW analytics.support_tickets AS
SELECT t.id AS ticket_id, t.category, t.priority, t.status, t.order_id, t.created_at,
       (t.created_at AT TIME ZONE 'Australia/Sydney')::date AS created_day
FROM support_tickets t;
COMMENT ON VIEW analytics.support_tickets IS 'Support tickets without the customer''s email or message. category: delivery, warranty, installation, billing or general.';

-- Runs one query the AI wrote, as the caller (kivi_reader), and returns the rows as JSON.
-- Never raises: every failure comes back as {"ok": false, "stage": ..., "error": ...} so
-- workflow 11 can show the AI the error and let it try once more.
CREATE FUNCTION analytics.run_readonly(p_sql text, p_max_cost numeric, p_max_rows int)
RETURNS jsonb
LANGUAGE plpgsql
AS $$
DECLARE
    v_plan    json;
    v_cost    numeric;
    v_rows    json;
    v_n       int;
    v_started timestamptz := clock_timestamp();
BEGIN
    IF current_setting('transaction_read_only') <> 'on' THEN
        RETURN jsonb_build_object('ok', false, 'stage', 'guard',
            'error', 'refusing to run: this connection is not read-only (use the kivi_reader login)');
    END IF;

    BEGIN
        EXECUTE 'EXPLAIN (FORMAT JSON) ' || p_sql INTO v_plan;
    EXCEPTION
        WHEN query_canceled THEN
            RETURN jsonb_build_object('ok', false, 'stage', 'timeout', 'error', 'planning the query took too long');
        WHEN OTHERS THEN
            RETURN jsonb_build_object('ok', false, 'stage', 'plan', 'error', SQLERRM, 'sqlstate', SQLSTATE);
    END;

    v_cost := (v_plan -> 0 -> 'Plan' ->> 'Total Cost')::numeric;
    IF v_cost > p_max_cost THEN
        RETURN jsonb_build_object('ok', false, 'stage', 'cost', 'cost', round(v_cost),
            'error', format('the database estimates this query at %s cost units and the limit is %s', round(v_cost), p_max_cost));
    END IF;

    BEGIN
        EXECUTE format('SELECT coalesce(json_agg(t), ''[]''::json), count(*) FROM (SELECT * FROM (%s) AS answer LIMIT %s) t',
                       p_sql, p_max_rows + 1)
           INTO v_rows, v_n;
    EXCEPTION
        WHEN query_canceled THEN
            RETURN jsonb_build_object('ok', false, 'stage', 'timeout', 'cost', round(v_cost),
                'error', format('the query was stopped after %s (statement_timeout)', current_setting('statement_timeout')));
        WHEN OTHERS THEN
            RETURN jsonb_build_object('ok', false, 'stage', 'run', 'cost', round(v_cost), 'error', SQLERRM, 'sqlstate', SQLSTATE);
    END;

    RETURN jsonb_build_object('ok', true, 'cost', round(v_cost), 'rows', v_rows,
        'row_count', least(v_n, p_max_rows), 'truncated', v_n > p_max_rows,
        'ms', round(extract(epoch FROM clock_timestamp() - v_started) * 1000));
END;
$$;
REVOKE ALL ON FUNCTION analytics.run_readonly(text, numeric, int) FROM PUBLIC;

-- The login workflow 11 runs the AI's SQL with. It can read the views above and nothing else.
CREATE ROLE kivi_reader LOGIN PASSWORD 'kivi_reader_local_only';
ALTER ROLE kivi_reader SET default_transaction_read_only = on;
ALTER ROLE kivi_reader SET statement_timeout = '4s';
ALTER ROLE kivi_reader SET search_path = analytics;
ALTER ROLE kivi_reader SET TIME ZONE 'Australia/Sydney';
ALTER ROLE kivi_reader CONNECTION LIMIT 5;
REVOKE ALL ON SCHEMA public FROM PUBLIC;                -- no reading the raw tables or calling their functions
REVOKE CONNECT ON DATABASE n8n FROM PUBLIC;             -- and nothing in n8n's own database
GRANT USAGE ON SCHEMA analytics TO kivi_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA analytics TO kivi_reader;
GRANT EXECUTE ON FUNCTION analytics.run_readonly(text, numeric, int) TO kivi_reader;
