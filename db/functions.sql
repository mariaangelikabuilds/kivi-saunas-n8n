-- Database functions the n8n workflows call.
-- Keeping multi-table writes in one function means each one runs in a single transaction:
-- either the whole order (customer, header, lines, stock) is saved, or none of it is.

SET TIME ZONE 'Australia/Sydney';

-- Find a customer by email the way people actually type emails, or create one.
CREATE OR REPLACE FUNCTION kivi_find_or_create_customer(
    p_email text, p_name text, p_phone text, p_state text, p_type text DEFAULT 'retail', p_crm_id text DEFAULT NULL)
RETURNS TABLE (customer_id int, created boolean)
LANGUAGE plpgsql AS $$
DECLARE v_id int;
BEGIN
    SELECT c.id INTO v_id FROM customers c
    WHERE lower(trim(c.email)) = lower(trim(p_email))
    ORDER BY c.id LIMIT 1;
    IF v_id IS NOT NULL THEN
        UPDATE customers SET crm_contact_id = coalesce(crm_contact_id, p_crm_id) WHERE id = v_id;
        RETURN QUERY SELECT v_id, false;
        RETURN;
    END IF;
    INSERT INTO customers (email, full_name, phone, state, customer_type, crm_contact_id)
    VALUES (lower(trim(p_email)), p_name, p_phone, p_state, coalesce(p_type, 'retail'), p_crm_id)
    RETURNING id INTO v_id;
    RETURN QUERY SELECT v_id, true;
END $$;


-- Web shop order intake (workflow 01).
-- Returns status: created | duplicate | rejected.
-- Idempotent: the webshop order id is claimed in webhook_events inside the same transaction,
-- so a retried delivery of the same order can never create a second order.
CREATE OR REPLACE FUNCTION kivi_ingest_webshop_order(p jsonb)
RETURNS TABLE (status text, order_number text, order_id int, customer_id int, new_customer boolean, detail text)
LANGUAGE plpgsql AS $$
DECLARE
    v_ref        text := p->>'order_id';
    v_unknown    text;
    v_claimed    bigint;
    v_order_id   int;
    v_number     text;
    v_cust       int;
    v_new        boolean;
    v_sub        numeric;
