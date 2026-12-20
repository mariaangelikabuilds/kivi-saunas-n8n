# 14 PO approvals

**Purpose.** Draft purchase orders (from workflow 04 or typed in by hand) need a yes from the
right people before they go to a supplier. This asks them in chat, chases them in working
hours, hands the request to a backup when nobody answers, and puts the approved PO into Zoho
Books and emails it to the supplier.

**Trigger.** Every 15 minutes, or `POST /webhook/ops/run/po-approvals` with `X-Kivi-Ops-Key`.
Body (optional): `{"now": "<time>"}` to run the timers as of another time, `{"rerequest": "PO-3003"}`
to ask again for a PO whose request expired or was rejected. The approval link itself is
`GET /webhook/po-approval?t=<token>` (shows the PO) and `POST /webhook/po-approval` (the decision).

**Who approves.** Totals are ex GST, from the PO lines.

| PO total | Needs |
|---|---|
| under $5,000 | nobody: approved by rule and sent |
| $5,000 to $20,000 | the ops manager |
| over $20,000 | the ops manager **and** finance |

Each role has a primary and a backup in `approvers`. Nobody approves a PO they created: if the
primary made it, the backup is asked first.

**Steps (scheduled).**
1. *Settings*: the time to run as (default now) and any `rerequest`.
2. *Time out, remind, hand to backup*: `kivi_po_approval_timers()`. Working hours are 9 to 5
   Sydney time on weekdays, skipping `public_holidays`:
   - after 4 working hours: a reminder with a new link (the old link stops working);
   - after 8: the backup for that role is asked too, and told who didn't answer
     (`no_backup` when there is nobody else);
   - after 24 (three working days): the round expires and the PO is not sent.
3. *Ask for approvals*: `kivi_po_request_approvals()` starts a round for each draft PO without a
   current one. A round is one version of the PO: it stores a fingerprint of the supplier and
   lines, and if the PO changes, the old round is closed and a new one starts. Links are two
   random UUIDs; only their SHA-256 is stored, so the plain link exists only in the chat message.
4. *Message the approvers* in chat.
5. *Approved POs to send* (`v_pos_to_send`) → *Get Zoho token* → *Create them in Zoho Books*:
   - find the vendor in Books by name, or create it;
   - map our SKUs to Books item ids;
   - look for a PO with our PO number as `reference_number` first, so a run that crashed after
     creating it doesn't make a second one;
   - create it, then email it to the supplier from Books (only if it's still a draft there).
6. *Mark them sent* (`kivi_record_po_sent()`): status `sent`, the Books id, and the expected
   date from the supplier's lead time. A PO that failed stays approved and unsent, so the next
   run tries again.
7. *Write the summary*, *Log the run*, *Result*.

**Steps (the link).**
- *Open approval link* → *Look up the link* (`kivi_po_approval_view()`) → *Build the page*. GET
  never changes anything, so a chat app that previews links can't approve a PO by accident.
- *Approve or reject* → *Record the decision* (`kivi_po_decide()`), in one transaction with the
  PO locked. It refuses a link that's unknown, already answered or expired, a PO that changed
  since the link went out (`po_changed`), and an approver who created the PO. A rejection stays
  a draft; changing it starts a new round. When the last approval is in, the PO is sent straight
  away by a copy of step 5.

**Writes.** `po_approvals`, `purchase_orders` (`approved_at`, `status`, `books_po_id`,
`sent_at`, `expected_at`), Zoho Books contacts and purchase orders, chat, `integration_log`.

**Tested by.** "14 PO approvals": two roles asked with separate links, the creator skipped,
only hashes stored, GET read-only, an unknown link, a PO changed after the link went out and
asked again, reminders replacing links, escalation to backups, one approval of two, the PO
created in Books once with our reference and emailed once, a rejection with a comment, expiry
after three working days and asking again, approval by rule under $5,000, and a Books outage
that the next run recovers from.

**Not tested yet.** Real Zoho Books purchase orders: the mock follows the Books API docs for
`/purchaseorders`, but the PDF and email template come from the Books account.
