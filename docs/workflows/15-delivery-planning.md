# 15 Delivery planning

**Purpose.** Every paid order leaves the Nowra warehouse either on our own truck, which runs
to set areas on set weekdays, or with a freight carrier. This plans which, books the freight,
and tells dispatch what the week looks like and what needs a person.

**Trigger.** Weekdays at 6:00, or `POST /webhook/ops/run/delivery-plan` with `X-Kivi-Ops-Key`.
Body (optional): `{"today": "2026-12-21"}` to plan as of another day.

**Steps.**
1. *Plan deliveries*: `kivi_plan_deliveries()`, one planner at a time (advisory lock):
   - a cancelled order frees its truck slot; a booked freight becomes `cancel_requested`;
   - stock: oldest order first, each order takes Nowra stock. If an item is short, the
     earliest sent PO sets the ready date (expected date + 2 days). No stock and no PO: the
     order isn't planned and is reported;
   - truck: the postcode's zone (`delivery_zones`) gives the weekday. The first run within 14
     days that still has room (m3) and, if our crew assembles it, an install slot. Public
     holidays are skipped;
   - otherwise freight, `to_book`, picked up on the next working day the stock is ready;
   - no postcode: reported, never guessed;
   - one live delivery per order is a unique index, so planning twice can't double up.
2. *Freight to book or cancel*: `kivi_claim_freight()` claims due jobs with
   `FOR UPDATE SKIP LOCKED` for 10 minutes, so two runs never book the same delivery.
3. *Book and cancel freight*, for each job:
   - cancel: `DELETE /bookings/{ref}`;
   - book: first `GET /bookings?reference=KIVI-D<id>`, in case an earlier try landed and its
     answer was lost; then a quote, then `POST /bookings` with an `Idempotency-Key` made from
     the delivery and the quote;
   - 409 (quote expired): one new quote. A timeout or 5xx: the same request again with the
     same key, which the carrier answers with the booking it already made. 429: wait for
     `Retry-After`. Other 4xx (a postcode the carrier won't take): a person.
4. *Save the outcomes*: `kivi_record_freight()`. Retries back off 2, 4, 8 minutes (or
   `Retry-After`); after 5 tries the delivery goes to `needs_review`. Each try is kept in the
   delivery's `history` with every step.
5. *The week ahead* (`v_truck_runs`), *Tell dispatch* (each run with orders, m3 and installs,
   then what needs a person), *Log the run*, *Result*.

**Writes.** `deliveries`, the carrier's bookings, chat, `integration_log`.

**Tested by.** "15 Delivery planning": truck and freight planned, every freight booked once
under our reference and pickup date, runs within m3 and install slots on their weekday and
never on a holiday, missing postcodes reported, planning twice changes nothing, a cancelled
order freeing its slot and cancelling its freight, an expired quote, a lost answer replayed
with the same key (one booking, not two), a 429 retried, a postcode the carrier refuses, and a
booking that landed before a crash found again.

**Not tested yet.** A real carrier. The freight API is a made-up one shaped like the common
ones (quote, then book with an idempotency key); a real carrier's names and limits will differ.
