-- Purchase order approvals (workflow 14) and delivery planning (workflow 15).
-- Loaded after seed.sql and functions.sql. Fictional demo data only.

SET TIME ZONE 'Australia/Sydney';

-- =====================================================================================
-- Working hours
-- =====================================================================================
-- NSW public holidays: no approvals counted, no truck runs, no freight pickups.
CREATE TABLE public_holidays (day date PRIMARY KEY, name text NOT NULL);
INSERT INTO public_holidays VALUES
  ('2026-12-25', 'Christmas Day'), ('2026-12-28', 'Boxing Day (observed)'), ('2027-01-01', 'New Year''s Day'),
  ('2027-01-26', 'Australia Day'), ('2027-03-26', 'Good Friday'), ('2027-03-29', 'Easter Monday'),
  ('2027-04-26', 'Anzac Day (observed)'), ('2027-06-14', 'King''s Birthday');

CREATE OR REPLACE FUNCTION kivi_is_workday(p_day date) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT extract(isodow FROM p_day) < 6 AND NOT EXISTS (SELECT 1 FROM public_holidays h WHERE h.day = p_day)
$$;

-- Hours between two moments that fall inside 9:00 to 17:00 Sydney time on working days.
CREATE OR REPLACE FUNCTION kivi_business_hours(p_from timestamptz, p_to timestamptz) RETURNS numeric
LANGUAGE sql STABLE AS $$
    SELECT round(coalesce(sum(greatest(0, extract(epoch FROM
             least(p_to, (g.d::date + time '17:00') AT TIME ZONE 'Australia/Sydney')
           - greatest(p_from, (g.d::date + time '09:00') AT TIME ZONE 'Australia/Sydney')) / 3600)), 0)::numeric, 2)
    FROM generate_series((p_from AT TIME ZONE 'Australia/Sydney')::date,
                         (p_to AT TIME ZONE 'Australia/Sydney')::date, interval '1 day') g(d)
    WHERE p_to > p_from AND kivi_is_workday(g.d::date)
$$;


-- =====================================================================================
-- Purchase order approvals (workflow 14)
-- =====================================================================================
-- Who can approve. Each role has one primary approver and a backup who gets the request
-- when the primary hasn't answered in a working day, or when the primary created the PO.
CREATE TABLE approvers (
    id              serial PRIMARY KEY,
    name            text NOT NULL UNIQUE,
    role            text NOT NULL CHECK (role IN ('ops_manager', 'finance')),
    chat_handle     text NOT NULL,
    is_primary      boolean NOT NULL DEFAULT false,
    active          boolean NOT NULL DEFAULT true
);
CREATE UNIQUE INDEX approvers_one_primary_idx ON approvers (role) WHERE is_primary AND active;

INSERT INTO approvers (name, role, chat_handle, is_primary) VALUES
  ('Priya Shah',    'ops_manager', '@priya',  true),
  ('Tom Becker',    'ops_manager', '@tom',    false),
  ('Mei Lin',       'finance',     '@mei',    true),
  ('Daniel Okafor', 'finance',     '@daniel', false);

-- One row per approval asked for. A "round" is one version of the PO: if its lines change,
-- the open round is superseded and a new one starts, so nobody approves something they didn't see.
CREATE TABLE po_approvals (
    id              serial PRIMARY KEY,
    po_id           int  NOT NULL REFERENCES purchase_orders(id),
    round           int  NOT NULL,
    role            text NOT NULL CHECK (role IN ('auto', 'ops_manager', 'finance')),
    approver_id     int  REFERENCES approvers(id),       -- null when no approval was needed
    status          text NOT NULL CHECK (status IN ('pending', 'approved', 'rejected', 'expired', 'superseded')),
    token_hash      text UNIQUE,                         -- sha256 of the one-time link; the link itself is never stored
    po_hash         text NOT NULL,                       -- what the PO looked like when we asked
    po_total        numeric(12,2) NOT NULL,              -- ex GST
    requested_at    timestamptz NOT NULL DEFAULT now(),
    reminded_at     timestamptz,
    escalated_at    timestamptz,                         -- set on the primary's row when the backup was asked
    decided_at      timestamptz,
    decided_by      text,
    comment         text
);
CREATE INDEX po_approvals_open_idx ON po_approvals (po_id, round) WHERE status = 'pending';

-- Fingerprint of a PO: supplier and every line. Any change gives a different hash.
CREATE OR REPLACE FUNCTION kivi_po_hash(p_po int) RETURNS text LANGUAGE sql STABLE AS $$
    SELECT md5(po.supplier_id || '|' || coalesce(string_agg(l.sku || ':' || l.qty || ':' || l.unit_cost, ',' ORDER BY l.sku, l.id), ''))
    FROM purchase_orders po LEFT JOIN po_lines l ON l.po_id = po.id
    WHERE po.id = p_po GROUP BY po.supplier_id
$$;

CREATE OR REPLACE FUNCTION kivi_po_total(p_po int) RETURNS numeric LANGUAGE sql STABLE AS $$
    SELECT coalesce(round(sum(qty * unit_cost), 2), 0) FROM po_lines WHERE po_id = p_po
