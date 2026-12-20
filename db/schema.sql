-- Kivi Saunas operations database (fictional company, demo data only)
-- One schema that covers sales, purchasing, inventory, finance and customer support,
-- plus the tables the n8n workflows use for logging, idempotency and sync state.
--
-- Note: this is the schema "as found". Some constraints are deliberately missing so the
-- seed data can contain the kinds of mistakes real systems collect. The permanent fixes
-- live in db/fixes/ and are applied by scripts/apply-fixes.sh.

SET TIME ZONE 'Australia/Sydney';

-- ---------- Master data ----------
CREATE TABLE suppliers (
    id              serial PRIMARY KEY,
    name            text NOT NULL,
    country         text NOT NULL,
    email           text NOT NULL,
    lead_time_days  int  NOT NULL CHECK (lead_time_days > 0)
);

CREATE TABLE products (
    sku             text PRIMARY KEY,
    name            text NOT NULL,
    category        text NOT NULL CHECK (category IN ('sauna', 'heater', 'accessory')),
    supplier_id     int  NOT NULL REFERENCES suppliers(id),
    unit_cost       numeric(10,2) NOT NULL,   -- AUD ex GST, landed cost
    unit_price      numeric(10,2) NOT NULL,   -- AUD ex GST, list price
    reorder_point   int  NOT NULL,
    reorder_qty     int  NOT NULL,
    active          boolean NOT NULL DEFAULT true,
    -- for delivery planning (workflow 15); filled in db/logistics.sql
    weight_kg       numeric(7,1)  NOT NULL DEFAULT 0,
    volume_m3       numeric(6,3)  NOT NULL DEFAULT 0,   -- packed, on the truck
    needs_install   boolean NOT NULL DEFAULT false      -- our crew assembles it on site
);

CREATE TABLE customers (
    id              serial PRIMARY KEY,
    email           text NOT NULL,            -- no uniqueness yet: see db/fixes/002
    full_name       text NOT NULL,
    phone           text,
    state           text,
    customer_type   text NOT NULL DEFAULT 'retail' CHECK (customer_type IN ('retail', 'trade')),
    crm_contact_id  text,
    created_at      timestamptz NOT NULL DEFAULT now()
);

