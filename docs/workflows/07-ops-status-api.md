# 07 Ops status API

**Purpose.** Feed the small status page at http://localhost:8080 (HTML/CSS/JavaScript in
`mock-apis/public/index.html`).

**Trigger.** `GET /webhook/ops-status` (CORS allowed for http://localhost:8080 only).

**Steps.** One SQL query builds the whole JSON with `json_build_object`: orders and revenue
today and over 7 days (Sydney time), open data issues by check, the latest warnings and
errors, and each workflow's last log line.

**Writes.** Nothing.

**Tested by.** "07 Ops status API": returns the JSON and the page is served.
