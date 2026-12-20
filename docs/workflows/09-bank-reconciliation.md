# 09 Bank reconciliation

**Purpose.** Tick off customer payments on the bank statement against invoices, record them
in Zoho Books, and explain every line that can't be matched for certain.

**Trigger.** `POST /webhook/finance/bank-feed` (header `X-Kivi-Ops-Key`), body `{"csv": "..."}`:
the statement as the bank exports it (Date, Description, Amount or Debit/Credit, optional
Reference).

**Steps.**
1. *Parse bank CSV*: quoted fields, `dd/mm/yyyy` or ISO dates, `1,234.50` and `(50.00)`
   amounts. Broken lines are listed with the reason, not dropped silently. Each line gets a
   hash, so the same statement can be sent again safely.
2. *Load statement lines*: `kivi_load_bank_lines()` skips lines already loaded.
3. *Match payments to invoices*: `kivi_reconcile_bank()`, oldest line first:
   - invoice or order number in the text and the exact amount owed: matched;
   - one transfer naming several invoices of one customer and paying all of them: matched;
   - no reference, but exactly one open invoice for that amount whose customer's surname is
     in the text: matched;
   - short or over payments, invoices already paid (paid twice?), several possible invoices,
     no match: **needs review** with the reason; money out is ignored.
4. *Record payments in Zoho Books*: per bank line, reads each invoice in Books first and
   refuses if Books shows less left to pay than we'd apply (already recorded), checks the
   invoices are one customer's, marks a draft invoice sent, then creates one customer payment
   with the reference `KIVI-BANK-<bank line id>`. Reads are retried; the payment itself is
   sent **once**. If Books answers 5xx, 429 or times out, the line is `queued` for
   [workflow 12](12-retry-queue.md) instead of retried on the spot, because Books may have
   saved it.
5. *Save payments*: `kivi_record_bank_payments()` writes `payments`, updates invoice status,
   queues a line Books didn't answer, or sends a refused line to review with Books' answer.
6. *Write the summary*, *Tell finance* in chat, *Log reconciliation*, reply with the summary.

**Writes.** `bank_transactions`, `bank_matches`, `payments`, `invoices.status`, Zoho Books
customer payments, chat, `integration_log`.

**Tested by.** "09 Bank reconciliation": a generated statement (`scripts/make_bank_statement.py`)
with an exact invoice reference, an order number, one transfer for two invoices, surname and
amount only, a short payment, a double payment, an unknown deposit, bank fees and a broken
date. Checks each line's outcome, the invoices' status in Postgres and in Zoho Books, one
Books payment per bank line, and that sending the same statement again pays nothing twice.
A file that isn't a statement is refused.

**Not tested yet.** A live Zoho Books account. Books outages are now tested through workflow 12.
