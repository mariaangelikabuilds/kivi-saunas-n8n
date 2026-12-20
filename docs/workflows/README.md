# Workflow documentation

One page per workflow. Every page has the same parts, so anyone picking up a workflow
later can find what it does, what it touches and what to check when it breaks.

| # | Workflow | Trigger | Writes to |
|---|---|---|---|
| 00 | [Error handler](00-error-handler.md) | Any other workflow fails | `integration_log`, team chat |
| 01 | [Web order intake](01-web-order-intake.md) | Web shop webhook | orders, customers, stock, Zoho CRM link |
| 02 | [Zoho CRM sales order sync](02-zoho-crm-sales-order-sync.md) | Every 15 min / run now | orders, stock, sync cursor |
| 03 | [Invoice orders in Zoho Books](03-invoice-orders-in-zoho-books.md) | Every hour / run now | Zoho Books invoices, `invoices` |
| 04 | [Low stock to draft purchase orders](04-low-stock-to-draft-purchase-orders.md) | Daily 7:00 / run now | draft purchase orders, chat |
| 05 | [Support ticket intake](05-support-ticket-intake.md) | Help desk webhook (signed) | `support_tickets`, chat |
| 06 | [Nightly data checks](06-nightly-data-checks.md) | Nightly 2:00 / run now | `dq_issues`, chat digest |
| 07 | [Ops status API](07-ops-status-api.md) | GET from the status page | nothing (read only) |
| 08 | [AI enquiry triage](08-ai-enquiry-triage.md) | Website enquiry webhook | `enquiries`, `ai_runs`, draft quotes, Zoho CRM leads, chat |
| 09 | [Bank reconciliation](09-bank-reconciliation.md) | Bank statement CSV (webhook) | `bank_transactions`, payments, Zoho Books payments, chat |
| 10 | [Daily sales export to Google Cloud](10-daily-sales-export-to-google-cloud.md) | Nightly 3:00 / run now | Cloud Storage files, `export_runs`, chat on failure |
| 11 | [Ask the database](11-ask-the-database.md) | Question webhook | `ai_questions`, chat on refusals (reads `analytics` views only) |
| 12 | [Retry queue](12-retry-queue.md) | Every 5 min / run now | `retry_queue`, payments, Zoho Books payments, chat |
| 13 | [Zoho Books payment sync](13-zoho-books-payment-sync.md) | Zoho Books webhook (shared secret) | payments, invoices, bank lines, `dq_issues`, chat |
| 14 | [PO approvals](14-po-approvals.md) | Every 15 min / run now / approval link | `po_approvals`, purchase orders, Zoho Books POs, chat |
| 15 | [Delivery planning](15-delivery-planning.md) | Weekdays 6:00 / run now | `deliveries`, carrier bookings, chat |
| 90 | [Zoho access token](90-zoho-access-token.md) | Called by 01, 02, 03, 08, 09, 12, 13, 14 | token cache in `sync_state` |

All times are Sydney time (`GENERIC_TIMEZONE=Australia/Sydney`). Every workflow except 00
names 00 as its error workflow, and every one writes what it did to `integration_log`.
Each workflow also carries the short version of its page as a sticky note in the n8n editor.