-- ---------- Sales ----------
CREATE TABLE orders (
    id              serial PRIMARY KEY,
    order_number    text NOT NULL,
    channel         text NOT NULL CHECK (channel IN ('web', 'showroom', 'phone', 'trade')),
    source_system   text NOT NULL CHECK (source_system IN ('webshop', 'zoho_crm', 'manual')),
    external_ref    text,                     -- webshop order id or CRM sales order id
    customer_id     int  NOT NULL REFERENCES customers(id),
    status          text NOT NULL CHECK (status IN ('pending', 'paid', 'fulfilled', 'cancelled')),
    order_date      timestamptz NOT NULL,
    subtotal        numeric(12,2) NOT NULL,   -- ex GST
    gst             numeric(12,2) NOT NULL,
    total           numeric(12,2) NOT NULL,   -- inc GST
    delivery_postcode text,                   -- where it goes (workflow 15)
    created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX orders_external_ref_idx ON orders (source_system, external_ref);
CREATE INDEX orders_order_date_idx ON orders (order_date);

CREATE TABLE order_lines (
    id              serial PRIMARY KEY,
    order_id        int  NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    sku             text NOT NULL REFERENCES products(sku),
    qty             int  NOT NULL CHECK (qty > 0),
    unit_price      numeric(10,2) NOT NULL,   -- ex GST, price actually charged
    line_total      numeric(12,2) NOT NULL
);
CREATE INDEX order_lines_order_idx ON order_lines (order_id);

-- ---------- Purchasing ----------
CREATE TABLE purchase_orders (
    id              serial PRIMARY KEY,
    po_number       text NOT NULL UNIQUE,
    supplier_id     int  NOT NULL REFERENCES suppliers(id),
    status          text NOT NULL CHECK (status IN ('draft', 'sent', 'received', 'cancelled')),
    created_at      timestamptz NOT NULL DEFAULT now(),
    expected_at     date,
    created_by      text NOT NULL DEFAULT 'manual',
    approved_at     timestamptz,              -- every approval it needed is in (workflow 14)
    books_po_id     text,                     -- the purchase order in Zoho Books, once sent
    sent_at         timestamptz
);

CREATE TABLE po_lines (
    id              serial PRIMARY KEY,
    po_id           int  NOT NULL REFERENCES purchase_orders(id) ON DELETE CASCADE,
    sku             text NOT NULL REFERENCES products(sku),
    qty             int  NOT NULL CHECK (qty > 0),
    unit_cost       numeric(10,2) NOT NULL
);

-- ---------- Inventory ----------
CREATE TABLE stock_levels (
    sku             text NOT NULL REFERENCES products(sku),
    warehouse       text NOT NULL CHECK (warehouse IN ('NOWRA', 'SYDNEY_SHOWROOM')),
    on_hand         int  NOT NULL,            -- no CHECK >= 0 yet: negative stock is a seeded issue
    reserved        int  NOT NULL DEFAULT 0,
    PRIMARY KEY (sku, warehouse)
);

CREATE TABLE stock_movements (
    id              serial PRIMARY KEY,
    sku             text NOT NULL REFERENCES products(sku),
    warehouse       text NOT NULL,
    qty             int  NOT NULL,            -- + in, - out
    reason          text NOT NULL CHECK (reason IN ('opening', 'sale', 'po_receipt', 'adjustment', 'return')),
    ref             text,
    created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX stock_movements_sku_idx ON stock_movements (sku, warehouse);

-- ---------- Finance ----------
CREATE TABLE invoices (
    id               serial PRIMARY KEY,
    order_id         int  NOT NULL REFERENCES orders(id),
    books_invoice_id text,                    -- id returned by (mock) Zoho Books
    invoice_number   text,
    total            numeric(12,2) NOT NULL,
    status           text NOT NULL CHECK (status IN ('draft', 'sent', 'paid', 'void')),
    issued_at        timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX invoices_order_idx ON invoices (order_id);

CREATE TABLE payments (
    id              serial PRIMARY KEY,
    invoice_id      int  NOT NULL REFERENCES invoices(id),
    amount          numeric(12,2) NOT NULL,
    method          text NOT NULL CHECK (method IN ('card', 'bank_transfer', 'finance', 'other')),
    reference       text,
    paid_at         timestamptz NOT NULL DEFAULT now(),
    source          text NOT NULL DEFAULT 'local' CHECK (source IN ('local', 'bank_recon', 'books_sync')),
    books_payment_id text                     -- the Zoho Books customer payment this came from or went to
);
-- one local row per Books payment per invoice: a webhook delivered twice can't pay twice
CREATE UNIQUE INDEX payments_books_payment_idx ON payments (books_payment_id, invoice_id) WHERE books_payment_id IS NOT NULL;

-- ---------- Customer support ----------
CREATE TABLE support_tickets (
    id              serial PRIMARY KEY,
    ticket_ref      text NOT NULL UNIQUE,     -- helpdesk's own id
    customer_email  text NOT NULL,
    subject         text NOT NULL,
    body            text NOT NULL,
    category        text,                     -- delivery | warranty | installation | billing | general
    priority        text,                     -- low | normal | high
    order_id        int REFERENCES orders(id),
    customer_id     int REFERENCES customers(id),
    status          text NOT NULL DEFAULT 'open',
    created_at      timestamptz NOT NULL DEFAULT now()
);

-- ---------- Automation plumbing (used by the n8n workflows) ----------
-- Every workflow writes one row per meaningful step. This is what you read when something breaks.
CREATE TABLE integration_log (
    id              bigserial PRIMARY KEY,
    workflow        text NOT NULL,
    execution_id    text,
    step            text NOT NULL,
    level           text NOT NULL CHECK (level IN ('info', 'warn', 'error')),
    message         text NOT NULL,
    ref             text,                     -- business key, e.g. webshop order id
    payload         jsonb,
    created_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX integration_log_ref_idx ON integration_log (ref);
CREATE INDEX integration_log_created_idx ON integration_log (created_at);

-- Idempotency: one row per inbound webhook delivery key. A retry with the same key is ignored.
CREATE TABLE webhook_events (
    id              bigserial PRIMARY KEY,
    source          text NOT NULL,
    idempotency_key text NOT NULL,
    received_at     timestamptz NOT NULL DEFAULT now(),
    payload         jsonb,
    UNIQUE (source, idempotency_key)
);

-- Cursors and cached tokens for API syncs
CREATE TABLE sync_state (
    key             text PRIMARY KEY,
    value           text NOT NULL,
    updated_at      timestamptz NOT NULL DEFAULT now()
);

-- Findings from the nightly data checks (see db/checks/data_quality.sql)
CREATE TABLE dq_issues (
    id              bigserial PRIMARY KEY,
    check_name      text NOT NULL,
    entity          text NOT NULL,
    entity_id       text NOT NULL,
    severity        text NOT NULL CHECK (severity IN ('low', 'medium', 'high')),
    detail          text NOT NULL,
    first_seen      timestamptz NOT NULL DEFAULT now(),
    last_seen       timestamptz NOT NULL DEFAULT now(),
    resolved_at     timestamptz,
    UNIQUE (check_name, entity, entity_id)
);

-- ---------- AI enquiry triage (workflow 08) ----------
-- Website enquiries in free text. The AI reads them; checks in workflow 08 decide whether
-- its reading can be trusted. Prices always come from this database, never from the AI.
CREATE TABLE enquiries (
    id              serial PRIMARY KEY,
    enquiry_ref     text NOT NULL UNIQUE,     -- the website form's own id (idempotency key)
    from_email      text NOT NULL,
    from_name       text,
    subject         text NOT NULL DEFAULT '',
    message         text NOT NULL,
    received_at     timestamptz NOT NULL DEFAULT now(),
    status          text NOT NULL DEFAULT 'new'
                    CHECK (status IN ('new', 'auto_quoted', 'needs_review', 'routed_to_support', 'failed')),
    review_reasons  jsonb NOT NULL DEFAULT '[]'
);

-- One row per call to the AI: what was asked, what came back, what the checks said.
-- This is the audit trail for "why did the AI say that?" and the data the eval reads.
CREATE TABLE ai_runs (
    id              bigserial PRIMARY KEY,
    enquiry_id      int NOT NULL REFERENCES enquiries(id),
    prompt_version  text NOT NULL,
    model           text,
    latency_ms      int,
    input_tokens    int,
    output_tokens   int,
    stop_reason     text,
    extracted       jsonb,                    -- the AI's answer, parsed
    checks          jsonb NOT NULL,           -- every check, passed or failed, with its reason
    ai_errors       int NOT NULL,             -- checks that show the AI got something wrong
    business_flags  int NOT NULL,             -- correct reading, but a person should decide
    outcome         text NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE quotes (
    id              serial PRIMARY KEY,
    quote_number    text NOT NULL UNIQUE,
    enquiry_id      int NOT NULL UNIQUE REFERENCES enquiries(id),
    customer_email  text NOT NULL,
    status          text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'sent', 'accepted', 'lost')),
    subtotal        numeric(12,2) NOT NULL,
    gst             numeric(12,2) NOT NULL,
    total           numeric(12,2) NOT NULL,
    crm_lead_id     text,
    created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE quote_lines (
    id              serial PRIMARY KEY,
    quote_id        int NOT NULL REFERENCES quotes(id) ON DELETE CASCADE,
    sku             text NOT NULL REFERENCES products(sku),
    qty             int NOT NULL CHECK (qty BETWEEN 1 AND 20),
    unit_price      numeric(10,2) NOT NULL,
    line_total      numeric(12,2) NOT NULL
);

-- ---------- Bank reconciliation (workflow 09) ----------
CREATE TABLE bank_transactions (
    id              serial PRIMARY KEY,
    line_hash       text NOT NULL UNIQUE,     -- the same statement line loaded twice is ignored
    statement_date  date NOT NULL,
    description     text NOT NULL,
    amount          numeric(12,2) NOT NULL,   -- + money in, - money out
    bank_ref        text,
    status          text NOT NULL DEFAULT 'unmatched'
                    CHECK (status IN ('unmatched', 'matched', 'queued', 'needs_review', 'ignored')),
    review_reason   text,
    loaded_at       timestamptz NOT NULL DEFAULT now()
);

-- How each bank line was matched. One bank line can pay several invoices.
CREATE TABLE bank_matches (
    id               serial PRIMARY KEY,
    bank_txn_id      int NOT NULL REFERENCES bank_transactions(id),
    invoice_id       int NOT NULL REFERENCES invoices(id),
    amount           numeric(12,2) NOT NULL,
    rule             text NOT NULL,           -- which matching pass found it
    books_payment_id text,                    -- set once the payment is recorded in Zoho Books
    payment_id       int REFERENCES payments(id),
    created_at       timestamptz NOT NULL DEFAULT now(),
    UNIQUE (bank_txn_id, invoice_id)
);

-- ---------- Google Cloud export (workflow 10) ----------
CREATE TABLE export_runs (
    id              serial PRIMARY KEY,
    target          text NOT NULL,            -- e.g. gs://kivi-exports/order_lines
    from_date       date NOT NULL,
    to_date         date NOT NULL,
    files           jsonb NOT NULL,           -- one entry per file written: name, rows, md5, revenue
    row_count       int NOT NULL,             -- rows the export wrote
    revenue_ex_gst  numeric(14,2) NOT NULL,   -- revenue in the files
    db_row_count    int,                      -- what the database says for the same dates
    db_revenue      numeric(14,2),
    status          text NOT NULL CHECK (status IN ('ok', 'mismatch', 'failed')),
    error           text,
    created_at      timestamptz NOT NULL DEFAULT now()
);

-- ---------- Ask the database (workflow 11) ----------
-- One row per question. Holds every SQL the AI wrote, what the checks said about it, what the
-- database returned and whether the written answer matched the numbers.
CREATE TABLE ai_questions (
    id              serial PRIMARY KEY,
    question        text NOT NULL,
    status          text NOT NULL CHECK (status IN ('answered', 'answer_withheld', 'refused', 'cannot_answer',
                                                    'query_failed', 'ai_failed')),
    attempts        jsonb NOT NULL,           -- each SQL the AI wrote, its checks and what the database said
    final_sql       text,
    row_count       int,
    answer          text,
    answer_checks   jsonb,
    reasons         jsonb NOT NULL DEFAULT '[]',
    model           text,
    input_tokens    int,
    output_tokens   int,
    latency_ms      int,
    created_at      timestamptz NOT NULL DEFAULT now()
);

-- ---------- Retry queue (workflow 12) ----------
-- A call to another system that failed for a reason that may pass (HTTP 5xx, 429, a timeout)
-- waits here instead of being lost or retried blindly. Workflow 12 replays due jobs with
-- exponential backoff and, before replaying a write, checks whether the first try landed after all.
CREATE TABLE retry_queue (
    id              bigserial PRIMARY KEY,
    kind            text NOT NULL CHECK (kind IN ('books_payment')),
    idempotency_key text NOT NULL UNIQUE,     -- the same job can't be queued twice
    payload         jsonb NOT NULL,           -- everything needed to replay the call
    ref             text,                     -- business key, e.g. the bank line id
    status          text NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'running', 'done', 'dead', 'cancelled')),
    attempts        int NOT NULL DEFAULT 1,   -- the original call counts as the first
    max_attempts    int NOT NULL DEFAULT 8,
    next_attempt_at timestamptz NOT NULL,
    locked_at       timestamptz,              -- set while a worker holds the job
    last_status     int,                      -- last HTTP status (null for a network error)
    last_error      text,
    history         jsonb NOT NULL DEFAULT '[]',  -- one entry per attempt
    result          jsonb,
    created_at      timestamptz NOT NULL DEFAULT now(),
    finished_at     timestamptz
);
CREATE INDEX retry_queue_due_idx ON retry_queue (next_attempt_at) WHERE status = 'pending';

-- ---------- Zoho Books sync back (workflow 13) ----------
-- Payments deleted in Zoho Books. Webhooks can arrive out of order: if "deleted" comes before
-- "created", this remembers it so the late "created" is ignored instead of re-adding the payment.
CREATE TABLE books_deleted_payments (
    books_payment_id text PRIMARY KEY,
    deleted_at       timestamptz NOT NULL DEFAULT now(),
    event_id         text
);
