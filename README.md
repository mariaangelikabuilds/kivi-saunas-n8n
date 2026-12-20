# Kivi Saunas operations automation (n8n)

A working, tested set of n8n workflows for the back office of **Kivi Saunas**, a fictional
importer of European saunas, heaters and accessories with a Sydney showroom and a Nowra
warehouse. It connects a web shop, Zoho CRM, Zoho Books, a help desk, a bank statement, an
AI model, Google Cloud Storage and a team chat to one PostgreSQL operations database, and it
watches that data for mistakes.

Everything runs on your machine with one command, offline, against a local mock of Zoho. The
same workflows run against a **real Zoho CRM and Zoho Books account** by switching one settings
file: see [Run it against real Zoho](docs/zoho-setup.md). The web shop, help desk and chat are
local mocks (see [What is real and what is mocked](#what-is-real-and-what-is-mocked)). The
AI step can use the real Claude API ([docs/ai-triage.md](docs/ai-triage.md)) and the export a
real Google Cloud bucket ([docs/google-cloud.md](docs/google-cloud.md)).

## What it does

| Workflow | In one line |
|---|---|
| 01 Web order intake | Saves each paid web order exactly once, replies in ~0.1 s, then links the customer in Zoho CRM |
| 02 Zoho CRM sales order sync | Pulls new and changed showroom, phone and trade orders from Zoho CRM every 15 minutes |
| 03 Invoice orders in Zoho Books | Creates a Books invoice for every paid order that has none, without ever making a duplicate |
| 04 Low stock to draft purchase orders | Works out what to reorder from sales speed and supplier lead times; leaves drafts for a person |
| 05 Support ticket intake | Verifies signed help desk webhooks, matches the ticket to its order, alerts on urgent ones |
| 06 Nightly data checks | Twelve SQL checks; tracks each issue from first seen to resolved; posts a digest |
| 07 Ops status API | Feeds the status page |
| 08 AI enquiry triage | Claude reads free-text enquiries; code checks every answer before a lead and a draft quote are made |
| 09 Bank reconciliation | Matches the bank statement to invoices in SQL, records the payments in Zoho Books, explains the rest |
| 10 Daily sales export to Google Cloud | Signs in as a Google service account and writes each day's sales to Cloud Storage for BigQuery |
| 11 Ask the database | Answers plain-English questions: the AI writes SQL, which is checked and run read-only on reporting views with no personal details |
| 12 Retry queue | Retries Zoho Books payments that failed, with backoff, without ever paying twice; gives up to a person after 8 tries |
| 13 Zoho Books payment sync | Takes Books' webhooks for payments made or deleted in Books, keeps our records in line and reports balance drift |
| 00 Error handler | Any failure in any workflow is logged and posted to chat |
| 90 Zoho access token | Shared OAuth token cache and refresh for the Zoho workflows |

Each workflow has a documentation page in [docs/workflows](docs/workflows/README.md) and the
same notes as a sticky note inside n8n.

## Quick start

Needs Docker (with Compose) and Python 3. Ports 5678, 8080, 5433 and 4443 must be free.

```bash
./scripts/setup.sh        # starts Postgres, the mock APIs, a Cloud Storage emulator and n8n;
                          # imports and activates the workflows
```

Then:

- **n8n editor**: http://localhost:5678 (create a local owner account on first visit)
- **Status page**: http://localhost:8080
- **Database**: `postgresql://kivi:kivi_local_only@localhost:5433/kivi_ops`

Try it:

```bash
# a web order
curl -s -X POST localhost:5678/webhook/webshop/orders \
  -H 'Content-Type: application/json' -H 'X-Kivi-Webshop-Key: local-webshop-key' \
  -d '{"order_id":"WS-90001","customer":{"email":"olivia.reid@example.com","name":"Olivia Reid"},
       "lines":[{"sku":"KS-HTR-9KW","qty":1,"unit_price":2290}],"total":2519}'

# run a scheduled workflow now: crm-sync, invoices, low-stock or data-checks
curl -s -X POST localhost:5678/webhook/ops/run/crm-sync -H 'X-Kivi-Ops-Key: local-ops-key'

# an enquiry for the AI to read: becomes a draft quote in the quotes table. The mock AI knows
# the 20 test enquiries in ai/enquiries.json (this is E-1001); other text goes to review.
curl -s -X POST localhost:5678/webhook/enquiries \
  -H 'Content-Type: application/json' -H 'X-Kivi-Webshop-Key: local-webshop-key' \
  -d '{"enquiry_id":"WEB-1","email":"priya.shah@example.com","name":"Priya Shah","subject":"Quote for indoor sauna",
       "message":"Hi, we'"'"'d like a quote for the 4 person indoor cabin sauna with the 6 kW heater and a control panel. Single phase power in our garage. Postcode 2541. Budget around $15,000. Thanks, Priya Shah 0412 555 101"}'

# reconcile a bank statement (makes one from the open invoices first)
python3 scripts/make_bank_statement.py --make-orders > /tmp/statement.csv
python3 -c "import json;print(json.dumps({'csv':open('/tmp/statement.csv').read()}))" | \
  curl -s -X POST localhost:5678/webhook/finance/bank-feed -H 'Content-Type: application/json' \
       -H 'X-Kivi-Ops-Key: local-ops-key' -d @-

# export yesterday's sales to the Cloud Storage emulator (or send {"from":"YYYY-MM-DD","to":"YYYY-MM-DD"})
curl -s -X POST localhost:5678/webhook/ops/run/gcs-export -H 'X-Kivi-Ops-Key: local-ops-key'

# ask the database a question (the mock AI knows the 14 questions in ai/questions.json)
curl -s -X POST localhost:5678/webhook/ops/ask -H 'Content-Type: application/json' \
     -H 'X-Kivi-Ops-Key: local-ops-key' -d '{"question":"Which products are below their reorder point right now?"}'

# replay Zoho Books payments that failed (also runs every 5 minutes)
curl -s -X POST localhost:5678/webhook/ops/run/retry-queue -H 'X-Kivi-Ops-Key: local-ops-key'

# what the team chat received
curl -s localhost:8080/chat/messages
```

Run it against your own Zoho CRM and Books instead of the mock ([steps](docs/zoho-setup.md)):

```bash
cp .env.zoho.example .env.zoho    # fill in your Zoho client, refresh token and Books org
./scripts/use-real-zoho.sh
python3 scripts/zoho_bootstrap.py --env-file .env.zoho   # loads sample products, contacts, orders
```

Run the whole test suite from a clean database (about 10 minutes):

```bash
./scripts/test.sh
```

## How the job requirements map to this project

| Requirement | Where to look |
|---|---|
| **n8n**: build, modify, maintain, troubleshoot | `workflows/*.json` (generated from `scripts/build_workflows.py`). Webhooks with header auth and HMAC, schedules, sub-workflow, error workflow, Code nodes, HTTP Request with retries, Postgres, If branches, Respond to Webhook. A database-backed retry queue (12) and inbound Zoho Books webhooks (13). |
| **SQL**: joins, aggregations, subqueries, transformations | [Where the SQL is](#where-the-sql-is). `db/functions.sql` (transactional, idempotent ingest functions; reorder view with CTEs), `db/checks/data_quality.sql` (12 checks, upsert and resolve tracking), `db/analytics.sql` (reporting views, a read-only role and a guarded `run_readonly()` with EXPLAIN cost limits), the retry queue (`FOR UPDATE SKIP LOCKED`, exponential backoff with jitter), `db/reports/*.sql` (window functions: `lag`, `rank`, `ntile`, running shares; Sydney-time bucketing; AR aging with a payments subquery), `db/fixes/*.sql` (audited clean-up with `to_jsonb`, `LATERAL`, unique indexes) |
| **JavaScript or Python** | JavaScript in the n8n Code nodes (validation in cents, paging with backoff, HMAC verification, classification) and the mock API server (`mock-apis/server.js`). Python for the seed generator, the anomaly analysis (`analysis/`) with unit tests, and the end-to-end tests. |
| **REST APIs**: HTTP, JSON, auth, webhooks | Google service-account sign-in done by hand (RS256-signed JWT swapped for a token) and the Cloud Storage upload API with MD5 checks; the Claude Messages API with structured output and 429/529 retries; Zoho Books customer payments, sent once and retried later only after checking Books for them (a lost answer is not a failed call), and Books webhooks with a shared secret, idempotent event ids and out-of-order handling; OAuth 2 refresh-token flow with a shared token cache (and the "HTTP 200 with an error" answer Zoho gives for bad credentials); `Zoho-oauthtoken` header auth; pagination; 429 backoff; 401 refresh; batched lookups by id; idempotent invoicing by checking the reference first; inbound webhooks with header keys and HMAC-SHA256 signatures with a replay window; CORS on the status API. |
| **Data analysis**: inconsistencies and anomalies | Bank reconciliation that explains every line it can't match (short paid, paid twice, several possible invoices); the export's independent SQL total check; nightly data checks (`db/checks`), `analysis/anomaly_report.py` (price typos, below-cost sales, robust z-score on daily revenue using median and MAD). Workflow 13 compares invoice balances with Books after every payment event and reports drift. Every planted mistake is listed in [docs/seeded-issues.md](docs/seeded-issues.md) with what found it. |
| **Business processes**: sales, purchasing, inventory, finance, support | Enquiry to lead to draft quote; bank statement to recorded payment, including payments entered or deleted in Books; web and CRM sales into one order table; stock reservation and movements; reorder maths and draft POs; invoicing in Books; accounts receivable aging; ticket triage with order and payment context. |
| **Troubleshooting with logs, root cause** | Every workflow writes to `integration_log`; failures go through the error handler. [INC-001](docs/incidents/INC-001-duplicate-web-orders.md) walks a duplicate-order incident from the log lines to the root cause, the fix and the regression test. |
| **AI tools, checking their results** | Workflow 08 asks Claude for structured output **with the customer's exact words as evidence**, then checks every field in code (evidence really in the message, numbers, products, quantities, email, intent) and applies business rules. Prices never come from the AI. Every call is logged in `ai_runs`. Tested on 20 hand-labelled enquiries where the mock AI gives 8 deliberately wrong answers: all 8 caught ([docs/ai-triage.md](docs/ai-triage.md), [report](analysis/ai_eval_report.md)). Workflow 11 lets the AI write SQL behind five layers of checks, each tested on its own ([docs/ask-the-database.md](docs/ask-the-database.md)). |
| **Documentation** | [docs/workflows](docs/workflows/README.md), sticky notes in every workflow, the incident write-up, comments on every SQL object. |
| **Zoho CRM and Books** (desirable) | Written against Zoho CRM API v8 and Zoho Books API v3: sales order sync with line items, contact and product lookups, Books customers, items, GST and invoices, Books customer payments applied to invoices (workflow 09) with a retry queue (12), Books payment webhooks (13, [docs/books-sync.md](docs/books-sync.md)), CRM leads (08), a Self Client OAuth setup, and a script that loads sample data into a real account ([setup](docs/zoho-setup.md)). Tested end to end against the mock; not yet run against a live account. |
| **HTML/CSS** (desirable) | The status page, `mock-apis/public/index.html` (plain HTML, CSS and JavaScript, light and dark). |
| **Google Cloud** (desirable) | Workflow 10 writes each day's sales to Cloud Storage as partitioned newline-delimited JSON with manifests, signing in as a service account; BigQuery tables and queries for it in [gcp/bigquery.sql](gcp/bigquery.sql). Tested against a local Cloud Storage emulator; not yet run against a real Google Cloud project, and the BigQuery part is not run at all ([docs/google-cloud.md](docs/google-cloud.md)). |

## Architecture

```
 Web shop ──webhook──▶ ┌──────────────┐ ──OAuth / REST──▶ Zoho CRM   (mock or real)
 Enquiries ─webhook──▶ │              │ ──REST─────────▶ Zoho Books (mock or real)
 Help desk ─signed──▶  │     n8n      │ ──REST─────────▶ Claude API (mock or real)
 Bank CSV ──webhook──▶ │ 15 workflows │ ──JWT / REST───▶ Cloud Storage (emulator or real)
 Schedules ──────────▶ │              │ ──webhook──────▶ Team chat  (mock)
 Zoho Books ─webhook─▶ │              │
                       └──────┬───────┘
                              │ SQL
                       ┌──────▼───────┐
                       │  PostgreSQL  │  orders, stock, POs, invoices, payments, tickets,
                       │   kivi_ops   │  enquiries, ai_runs, bank lines, retry_queue, logs
                       └──────▲───────┘
 Status page (HTML) ──GET /webhook/ops-status (workflow 07)
```

Design choices worth knowing:

- **Business rules live in SQL functions** (`db/functions.sql`), called by n8n. Each one runs
  in a single transaction, so an order is either saved whole or not at all, and the rules can
  be tested without n8n.
- **Reply first, slow work after.** Webhook senders get an answer before any call to Zoho.
- **Idempotent everywhere it matters**: web orders (`webhook_events`), CRM sync (upsert on the
  CRM id, cursor only moves after success), Books invoices (look up our order number as the
  reference first and link it, because Books itself allows duplicates), Books payments (sent
  once; a failed one is retried only after looking for it in Books), Books webhooks (event ids,
  tombstones for deletions), tickets (unique help desk id), purchase orders (stock on order counts).
- **People decide the expensive things.** Purchase orders and AI quotes are drafts; data
  problems and bank lines that need judgement are reported with the reason, not
  auto-corrected.
- **AI output is input, not truth.** It's checked like any other untrusted data before it
  reaches the CRM, and prices come from the database. SQL the AI writes runs only on a
  read-only login, on views without personal details.

## What is real and what is mocked

| Real | Mocked |
|---|---|
| n8n (current `n8nio/n8n` image), every workflow, credential and setting | Zoho CRM and Zoho Books **by default**: `mock-apis/server.js` copies the shapes in Zoho's public API docs (CRM v8: `fields` required, no line items in list calls, `Ordered_Items` on the record, 204 for no data; Books v3: `customer_id` and `item_id` required, `page_context`; OAuth errors as HTTP 200). Its error codes are simplified. With `.env.zoho` the workflows call real Zoho instead |
| PostgreSQL 17 with all schema, functions, checks, reports and fixes | Web shop, help desk, bank statement (a generated CSV) and team chat (a webhook that stores messages) |
| Google's service-account sign-in and the Cloud Storage JSON API calls | Cloud Storage **by default** (`fake-gcs-server`, same API) and Google's token endpoint (a mock that checks the JWT's signature and claims). With `.env.gcp` the workflow uses a real bucket |
| | The Claude API **by default**: a mock with fixed answers per test enquiry, 8 deliberately wrong. With `.env.ai` the real API |
| The test suite, which drives every workflow through its real webhooks | The business, its products, customers and orders (generated, fictional) |

The mock can be told to misbehave so the error paths are tested: slow contact lookups,
rate limits (429), revoked tokens (401) and outages (503). See `/admin/config` in
`mock-apis/server.js`.

To run against real Zoho, follow [docs/zoho-setup.md](docs/zoho-setup.md): a Self Client in
the Zoho API console, a refresh token (`scripts/zoho_get_refresh_token.py`), `.env.zoho`,
`scripts/use-real-zoho.sh`, then `scripts/zoho_bootstrap.py` to load the sample data.

## Where the SQL is

All of it is plain PostgreSQL you can open and run on its own:

| File | What it shows |
|---|---|
| [db/schema.sql](db/schema.sql) | 26 tables with keys, checks and comments: orders, lines, stock, movements, POs, invoices, payments, tickets, enquiries, AI runs, quotes, bank lines and matches, the retry queue, Books deletion tombstones, AI questions, exports, logs (plus `fix_audit`, made by the fixes) |
| [db/functions.sql](db/functions.sql) | PL/pgSQL functions the workflows call: web order and CRM upsert in one transaction each, ticket matching, draft POs, AI triage results with quote pricing; **bank reconciliation** (`kivi_reconcile_bank`: reference, multi-invoice and amount-plus-surname matching with word tokens, outstanding balances, a reason for every line it won't match); the **retry queue** (`kivi_claim_retry_jobs` with `SKIP LOCKED`, `kivi_finish_retry_jobs`, backoff in `kivi_retry_delay`); **Books webhooks** (`kivi_apply_books_payment_event`: idempotent, advisory locks, tombstones); views such as `v_reorder_suggestions` (CTEs) and `v_orders_to_invoice` (`json_agg`) |
| [db/analytics.sql](db/analytics.sql) | Reporting views for workflow 11 with no personal details, the `kivi_reader` role, and `analytics.run_readonly()` (refuses a writable connection, EXPLAIN cost limit, row cap) |
| [gcp/bigquery.sql](gcp/bigquery.sql) | BigQuery for the export: external table over the day folders, a partitioned and clustered table, a reconciliation query and a window-function report (not run here) |
| [db/checks/data_quality.sql](db/checks/data_quality.sql) | 12 data checks (duplicates, stock drift, invoice vs order totals, overpayments...) with first-seen and resolved tracking |
| [db/reports/](db/reports) | 7 reports: sales by channel and month, margin, customer value (`rank`, `ntile`), AR aging, reorder, incident trace (`lag`), support load |
| [db/fixes/](db/fixes) | Audited fixes for duplicate orders and customers: copies to `fix_audit`, `LATERAL`, then unique indexes so it can't happen again |

```bash
psql postgresql://kivi:kivi_local_only@localhost:5433/kivi_ops -f db/reports/04_accounts_receivable_aging.sql
```

## What was tested

`./scripts/test.sh` starts from an empty database and runs **198 checks**, all passing on the
last run. Highlights:

- Web intake: created, duplicate, wrong total, fractional quantity, unknown SKU, wrong key,
  email normalised, stock reserved, CRM contact linked after replying.
- INC-001 regression: a 12 s CRM still gets a 0.1 s reply; 3 simultaneous deliveries → 1 order.
- CRM sync: 3 pages, a forced 429, line items read per order, product codes looked up,
  4 created and 1 rejected, cursor moves, a revoked token is refreshed once, a re-sync changes
  nothing, a product with no code is rejected.
- Books: every waiting order invoiced, customers found or created; a lost invoice record is
  re-linked, not duplicated.
- Zoho bootstrap from an empty account: dry run changes nothing, one run creates everything,
  a second creates nothing, a wrong client secret is reported clearly.
- Purchasing: drafts for the low heaters, no duplicates on rerun.
- Tickets: valid signature, tampered body, replayed timestamp, duplicate, classification.
- Error handler: a CRM outage fails loudly, is logged and alerted, and the cursor stays put.
- Data checks find exactly the planted mistakes; the right ones resolve after the workflows
  and fixes run.
- Every SQL report runs; the anomaly report finds both price typos; the Python unit tests pass.
- Fixes apply cleanly, can run twice, put stock back, and the database then refuses a
  duplicate web order.
- AI triage: wrong heater, invented product, three-phase rule, an instruction hidden in a
  message, order questions to support, the API overloaded (retried) and down (kept for a
  person); the 20-enquiry evaluation.
- Bank reconciliation: each kind of line ends where it should, Books shows the invoices
  paid, one Books payment per bank line, the same statement twice pays nothing twice.
- Google Cloud export: files match the database and read back with matching checksums, no
  personal details in them, re-runs replace instead of doubling, bad dates and a badly
  signed JWT are refused, storage down is recorded and alerted and a re-run recovers.
- Ask the database: good answers checked against the raw tables, a wrong column fixed on the
  second try, an invented figure withheld; SQL that deletes, reads customers, hides a second
  statement or a comment, calls a server function, is too expensive or runs too long is
  refused or stopped; the read-only login is tested on its own too.
- Retry queue: Books down, Retry-After, Books back, Books saving a payment but answering 504
  (found, not re-sent), running out of tries, paid by hand while waiting, three runs at once,
  a run that died holding a job. No case pays twice.
- Books sync: hand-entered and deleted payments, the same webhook twice, webhooks out of order,
  a lost webhook found as balance drift, a webhook for a payment still in the retry queue,
  a reconciled payment deleted in Books, an unknown invoice, a wrong secret.

The end-to-end tests also caught three bugs while this was being built, which are now fixed
and covered:

1. The "run now" webhooks returned the chat message's reply instead of the workflow's result,
   because n8n returns the last node that ran. Each workflow now ends with a summary node.
2. Workflow 02 refreshed the Zoho token after a 401 but kept it to itself, so workflow 03 kept
   using the revoked token. The token is now written back to the shared cache, and 03 drops
   the cache when Books says 401.
3. The seed data put a price typo inside one of the duplicate order pairs, so the "duplicate"
   didn't match its original. Duplicates are now kept identical.

Not tested: a live Zoho account (including a real Books workflow rule sending the webhooks), the real Claude API and a real Google Cloud project (the
code is written for each, with setup steps above), BigQuery, a real web shop, help desk or
bank feed, n8n in queue mode or under load.

## Before using anything like this for real

- Replace every value in `n8n/credentials.json` and `docker-compose.yml` (they are local demo
  values) and keep secrets in n8n credentials or a secret manager. `.env.zoho`, `.env.ai`,
  `.env.gcp` and `gcp/*.json` are for a local trial only and are never committed.
- Give the Google service account access to the one bucket only, and rotate its key.
- Put n8n behind HTTPS and turn on its user management.
- Void the duplicate invoices in Books as well when running a fix like `db/fixes/001`.

## Layout

```
docker-compose.yml        Postgres, mock APIs, Cloud Storage emulator, n8n
.env.*.example            settings for real Zoho (.env.zoho), Claude API (.env.ai), Google Cloud (.env.gcp)
scripts/                  setup, test, apply-fixes, export_csv, build_workflows.py, generate_seed.py,
                          use-real-zoho.sh, zoho_bootstrap.py, zoho_get_refresh_token.py, zoho_api.py,
                          use-real-ai.sh, ai_eval.py, make_bank_statement.py
ai/enquiries.json         20 labelled test enquiries for the AI evaluation
ai/questions.json         14 test questions for Ask the database (several deliberately bad)
gcp/                      BigQuery SQL; local throwaway key maker (keys themselves are not committed)
zoho/sample_data.json     sample CRM contacts and sales orders (used by the mock and the bootstrap)
workflows/                the n8n workflows (JSON, generated by scripts/build_workflows.py)
n8n/credentials.json      local demo credentials, imported by setup
db/schema.sql             tables
db/functions.sql          ingest and upsert functions, views, retry queue, Books sync
db/analytics.sql          read-only reporting views and role for Ask the database
db/checks/                the 12 data checks
db/reports/               7 reporting queries
db/fixes/                 audited one-off data fixes
db/seed.sql               generated demo data (with planted mistakes)
analysis/                 Python anomaly report and its tests; the AI evaluation report
mock-apis/                mock Zoho, Claude API, Google token endpoint, chat, and the status page
tests/test_e2e.py         end-to-end tests
docs/                     workflow pages, Zoho, Books sync, AI, Ask the database and Google Cloud guides, incident write-up,
                          seeded-issue answer key
```

## How this was built

Built with an AI coding assistant (Claude Code). Every behaviour described here is checked
by the test suite rather than taken on trust, which is how the three bugs above were found.
