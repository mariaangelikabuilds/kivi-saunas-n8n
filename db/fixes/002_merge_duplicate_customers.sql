-- Merge customers that are the same person with the email typed differently
-- ("JACK.NGUYEN@EXAMPLE.COM", " mia.campbell@example.com"). The workflows already match on
-- lower(trim(email)); this cleans up the old rows and makes the database enforce it.
--
-- Keeps the record that has a Zoho CRM contact id (else the oldest), moves orders and
-- tickets across, saves the removed rows in fix_audit, then adds a unique index.
-- Safe to run twice.

BEGIN;

CREATE TABLE IF NOT EXISTS fix_audit (
    id          bigserial PRIMARY KEY,
    fix         text NOT NULL,
    entity      text NOT NULL,
    entity_id   text NOT NULL,
    row_data    jsonb NOT NULL,
    removed_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TEMP TABLE merge_map ON COMMIT DROP AS
WITH ranked AS (
    SELECT id,
           first_value(id) OVER (PARTITION BY lower(trim(email))
                                 ORDER BY (crm_contact_id IS NULL), created_at, id) AS keep_id
    FROM customers
)
SELECT id AS drop_id, keep_id FROM ranked WHERE id <> keep_id;

INSERT INTO fix_audit (fix, entity, entity_id, row_data)
SELECT '002', 'customers', c.id::text, to_jsonb(c) || jsonb_build_object('merged_into', m.keep_id)
FROM customers c JOIN merge_map m ON m.drop_id = c.id;

UPDATE orders o          SET customer_id = m.keep_id FROM merge_map m WHERE o.customer_id = m.drop_id;
UPDATE support_tickets t SET customer_id = m.keep_id FROM merge_map m WHERE t.customer_id = m.drop_id;

-- Keep a phone number or state the kept record is missing.
UPDATE customers k
SET phone = coalesce(k.phone, d.phone), state = coalesce(k.state, d.state)
FROM merge_map m JOIN customers d ON d.id = m.drop_id
WHERE k.id = m.keep_id;

DELETE FROM customers WHERE id IN (SELECT drop_id FROM merge_map);

UPDATE customers SET email = lower(trim(email)) WHERE email <> lower(trim(email));

INSERT INTO integration_log (workflow, step, level, message, payload)
SELECT 'db/fixes/002', 'merge_customers', 'info',
       format('Merged %s duplicate customer record(s)', count(*)), jsonb_agg(to_jsonb(merge_map))
FROM merge_map
HAVING count(*) > 0;

CREATE UNIQUE INDEX IF NOT EXISTS customers_email_key ON customers (lower(trim(email)));

COMMIT;