$$;

-- The approval rule, in one place. Ex GST: under $5,000 needs nobody, up to $20,000 the
-- ops manager, above that the ops manager and finance.
CREATE OR REPLACE FUNCTION kivi_po_required_roles(p_total numeric) RETURNS text[] LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE WHEN p_total < 5000 THEN ARRAY[]::text[]
                WHEN p_total <= 20000 THEN ARRAY['ops_manager']
                ELSE ARRAY['ops_manager', 'finance'] END
$$;

-- A fresh one-time token: 64 hex characters from two random UUIDs (gen_random_uuid uses a
-- strong random source). Only its sha256 goes in the table.
CREATE OR REPLACE FUNCTION kivi_new_token() RETURNS text LANGUAGE sql VOLATILE AS $$
    SELECT replace(gen_random_uuid()::text, '-', '') || replace(gen_random_uuid()::text, '-', '')
$$;
CREATE OR REPLACE FUNCTION kivi_token_hash(p_token text) RETURNS text LANGUAGE sql IMMUTABLE AS $$
    SELECT encode(sha256(convert_to(p_token, 'UTF8')), 'hex')
$$;

-- Who gets asked for a role on this PO: the primary, unless the primary created the PO
-- (nobody approves their own purchase) or is excluded; then an active backup.
CREATE OR REPLACE FUNCTION kivi_pick_approver(p_role text, p_po int, p_exclude int[] DEFAULT '{}')
RETURNS int LANGUAGE sql STABLE AS $$
    SELECT a.id FROM approvers a, purchase_orders po
    WHERE po.id = p_po AND a.role = p_role AND a.active
      AND a.name <> po.created_by AND NOT (a.id = ANY (p_exclude))
    ORDER BY a.is_primary DESC, a.id LIMIT 1
$$;

-- Starts approval rounds for draft POs that don't have a current one.
-- p_rerequest: a PO number whose expired or rejected round should be asked again.
-- Returns one row per message to send (with the plain token, which exists only here),
-- and one row per PO that needed no approval.
CREATE OR REPLACE FUNCTION kivi_po_request_approvals(p_now timestamptz DEFAULT now(), p_rerequest text DEFAULT NULL)
RETURNS TABLE (kind text, po_number text, supplier text, po_total numeric, role text, approver text,
               chat_handle text, token text, lines text)
LANGUAGE plpgsql AS $$
DECLARE
    po        record;
    v_hash    text;
    v_total   numeric;
    v_round   int;
    v_roles   text[];
    v_role    text;
    v_appr    int;
    v_token   text;
BEGIN
    FOR po IN
        SELECT p.* FROM purchase_orders p
        WHERE p.status = 'draft' AND p.approved_at IS NULL AND EXISTS (SELECT 1 FROM po_lines l WHERE l.po_id = p.id)
        ORDER BY p.id FOR UPDATE OF p
    LOOP
        v_hash := kivi_po_hash(po.id);
        -- the PO changed since we asked: the open round no longer applies
        UPDATE po_approvals a SET status = 'superseded', decided_at = p_now, comment = 'PO changed after the request'
        WHERE a.po_id = po.id AND a.status = 'pending' AND a.po_hash <> v_hash;
        -- already asked about this version? (pending, or answered, or timed out: those wait for a person)
        CONTINUE WHEN EXISTS (
            SELECT 1 FROM po_approvals a WHERE a.po_id = po.id AND a.po_hash = v_hash
              AND (a.status IN ('pending', 'approved')
                   OR (a.status IN ('expired', 'rejected') AND po.po_number IS DISTINCT FROM p_rerequest)));

        v_total := kivi_po_total(po.id);
        v_roles := kivi_po_required_roles(v_total);
        SELECT coalesce(max(a.round), 0) + 1 INTO v_round FROM po_approvals a WHERE a.po_id = po.id;

        IF cardinality(v_roles) = 0 THEN
            INSERT INTO po_approvals (po_id, round, role, status, po_hash, po_total, requested_at, decided_at, decided_by, comment)
            VALUES (po.id, v_round, 'auto', 'approved', v_hash, v_total, p_now, p_now, 'rule', 'under $5,000 ex GST');
            UPDATE purchase_orders SET approved_at = p_now WHERE id = po.id;
            RETURN QUERY SELECT 'auto_approved', po.po_number, s.name, v_total, NULL::text, NULL::text, NULL::text, NULL::text,
                                (SELECT string_agg(l.qty || ' x ' || l.sku, ', ' ORDER BY l.sku) FROM po_lines l WHERE l.po_id = po.id)
                         FROM suppliers s WHERE s.id = po.supplier_id;
            CONTINUE;
        END IF;

        FOREACH v_role IN ARRAY v_roles LOOP
            v_appr := kivi_pick_approver(v_role, po.id);
            IF v_appr IS NULL THEN
                RAISE EXCEPTION 'No one can approve % for %: add an active approver who did not create it', v_role, po.po_number;
            END IF;
            v_token := kivi_new_token();
            INSERT INTO po_approvals (po_id, round, role, approver_id, status, token_hash, po_hash, po_total, requested_at)
            VALUES (po.id, v_round, v_role, v_appr, 'pending', kivi_token_hash(v_token), v_hash, v_total, p_now);
            RETURN QUERY SELECT 'request', po.po_number, s.name, v_total, v_role, ap.name, ap.chat_handle, v_token,
                                (SELECT string_agg(l.qty || ' x ' || l.sku, ', ' ORDER BY l.sku) FROM po_lines l WHERE l.po_id = po.id)
                         FROM suppliers s, approvers ap WHERE s.id = po.supplier_id AND ap.id = v_appr;
        END LOOP;
    END LOOP;
