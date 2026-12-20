# 10 Daily sales export to Google Cloud

**Purpose.** Put each day's sales in Google Cloud Storage for BigQuery and Looker Studio,
with a check that the files add up to the database.

**Trigger.** Every night at 3:00, or `POST /webhook/ops/run/gcs-export` with
`{"from": "YYYY-MM-DD", "to": "YYYY-MM-DD"}` to back-fill (no body: yesterday).

**Steps.**
1. *Pick the dates*: yesterday in Sydney by default; refuses dates in the wrong order, a day
   that isn't over yet, and more than 31 days.
2. *Read order lines*: non-cancelled orders by Sydney calendar day, with product and the
   customer's state and type (no names or contact details).
3. *Upload to Google Cloud Storage*: service-account JWT signed in the Code node, swapped for
   an access token; one `order_lines/dt=YYYY-MM-DD/part-000.ndjson` and one `_manifest.json`
   per day; MD5 checked against what Google stored; retries on 429, 5xx and dropped
   connections. A failure stops the run and is reported, not hidden.
4. *Record the export*: one SQL statement counts the same lines independently and stores the
   run in `export_runs` as `ok`, `mismatch` or `failed`.
5. *Export OK?* No: *Alert the team* with the reason and the command to re-run it.
   *Log export*, *Export summary*.

**Writes.** Cloud Storage objects, `export_runs`, chat, `integration_log`.

**Settings.** `GCS_API_URL`, `GCS_BUCKET`, `GCP_SA_KEY_FILE`. Default: the local emulator.
Real bucket and BigQuery: [docs/google-cloud.md](../google-cloud.md).

**Tested by.** "10 Daily sales export": see [docs/google-cloud.md](../google-cloud.md#tested).
