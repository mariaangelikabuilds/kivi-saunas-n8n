# 13 Zoho Books payment sync

**Purpose.** Keep our payments in step when someone records or deletes a payment directly in
Zoho Books, so the database and Books agree on what each customer owes.

**Trigger.** `POST /webhook/zoho/books-payments` with header `X-Kivi-Books-Secret`, sent by a
Zoho Books workflow rule on customer payments ([setup](../books-sync.md)). Body:
`{event_id, event_type: customer_payment.created | customer_payment.deleted, data: {payment}}`.

**Steps.**
1. *Apply the event*: `kivi_apply_books_payment_event()` in one transaction:
   - a repeated `event_id` changes nothing (`duplicate`);
   - one advisory lock per Books payment, so a `created` and a `deleted` for the same payment
     can't interleave;
   - **created**, with our reference `KIVI-BANK-<id>`: a payment workflow 09 or 12 made. It is
     linked to its bank line (`linked`), and if the retry queue was still holding that payment
     the job is cancelled (`linked_queued_job`). Already known: `already_known`;
   - **created**, any other reference: entered by hand in Books. Saved as a payment with
     source `books_sync` and the invoice's status updated (`recorded`). On an invoice we don't
     have: a data issue `books_payment_unknown_invoice` (`no_local_invoice`);
   - **deleted**: a tombstone is kept, so a `created` that arrives late is ignored
     (`ignored_deleted`). A hand-entered payment is removed and the invoice reopened
     (`removed`). A payment that came from our bank reconciliation is **not** removed: the bank
     line goes back to review and a high data issue `books_payment_deleted` is raised, because
     the money really is in the bank (`needs_review`).
2. *Valid event?* No: 400. A wrong secret gets 403 from the webhook node.
3. *Changed our records?* Yes: *Compare balances with Books* reads each touched invoice in
   Books, and *Record balance drift* raises or resolves a `books_balance_drift` data issue when
   the two balances differ (for example after a webhook that never arrived).
4. *Decide what to tell finance*, *Tell finance* (deleted reconciled payments, unknown invoices,
   our reference on a payment that doesn't match its bank line, drift), *Log the event*,
   *Reply to Books* with 200 and the outcome.

**Writes.** `payments`, `invoices.status`, `bank_transactions`, `retry_queue`,
`books_deleted_payments`, `webhook_events`, `dq_issues`, chat, `integration_log`.

**Tested by.** "13 Zoho Books payment sync": Books' webhooks for 09's own payments add no
duplicates, a hand-entered card payment, the same webhook twice, a deletion reopening the
invoice, deleted-before-created out of order, a lost webhook found as balance drift (and not
closed by the nightly checks, which can't see Books), a webhook for a payment the queue was
still retrying, deleting a reconciled payment, a payment on an invoice we don't have, a wrong
secret and a non-payment event.

**Not tested yet.** A real Books workflow rule: the body above is what the mock sends; in Books
you build it from the rule's placeholders ([docs/books-sync.md](../books-sync.md)).
