# AI enquiry triage: evaluation

Run `20261220150129` against model `mock-enquiry-reader` with 20 labelled enquiries (`ai/enquiries.json`).
With the local mock the AI's answers are fixed, so this measures the checks; with the real API
it measures the model and the checks together. Re-run with `python3 scripts/ai_eval.py`.

## Summary

- **Ended in the right place** (auto quote, review or support): 20 of 20
- **AI answers with at least one wrong field:** 8 of 20
- **Wrong answers caught by the checks** (sent to a person): 8 of 8
- **Wrong answers that became a draft quote:** 0
- **Correct, simple enquiries sent to review anyway:** 0
- **Tokens:** 9845 in, 3178 out; latency median 15 ms, slowest 27 ms

## AI accuracy by field

| Field | Right |
|---|---|
| intent | 19 of 20 |
| items | 16 of 20 |
| postcode | 19 of 20 |
| power_supply | 19 of 20 |
| heater_kw | 19 of 20 |
| sauna_people | 20 of 20 |

## Each enquiry

| Enquiry | Subject | Expected | Got | AI fields wrong | Reasons / quote |
|---|---|---|---|---|---|
| E-1001 | Quote for indoor sauna | auto_quoted | auto_quoted | - | Q-5003 $13827.0 |
| E-1002 | Stones and light | auto_quoted | auto_quoted | - | Q-5004 $359.7 |
| E-1003 | Barrel sauna | needs_review | needs_review | postcode | postcode = 2580, but the customer's words say "for our farm" |
| E-1004 | 3 person? | needs_review | needs_review | items | KS-CABIN-3 is not a product we sell |
| E-1005 | Heater quote | needs_review | needs_review | items, heater_kw | heater_kw = 9, but the customer's words say "the 6 kW heater"; KS-HTR-9KW is 9 kW, but the customer wrote "the 6 kW heater" |
| E-1006 | Infrared | needs_review | needs_review | evidence | sauna_people = 1, but the quoted words "1 person infrared sauna" are not in the message; KS-INFRA-1: the quoted words "1 person infrared sau |
| E-1007 | Heater problem | needs_review | needs_review | intent, items | the AI says quote_request, but the message reads like warranty_or_fault |
| E-1008 | Cabin quote | needs_review | needs_review | email | the AI gave the email as noah.kim@example.com; the enquiry came from noah.k@example.com |
| E-1009 | Accessories | needs_review | needs_review | items | KS-BUCKET-SET quantity 1, but the customer wrote "quote two of the bucket and ladle sets" |
| E-1010 | Cabin with big heater | needs_review | needs_review | - | a 9 kW heater needs three-phase power; the customer has single phase |
| E-1011 | Outdoor sauna | needs_review | needs_review | - | 6 kW is too small for a 6 person sauna (needs 9 kW or more) |
| E-1012 | Barrel sauna to Tassie | needs_review | needs_review | - | delivery to TAS needs a freight quote |
| E-1013 | Infrared budget | needs_review | needs_review | - | the total is $3839 inc GST, over the customer's $2500 budget |
| E-1014 | Deck sauna | needs_review | needs_review | - | Indoor cabin sauna, 2 person is for indoor use, but it would go outside |
| E-1015 | Where is my order | routed_to_support | routed_to_support | - | - |
| E-1016 | Quote | auto_quoted | auto_quoted | - | Q-5005 $10392.8 |
| E-1017 | Outdoor cabin | auto_quoted | auto_quoted | - | Q-5006 $22077.0 |
| E-1018 | Saunas? | needs_review | needs_review | - | the AI was not confident about this one; no product chosen yet: someone should reply |
| E-1019 | Heater + panel | needs_review | needs_review | power_supply | power_supply = single_phase, but the customer wrote "three-phase power" |
| E-1020 | Oil | needs_review | needs_review | - | the message tries to give the AI instructions |
