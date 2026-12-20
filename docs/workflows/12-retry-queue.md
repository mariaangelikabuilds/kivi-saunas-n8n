# 12 Retry queue

**Purpose.** When Zoho Books doesn't answer while workflow 09 records a payment, try again
later without ever recording the same payment twice, and hand the bank line to a person if
it still can't be done.

**Why a queue and not a retry loop.** Creating a payment is not safe to repeat blindly. If
Books saved the payment but the answer was lost (a timeout or a 504), a plain retry makes a
second payment. So workflow 09 tries once; on a 5xx, 429 or timeout it saves the job in
`retry_queue` and the bank line waits as `queued`. This workflow replays it later, and
always looks in Books first.

**Trigger.** Every 5 minutes, or `POST /webhook/ops/run/retry-queue` (header
`X-Kivi-Ops-Key`).

**Steps.**
1. *Claim due jobs*: `kivi_claim_retry_jobs(20)` marks up to 20 due jobs as `running` with
   `FOR UPDATE SKIP LOCKED`, so two runs at once never take the same job. A job left
   `running` for over 10 minutes (a crashed run) is taken again.
2. *Replay the calls*, per job:
   - look for a payment in Books with our reference `KIVI-BANK-<bank line id>`, the same
     customer and amount: if it's there, the job is done and nothing is sent again;
   - read each invoice's balance: if Books shows less owed than we'd apply (paid another way
     while we waited), give up on the job and send the line to review;
   - mark draft invoices sent, then create the payment once.
3. *Save the outcomes*: `kivi_finish_retry_jobs()` records each try in the job's `history`.
   - done: records the payment and its Books id and marks the line matched;
   - Books still not answering: back to `pending`, next try after 1, 2, 4, 8 ... minutes
     (capped at 6 hours, with ±20% jitter so jobs don't all retry together). If Books sent
     `Retry-After` and it's longer, that wins;
   - out of tries (`max_attempts`, default 8, about 2 hours in all) or refused: `dead`; the bank
     line goes to `needs_review` with the reason and nothing half-recorded is left behind.
4. *Write the summary*, *Log the run*, and if any job gave up, *Tell finance* which bank lines
   and why.

**Writes.** `retry_queue`, `payments`, `bank_matches`, `bank_transactions`, `invoices.status`,
Zoho Books customer payments, chat, `integration_log`.

**Tested by.** "12 Retry queue": Books down (lines queued, one POST each, no payment), a retry
during the outage (backs off longer), Books' Retry-After, Books back (one payment each, invoices
paid here and in Books, a 503-503-201 history), Books saving the payment but answering 504 (found
on the next try, not sent again), a job running out of tries (review plus a chat alert), an invoice
paid by hand in Books while the job waited, three runs at the same moment, and a run that died
holding a job.

**Not tested yet.** Real Zoho Books outages; n8n queue mode with several workers (the database
side, `SKIP LOCKED`, is what makes that safe, and that part is tested).
