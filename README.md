<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/header-dark.png">
  <img alt="Kivi Saunas / Operations. The back office of a made-up sauna importer, run on n8n: 17 workflows, 31 tables, every end-to-end check passing." src="docs/img/header-light.png">
</picture>

# Kivi Saunas operations automation (n8n)

I built this to show how I'd run the back office of a small importer on n8n. Kivi Saunas is made up: it imports European saunas, heaters and accessories and has a showroom in Sydney and a warehouse in Nowra. The workflows connect its web shop, Zoho CRM, Zoho Books, a help desk, a bank statement, an AI model, Google Cloud Storage and a team chat to one PostgreSQL operations database, and they keep an eye on that data for mistakes.

It all runs on your machine with one command, offline, against a local mock of Zoho. If you have a **real Zoho CRM and Zoho Books account**, the same workflows run against it once you switch one settings file: see [Run it against real Zoho](docs/zoho-setup.md). The web shop, help desk and chat stay mocked (more in [What is real and what is mocked](#what-is-real-and-what-is-mocked)). The AI step can call the real Claude API ([docs/ai-triage.md](docs/ai-triage.md)), and the export can write to a real Google Cloud bucket ([docs/google-cloud.md](docs/google-cloud.md)).

## If you're hiring, start here

I build n8n automations that a small business can trust with its orders and its money. In this project that means:

- A web order is saved once, even when the shop sends it three times at once ([how I found and fixed that](docs/incidents/INC-001-duplicate-web-orders.md)).
- A payment goes into Zoho Books once, even when Books saves it and then times out before answering ([retry queue](docs/workflows/12-retry-queue.md)).
- The AI reads customer enquiries, but it can't invent a product or set a price. I gave it 8 wrong answers on purpose and the checks caught all 8 ([AI triage](docs/ai-triage.md)).
- The bank statement gets matched to invoices, and every line that can't be matched comes with a reason a person can act on ([workflow 09](docs/workflows/09-bank-reconciliation.md)).
- Bad data gets found every night and tracked until someone fixes it ([data checks](docs/workflows/06-nightly-data-checks.md)).
- A $60,000 purchase order needs a yes from ops and finance in chat. If someone's away it goes to their backup after a business day, and the person who raised it can't approve it ([workflow 14](docs/workflows/14-po-approvals.md)).

If you only have five minutes:

1. Skim [the workflows](#the-workflows) below.
2. Read the [INC-001 incident write-up](docs/incidents/INC-001-duplicate-web-orders.md) to see how I troubleshoot from the logs to the root cause.
3. Look at [Ask the database](docs/ask-the-database.md) to see how I let an AI write SQL without letting it break anything.
4. Open [db/functions.sql](db/functions.sql) for the SQL behind the bank matching, the retry queue and the Books sync.
5. Check [What I tested](#what-i-tested): 237 checks, all passing on the last run.

## The workflows

| Workflow | What it does |
|---|---|
| 01 Web order intake | Saves each paid web order exactly once, answers in about 0.1 s, then links the customer in Zoho CRM |
| 02 Zoho CRM sales order sync | Pulls new and changed showroom, phone and trade orders from Zoho CRM every 15 minutes |
| 03 Invoice orders in Zoho Books | Makes a Books invoice for every paid order that doesn't have one, and never a duplicate |
| 04 Low stock to draft purchase orders | Works out what to reorder from how fast things sell and supplier lead times, then leaves drafts for a person |
| 05 Support ticket intake | Checks the help desk's signed webhooks, matches each ticket to its order and flags urgent ones |
| 06 Nightly data checks | Runs twelve SQL checks, tracks each issue from the day it shows up until it's fixed, and posts a digest |
| 07 Ops status API | Feeds the status page |
| 08 AI enquiry triage | Claude reads free-text enquiries, and code checks every answer before a lead and a draft quote get made |
| 09 Bank reconciliation | Matches the bank statement to invoices in SQL, records the payments in Zoho Books and explains whatever it couldn't match |
| 10 Daily sales export to Google Cloud | Signs in as a Google service account and writes each day's sales to Cloud Storage for BigQuery |
| 11 Ask the database | Answers questions in plain English: the AI writes the SQL, and it's checked and run read-only on reporting views with no personal details |
| 12 Retry queue | Retries Zoho Books payments that failed, with backoff, without ever paying twice, and hands them to a person after 8 tries |
| 13 Zoho Books payment sync | Takes Books' webhooks for payments made or deleted in Books, keeps our records in line and reports balance drift |
| 14 PO approvals | Asks the right people to approve a purchase order in chat, reminds them, hands it to a backup when they're away, then sends it to the supplier through Zoho Books |
| 15 Delivery planning | Fills the Nowra truck runs by area and capacity, books freight for everything else, and cancels the booking if the order is cancelled |
| 00 Error handler | Logs any failure in any workflow and posts it to chat |
| 90 Zoho access token | Shared OAuth token cache and refresh for the Zoho workflows |

Every workflow has its own page in [docs/workflows](docs/workflows/README.md), and the same notes sit on a sticky note inside n8n.

## The status page

Workflow 07 feeds a small status page at http://localhost:8080. It shows today's orders and revenue, what's waiting on a person, the open data issues, when each workflow last ran, and the latest warnings and errors. It follows your system's light or dark setting and works on a phone.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/img/status-desktop-dark.png">
  <img alt="The Kivi Saunas operations status page on a desktop: four figures across the top, a table of work waiting on a person, open data issues, workflow runs and recent warnings." src="docs/img/status-desktop-light.png">
</picture>

<img alt="The same status page on a phone, with the tables stacked." src="docs/img/status-phone.png" width="300">

## Quick start

You need Docker (with Compose) and Python 3, and ports 5678, 8080, 5433 and 4443 free.

```bash
./scripts/setup.sh        # starts Postgres, the mock APIs, a Cloud Storage emulator and n8n;
                          # imports and activates the workflows
```

Then open:

- the n8n editor at http://localhost:5678 (it asks you to make a local owner account the first time)
- the status page at http://localhost:8080
- the database at `postgresql://kivi:kivi_local_only@localhost:5433/kivi_ops`

Some things to try:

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

To run it against your own Zoho CRM and Books instead of the mock ([steps](docs/zoho-setup.md)):

```bash
cp .env.zoho.example .env.zoho    # fill in your Zoho client, refresh token and Books org
./scripts/use-real-zoho.sh
python3 scripts/zoho_bootstrap.py --env-file .env.zoho   # loads sample products, contacts, orders
```

To run the whole test suite from a clean database (it takes about 10 minutes):

```bash
./scripts/test.sh
```

## Skills, and where to see them

| Requirement | Where to look |
|---|---|
| n8n: build, modify, maintain, troubleshoot | `workflows/*.json`, generated from `scripts/build_workflows.py`. Webhooks with header auth and HMAC, schedules, a sub-workflow, an error workflow, Code nodes, HTTP Request with retries, Postgres, If branches and Respond to Webhook. Also a retry queue kept in the database (12) and incoming Zoho Books webhooks (13). |
| SQL: joins, aggregations, subqueries, transformations | See [Where the SQL is](#where-the-sql-is). `db/functions.sql` has ingest functions that run in one transaction and are safe to repeat, plus a reorder view built with CTEs. `db/checks/data_quality.sql` has the 12 checks with upsert and resolve tracking. `db/analytics.sql` has reporting views, a read-only role and a guarded `run_readonly()` with EXPLAIN cost limits. The retry queue uses `FOR UPDATE SKIP LOCKED` and exponential backoff with jitter. `db/reports/*.sql` uses window functions (`lag`, `rank`, `ntile`, running shares), Sydney-time bucketing and AR aging with a payments subquery. `db/fixes/*.sql` does audited clean-up with `to_jsonb`, `LATERAL` and unique indexes. |
| JavaScript or Python | JavaScript in the n8n Code nodes (validation in cents, paging with backoff, HMAC checks, classification) and in the mock API server (`mock-apis/server.js`). Python for the seed generator, the anomaly analysis in `analysis/` with its unit tests, and the end-to-end tests. |
| REST APIs: HTTP, JSON, auth, webhooks | Google's service-account sign-in done by hand (an RS256-signed JWT swapped for a token) and the Cloud Storage upload API with MD5 checks. The Claude Messages API with structured output and retries on 429 and 529. Zoho Books customer payments, sent once and only retried after checking Books for them, because a lost answer isn't the same as a failed call. Books webhooks with a shared secret, event ids so nothing is applied twice, and handling for events that arrive out of order. The OAuth 2 refresh-token flow with a shared token cache, including the "HTTP 200 with an error" answer Zoho gives for bad credentials. `Zoho-oauthtoken` header auth, pagination, 429 backoff, 401 refresh, batched lookups by id, and invoicing that checks the reference first so it can't double up. Incoming webhooks with header keys and HMAC-SHA256 signatures with a replay window. CORS on the status API. |
| Data analysis: inconsistencies and anomalies | Bank reconciliation explains every line it can't match (short paid, paid twice, more than one possible invoice). The export checks its own total with a separate SQL query. There are nightly data checks (`db/checks`) and `analysis/anomaly_report.py`, which finds price typos, sales below cost, and odd days in revenue with a robust z-score (median and MAD). Workflow 13 compares invoice balances with Books after every payment event and reports drift. I listed every mistake I planted in [docs/seeded-issues.md](docs/seeded-issues.md), with what found it. |
| Business processes: sales, purchasing, inventory, finance, support | Enquiry to lead to draft quote. Bank statement to recorded payment, including payments entered or deleted in Books. Web and CRM sales in one order table. Stock reservations and movements. Reorder maths and draft POs. Invoicing in Books. Accounts receivable aging. Ticket triage with the order and payment in view. |
| Troubleshooting with logs, root cause | Every workflow writes to `integration_log`, and failures go through the error handler. [INC-001](docs/incidents/INC-001-duplicate-web-orders.md) follows a duplicate-order incident from the log lines to the root cause, the fix and the regression test. |
| AI tools, checking their results | Workflow 08 asks Claude for structured output **with the customer's exact words as evidence**, then checks every field in code (that the evidence is really in the message, numbers, products, quantities, email, intent) and applies the business rules. Prices never come from the AI. Every call is logged in `ai_runs`. I tested it on 20 enquiries I labelled by hand, where the mock AI gives 8 answers that are wrong on purpose, and it caught all 8 ([docs/ai-triage.md](docs/ai-triage.md), [report](analysis/ai_eval_report.md)). Workflow 11 lets the AI write SQL behind five layers of checks, and each layer is tested on its own ([docs/ask-the-database.md](docs/ask-the-database.md)). |
| Documentation | [docs/workflows](docs/workflows/README.md), sticky notes in every workflow, the incident write-up and comments on every SQL object. |
| Zoho CRM and Books (desirable) | Written against Zoho CRM API v8 and Zoho Books API v3: sales order sync with line items, contact and product lookups, Books customers, items, GST and invoices, Books customer payments applied to invoices (workflow 09) with a retry queue (12), Books payment webhooks (13, [docs/books-sync.md](docs/books-sync.md)), CRM leads (08), a Self Client OAuth setup, and a script that loads sample data into a real account ([setup](docs/zoho-setup.md)). Tested end to end against the mock. I haven't run it against a live account yet. |
| HTML/CSS (desirable) | The status page, `mock-apis/public/index.html`: plain HTML, CSS and JavaScript, light and dark. |
| Google Cloud (desirable) | Workflow 10 signs in as a service account and writes each day's sales to Cloud Storage as partitioned newline-delimited JSON with manifests. The BigQuery tables and queries for it are in [gcp/bigquery.sql](gcp/bigquery.sql). Tested against a local Cloud Storage emulator. I haven't run it against a real Google Cloud project yet, and the BigQuery part isn't run at all ([docs/google-cloud.md](docs/google-cloud.md)). |

## Architecture

```
 Web shop ──webhook──▶ ┌──────────────┐ ──OAuth / REST──▶ Zoho CRM   (mock or real)
 Enquiries ─webhook──▶ │              │ ──REST─────────▶ Zoho Books (mock or real)
 Help desk ─signed──▶  │     n8n      │ ──REST─────────▶ Claude API (mock or real)
 Bank CSV ──webhook──▶ │ 17 workflows │ ──JWT / REST───▶ Cloud Storage (emulator or real)
 Schedules ──────────▶ │              │ ──webhook──────▶ Team chat  (mock)
 Approval links ─────▶ │              │ ──REST─────────▶ Freight carrier (mock)
 Zoho Books ─webhook─▶ │              │
                       └──────┬───────┘
                              │ SQL
                       ┌──────▼───────┐
                       │  PostgreSQL  │  orders, stock, POs, invoices, payments, tickets,
                       │   kivi_ops   │  enquiries, ai_runs, bank lines, retry_queue, logs,
                       │              │  approvals, deliveries
                       └──────▲───────┘
 Status page (HTML) ──GET /webhook/ops-status (workflow 07)
```

A few choices worth knowing about:

- **The business rules live in SQL functions** (`db/functions.sql`) that n8n calls. Each one runs in a single transaction, so an order is either saved whole or not at all, and I can test the rules without n8n.
- **Answer first, do the slow work after.** Anything sending a webhook gets its answer before any call to Zoho.
- **Nothing happens twice where it matters.** Web orders go through `webhook_events`. The CRM sync upserts on the CRM id and only moves its cursor after a run succeeds. Books invoices look up our order number as the reference first and link it, because Books itself will happily make duplicates. Books payments are sent once, and a failed one is only retried after looking for it in Books. Books webhooks use event ids, with tombstones for deletions. Tickets use the help desk's unique id, and purchase orders count stock that's already on order.
- **People make the expensive decisions.** Purchase orders and AI quotes are drafts. Data problems and bank lines that need judgement get reported with the reason, and nothing corrects them automatically.
- **I treat AI output as input, not truth.** It's checked like any other untrusted data before it reaches the CRM, and prices come from the database. SQL the AI writes only runs on a read-only login, on views with no personal details.

## What is real and what is mocked

| Real | Mocked |
|---|---|
| n8n (current `n8nio/n8n` image), every workflow, credential and setting | Zoho CRM and Zoho Books **by default**. `mock-apis/server.js` copies the shapes in Zoho's public API docs (CRM v8: `fields` required, no line items in list calls, `Ordered_Items` on the record, 204 for no data; Books v3: `customer_id` and `item_id` required, `page_context`; OAuth errors as HTTP 200). Its error codes are simpler than Zoho's. With `.env.zoho` the workflows call real Zoho instead |
| PostgreSQL 17 with all the schema, functions, checks, reports and fixes | The web shop, help desk, bank statement (a generated CSV) and team chat (a webhook that stores messages) |
| Google's service-account sign-in and the Cloud Storage JSON API calls | Cloud Storage **by default** (`fake-gcs-server`, same API) and Google's token endpoint (a mock that checks the JWT's signature and claims). With `.env.gcp` the workflow uses a real bucket |
| | A freight carrier's booking API (quotes, bookings with idempotency keys, 429s, timeouts and expired quotes on request) |
| | The Claude API **by default**: a mock with fixed answers for each test enquiry, 8 of them wrong on purpose. With `.env.ai` it's the real API |
| The test suite, which drives every workflow through its real webhooks | The business, its products, customers and orders (generated and made up) |

You can tell the mock to misbehave so the error paths get tested: slow contact lookups, rate limits (429), revoked tokens (401) and outages (503). See `/admin/config` in `mock-apis/server.js`.

To run it against real Zoho, follow [docs/zoho-setup.md](docs/zoho-setup.md): a Self Client in the Zoho API console, a refresh token (`scripts/zoho_get_refresh_token.py`), `.env.zoho`, `scripts/use-real-zoho.sh`, then `scripts/zoho_bootstrap.py` to load the sample data.

## Where the SQL is

It's all plain PostgreSQL that you can open and run on its own:

| File | What's in it |
|---|---|
| [db/schema.sql](db/schema.sql) | 26 tables with keys, checks and comments: orders, lines, stock, movements, POs, invoices, payments, tickets, enquiries, AI runs, quotes, bank lines and matches, the retry queue, Books deletion tombstones, AI questions, exports and logs (plus `fix_audit`, which the fixes create) |
| [db/functions.sql](db/functions.sql) | The PL/pgSQL functions the workflows call. Web order and CRM upserts, each in one transaction. Ticket matching, draft POs, and AI triage results with quote pricing. **Bank reconciliation** (`kivi_reconcile_bank`): matching by reference, across several invoices, and by amount plus surname using word tokens, with outstanding balances and a reason for every line it won't match. The **retry queue** (`kivi_claim_retry_jobs` with `SKIP LOCKED`, `kivi_finish_retry_jobs`, and the backoff in `kivi_retry_delay`). **Books webhooks** (`kivi_apply_books_payment_event`, which is safe to repeat and uses advisory locks and tombstones). Views such as `v_reorder_suggestions` (CTEs) and `v_orders_to_invoice` (`json_agg`) |
| [db/logistics.sql](db/logistics.sql) | 5 more tables and the functions for workflows 14 and 15: approval rules by amount, business hours with public holidays, reminder and backup timers, one-time links stored as hashes, and the delivery planner that packs truck runs by area, weekday and cubic metres before the rest goes to freight |
| [db/analytics.sql](db/analytics.sql) | Reporting views for workflow 11 with no personal details, the `kivi_reader` role, and `analytics.run_readonly()`, which refuses a writable connection and has an EXPLAIN cost limit and a row cap |
| [gcp/bigquery.sql](gcp/bigquery.sql) | BigQuery for the export: an external table over the day folders, a partitioned and clustered table, a reconciliation query and a window-function report (not run here) |
| [db/checks/data_quality.sql](db/checks/data_quality.sql) | 12 data checks (duplicates, stock drift, invoice vs order totals, overpayments and more), tracking when each issue was first seen and when it was resolved |
| [db/reports/](db/reports) | 7 reports: sales by channel and month, margin, customer value (`rank`, `ntile`), AR aging, reorder, incident trace (`lag`) and support load |
| [db/fixes/](db/fixes) | Audited fixes for duplicate orders and customers. They copy the rows to `fix_audit`, use `LATERAL`, then add unique indexes so it can't happen again |

```bash
psql postgresql://kivi:kivi_local_only@localhost:5433/kivi_ops -f db/reports/04_accounts_receivable_aging.sql
```

## What I tested

`./scripts/test.sh` starts from an empty database and runs **237 checks**. All of them passed on the last run. The main ones:

- Web intake: created, duplicate, wrong total, fractional quantity, unknown SKU, wrong key, email normalised, stock reserved, CRM contact linked after answering.
- INC-001 regression: a CRM that takes 12 s still gets a 0.1 s answer, and 3 deliveries of the same order at once make 1 order.
- CRM sync: 3 pages, a forced 429, line items read per order, product codes looked up, 4 created and 1 rejected, the cursor moves, a revoked token gets refreshed once, a second sync changes nothing, and a product with no code is rejected.
- Books: every waiting order gets invoiced and customers are found or created. A lost invoice record gets linked again instead of duplicated.
- Zoho bootstrap from an empty account: a dry run changes nothing, one run creates everything, a second run creates nothing, and a wrong client secret is reported clearly.
- Purchasing: drafts for the heaters that are running low, and no duplicates when it runs again.
- Tickets: valid signature, tampered body, replayed timestamp, duplicate and classification.
- Error handler: a CRM outage fails loudly, gets logged and alerted, and the cursor stays where it was.
- Data checks find exactly the mistakes I planted, and the right ones resolve after the workflows and fixes run.
- Every SQL report runs, the anomaly report finds both price typos, and the Python unit tests pass.
- Fixes apply cleanly, can run twice and put stock back, and after them the database refuses a duplicate web order.
- AI triage: the wrong heater, a product that doesn't exist, the three-phase rule, an instruction hidden in a message, order questions sent to support, the API overloaded (retried) and down (kept for a person), plus the 20-enquiry evaluation.
- Bank reconciliation: every kind of line ends up where it should, Books shows the invoices paid, there's one Books payment per bank line, and the same statement sent twice pays nothing twice.
- Google Cloud export: the files match the database and read back with matching checksums, there are no personal details in them, a re-run replaces files instead of doubling them, bad dates and a badly signed JWT are refused, and when storage is down it's recorded and alerted and a re-run recovers.
- Ask the database: good answers are checked against the raw tables, a wrong column is fixed on the second try, and an invented figure is held back. SQL that deletes, reads customers, hides a second statement or a comment, calls a server function, costs too much or runs too long is refused or stopped. The read-only login is tested on its own too.
- Retry queue: Books down, Retry-After, Books back, Books saving a payment but answering 504 (found, not sent again), running out of tries, paid by hand while waiting, three runs at once, and a run that died holding a job. None of them pays twice.
- PO approvals: who gets asked at each amount, the person who raised a PO never approving it, a chat link preview that can't approve anything, a PO edited after the links went out, reminders and a hand-off to the backup counted in business hours with public holidays, a link clicked twice, a rejection with its reason, an expired request asked again, and Books down when the PO is sent. Each approved PO reaches Books and the supplier once.
- Delivery planning: truck runs filled by area, weekday and cubic metres without going over, holidays skipped, a second plan changing nothing, cancelled orders giving their slot back or cancelling their freight, and the carrier failing every way the mock can (expired quote, saved then timed out, 429, a postcode it won't serve, and a crash after booking). None of them books twice.
- Books sync: payments entered and deleted by hand, the same webhook twice, webhooks out of order, a lost webhook found as balance drift, a webhook for a payment still in the retry queue, a reconciled payment deleted in Books, an unknown invoice and a wrong secret.

The end-to-end tests also caught four bugs while I was building this. They're fixed now and covered by tests:

1. The "run now" webhooks gave back the chat message's reply instead of the workflow's result, because n8n returns whatever node ran last. Each workflow now ends with a summary node.
2. Workflow 02 refreshed the Zoho token after a 401 but kept the new one to itself, so workflow 03 kept using the revoked token. The token now goes back into the shared cache, and 03 clears the cache when Books says 401.
3. The seed data put a price typo inside one of the duplicate order pairs, so the "duplicate" didn't match its original. Duplicates are now kept identical.
4. Delivery dates came out a day early. Postgres dates reached n8n as midnight UTC, which is the day before in Sydney, so a Tuesday run showed up as Monday and the freight pickup was booked for the wrong day. The queries now hand n8n the date as plain text.

What I haven't tested: a live Zoho account (including a real Books workflow rule sending the webhooks), the real Claude API, a real Google Cloud project, BigQuery, a real web shop, help desk or bank feed, and n8n in queue mode or under load. The code is written for Zoho, the Claude API and Google Cloud, and the setup steps for each are above.

## Before using anything like this for real

- Replace every value in `n8n/credentials.json` and `docker-compose.yml`, since they're local demo values, and keep secrets in n8n credentials or a secret manager. `.env.zoho`, `.env.ai`, `.env.gcp` and `gcp/*.json` are only for a local trial and never get committed.
- Give the Google service account access to the one bucket only, and rotate its key.
- Put n8n behind HTTPS and turn on its user management.
- When you run a fix like `db/fixes/001`, void the duplicate invoices in Books as well.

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
db/logistics.sql          PO approvals and delivery planning: tables, timers, planner
db/analytics.sql          read-only reporting views and role for Ask the database
db/checks/                the 12 data checks
db/reports/               7 reporting queries
db/fixes/                 audited one-off data fixes
db/seed.sql               generated demo data (with planted mistakes)
analysis/                 Python anomaly report and its tests; the AI evaluation report
mock-apis/                mock Zoho, Claude API, Google token endpoint, freight carrier, chat, and the status page
tests/test_e2e.py         end-to-end tests
docs/                     workflow pages, Zoho, Books sync, AI, Ask the database and Google Cloud guides, incident write-up,
                          seeded-issue answer key, and the README images (docs/img)
```

## How I built it

I used an AI coding assistant (Claude Code) while building this. I didn't take its word for anything: every behaviour described here is checked by the test suite, and that's how the four bugs above got caught.
