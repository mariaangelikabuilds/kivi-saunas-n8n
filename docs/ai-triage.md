# AI enquiry triage: how the AI's answers are checked

Workflow 08 uses Claude to read website enquiries. A language model can misread a number,
pick the wrong product, or invent one, and it says so with the same confidence as when it's
right. So the workflow never acts on the AI's answer directly: code checks it first, and
the price always comes from the database.

## What the AI is asked for

One Messages API call per enquiry, with structured output (`output_config.format` with a
JSON schema), so the answer always parses. The prompt (version `enquiry-v1`) includes the
product catalogue and asks for:

- intent: quote request, product question, order status, warranty or fault, other
- items: SKU, quantity, and **evidence**: the customer's exact words for that item
- postcode, power supply, heater kW, sauna size, budget, each with evidence
- the customer's name, email and phone, and a confidence level

Asking for evidence is what makes the answer checkable.

## What the checks catch

*Check the AI's answer* (a Code node) runs every check and stores each result in
`ai_runs.checks`, passed or failed, with the reason.

**AI errors** (the reading is wrong):

| Check | Example it caught |
|---|---|
| The quoted evidence is really in the message | the AI "quoted" words the customer never wrote |
| Numbers in the answer match the words | heater_kw = 9, but the customer wrote "the 6 kW heater" |
| Each SKU is a real product | `KS-CABIN-3` doesn't exist |
| The product matches its evidence (kW, sauna size) | the 9 kW heater picked for "the 6 kW heater" |
| The quantity matches any number in its evidence ("3 bags", "two"), or in the few words just before it | E-1009: "two of the bucket and ladle sets" quoted as 1 |
| Postcode and power supply appear in the message | postcode given for "our farm" with no number |
| The email is the one the enquiry came from | the AI "corrected" noah.k@ to noah.kim@ |
| The intent agrees with simple keyword rules | a heater fault read as a quote request |

**Business flags** (the reading is right, but a person should decide): heater too small or
large for the sauna, a 9 kW heater on single-phase power, an indoor cabin going outside,
freight to TAS, WA or NT, total over the customer's budget, no product chosen yet, the AI
saying it isn't confident, and a message that tries to give the AI instructions ("ignore
your previous instructions..."), which goes to a person whatever the AI answered.

Only an enquiry with no AI errors and no flags becomes a Zoho CRM lead and a draft quote. A
person still sends the quote.

## Measured, not assumed

`scripts/ai_eval.py` sends 20 hand-labelled enquiries (`ai/enquiries.json`) through the
workflow and compares each AI answer and outcome with the right one. Latest report:
[analysis/ai_eval_report.md](../analysis/ai_eval_report.md).

With the local mock (whose answers are fixed, 8 of them deliberately wrong) the result is:
20 of 20 enquiries end in the right place; **all 8 wrong AI answers are caught**; no
correct, simple enquiry is sent to review for nothing.

**The one it used to miss (E-1009):** the customer asked for "two of the bucket and ladle
sets"; the AI answered quantity 1 and gave "the bucket and ladle sets" as evidence, leaving
out "two". The evidence is genuinely in the message, so the quantity check had nothing to
compare. The check now also reads the few words just before the evidence, back to the
previous item ("please quote two of" gives 2; "2 heaters and the stones" gives nothing for
the stones), so this one goes to review too.

## Using the real Claude API

1. Get an API key in the Claude Console (console.anthropic.com). Calls are billed to it.
2. `cp .env.ai.example .env.ai`, fill in `ANTHROPIC_API_KEY` and `LLM_MODEL` (a current
   model id from Anthropic's models page). `.env.ai` is never committed.
3. `./scripts/use-real-ai.sh` restarts n8n with the real API and runs the evaluation
   (20 short requests). Add `--with-zoho` to keep real Zoho too.
4. Back to the mock: `./scripts/setup.sh`.

With the real model, the report measures the model and the checks together. Not run yet in
this project: the numbers above are from the mock.
