# Google Cloud: the nightly sales export (workflow 10)

Workflow 10 writes each day's order lines to a Google Cloud Storage bucket, ready for
BigQuery or Looker Studio. This page explains how it signs in to Google, how to run it
against a real bucket, and what was and wasn't tested.

## What lands in the bucket

```
gs://kivi-exports/order_lines/dt=2026-12-19/part-000.ndjson   one JSON object per order line
gs://kivi-exports/order_lines/dt=2026-12-19/_manifest.json    rows, revenue, when, which run
```

- One folder per Sydney calendar day (`dt=` is the folder style BigQuery reads as a partition).
- Newline-delimited JSON, the format BigQuery loads directly.
- No customer names, emails or phone numbers: only the customer's state and type. Reporting
  doesn't need them, and they stay in the database.
- A day with no sales still gets a manifest, so "no sales" can be told apart from "the export
  didn't run".
- Running a day again overwrites its files, so a re-run or back-fill never doubles revenue.

## How it signs in (no Google library)

The Code node *Upload to Google Cloud Storage* does Google's service-account flow by hand,
so every step is visible:

1. Reads the service account's JSON key from `GCP_SA_KEY_FILE`.
2. Builds a JWT (issuer = the service account, scope = `devstorage.read_write`, audience =
   the key's `token_uri`, valid one hour) and signs it with the key's private key (RS256,
   Node's `crypto`).
3. Swaps the JWT for an access token at the key's `token_uri`
   (`grant_type=urn:ietf:params:oauth:grant-type:jwt-bearer`).
4. Uploads each file with the Cloud Storage JSON API (`POST /upload/storage/v1/b/{bucket}/o?uploadType=media&name=...`,
   `Authorization: Bearer ...`), and compares the MD5 Google reports back with its own.
5. Retries 429 and 5xx answers and dropped connections (four tries with backoff).

In production you could swap this node for n8n's built-in **Google Cloud Storage** node with
a *Google Service Account* credential. It's written by hand here because the built-in node
only talks to Google's own addresses, so it couldn't be tested against the local emulator.

## Locally (the default)

`scripts/setup.sh` starts:

- **fake-gcs** (`fsouza/fake-gcs-server`): a Cloud Storage emulator that speaks the same JSON
  API. Browse it at http://localhost:4443/storage/v1/b/kivi-exports/o
- a **token endpoint** in `mock-apis` (`/gcp/token`) that checks the JWT the way Google does:
  signature against the key, issuer, audience, scope and lifetime. A bad signature gets
  `400 invalid_grant`.
- a throwaway local key, `gcp/local-service-account.json`, made by `gcp/make-local-key.js` on
  first setup (never committed).

```bash
# export a date range now (default with no body: yesterday, Sydney time)
curl -s -X POST localhost:5678/webhook/ops/run/gcs-export \
  -H 'X-Kivi-Ops-Key: local-ops-key' -H 'Content-Type: application/json' \
  -d '{"from": "2026-12-13", "to": "2026-12-19"}'

# what's in the bucket, and one file
curl -s 'localhost:4443/storage/v1/b/kivi-exports/o?prefix=order_lines/'
curl -s 'localhost:4443/storage/v1/b/kivi-exports/o/order_lines%2Fdt%3D2026-12-19%2Fpart-000.ndjson?alt=media'

# every run, with the database's own count next to the export's
psql postgresql://kivi:kivi_local_only@localhost:5433/kivi_ops \
  -c "SELECT id, from_date, to_date, row_count, db_row_count, revenue_ex_gst, db_revenue, status, error FROM export_runs ORDER BY id DESC"
```

## Against a real bucket

Needs a Google Cloud project with billing on. These steps create a bucket and a service
account in **your** project.

1. Create a bucket, e.g. `kivi-exports-yourname`, region `australia-southeast1`, uniform access.
2. IAM > Service accounts > create `n8n-exporter`. On the bucket (not the whole project),
   grant it **Storage Object User** (create and overwrite objects; nothing else).
3. Create a JSON key for it and save it as `gcp/service-account.json` in this folder.
   `.gitignore` keeps `gcp/*.json` out of git. Treat it like a password.
4. `cp .env.gcp.example .env.gcp` and set `GCS_BUCKET`.
5. `KIVI_ENV_FILE=.env.gcp ./scripts/setup.sh`, then run the export as above.

The key's own `token_uri` (`https://oauth2.googleapis.com/token`) is used, so the workflow
code is the same as locally. Back to the emulator: `./scripts/setup.sh`.

## BigQuery

[gcp/bigquery.sql](../gcp/bigquery.sql) has the BigQuery side: an external table over the
folders, a native table partitioned by `sale_date`, the `bq load` command that replaces one
day, the same row and revenue check against BigQuery, and a reporting query.

**Not run here**: there is no BigQuery emulator in this project, so those statements are
written against BigQuery's documented syntax but untested.

## Tested

`./scripts/test.sh`, section "10 Daily sales export": a week's export matches the database;
the files read back from the bucket have matching checksums, manifests and totals; no names
or emails in them; a re-run replaces instead of doubling; the default run is yesterday in
Sydney; wrong date order, today and more than 31 days are refused; a badly signed JWT is
refused; with storage down the run is recorded as failed, the team is told how to re-run
it, and the re-run works once storage is back.

Not tested: a real Google Cloud project, IAM, and BigQuery.