END $$;

-- Reminders, hand-over to the backup, and expiry, counted in working hours:
-- after 4 a reminder (with a new link: the old one stops working), after 8 the backup is
-- asked too (first answer for the role counts), after 24 (three working days) the round expires.
CREATE OR REPLACE FUNCTION kivi_po_approval_timers(p_now timestamptz DEFAULT now())
RETURNS TABLE (kind text, po_number text, supplier text, po_total numeric, role text, approver text,
               chat_handle text, token text, lines text)
LANGUAGE plpgsql AS $$
DECLARE
    r        record;
    v_token  text;
    v_backup int;
BEGIN
    -- expire first: an expired round gets no reminders
    FOR r IN
        SELECT DISTINCT ON (a.po_id, a.round) a.po_id, a.round, po.po_number, s.name AS supplier, a.po_total
        FROM po_approvals a JOIN purchase_orders po ON po.id = a.po_id JOIN suppliers s ON s.id = po.supplier_id
        WHERE a.status = 'pending'
          AND kivi_business_hours((SELECT min(x.requested_at) FROM po_approvals x WHERE x.po_id = a.po_id AND x.round = a.round), p_now) >= 24
    LOOP
        UPDATE po_approvals SET status = 'expired', decided_at = p_now, comment = 'no answer in 3 working days'
        WHERE po_id = r.po_id AND round = r.round AND status = 'pending';
        RETURN QUERY SELECT 'expired', r.po_number, r.supplier, r.po_total, NULL::text, NULL::text, NULL::text, NULL::text, NULL::text;
    END LOOP;

    FOR r IN
        SELECT a.*, po.po_number, s.name AS supplier, ap.name AS approver_name, ap.chat_handle,
               kivi_business_hours(a.requested_at, p_now) AS waited
        FROM po_approvals a
        JOIN purchase_orders po ON po.id = a.po_id JOIN suppliers s ON s.id = po.supplier_id
        JOIN approvers ap ON ap.id = a.approver_id
        WHERE a.status = 'pending'
        ORDER BY a.id FOR UPDATE OF a
    LOOP
        IF r.waited >= 8 AND r.escalated_at IS NULL
           AND NOT EXISTS (SELECT 1 FROM po_approvals x WHERE x.po_id = r.po_id AND x.round = r.round
                           AND x.role = r.role AND x.id <> r.id) THEN
            v_backup := kivi_pick_approver(r.role, r.po_id, ARRAY[r.approver_id]);
            UPDATE po_approvals SET escalated_at = p_now WHERE id = r.id;
            IF v_backup IS NOT NULL THEN
                v_token := kivi_new_token();
                INSERT INTO po_approvals (po_id, round, role, approver_id, status, token_hash, po_hash, po_total, requested_at)
                VALUES (r.po_id, r.round, r.role, v_backup, 'pending', kivi_token_hash(v_token), r.po_hash, r.po_total, p_now);
                -- for an escalation, "lines" carries the name of the person who didn't answer
                RETURN QUERY SELECT 'escalated', r.po_number, r.supplier, r.po_total, r.role, ap.name, ap.chat_handle, v_token,
                                    r.approver_name
                             FROM approvers ap WHERE ap.id = v_backup;
            ELSE
                RETURN QUERY SELECT 'no_backup', r.po_number, r.supplier, r.po_total, r.role, r.approver_name, r.chat_handle,
                                    NULL::text, NULL::text;
            END IF;
        ELSIF r.waited >= 4 AND r.reminded_at IS NULL AND r.escalated_at IS NULL THEN
            v_token := kivi_new_token();
            UPDATE po_approvals SET reminded_at = p_now, token_hash = kivi_token_hash(v_token) WHERE id = r.id;
            RETURN QUERY SELECT 'reminder', r.po_number, r.supplier, r.po_total, r.role, r.approver_name, r.chat_handle, v_token, NULL::text;
        END IF;
    END LOOP;
END $$;

