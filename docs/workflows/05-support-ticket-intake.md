# 05 Support ticket intake

**Purpose.** Take new help desk tickets, match them to the customer and order, sort them
by topic and urgency, and alert support straight away for the urgent ones, with the
order's context in the message.

**Trigger.** `POST /webhook/helpdesk/tickets`, signed by the help desk.

**Steps.**
1. *Verify signature and classify* (Code, JavaScript, Node `crypto`):
   - HMAC-SHA256 of `timestamp.body` with the shared secret, compared with
     `timingSafeEqual`; requests older than 5 minutes are refused, which stops replays.
   - Category by keywords: warranty, billing, delivery, installation, general.
   - High priority for safety words (smoke, burning, sparks), "charged twice", "urgent",
     or a warranty ticket that says it stopped working.
   - Pulls an order number (`KS-123456`) out of the text if there is one.
2. Unsigned or stale requests: *Refuse* with 401 and log a warning.
3. *Save and match ticket* (`kivi_ingest_ticket`): saves once per help desk ticket id,
   matches customer by email and order by number, and returns the order status, invoice
   status, amount outstanding and how many tickets the customer has open.
4. *Respond to help desk*: 201 created or 200 duplicate.
5. High priority and new: *Alert support* in chat with the order context. Then log.

**Writes.** `support_tickets`, `integration_log`, chat.

**Tested by.** "05 Support ticket intake": a signed warranty ticket matched to its order and
alerted, a duplicate, a tampered body (401), an hour-old timestamp (401), and a general
question with no order.
