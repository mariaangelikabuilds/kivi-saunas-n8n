# 08 AI enquiry triage

**Purpose.** Turn free-text website enquiries into structured quote requests with an AI,
without trusting the AI: every answer is checked in code before anything is drafted, and
anything doubtful goes to a person with the reason.

**Trigger.** `POST /webhook/enquiries` (header `X-Kivi-Webshop-Key`), body
`{"enquiry_id", "email", "name", "subject", "message"}`.

**Steps.**
1. *Validate enquiry*, *Save enquiry*: rejects a missing email or message (400); saves once
   per form id (`enquiries.enquiry_ref` is unique), so a resent form is answered "already
   received" and not processed twice. Replies **202** before the AI is called.
2. *Load catalogue*, *Ask the AI to read the enquiry*: Claude Messages API with structured
   output (a JSON schema: intent, items with SKU, quantity and the customer's exact words,
   postcode, power supply, heater kW, sauna size, budget, confidence). Retries 429, 5xx and
   529 (overloaded) with `retry-after`; checks `stop_reason`.
3. *Check the AI's answer*: see [the full list](../ai-triage.md#what-the-checks-catch).
   Splits failures into **AI errors** (the AI got something wrong) and **business flags**
   (the reading is right, but a person should decide).
4. All clear: *Create lead in Zoho CRM* (searches by email first) and a **draft** quote priced
   from `products`, never from the AI. Otherwise `needs_review` with the reasons; order and
   fault questions go to `routed_to_support`.
5. *Record result and draft quote*: `kivi_record_ai_triage()` writes `ai_runs`, the quote and
   the enquiry's status in one transaction. *Post to sales chat*, *Log triage*.

**Writes.** `enquiries`, `ai_runs`, `quotes`, `quote_lines`, Zoho CRM Leads, chat, `integration_log`.

**Settings.** `LLM_API_URL`, `LLM_API_KEY`, `LLM_MODEL`, `LLM_EFFORT`. Default: the local mock
of the Messages API. Real API: [docs/ai-triage.md](../ai-triage.md).

**Tested by.** "08 AI enquiry triage": quote, review and support routes, a resent form, an
invalid form, an instruction hidden in a message, the API overloaded twice (retried) and
down (kept and sent to review), every call logged; plus the evaluation on 20 labelled
enquiries ([report](../../analysis/ai_eval_report.md)).
