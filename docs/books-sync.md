# Zoho Books: retries and syncing payments back (workflows 12 and 13)

Workflow 09 records bank payments in Zoho Books. Two things can go wrong after that, and each
has its own workflow:

1. **Books doesn't answer** when we create the payment. Workflow 12 retries later, safely.
2. **Someone changes payments in Books directly** (records a card payment, deletes a mistake).
   Workflow 13 receives Books' webhook and brings our records in line.

## How the two fit together

```
 bank line ─▶ 09 ─POST payment─▶ Books ──ok──▶ recorded, line matched
                      │
                      └─ 5xx / 429 / timeout ─▶ retry_queue (line "queued")
                                                   │ every 5 min
                                                   ▼
                                  12: already in Books? ─yes─▶ done, nothing re-sent
                                      balances still owed? ─no─▶ dead, line to review
                                      POST once ─▶ done / try later / dead
 Books ─webhook─▶ 13: our KIVI-BANK reference? ─▶ link to the bank line, cancel any queued job
                      someone else's payment?  ─▶ save it (source books_sync)
                      deleted?                 ─▶ tombstone; remove it, or review if reconciled
                      then compare balances with Books ─▶ drift becomes a data issue
```

The reference `KIVI-BANK-<bank line id>` on every payment we create is what lets both
workflows recognise our own payments in Books. A unique index on
`payments (books_payment_id, invoice_id)` means that if 09, 12 and 13 all see the same Books
payment, it is still saved once.

## Setting up the webhook in a real Zoho Books

Zoho Books sends webhooks from **workflow rules** (Settings > Automation > Workflow Rules). The
help pages list Created, Edited and Deleted as event triggers and webhooks as an action. I
haven't confirmed in a live account that the customer payments module offers both Created and
Deleted, so check that first.

1. In Books, add a workflow rule on customer payments (payments received), triggered when a
   payment is **created**, with a webhook action:
   - URL: `https://<your n8n>/webhook/zoho/books-payments`
   - Method: POST, body as JSON
   - Header `X-Kivi-Books-Secret` with a long random value; put the same value in the n8n
     credential "Zoho Books webhook secret"
   - Body: build `{event_id, event_type, data: {payment: {...}}}` from the rule's placeholders:
     `event_type` fixed to `customer_payment.created`, the payment's id, amount, mode,
     reference, date, and the invoices it is applied to. `event_id` must be unique per event;
     if no event id placeholder is offered, use the payment id plus the event type.
2. A second rule for **deleted**, with `event_type` set to `customer_payment.deleted`.
3. Record a test payment in Books on a test invoice and check `integration_log` and the chat.

If a deletion trigger isn't available, a payment deleted in Books only shows up when another
payment event touches the same invoice (as balance drift). That gap is written down rather
than hidden.

## Trying it locally

The mock sends the webhooks itself. Its admin endpoints act like someone using Books:

```bash
# someone records a card payment in Books (the webhook is sent at once)
curl -s -X POST localhost:8080/admin/books/record-payment -H 'Content-Type: application/json' \
     -d '{"invoice_number":"<an open invoice number>","payment_mode":"creditcard","reference_number":"EFTPOS 4471"}'
# ...deletes it (use the payment_id from the answer)
curl -s -X POST localhost:8080/admin/books/delete-payment -H 'Content-Type: application/json' \
     -d '{"payment_id":"..."}'
# make Books go down, then send a bank statement to workflow 09 and run the queue
curl -s -X POST localhost:8080/admin/config -H 'Content-Type: application/json' -d '{"booksPaymentOutage":true}'
curl -s -X POST localhost:5678/webhook/ops/run/retry-queue -H 'X-Kivi-Ops-Key: local-ops-key'
```

Other switches in `/admin/config`: `booksPaymentFailNext` (the next N payments get 503),
`booksPaymentSaveThenTimeout` (saves the payment, then answers 504), `booksRetryAfterSeconds`
and `booksWebhooks` (off to simulate lost webhooks; `/admin/books/deliver` sends a stored one
later, in any order).
