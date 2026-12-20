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
    active          boolean NOT NULL DEFAULT true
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
    created_by      text NOT NULL DEFAULT 'manual'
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
    method          text NOT NULL CHECK (method IN ('card', 'bank_transfer', 'finance')),
    reference       text,
    paid_at         timestamptz NOT NULL DEFAULT now()
);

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