BEGIN
    -- 1. every SKU must exist and be active
    SELECT string_agg(l->>'sku', ', ') INTO v_unknown
    FROM jsonb_array_elements(p->'lines') l
    LEFT JOIN products pr ON pr.sku = l->>'sku' AND pr.active
    WHERE pr.sku IS NULL;
    IF v_unknown IS NOT NULL THEN
        RETURN QUERY SELECT 'rejected', NULL::text, NULL::int, NULL::int, NULL::boolean, 'Unknown or inactive SKU: ' || v_unknown;
        RETURN;
    END IF;

    -- 2. claim the idempotency key; a second delivery of the same order stops here
    INSERT INTO webhook_events (source, idempotency_key, payload)
    VALUES ('webshop', v_ref, p)
    ON CONFLICT (source, idempotency_key) DO NOTHING
    RETURNING id INTO v_claimed;
    IF v_claimed IS NULL THEN
        RETURN QUERY
        SELECT 'duplicate', o.order_number, o.id, o.customer_id, false, 'Already received; no new order created'
        FROM orders o WHERE o.source_system = 'webshop' AND o.external_ref = v_ref
        ORDER BY o.id LIMIT 1;
        IF NOT FOUND THEN
            RETURN QUERY SELECT 'duplicate', NULL::text, NULL::int, NULL::int, false, 'Already received';
        END IF;
        RETURN;
    END IF;

    -- 3. customer
    SELECT c.customer_id, c.created INTO v_cust, v_new
    FROM kivi_find_or_create_customer(p#>>'{customer,email}', p#>>'{customer,name}',
                                      p#>>'{customer,phone}', p#>>'{customer,state}') c;

    -- 4. order header + lines (totals are recalculated here; the caller already checked them)
    SELECT round(sum((l->>'qty')::int * (l->>'unit_price')::numeric), 2) INTO v_sub
    FROM jsonb_array_elements(p->'lines') l;

    v_order_id := nextval(pg_get_serial_sequence('orders', 'id'));
    v_number   := 'KS-' || (100000 + v_order_id);
    INSERT INTO orders (id, order_number, channel, source_system, external_ref, customer_id, status,
                        order_date, subtotal, gst, total, delivery_postcode)
    VALUES (v_order_id, v_number, 'web', 'webshop', v_ref, v_cust, 'paid',
            coalesce((p->>'created_at')::timestamptz, now()), v_sub, round(v_sub * 0.10, 2), v_sub + round(v_sub * 0.10, 2),
            nullif(p#>>'{customer,postcode}', ''));

    INSERT INTO order_lines (order_id, sku, qty, unit_price, line_total)
    SELECT v_order_id, l->>'sku', (l->>'qty')::int, (l->>'unit_price')::numeric,
           round((l->>'qty')::int * (l->>'unit_price')::numeric, 2)
    FROM jsonb_array_elements(p->'lines') l;

    -- 5. reserve stock in the Nowra warehouse
    UPDATE stock_levels s SET reserved = s.reserved + x.qty
    FROM (SELECT l->>'sku' AS sku, sum((l->>'qty')::int) AS qty
          FROM jsonb_array_elements(p->'lines') l GROUP BY 1) x
    WHERE s.sku = x.sku AND s.warehouse = 'NOWRA';

    RETURN QUERY SELECT 'created', v_number, v_order_id, v_cust, v_new, NULL::text;
END $$;


-- Zoho CRM sales order upsert (workflow 02). Returns status: created | updated | unchanged | rejected.
CREATE OR REPLACE FUNCTION kivi_upsert_crm_order(p jsonb)
RETURNS TABLE (status text, order_number text, detail text)
LANGUAGE plpgsql AS $$
DECLARE
    v_ref       text := p->>'external_ref';
    v_unknown   text;
    v_existing  orders%ROWTYPE;
    v_cust      int;
    v_order_id  int;
    v_number    text;
    v_sub       numeric;
    v_warn      text;
BEGIN
    -- A CRM product with no Product_Code arrives as a null sku: name it instead of letting
    -- string_agg skip it (string_agg ignores nulls, which would wave the order through).
    SELECT string_agg(coalesce(l->>'sku', '(product with no code)'), ', ') INTO v_unknown
    FROM jsonb_array_elements(p->'lines') l
    LEFT JOIN products pr ON pr.sku = l->>'sku'
    WHERE pr.sku IS NULL;
    IF jsonb_array_length(coalesce(p->'lines', '[]'::jsonb)) = 0 THEN
        RETURN QUERY SELECT 'rejected', NULL::text, 'CRM sales order has no line items';
        RETURN;
    END IF;
    IF v_unknown IS NOT NULL THEN
        RETURN QUERY SELECT 'rejected', NULL::text, 'Unknown SKU in CRM: ' || v_unknown;
        RETURN;
    END IF;

    SELECT round(sum((l->>'qty')::numeric * (l->>'unit_price')::numeric), 2) INTO v_sub
    FROM jsonb_array_elements(p->'lines') l;
    IF abs(v_sub - (p->>'subtotal')::numeric) > 0.01 THEN
        v_warn := format('CRM subtotal %s but lines add up to %s; used the lines', p->>'subtotal', v_sub);
    END IF;

    SELECT * INTO v_existing FROM orders o WHERE o.source_system = 'zoho_crm' AND o.external_ref = v_ref;
    IF FOUND THEN
        IF v_existing.status = p->>'status' AND v_existing.subtotal = v_sub THEN
            RETURN QUERY SELECT 'unchanged', v_existing.order_number, v_warn;
            RETURN;
        END IF;
        UPDATE orders SET status = p->>'status', subtotal = v_sub, gst = round(v_sub * 0.10, 2),
                          total = v_sub + round(v_sub * 0.10, 2)
        WHERE id = v_existing.id;
        RETURN QUERY SELECT 'updated', v_existing.order_number, v_warn;
        RETURN;
    END IF;

    SELECT c.customer_id INTO v_cust
    FROM kivi_find_or_create_customer(p->>'email', p->>'customer_name', NULL, NULL,
                                      CASE WHEN p->>'channel' = 'trade' THEN 'trade' ELSE 'retail' END,
                                      p->>'crm_contact_id') c;

    v_order_id := nextval(pg_get_serial_sequence('orders', 'id'));
    v_number   := 'KS-' || (100000 + v_order_id);
    INSERT INTO orders (id, order_number, channel, source_system, external_ref, customer_id, status,
                        order_date, subtotal, gst, total)
    VALUES (v_order_id, v_number, p->>'channel', 'zoho_crm', v_ref, v_cust, p->>'status',
            (p->>'order_date')::timestamptz, v_sub, round(v_sub * 0.10, 2), v_sub + round(v_sub * 0.10, 2));

    INSERT INTO order_lines (order_id, sku, qty, unit_price, line_total)
    SELECT v_order_id, l->>'sku', (l->>'qty')::int, (l->>'unit_price')::numeric,
           round((l->>'qty')::int * (l->>'unit_price')::numeric, 2)
    FROM jsonb_array_elements(p->'lines') l;

    IF p->>'status' = 'fulfilled' THEN
        -- goods already left: record the movement and take it off stock
        INSERT INTO stock_movements (sku, warehouse, qty, reason, ref)
        SELECT l->>'sku', 'NOWRA', -(l->>'qty')::int, 'sale', v_number FROM jsonb_array_elements(p->'lines') l;
        UPDATE stock_levels s SET on_hand = s.on_hand - x.qty
        FROM (SELECT l->>'sku' AS sku, sum((l->>'qty')::int) AS qty FROM jsonb_array_elements(p->'lines') l GROUP BY 1) x
        WHERE s.sku = x.sku AND s.warehouse = 'NOWRA';
    ELSE
        UPDATE stock_levels s SET reserved = s.reserved + x.qty
        FROM (SELECT l->>'sku' AS sku, sum((l->>'qty')::int) AS qty FROM jsonb_array_elements(p->'lines') l GROUP BY 1) x
        WHERE s.sku = x.sku AND s.warehouse = 'NOWRA';
    END IF;

    RETURN QUERY SELECT 'created', v_number, v_warn;
END $$;


-- Orders that need an invoice in Zoho Books (workflow 03): paid or fulfilled, no live invoice.
CREATE OR REPLACE VIEW v_orders_to_invoice AS
SELECT o.id AS order_id, o.order_number, o.total, o.order_date,
       c.full_name AS customer_name, lower(trim(c.email)) AS customer_email,
       json_agg(json_build_object('name', l.sku, 'description', p.name,
                                  'rate', l.unit_price, 'quantity', l.qty) ORDER BY l.id) AS line_items
FROM orders o
JOIN customers c ON c.id = o.customer_id
JOIN order_lines l ON l.order_id = o.id
JOIN products p ON p.sku = l.sku
WHERE o.status IN ('paid', 'fulfilled')
  AND NOT EXISTS (SELECT 1 FROM invoices i WHERE i.order_id = o.id AND i.status <> 'void')
GROUP BY o.id, c.id;


-- Support ticket intake (workflow 05): store the ticket and link it to the order and customer.
CREATE OR REPLACE FUNCTION kivi_ingest_ticket(p jsonb)
RETURNS TABLE (status text, ticket_id int, order_number text, order_status text, customer_id int,
               invoice_status text, amount_outstanding numeric, open_tickets_for_customer bigint)
LANGUAGE plpgsql AS $$
DECLARE
    v_order   orders%ROWTYPE;
    v_cust    int;
    v_id      int;
BEGIN
    IF EXISTS (SELECT 1 FROM support_tickets t WHERE t.ticket_ref = p->>'ticket_ref') THEN
        RETURN QUERY SELECT 'duplicate', t.id, NULL::text, NULL::text, t.customer_id, NULL::text, NULL::numeric, NULL::bigint
                     FROM support_tickets t WHERE t.ticket_ref = p->>'ticket_ref';
        RETURN;
    END IF;

    IF p->>'order_number' IS NOT NULL THEN
        SELECT * INTO v_order FROM orders o WHERE o.order_number = p->>'order_number';
    END IF;
    SELECT c.id INTO v_cust FROM customers c
    WHERE lower(trim(c.email)) = lower(trim(p->>'customer_email')) ORDER BY c.id LIMIT 1;
    v_cust := coalesce(v_order.customer_id, v_cust);

    INSERT INTO support_tickets (ticket_ref, customer_email, subject, body, category, priority, order_id, customer_id)
    VALUES (p->>'ticket_ref', lower(trim(p->>'customer_email')), p->>'subject', p->>'body',
            p->>'category', p->>'priority', v_order.id, v_cust)
    RETURNING id INTO v_id;

    RETURN QUERY
    SELECT 'created', v_id, v_order.order_number, v_order.status, v_cust,
           (SELECT i.status FROM invoices i WHERE i.order_id = v_order.id AND i.status <> 'void' ORDER BY i.id DESC LIMIT 1),
           (SELECT i.total - coalesce((SELECT sum(pm.amount) FROM payments pm WHERE pm.invoice_id = i.id), 0)
              FROM invoices i WHERE i.order_id = v_order.id AND i.status <> 'void' ORDER BY i.id DESC LIMIT 1),
           (SELECT count(*) FROM support_tickets t WHERE t.customer_id = v_cust AND t.status = 'open');
END $$;


-- Reorder suggestions (workflow 04). Also in db/reports/reorder_suggestions.sql with comments.
CREATE OR REPLACE VIEW v_reorder_suggestions AS
WITH stock AS (
    SELECT sku, sum(on_hand) AS on_hand, sum(reserved) AS reserved
    FROM stock_levels GROUP BY sku
), velocity AS (           -- units sold per day over the last 30 days
    SELECT l.sku, sum(l.qty)::numeric / 30 AS per_day
    FROM order_lines l JOIN orders o ON o.id = l.order_id
    WHERE o.status <> 'cancelled' AND o.order_date >= now() - interval '30 days'
    GROUP BY l.sku
), on_order AS (           -- already ordered from the supplier, not yet received
    SELECT pl.sku, sum(pl.qty) AS qty
    FROM po_lines pl JOIN purchase_orders po ON po.id = pl.po_id
    WHERE po.status IN ('draft', 'sent')
    GROUP BY pl.sku
)
SELECT p.sku, p.name, s.id AS supplier_id, s.name AS supplier, s.email AS supplier_email, s.lead_time_days,
       st.on_hand, st.reserved, st.on_hand - st.reserved AS available,
       coalesce(oo.qty, 0) AS on_order,
       round(coalesce(v.per_day, 0), 2) AS sold_per_day,
       CASE WHEN coalesce(v.per_day, 0) = 0 THEN NULL
            ELSE round((st.on_hand - st.reserved) / v.per_day, 1) END AS days_of_cover,
       p.reorder_point,
       -- cover the supplier lead time at the current sales rate, plus the reorder point as safety stock
       greatest(p.reorder_qty,
                ceil(coalesce(v.per_day, 0) * s.lead_time_days + p.reorder_point
                     - (st.on_hand - st.reserved + coalesce(oo.qty, 0))))::int AS suggested_qty,
       p.unit_cost
FROM products p
JOIN suppliers s ON s.id = p.supplier_id
JOIN stock st ON st.sku = p.sku
LEFT JOIN velocity v ON v.sku = p.sku
LEFT JOIN on_order oo ON oo.sku = p.sku
WHERE p.active
  AND st.on_hand - st.reserved + coalesce(oo.qty, 0) <= p.reorder_point;


-- Create one draft PO per supplier from a list of suggestions (workflow 04). Drafts only:
-- a person reviews and sends them.
CREATE OR REPLACE FUNCTION kivi_create_draft_po(p jsonb)
RETURNS TABLE (po_number text, supplier text, line_count int, po_value numeric)
LANGUAGE plpgsql AS $$
DECLARE
    v_po_id int;
    v_number text;
BEGIN
    v_po_id := nextval(pg_get_serial_sequence('purchase_orders', 'id'));
    v_number := 'PO-' || (3000 + v_po_id);
    INSERT INTO purchase_orders (id, po_number, supplier_id, status, expected_at, created_by)
    SELECT v_po_id, v_number, (p->>'supplier_id')::int, 'draft',
           current_date + s.lead_time_days, 'n8n:04-low-stock'
    FROM suppliers s WHERE s.id = (p->>'supplier_id')::int;

    INSERT INTO po_lines (po_id, sku, qty, unit_cost)
    SELECT v_po_id, l->>'sku', (l->>'qty')::int, (l->>'unit_cost')::numeric
    FROM jsonb_array_elements(p->'lines') l;

    RETURN QUERY
    SELECT v_number, p->>'supplier', jsonb_array_length(p->'lines'),
           (SELECT sum(pl.qty * pl.unit_cost) FROM po_lines pl WHERE pl.po_id = v_po_id);
END $$;

-- ---------------------------------------------------------------------------------------
-- Workflow 08: record what the AI read, what the checks said, and draft a quote when it's safe.
-- Prices come from the products table here, never from the AI's answer.
-- ---------------------------------------------------------------------------------------
CREATE SEQUENCE IF NOT EXISTS quote_number_seq START 5001;

CREATE OR REPLACE FUNCTION kivi_record_ai_triage(p jsonb)
RETURNS TABLE (enquiry_ref text, outcome text, quote_number text, subtotal numeric, total numeric, reasons jsonb)
LANGUAGE plpgsql AS $$
DECLARE
    v_enquiry  enquiries%ROWTYPE;
    v_outcome  text := p->>'outcome';
    v_quote_id int;
    v_unknown  text;
BEGIN
    SELECT * INTO v_enquiry FROM enquiries WHERE id = (p->>'enquiry_id')::int FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'enquiry % not found', p->>'enquiry_id';
    END IF;

    INSERT INTO ai_runs (enquiry_id, prompt_version, model, latency_ms, input_tokens, output_tokens, stop_reason,
                         extracted, checks, ai_errors, business_flags, outcome)
    VALUES (v_enquiry.id, p->>'prompt_version', p->>'model', (p->>'latency_ms')::int, (p->>'input_tokens')::int,
            (p->>'output_tokens')::int, p->>'stop_reason', p->'extracted', coalesce(p->'checks', '[]'),
            coalesce((p->>'ai_errors')::int, 0), coalesce((p->>'business_flags')::int, 0), v_outcome);

    IF v_outcome = 'auto_quoted' THEN
        -- Belt and braces: the workflow already checked the SKUs, but the database decides.
        SELECT string_agg(l->>'sku', ', ') INTO v_unknown
        FROM jsonb_array_elements(p->'lines') l
        LEFT JOIN products pr ON pr.sku = l->>'sku' AND pr.active
        WHERE pr.sku IS NULL;
        IF v_unknown IS NOT NULL OR jsonb_array_length(coalesce(p->'lines', '[]')) = 0 THEN
            v_outcome := 'needs_review';
            p := jsonb_set(p, '{reasons}', coalesce(p->'reasons', '[]') ||
                 jsonb_build_array('Database refused the quote: unknown or no products ' || coalesce(v_unknown, '')));
        ELSE
            INSERT INTO quotes (quote_number, enquiry_id, customer_email, subtotal, gst, total, crm_lead_id)
            SELECT 'Q-' || nextval('quote_number_seq'), v_enquiry.id, v_enquiry.from_email, s.sub, round(s.sub * 0.10, 2),
                   s.sub + round(s.sub * 0.10, 2), nullif(p->>'crm_lead_id', '')
            FROM (SELECT sum(pr.unit_price * (l->>'qty')::int) AS sub
                  FROM jsonb_array_elements(p->'lines') l JOIN products pr ON pr.sku = l->>'sku') s
            ON CONFLICT (enquiry_id) DO NOTHING
            RETURNING id INTO v_quote_id;

            IF v_quote_id IS NOT NULL THEN
                INSERT INTO quote_lines (quote_id, sku, qty, unit_price, line_total)
                SELECT v_quote_id, pr.sku, (l->>'qty')::int, pr.unit_price, pr.unit_price * (l->>'qty')::int
                FROM jsonb_array_elements(p->'lines') l JOIN products pr ON pr.sku = l->>'sku';
            END IF;
        END IF;
    END IF;

    UPDATE enquiries SET status = v_outcome, review_reasons = coalesce(p->'reasons', '[]')
    WHERE id = v_enquiry.id;

    RETURN QUERY
    SELECT v_enquiry.enquiry_ref, v_outcome, q.quote_number, q.subtotal, q.total, coalesce(p->'reasons', '[]')
    FROM (SELECT 1) one LEFT JOIN quotes q ON q.enquiry_id = v_enquiry.id;
END;
$$;

-- =====================================================================================
-- Bank reconciliation (workflow 09)
-- =====================================================================================

-- What is still owed on an invoice: total, less payments recorded, less bank lines already
-- matched to it that are waiting to be recorded in Zoho Books.
CREATE OR REPLACE FUNCTION kivi_invoice_outstanding(p_invoice int) RETURNS numeric
LANGUAGE sql STABLE AS $$
    SELECT i.total
           - coalesce((SELECT sum(amount) FROM payments WHERE invoice_id = i.id), 0)
           - coalesce((SELECT sum(amount) FROM bank_matches WHERE invoice_id = i.id AND payment_id IS NULL), 0)
    FROM invoices i WHERE i.id = p_invoice;
$$;

-- Upper-case words only, so "Hughes," "HUGHES" and "L. Hughes" compare equal.
CREATE OR REPLACE FUNCTION kivi_words(p text) RETURNS text
LANGUAGE sql IMMUTABLE AS $$
    SELECT ' ' || trim(regexp_replace(upper(coalesce(p, '')), '[^A-Z0-9-]+', ' ', 'g')) || ' ';
$$;

-- Load parsed statement lines. The same line loaded twice (same hash) is skipped.
CREATE OR REPLACE FUNCTION kivi_load_bank_lines(p jsonb) RETURNS TABLE (loaded int, skipped int)
LANGUAGE plpgsql AS $$
DECLARE v_loaded int;
BEGIN
    INSERT INTO bank_transactions (line_hash, statement_date, description, amount, bank_ref)
    SELECT line_hash, statement_date, description, amount, nullif(bank_ref, '')
    FROM jsonb_to_recordset(p) AS x(line_hash text, statement_date date, description text, amount numeric, bank_ref text)
    ON CONFLICT (line_hash) DO NOTHING;
    GET DIAGNOSTICS v_loaded = ROW_COUNT;
    RETURN QUERY SELECT v_loaded, jsonb_array_length(p) - v_loaded;
END;
$$;

-- Match every unmatched bank line to the invoice(s) it pays, oldest line first.
-- Only a match that is certain is made; everything else goes to review with the reason:
--   1. the line names invoice or order numbers and pays exactly what they still owe
--      ("reference", or "reference_several_invoices" when one deposit pays several)
--   2. no reference, but exactly one open invoice owes this amount and the customer's
--      surname is in the description ("amount_and_name")
--   review: a named invoice that's already paid (customer paid twice), the right
--   reference with the wrong amount, an amount that fits several invoices, a likely match
--   with no reference or name, or nothing that fits.
-- Returns the matches still to be recorded in Zoho Books.
DROP FUNCTION IF EXISTS kivi_reconcile_bank();
CREATE FUNCTION kivi_reconcile_bank()
RETURNS TABLE (bank_txn_id int, statement_date text, payment_amount numeric, bank_ref text, description text,
               invoice_id int, books_invoice_id text, invoice_number text, amount_applied numeric, rule text)
LANGUAGE plpgsql AS $$
#variable_conflict use_column
DECLARE
    t        record;
    v_text   text;
    v_refs   int[];
    v_owed   numeric;
    v_names  text;
    v_open   int;
    v_cands  int[];
    v_review text;
BEGIN
    UPDATE bank_transactions SET status = 'ignored', review_reason = 'Money out, not a customer payment'
    WHERE status = 'unmatched' AND amount <= 0;

    FOR t IN SELECT * FROM bank_transactions WHERE status = 'unmatched' ORDER BY statement_date, id LOOP
        v_text := kivi_words(t.description || ' ' || coalesce(t.bank_ref, ''));
        v_review := NULL;

        -- invoices the line names, by invoice number or order number
        SELECT array_agg(DISTINCT i.id) INTO v_refs
        FROM invoices i JOIN orders o ON o.id = i.order_id
        WHERE i.status <> 'void'
          AND (position(' ' || upper(i.invoice_number) || ' ' IN v_text) > 0
               OR position(' ' || upper(o.order_number) || ' ' IN v_text) > 0);

        IF v_refs IS NOT NULL THEN
            SELECT sum(greatest(kivi_invoice_outstanding(i.id), 0)), string_agg(i.invoice_number, ', ' ORDER BY i.invoice_number),
                   count(*) FILTER (WHERE kivi_invoice_outstanding(i.id) > 0 AND i.books_invoice_id IS NOT NULL)
            INTO v_owed, v_names, v_open
            FROM invoices i WHERE i.id = ANY (v_refs);

            IF v_open = 0 THEN
                SELECT 'Names ' || v_names || ', which is already paid' ||
                       coalesce(' (bank line of ' || to_char(max(b.statement_date), 'DD/MM/YYYY') || ')', '') ||
                       ': the customer may have paid twice'
                INTO v_review
                FROM bank_matches m JOIN bank_transactions b ON b.id = m.bank_txn_id
                WHERE m.invoice_id = ANY (v_refs) AND b.id <> t.id;
            ELSIF v_open = cardinality(v_refs) AND v_owed = t.amount THEN
                INSERT INTO bank_matches (bank_txn_id, invoice_id, amount, rule)
                SELECT t.id, i.id, kivi_invoice_outstanding(i.id),
                       CASE WHEN cardinality(v_refs) = 1 THEN 'reference' ELSE 'reference_several_invoices' END
                FROM invoices i WHERE i.id = ANY (v_refs);
                UPDATE bank_transactions SET status = 'matched', review_reason = NULL WHERE id = t.id;
                CONTINUE;
            ELSE
                v_review := format('Names %s, but paid $%s and $%s is owed ($%s %s)',
                                   v_names, t.amount, v_owed, abs(t.amount - v_owed),
                                   CASE WHEN t.amount < v_owed THEN 'short' ELSE 'over' END);
            END IF;
        ELSE
            -- no reference: an open invoice for exactly this amount whose customer's surname is named
            SELECT array_agg(i.id) INTO v_cands
            FROM invoices i
            JOIN orders o ON o.id = i.order_id
            JOIN customers c ON c.id = o.customer_id
            WHERE i.status IN ('draft', 'sent') AND i.books_invoice_id IS NOT NULL
              AND kivi_invoice_outstanding(i.id) = t.amount
              AND position(' ' || (regexp_split_to_array(trim(upper(c.full_name)), '\s+'))[
                      cardinality(regexp_split_to_array(trim(upper(c.full_name)), '\s+'))] || ' ' IN v_text) > 0;

            IF cardinality(v_cands) = 1 THEN
                INSERT INTO bank_matches (bank_txn_id, invoice_id, amount, rule) VALUES (t.id, v_cands[1], t.amount, 'amount_and_name');
                UPDATE bank_transactions SET status = 'matched', review_reason = NULL WHERE id = t.id;
                CONTINUE;
            ELSIF cardinality(v_cands) > 1 THEN
                v_review := format('%s open invoices for $%s from customers with this name: pick the right one',
                                   cardinality(v_cands), t.amount);
            ELSE
                SELECT count(*), string_agg(i.invoice_number, ', ' ORDER BY i.invoice_number) INTO v_open, v_names
                FROM invoices i
                WHERE i.status IN ('draft', 'sent') AND i.books_invoice_id IS NOT NULL
                  AND kivi_invoice_outstanding(i.id) = t.amount;
                v_review := CASE
                    WHEN v_open = 1 THEN format('Probably %s (same amount), but there is no reference or customer name to confirm it', v_names)
                    WHEN v_open > 1 THEN format('%s open invoices for $%s (%s) and nothing to tell them apart', v_open, t.amount, v_names)
                    ELSE 'No open invoice matches this payment' END;
            END IF;
        END IF;

        UPDATE bank_transactions SET status = 'needs_review', review_reason = v_review WHERE id = t.id;
    END LOOP;

    RETURN QUERY
    SELECT b.id, to_char(b.statement_date, 'YYYY-MM-DD'), b.amount, b.bank_ref, b.description,
           i.id, i.books_invoice_id, i.invoice_number, m.amount, m.rule
    FROM bank_matches m
    JOIN bank_transactions b ON b.id = m.bank_txn_id
    JOIN invoices i ON i.id = m.invoice_id
    WHERE m.payment_id IS NULL
      AND b.status = 'matched'          -- a queued line belongs to the retry queue (workflow 12)
    ORDER BY b.statement_date, b.id, i.id;
END;
$$;

-- Save what Zoho Books said for each matched bank line (workflows 09, 12 and 13 all use it).
--   recorded: a payment row per invoice, linked to the Books payment, and the invoice marked
--             paid once nothing is owed. Safe to run twice for the same Books payment.
--   queued:   Books didn't answer (5xx, 429, timeout). The call goes to the retry queue and the
--             line waits as 'queued'; workflow 12 replays it.
--   anything else (refused, gave up): the match is undone and the line goes to review with
--             the reason, so it is never half-recorded.
DROP FUNCTION IF EXISTS kivi_record_bank_payments(jsonb);
CREATE FUNCTION kivi_record_bank_payments(p jsonb)
RETURNS TABLE (recorded int, refused int, queued int, amount_recorded numeric)
LANGUAGE plpgsql AS $$
DECLARE r jsonb; m record; v_id int; v_pay int; v_rec int := 0; v_ref int := 0; v_q int := 0; v_amt numeric := 0;
BEGIN
    FOR r IN SELECT * FROM jsonb_array_elements(p) LOOP
        v_id := (r->>'bank_txn_id')::int;
        IF r->>'outcome' = 'recorded' THEN
            FOR m IN SELECT * FROM bank_matches WHERE bank_txn_id = v_id AND payment_id IS NULL FOR UPDATE LOOP
                v_pay := NULL;
                INSERT INTO payments (invoice_id, amount, method, reference, paid_at, source, books_payment_id)
                VALUES (m.invoice_id, m.amount, 'bank_transfer', r->>'reference', (r->>'statement_date')::date,
                        'bank_recon', r->>'books_payment_id')
                ON CONFLICT (books_payment_id, invoice_id) WHERE books_payment_id IS NOT NULL DO NOTHING
                RETURNING id INTO v_pay;
                IF v_pay IS NULL THEN   -- already saved (e.g. Books' webhook got here first)
                    SELECT id INTO v_pay FROM payments
                    WHERE books_payment_id = r->>'books_payment_id' AND invoice_id = m.invoice_id;
                END IF;
                UPDATE bank_matches SET payment_id = v_pay, books_payment_id = r->>'books_payment_id' WHERE id = m.id;
            END LOOP;

            UPDATE invoices i SET status = CASE WHEN kivi_invoice_outstanding(i.id) <= 0 THEN 'paid' ELSE 'sent' END
            WHERE i.id IN (SELECT invoice_id FROM bank_matches WHERE bank_txn_id = v_id);
            UPDATE bank_transactions SET status = 'matched', review_reason = NULL WHERE id = v_id AND status = 'queued';
            v_rec := v_rec + 1;
            v_amt := v_amt + (r->>'amount')::numeric;
        ELSIF r->>'outcome' = 'queued' THEN
            -- Books' own webhook may already have told us this payment landed (workflow 13)
            IF NOT EXISTS (SELECT 1 FROM bank_matches WHERE bank_txn_id = v_id AND payment_id IS NULL) THEN
                v_rec := v_rec + 1;
                v_amt := v_amt + (r->>'amount')::numeric;
                CONTINUE;
            END IF;
            INSERT INTO retry_queue (kind, idempotency_key, payload, ref, attempts, next_attempt_at, last_status, last_error, history)
            VALUES ('books_payment', 'books_payment:bank_txn:' || v_id, r->'job', v_id::text, 1,
                    now() + kivi_retry_delay(1, (r->>'retry_after')::numeric),
                    (r->>'http_status')::int, r->>'error',
                    jsonb_build_array(jsonb_build_object('attempt', 1, 'at', now(), 'by', 'workflow 09',
                                                         'http_status', (r->>'http_status')::int, 'error', r->>'error')))
            ON CONFLICT (idempotency_key) DO UPDATE   -- a line that gave up before and was sent again
                SET status = 'pending', attempts = 1, payload = EXCLUDED.payload, next_attempt_at = EXCLUDED.next_attempt_at,
                    last_status = EXCLUDED.last_status, last_error = EXCLUDED.last_error,
                    history = retry_queue.history || EXCLUDED.history, finished_at = NULL, result = NULL
                WHERE retry_queue.status IN ('dead', 'cancelled');
            UPDATE bank_transactions
            SET status = 'queued', review_reason = 'Zoho Books didn''t answer (' || (r->>'error') || '); retrying automatically'
            WHERE id = v_id;
            v_q := v_q + 1;
        ELSE
            DELETE FROM bank_matches WHERE bank_txn_id = v_id AND payment_id IS NULL;
            UPDATE bank_transactions
            SET status = 'needs_review',
                review_reason = coalesce(r->>'review_reason', 'Zoho Books refused the payment: ' || (r->>'error'))
            WHERE id = v_id;
            v_ref := v_ref + 1;
        END IF;
    END LOOP;
    RETURN QUERY SELECT v_rec, v_ref, v_q, v_amt;
END;
$$;


-- =====================================================================================
-- Retry queue (workflow 12)
-- =====================================================================================
-- How long to wait before the next try: 60 s doubling each try, capped at 6 hours, with
-- +/-20% jitter so jobs that failed together don't all retry together. If the API sent
-- Retry-After and it is longer, that wins.
CREATE OR REPLACE FUNCTION kivi_retry_delay(p_attempts int, p_retry_after numeric DEFAULT NULL)
RETURNS interval LANGUAGE sql VOLATILE AS $$
    SELECT make_interval(secs => greatest(
             least(60 * power(2, greatest(p_attempts, 1) - 1), 21600) * (0.8 + random() * 0.4),
             coalesce(p_retry_after, 0)))::interval
$$;

-- Take up to p_limit jobs that are due. FOR UPDATE SKIP LOCKED means two workers running at
-- the same moment never take the same job. A job left 'running' for 10 minutes (the worker
-- died mid-call) is taken again; the replay checks Books first, so that can't pay twice.
CREATE OR REPLACE FUNCTION kivi_claim_retry_jobs(p_limit int DEFAULT 20)
RETURNS SETOF retry_queue LANGUAGE sql AS $$
    UPDATE retry_queue q SET status = 'running', locked_at = now()
    WHERE q.id IN (SELECT id FROM retry_queue
                   WHERE (status = 'pending' AND next_attempt_at <= now())
                      OR (status = 'running' AND locked_at < now() - interval '10 minutes')
                   ORDER BY next_attempt_at, id
                   LIMIT p_limit
                   FOR UPDATE SKIP LOCKED)
    RETURNING q.*
$$;

-- Save what workflow 12 found for each job: done (record the payment locally), retry (back
-- off and wait), or dead (4xx, a changed balance, or out of tries: the bank line goes to review).
CREATE OR REPLACE FUNCTION kivi_finish_retry_jobs(p jsonb)
RETURNS TABLE (done int, retrying int, dead int, dead_jobs jsonb)
LANGUAGE plpgsql AS $$
DECLARE r jsonb; j retry_queue; v_att int; v_entry jsonb; v_reason text;
        v_done int := 0; v_retry int := 0; v_dead int := 0; v_dead_jobs jsonb := '[]';
BEGIN
    FOR r IN SELECT * FROM jsonb_array_elements(p) LOOP
        SELECT * INTO j FROM retry_queue WHERE id = (r->>'job_id')::bigint FOR UPDATE;
        -- cancelled meanwhile (Books' webhook said the payment landed) or finished by another worker
        CONTINUE WHEN NOT FOUND OR j.status <> 'running';
        v_att := j.attempts + 1;
        v_entry := jsonb_strip_nulls(jsonb_build_object('attempt', v_att, 'at', now(), 'by', 'workflow 12',
                     'outcome', r->>'outcome', 'http_status', (r->>'http_status')::int, 'error', r->>'error', 'note', r->>'note'));

        IF r->>'outcome' = 'done' THEN
            UPDATE retry_queue SET status = 'done', attempts = v_att, locked_at = NULL, finished_at = now(),
                   last_status = (r->>'http_status')::int, result = r, history = history || v_entry
            WHERE id = j.id;
            PERFORM kivi_record_bank_payments(jsonb_build_array(jsonb_build_object(
                'bank_txn_id', j.payload->'bank_txn_id', 'outcome', 'recorded', 'books_payment_id', r->>'books_payment_id',
                'reference', j.payload->>'reference', 'statement_date', j.payload->>'statement_date', 'amount', j.payload->'amount')));
            v_done := v_done + 1;
        ELSIF r->>'outcome' = 'retry' AND v_att < j.max_attempts THEN
            UPDATE retry_queue SET status = 'pending', attempts = v_att, locked_at = NULL,
                   next_attempt_at = now() + kivi_retry_delay(v_att, (r->>'retry_after')::numeric),
                   last_status = (r->>'http_status')::int, last_error = r->>'error', history = history || v_entry
            WHERE id = j.id;
            v_retry := v_retry + 1;
        ELSE
            v_reason := CASE WHEN r->>'outcome' = 'retry'
                             THEN format('Zoho Books payment gave up after %s tries (last: %s)', v_att, r->>'error')
                             ELSE 'Zoho Books payment could not be retried: ' || (r->>'error') END;
            UPDATE retry_queue SET status = 'dead', attempts = v_att, locked_at = NULL, finished_at = now(),
                   last_status = (r->>'http_status')::int, last_error = r->>'error', history = history || v_entry
            WHERE id = j.id;
            PERFORM kivi_record_bank_payments(jsonb_build_array(jsonb_build_object(
                'bank_txn_id', j.payload->'bank_txn_id', 'outcome', 'dead', 'review_reason', v_reason)));
            v_dead := v_dead + 1;
            v_dead_jobs := v_dead_jobs || jsonb_build_object('job_id', j.id, 'bank_txn_id', j.payload->'bank_txn_id',
                                                             'reference', j.payload->>'reference', 'amount', j.payload->'amount',
                                                             'attempts', v_att, 'reason', v_reason);
        END IF;
    END LOOP;
    RETURN QUERY SELECT v_done, v_retry, v_dead, v_dead_jobs;
END;
$$;

-- =====================================================================================
-- Zoho Books sync back (workflow 13)
-- =====================================================================================
-- Apply one Books webhook event about a customer payment. Returns what it did, plus the
-- invoices it touched so workflow 13 can compare their balance with Books.
--   * each event is applied once (webhook_events), so a redelivered webhook changes nothing
--   * our own payments (reference KIVI-BANK-<line>) are linked, not added again; if the retry
--     queue is still trying to make that payment, the job is cancelled: Books already has it
--   * a payment someone entered in Books is added locally (source 'books_sync')
--   * a delete removes only payments that came from Books; deleting one our bank
--     reconciliation made sends the bank line to review instead of quietly undoing it
--   * "deleted" arriving before "created" leaves a tombstone, so the late "created" is ignored
CREATE OR REPLACE FUNCTION kivi_apply_books_payment_event(e jsonb)
RETURNS jsonb LANGUAGE plpgsql AS $$
DECLARE
    pay      jsonb := e->'data'->'payment';
    v_pid    text := e->'data'->'payment'->>'payment_id';
    v_type   text := e->>'event_type';
    v_line   int;
    v_bank   bank_transactions;
    v_job    retry_queue;
    v_inv    invoices;
    a        jsonb;
    v_method text;
    v_ids    int[] := '{}';
    v_n      int := 0;
    v_unknown text[] := '{}';
    v_out    jsonb;
BEGIN
    IF v_pid IS NULL OR e->>'event_id' IS NULL
       OR v_type NOT IN ('customer_payment.created', 'customer_payment.deleted') THEN
        RETURN jsonb_build_object('outcome', 'invalid', 'detail', 'need event_id, a customer_payment event_type and data.payment.payment_id');
    END IF;
    INSERT INTO webhook_events (source, idempotency_key, payload) VALUES ('zoho_books', e->>'event_id', e)
    ON CONFLICT (source, idempotency_key) DO NOTHING;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('outcome', 'duplicate', 'detail', 'this event was already applied', 'books_payment_id', v_pid);
    END IF;
    -- one event at a time per payment, so "created" and "deleted" racing each other stay in order
    PERFORM pg_advisory_xact_lock(hashtext('books_payment:' || v_pid));

    IF v_type = 'customer_payment.created' THEN
        IF EXISTS (SELECT 1 FROM books_deleted_payments WHERE books_payment_id = v_pid) THEN
            RETURN jsonb_build_object('outcome', 'ignored_deleted', 'books_payment_id', v_pid,
                                      'detail', 'Books already told us this payment was deleted');
        END IF;
        IF EXISTS (SELECT 1 FROM payments WHERE books_payment_id = v_pid)
           OR EXISTS (SELECT 1 FROM bank_matches WHERE books_payment_id = v_pid) THEN
            RETURN jsonb_build_object('outcome', 'already_known', 'books_payment_id', v_pid);
        END IF;

        -- one of ours: workflows 09/12 put KIVI-BANK-<bank line id> in the reference
        v_line := substring(pay->>'reference_number' FROM '^KIVI-BANK-(\d+)$')::int;
        IF v_line IS NOT NULL THEN
            SELECT * INTO v_bank FROM bank_transactions WHERE id = v_line;
            IF FOUND AND v_bank.amount = (pay->>'amount')::numeric
               AND EXISTS (SELECT 1 FROM bank_matches WHERE bank_txn_id = v_line AND payment_id IS NULL) THEN
                SELECT * INTO v_job FROM retry_queue
                WHERE kind = 'books_payment' AND ref = v_line::text AND status IN ('pending', 'running') FOR UPDATE;
                PERFORM kivi_record_bank_payments(jsonb_build_array(jsonb_build_object(
                    'bank_txn_id', v_line, 'outcome', 'recorded', 'books_payment_id', v_pid,
                    'reference', pay->>'reference_number', 'statement_date', v_bank.statement_date, 'amount', v_bank.amount)));
                IF v_job.id IS NOT NULL THEN
                    UPDATE retry_queue
                    SET status = 'cancelled', locked_at = NULL, finished_at = now(),
                        result = jsonb_build_object('books_payment_id', v_pid,
                                                    'note', 'Zoho Books reported the payment, so an earlier try had landed'),
                        history = history || jsonb_build_object('at', now(), 'by', 'workflow 13', 'outcome', 'cancelled',
                                                                'note', 'Books webhook: payment ' || v_pid || ' exists')
                    WHERE id = v_job.id;
                END IF;
                RETURN jsonb_build_object('outcome', CASE WHEN v_job.id IS NULL THEN 'linked' ELSE 'linked_queued_job' END,
                                          'books_payment_id', v_pid, 'bank_txn_id', v_line, 'job_id', v_job.id,
                                          'invoices', (SELECT jsonb_agg(jsonb_build_object('invoice_id', i.id, 'invoice_number', i.invoice_number,
                                                          'books_invoice_id', i.books_invoice_id, 'local_balance', kivi_invoice_outstanding(i.id)))
                                                       FROM invoices i JOIN bank_matches m ON m.invoice_id = i.id WHERE m.bank_txn_id = v_line));
            END IF;
            -- a KIVI-BANK reference we can't match: treat it as entered by hand, and say so
        END IF;

        -- entered in Books by a person
        v_method := CASE lower(replace(coalesce(pay->>'payment_mode', ''), ' ', ''))
                        WHEN 'banktransfer' THEN 'bank_transfer' WHEN 'creditcard' THEN 'card' ELSE 'other' END;
        FOR a IN SELECT * FROM jsonb_array_elements(coalesce(pay->'invoices', '[]'::jsonb)) LOOP
            SELECT * INTO v_inv FROM invoices WHERE books_invoice_id = a->>'invoice_id';
            IF NOT FOUND THEN
                v_unknown := v_unknown || (a->>'invoice_id');
                CONTINUE;
            END IF;
            INSERT INTO payments (invoice_id, amount, method, reference, paid_at, source, books_payment_id)
            VALUES (v_inv.id, (a->>'amount_applied')::numeric, v_method, pay->>'reference_number',
                    coalesce((pay->>'date')::date, now()), 'books_sync', v_pid)
            ON CONFLICT (books_payment_id, invoice_id) WHERE books_payment_id IS NOT NULL DO NOTHING;
            v_ids := v_ids || v_inv.id;
            v_n := v_n + 1;
        END LOOP;
        UPDATE invoices i SET status = CASE WHEN kivi_invoice_outstanding(i.id) <= 0 THEN 'paid' ELSE 'sent' END
        WHERE i.id = ANY (v_ids) AND i.status <> 'void';
        IF cardinality(v_unknown) > 0 THEN
            INSERT INTO dq_issues (check_name, entity, entity_id, severity, detail)
            VALUES ('books_payment_unknown_invoice', 'books_payment', v_pid, 'medium',
                    format('Zoho Books payment %s (ref %s) is applied to invoice(s) we don''t have: %s',
                           v_pid, coalesce(pay->>'reference_number', 'none'), array_to_string(v_unknown, ', ')))
            ON CONFLICT (check_name, entity, entity_id) DO UPDATE SET last_seen = now(), detail = EXCLUDED.detail, resolved_at = NULL;
        END IF;
        v_out := jsonb_build_object('outcome', CASE WHEN v_n = 0 THEN 'no_local_invoice' ELSE 'recorded' END,
                                    'books_payment_id', v_pid, 'payments_added', v_n, 'unknown_invoices', to_jsonb(v_unknown),
                                    'kivi_reference_unmatched', v_line IS NOT NULL);
    ELSE
        INSERT INTO books_deleted_payments (books_payment_id, event_id) VALUES (v_pid, e->>'event_id') ON CONFLICT DO NOTHING;
        IF EXISTS (SELECT 1 FROM payments WHERE books_payment_id = v_pid AND source <> 'books_sync') THEN
            UPDATE bank_transactions
            SET status = 'needs_review',
                review_reason = 'Its payment (' || v_pid || ') was deleted in Zoho Books: record it again there or explain why'
            WHERE id IN (SELECT bank_txn_id FROM bank_matches WHERE books_payment_id = v_pid);
            INSERT INTO dq_issues (check_name, entity, entity_id, severity, detail)
            VALUES ('books_payment_deleted', 'books_payment', v_pid, 'high',
                    'A payment our bank reconciliation recorded was deleted in Zoho Books; our records still have it')
            ON CONFLICT (check_name, entity, entity_id) DO UPDATE SET last_seen = now(), resolved_at = NULL;
            RETURN jsonb_build_object('outcome', 'needs_review', 'books_payment_id', v_pid,
                                      'detail', 'deleted in Books but it came from our bank reconciliation');
        END IF;
        WITH gone AS (DELETE FROM payments WHERE books_payment_id = v_pid AND source = 'books_sync' RETURNING invoice_id)
        SELECT coalesce(array_agg(invoice_id), '{}'), count(*) INTO v_ids, v_n FROM gone;
        UPDATE invoices i SET status = CASE WHEN kivi_invoice_outstanding(i.id) <= 0 THEN 'paid' ELSE 'sent' END
        WHERE i.id = ANY (v_ids) AND i.status <> 'void';
        v_out := jsonb_build_object('outcome', CASE WHEN v_n = 0 THEN 'tombstoned' ELSE 'removed' END,
                                    'books_payment_id', v_pid, 'payments_removed', v_n);
    END IF;

    RETURN v_out || jsonb_build_object('invoices', coalesce((
        SELECT jsonb_agg(jsonb_build_object('invoice_id', i.id, 'invoice_number', i.invoice_number,
                                            'books_invoice_id', i.books_invoice_id, 'local_balance', kivi_invoice_outstanding(i.id)))
        FROM invoices i WHERE i.id = ANY (v_ids)), '[]'::jsonb));
END;
$$;