-- What a link shows before anyone decides (GET is read-only, so link previews can't approve).
CREATE OR REPLACE FUNCTION kivi_po_approval_view(p_token text) RETURNS jsonb LANGUAGE sql STABLE AS $$
    SELECT coalesce((SELECT jsonb_build_object(
        'found', true, 'status', a.status, 'current', a.po_hash = kivi_po_hash(a.po_id),
        'po_number', po.po_number, 'supplier', s.name, 'po_total', a.po_total, 'role', a.role,
        'approver', ap.name, 'created_by', po.created_by,
        'lines', (SELECT jsonb_agg(jsonb_build_object('sku', l.sku, 'name', pr.name, 'qty', l.qty, 'unit_cost', l.unit_cost) ORDER BY l.sku)
                  FROM po_lines l JOIN products pr ON pr.sku = l.sku WHERE l.po_id = po.id))
    FROM po_approvals a JOIN purchase_orders po ON po.id = a.po_id
    JOIN suppliers s ON s.id = po.supplier_id JOIN approvers ap ON ap.id = a.approver_id
    WHERE a.token_hash = kivi_token_hash(p_token)), jsonb_build_object('found', false))
$$;

-- Records a decision. Everything is checked here, inside one transaction with the PO locked,
-- so two approvers answering at the same moment can't both "complete" it.
-- result: unknown_link | already_<status> | po_changed | expired | rejected | approved_waiting | fully_approved
CREATE OR REPLACE FUNCTION kivi_po_decide(p_token text, p_decision text, p_comment text DEFAULT NULL, p_now timestamptz DEFAULT now())
RETURNS jsonb LANGUAGE plpgsql AS $$
DECLARE
    a       record;
    po      record;
    v_left  text[];
BEGIN
    IF p_decision NOT IN ('approve', 'reject') THEN
        RETURN jsonb_build_object('result', 'bad_decision');
    END IF;
    SELECT x.* INTO a FROM po_approvals x WHERE x.token_hash = kivi_token_hash(p_token);
    IF NOT FOUND THEN RETURN jsonb_build_object('result', 'unknown_link'); END IF;
    SELECT p.* INTO po FROM purchase_orders p WHERE p.id = a.po_id FOR UPDATE;   -- one decision at a time per PO
    SELECT x.* INTO a FROM po_approvals x WHERE x.id = a.id;                     -- re-read under the lock

    IF a.status <> 'pending' THEN
        RETURN jsonb_build_object('result', 'already_' || a.status, 'po_number', po.po_number);
    END IF;
    IF a.po_hash <> kivi_po_hash(po.id) THEN
        UPDATE po_approvals SET status = 'superseded', decided_at = p_now, comment = 'PO changed after the request'
        WHERE po_id = po.id AND round = a.round AND status = 'pending';
        RETURN jsonb_build_object('result', 'po_changed', 'po_number', po.po_number);
    END IF;
    IF kivi_business_hours((SELECT min(requested_at) FROM po_approvals WHERE po_id = po.id AND round = a.round), p_now) >= 24 THEN
        UPDATE po_approvals SET status = 'expired', decided_at = p_now, comment = 'no answer in 3 working days'
        WHERE po_id = po.id AND round = a.round AND status = 'pending';
        RETURN jsonb_build_object('result', 'expired', 'po_number', po.po_number);
    END IF;
    IF (SELECT name FROM approvers WHERE id = a.approver_id) = po.created_by THEN
        RETURN jsonb_build_object('result', 'not_allowed', 'po_number', po.po_number);
    END IF;

    UPDATE po_approvals SET status = CASE WHEN p_decision = 'approve' THEN 'approved' ELSE 'rejected' END,
           decided_at = p_now, decided_by = (SELECT name FROM approvers WHERE id = a.approver_id), comment = p_comment
    WHERE id = a.id;

    IF p_decision = 'reject' THEN
        UPDATE po_approvals SET status = 'superseded', decided_at = p_now, comment = 'rejected by another approver'
        WHERE po_id = po.id AND round = a.round AND status = 'pending';
        RETURN jsonb_build_object('result', 'rejected', 'po_number', po.po_number,
                                  'by', (SELECT name FROM approvers WHERE id = a.approver_id), 'comment', p_comment);
    END IF;

    -- the other person asked for the same role (primary or backup) no longer needs to answer
    UPDATE po_approvals SET status = 'superseded', decided_at = p_now, comment = 'answered by someone else'
    WHERE po_id = po.id AND round = a.round AND role = a.role AND status = 'pending';

    SELECT array_agg(r) INTO v_left FROM unnest(kivi_po_required_roles(a.po_total)) r
    WHERE NOT EXISTS (SELECT 1 FROM po_approvals x WHERE x.po_id = po.id AND x.round = a.round AND x.role = r AND x.status = 'approved');
    IF v_left IS NULL THEN
        UPDATE purchase_orders SET approved_at = p_now WHERE id = po.id;
        RETURN jsonb_build_object('result', 'fully_approved', 'po_number', po.po_number,
                                  'by', (SELECT name FROM approvers WHERE id = a.approver_id));
    END IF;
    RETURN jsonb_build_object('result', 'approved_waiting', 'po_number', po.po_number, 'waiting_for', to_jsonb(v_left),
                              'by', (SELECT name FROM approvers WHERE id = a.approver_id));
END $$;

-- Approved POs not yet in Zoho Books, with everything the Books call needs.
CREATE OR REPLACE VIEW v_pos_to_send AS
SELECT po.id, po.po_number, po.supplier_id, s.name AS supplier, s.email AS supplier_email, s.lead_time_days,
       kivi_po_total(po.id) AS po_total,
       (SELECT jsonb_agg(jsonb_build_object('sku', l.sku, 'name', pr.name, 'qty', l.qty, 'unit_cost', l.unit_cost) ORDER BY l.sku)
        FROM po_lines l JOIN products pr ON pr.sku = l.sku WHERE l.po_id = po.id) AS lines
FROM purchase_orders po JOIN suppliers s ON s.id = po.supplier_id
WHERE po.status = 'draft' AND po.approved_at IS NOT NULL AND po.books_po_id IS NULL;

-- Results of the Books calls: [{po_number, ok, books_po_id, books_po_number, error}]
CREATE OR REPLACE FUNCTION kivi_record_po_sent(p jsonb) RETURNS TABLE (sent int, failed int)
LANGUAGE plpgsql AS $$
BEGIN
    UPDATE purchase_orders po SET status = 'sent', books_po_id = x->>'books_po_id', sent_at = now(),
           expected_at = (now() AT TIME ZONE 'Australia/Sydney')::date + s.lead_time_days
    FROM jsonb_array_elements(p) x, suppliers s
    WHERE (x->>'ok')::boolean AND po.po_number = x->>'po_number' AND s.id = po.supplier_id AND po.books_po_id IS NULL;
    RETURN QUERY SELECT count(*) FILTER (WHERE (x->>'ok')::boolean)::int, count(*) FILTER (WHERE NOT (x->>'ok')::boolean)::int
                 FROM jsonb_array_elements(p) x;
END $$;


-- =====================================================================================
-- Delivery planning (workflow 15)
-- =====================================================================================
-- Packed size and weight, and whether our crew installs it.
UPDATE products SET weight_kg = d.w, volume_m3 = d.v, needs_install = d.i
FROM (VALUES
  ('KS-BARREL-4',    620.0, 6.200, true),  ('KS-CABIN-2',     280.0, 2.100, true),
  ('KS-CABIN-4',     390.0, 3.000, true),  ('KS-OUTDOOR-6',   840.0, 7.500, true),
  ('KS-INFRA-1',     110.0, 0.900, false), ('KS-HTR-6KW',      22.0, 0.080, false),
  ('KS-HTR-9KW',      25.0, 0.090, false), ('KS-HTR-WOOD-16',  65.0, 0.180, false),
  ('KS-CTRL-PRO',      2.0, 0.010, false), ('KS-STONES-20',    20.0, 0.020, false),
  ('KS-BUCKET-SET',    2.5, 0.020, false), ('KS-THERMO',        0.4, 0.002, false),
  ('KS-LIGHT-LED',     1.5, 0.008, false), ('KS-OIL-EUC',       0.4, 0.001, false),
  ('KS-HEADREST',      1.2, 0.010, false)
) AS d(sku, w, v, i)
WHERE products.sku = d.sku;

-- Where the Nowra truck goes, and on which weekday (1 = Monday). Capacity is per run.
CREATE TABLE delivery_zones (
    code            text PRIMARY KEY,
    name            text NOT NULL,
    postcode_from   int  NOT NULL,
    postcode_to     int  NOT NULL,
    run_weekday     int  NOT NULL CHECK (run_weekday BETWEEN 1 AND 5),
    capacity_m3     numeric(6,2) NOT NULL,
    install_slots   int  NOT NULL,
    CHECK (postcode_from <= postcode_to)
);
INSERT INTO delivery_zones VALUES
  ('SOUTH_COAST',   'Shoalhaven and South Coast',    2533, 2551, 2, 12.0, 3),
  ('ILLAWARRA',     'Wollongong and Illawarra',      2500, 2532, 3, 12.0, 3),
  ('SYD_SOUTH',     'Sydney south and Sutherland',   2200, 2234, 3, 12.0, 2),
  ('SYD_EAST',      'Sydney city, east and inner west', 2000, 2050, 4, 10.0, 2),
  ('SYD_NORTH',     'North Shore and Northern Beaches', 2060, 2110, 4, 10.0, 2),
  ('SYD_WEST',      'Western Sydney',                2111, 2199, 5, 12.0, 3),
  ('HIGHLANDS',     'Southern Highlands',            2575, 2580, 2, 12.0, 2),
  ('CANBERRA',      'Canberra',                      2600, 2620, 5, 12.0, 2);

-- One delivery per order (a cancelled one doesn't count). Truck: a run date in a zone.
-- Freight: booked with the carrier, for postcodes the truck doesn't reach or runs that are full.
CREATE TABLE deliveries (
    id              serial PRIMARY KEY,
    order_id        int  NOT NULL REFERENCES orders(id),
    method          text NOT NULL CHECK (method IN ('truck', 'freight')),
    zone_code       text REFERENCES delivery_zones(code),
    run_date        date,                             -- truck run, or freight pickup from Nowra
    postcode        text NOT NULL,
    volume_m3       numeric(7,3) NOT NULL,
    weight_kg       numeric(8,1) NOT NULL,
    needs_install   boolean NOT NULL,
    status          text NOT NULL CHECK (status IN ('planned', 'to_book', 'booked', 'needs_review',
                                                    'cancel_requested', 'cancelled', 'delivered')),
    carrier_ref     text,                             -- the carrier's booking reference
    freight_price   numeric(10,2),
    attempts        int  NOT NULL DEFAULT 0,
    next_attempt_at timestamptz,
    last_error      text,
    history         jsonb NOT NULL DEFAULT '[]',
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
);
-- the guard that makes re-planning safe: an order can't get a second live delivery
CREATE UNIQUE INDEX deliveries_one_per_order_idx ON deliveries (order_id) WHERE status <> 'cancelled';
CREATE INDEX deliveries_run_idx ON deliveries (zone_code, run_date) WHERE method = 'truck' AND status = 'planned';

-- Postcodes for the orders in the seed (it predates delivery planning). Mostly NSW around the
-- truck routes, some interstate so freight gets used, a few left blank on purpose.
UPDATE orders o SET delivery_postcode = CASE c.state
        WHEN 'NSW' THEN (ARRAY['2541','2540','2535','2500','2526','2220','2232','2010','2040','2065','2099','2150','2170','2577','2340','2650'])[1 + (o.id * 7) % 16]
        WHEN 'ACT' THEN (ARRAY['2600','2612','2615'])[1 + o.id % 3]
        WHEN 'VIC' THEN (ARRAY['3000','3121','3220'])[1 + o.id % 3]
        WHEN 'QLD' THEN (ARRAY['4000','4217'])[1 + o.id % 2]
        WHEN 'SA'  THEN '5000' WHEN 'TAS' THEN '7000' WHEN 'WA' THEN '6000' END
FROM customers c
WHERE c.id = o.customer_id AND o.id % 23 <> 0;

CREATE OR REPLACE FUNCTION kivi_zone_for(p_postcode text) RETURNS text LANGUAGE sql STABLE AS $$
    SELECT code FROM delivery_zones
    WHERE p_postcode ~ '^\d{4}$' AND p_postcode::int BETWEEN postcode_from AND postcode_to
    ORDER BY postcode_to - postcode_from LIMIT 1
$$;

-- Plans paid orders that have no delivery yet, oldest first. Safe to run again: orders that
-- already have one are skipped, and the unique index stops a second one even if two runs overlap.
--   1. Orders cancelled since: their truck slot is freed; a booked freight is marked for cancelling.
--   2. Stock: each order takes Nowra stock in turn (on hand, minus what earlier planned deliveries
--      already took). Short? The earliest sent PO with that SKU sets the date (expected + 2 days).
--      No stock and no PO: not planned, reported back.
--   3. Truck: the first run in its zone, on or after the ready date and within 14 days, with room
--      for its volume (and an install slot if it needs one). Otherwise freight.
CREATE OR REPLACE FUNCTION kivi_plan_deliveries(p_today date DEFAULT (now() AT TIME ZONE 'Australia/Sydney')::date)
RETURNS jsonb LANGUAGE plpgsql AS $$
DECLARE
    o          record;
    l          record;
    v_ready    date;
    v_short    text;
    v_zone     delivery_zones%ROWTYPE;
    v_run      date;
    v_freed    int;
    v_cancel   int;
    v_planned  jsonb := '[]';
    v_waiting  jsonb := '[]';
    v_noaddr   jsonb := '[]';
    v_avail    jsonb;
    v_po_date  date;
    v_have     int;
BEGIN
    PERFORM pg_advisory_xact_lock(hashtext('kivi_plan_deliveries'));   -- one planner at a time

    UPDATE deliveries d SET status = 'cancelled', updated_at = now(),
           history = d.history || jsonb_build_array(jsonb_build_object('at', now(), 'event', 'order cancelled, slot freed'))
    FROM orders x WHERE x.id = d.order_id AND x.status = 'cancelled' AND d.status IN ('planned', 'to_book', 'needs_review');
    GET DIAGNOSTICS v_freed = ROW_COUNT;
    UPDATE deliveries d SET status = 'cancel_requested', updated_at = now(),
           history = d.history || jsonb_build_array(jsonb_build_object('at', now(), 'event', 'order cancelled, freight to cancel'))
    FROM orders x WHERE x.id = d.order_id AND x.status = 'cancelled' AND d.status = 'booked';
    GET DIAGNOSTICS v_cancel = ROW_COUNT;

    -- Nowra stock not yet taken by a live delivery
    SELECT coalesce(jsonb_object_agg(s.sku, s.on_hand - coalesce(t.taken, 0)), '{}') INTO v_avail
    FROM stock_levels s
    LEFT JOIN (SELECT ol.sku, sum(ol.qty) AS taken FROM deliveries d JOIN order_lines ol ON ol.order_id = d.order_id
               WHERE d.status IN ('planned', 'to_book', 'booked', 'needs_review') GROUP BY ol.sku) t ON t.sku = s.sku
    WHERE s.warehouse = 'NOWRA';

    FOR o IN
        SELECT ord.id, ord.order_number, ord.delivery_postcode,
               sum(ol.qty * p.volume_m3) AS volume, sum(ol.qty * p.weight_kg) AS weight, bool_or(p.needs_install) AS install
        FROM orders ord JOIN order_lines ol ON ol.order_id = ord.id JOIN products p ON p.sku = ol.sku
        WHERE ord.status = 'paid'
          AND NOT EXISTS (SELECT 1 FROM deliveries d WHERE d.order_id = ord.id AND d.status <> 'cancelled')
        GROUP BY ord.id ORDER BY ord.order_date, ord.id
    LOOP
        IF o.delivery_postcode IS NULL OR o.delivery_postcode !~ '^\d{4}$' THEN
            v_noaddr := v_noaddr || to_jsonb(o.order_number);
            CONTINUE;
        END IF;

        v_ready := p_today + 1;
        v_short := NULL;
        FOR l IN SELECT ol.sku, sum(ol.qty)::int AS qty FROM order_lines ol WHERE ol.order_id = o.id GROUP BY ol.sku LOOP
            v_have := coalesce((v_avail->>l.sku)::int, 0);
            IF v_have < l.qty THEN
                SELECT min(po.expected_at) INTO v_po_date FROM purchase_orders po JOIN po_lines pl ON pl.po_id = po.id
                WHERE po.status = 'sent' AND pl.sku = l.sku AND po.expected_at IS NOT NULL;
                IF v_po_date IS NULL THEN v_short := l.sku; EXIT; END IF;
                v_ready := greatest(v_ready, v_po_date + 2);
            END IF;
        END LOOP;
        IF v_short IS NOT NULL THEN
            v_waiting := v_waiting || jsonb_build_object('order', o.order_number, 'sku', v_short, 'reason', 'no stock and no PO on the way');
            CONTINUE;
        END IF;
        IF v_ready > p_today + 14 THEN   -- stock arrives too far out to book anything yet
            v_waiting := v_waiting || jsonb_build_object('order', o.order_number, 'reason', 'stock arrives ' || v_ready);
            CONTINUE;
        END IF;
        -- take the stock (what's on hand; anything from a PO arrives with it)
        FOR l IN SELECT ol.sku, sum(ol.qty)::int AS qty FROM order_lines ol WHERE ol.order_id = o.id GROUP BY ol.sku LOOP
            v_avail := jsonb_set(v_avail, ARRAY[l.sku], to_jsonb(coalesce((v_avail->>l.sku)::int, 0) - l.qty));
        END LOOP;

        v_run := NULL;
        SELECT z.* INTO v_zone FROM delivery_zones z WHERE z.code = kivi_zone_for(o.delivery_postcode);
        IF FOUND THEN
            SELECT d.day INTO v_run
            FROM generate_series(v_ready, p_today + 14, interval '1 day') g(day0)
            CROSS JOIN LATERAL (SELECT g.day0::date AS day) d
            WHERE extract(isodow FROM d.day) = v_zone.run_weekday AND kivi_is_workday(d.day)
              AND (SELECT coalesce(sum(x.volume_m3), 0) FROM deliveries x
                   WHERE x.zone_code = v_zone.code AND x.run_date = d.day AND x.method = 'truck' AND x.status = 'planned')
                  + o.volume <= v_zone.capacity_m3
              AND (NOT o.install OR (SELECT count(*) FROM deliveries x
                   WHERE x.zone_code = v_zone.code AND x.run_date = d.day AND x.method = 'truck'
                     AND x.status = 'planned' AND x.needs_install) < v_zone.install_slots)
            ORDER BY d.day LIMIT 1;
        END IF;

        IF v_run IS NOT NULL THEN
            INSERT INTO deliveries (order_id, method, zone_code, run_date, postcode, volume_m3, weight_kg, needs_install, status, history)
            VALUES (o.id, 'truck', v_zone.code, v_run, o.delivery_postcode, o.volume, o.weight, o.install, 'planned',
                    jsonb_build_array(jsonb_build_object('at', now(), 'event', 'planned on the ' || v_zone.code || ' run')));
            v_planned := v_planned || jsonb_build_object('order', o.order_number, 'method', 'truck', 'zone', v_zone.code, 'date', v_run);
        ELSE
            -- freight leaves Nowra on the next weekday on or after the ready date
            v_run := (SELECT d FROM generate_series(v_ready, v_ready + 10, interval '1 day') d
                      WHERE kivi_is_workday(d::date) ORDER BY d LIMIT 1);
            INSERT INTO deliveries (order_id, method, zone_code, run_date, postcode, volume_m3, weight_kg, needs_install,
                                    status, next_attempt_at, history)
            VALUES (o.id, 'freight', v_zone.code, v_run, o.delivery_postcode, o.volume, o.weight, o.install, 'to_book', now(),
                    jsonb_build_array(jsonb_build_object('at', now(), 'event',
                        CASE WHEN v_zone.code IS NULL THEN 'outside the truck routes: freight'
                             ELSE 'no room on the ' || v_zone.code || ' runs in the next 14 days: freight' END)));
            v_planned := v_planned || jsonb_build_object('order', o.order_number, 'method', 'freight', 'zone', v_zone.code, 'date', v_run);
        END IF;
    END LOOP;

    RETURN jsonb_build_object('planned', v_planned, 'waiting_for_stock', v_waiting, 'no_postcode', v_noaddr,
                              'freed', v_freed, 'freight_to_cancel', v_cancel);
END $$;

-- Freight calls due now: bookings to make and bookings to cancel. Claimed with SKIP LOCKED so
-- two runs never book the same delivery; a claim lasts 10 minutes.
CREATE OR REPLACE FUNCTION kivi_claim_freight(p_limit int DEFAULT 20)
RETURNS TABLE (id int, order_number text, status text, postcode text, volume_m3 numeric, weight_kg numeric,
               needs_install boolean, run_date date, carrier_ref text, attempts int)
LANGUAGE sql AS $$
    UPDATE deliveries d SET next_attempt_at = now() + interval '10 minutes', updated_at = now()
    FROM (SELECT x.id FROM deliveries x
          WHERE x.status IN ('to_book', 'cancel_requested') AND coalesce(x.next_attempt_at, now()) <= now()
          ORDER BY x.id LIMIT p_limit FOR UPDATE SKIP LOCKED) c
    WHERE d.id = c.id
    RETURNING d.id, (SELECT order_number FROM orders WHERE orders.id = d.order_id), d.status, d.postcode, d.volume_m3,
              d.weight_kg, d.needs_install, d.run_date, d.carrier_ref, d.attempts
$$;

-- Outcomes from the carrier: [{id, outcome: booked|cancelled|retry|review, carrier_ref, price, retry_after, error, steps}]
-- retry: back off (2, 4, 8 ... minutes, or Retry-After); after 5 tries it goes to a person.
CREATE OR REPLACE FUNCTION kivi_record_freight(p jsonb) RETURNS jsonb LANGUAGE plpgsql AS $$
DECLARE
    x jsonb;
    n_booked int := 0; n_cancelled int := 0; n_retry int := 0; n_review int := 0;
    v_review jsonb := '[]';
BEGIN
    FOR x IN SELECT * FROM jsonb_array_elements(p) LOOP
        UPDATE deliveries d SET
            attempts = d.attempts + 1,
            updated_at = now(),
            history = d.history || jsonb_build_array(jsonb_build_object('at', now(), 'event', x->>'outcome',
                          'detail', coalesce(x->>'error', x->>'carrier_ref'), 'steps', x->'steps')),
            status = CASE x->>'outcome'
                       WHEN 'booked' THEN 'booked'
                       WHEN 'cancelled' THEN 'cancelled'
                       WHEN 'review' THEN 'needs_review'
                       ELSE CASE WHEN d.attempts + 1 >= 5 THEN 'needs_review' ELSE d.status END END,
            carrier_ref = coalesce(x->>'carrier_ref', d.carrier_ref),
            freight_price = coalesce((x->>'price')::numeric, d.freight_price),
            last_error = CASE WHEN x->>'outcome' IN ('booked', 'cancelled') THEN NULL ELSE x->>'error' END,
            next_attempt_at = CASE WHEN x->>'outcome' = 'retry'
                                   THEN now() + make_interval(secs => greatest(coalesce((x->>'retry_after')::numeric, 0),
                                                                               60 * power(2, least(d.attempts + 1, 8))))
                                   ELSE NULL END
        WHERE d.id = (x->>'id')::int;
        CASE x->>'outcome'
            WHEN 'booked' THEN n_booked := n_booked + 1;
            WHEN 'cancelled' THEN n_cancelled := n_cancelled + 1;
            WHEN 'retry' THEN n_retry := n_retry + 1;
            ELSE n_review := n_review + 1;
        END CASE;
    END LOOP;
    SELECT coalesce(jsonb_agg(jsonb_build_object('order', o.order_number, 'reason', d.last_error) ORDER BY d.id), '[]') INTO v_review
    FROM deliveries d JOIN orders o ON o.id = d.order_id
    WHERE d.status = 'needs_review' AND d.id IN (SELECT (e->>'id')::int FROM jsonb_array_elements(p) e);
    RETURN jsonb_build_object('booked', n_booked, 'cancelled', n_cancelled, 'retrying', n_retry,
                              'needs_review', jsonb_array_length(v_review), 'review', v_review);
END $$;

-- The week ahead, for the dispatch message and the status page.
CREATE OR REPLACE VIEW v_truck_runs AS
SELECT d.run_date, z.code AS zone_code, z.name AS zone, count(*) AS orders,
       sum(d.volume_m3) AS volume_m3, z.capacity_m3,
       count(*) FILTER (WHERE d.needs_install) AS installs, z.install_slots
FROM deliveries d JOIN delivery_zones z ON z.code = d.zone_code
WHERE d.method = 'truck' AND d.status = 'planned'
GROUP BY d.run_date, z.code, z.name, z.capacity_m3, z.install_slots;
