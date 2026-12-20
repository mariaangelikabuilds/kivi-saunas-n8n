#!/usr/bin/env bash
# Point the n8n workflows at your real Zoho CRM and Zoho Books (settings in .env.zoho).
# Steps to get those settings: docs/zoho-setup.md. Go back to the mock with ./scripts/setup.sh
set -euo pipefail
cd "$(dirname "$0")/.."
ENV_FILE="${1:-.env.zoho}"

[ -f "$ENV_FILE" ] || { echo "$ENV_FILE not found: copy .env.zoho.example and fill it in (docs/zoho-setup.md)"; exit 1; }
for key in ZOHO_ACCOUNTS_URL ZOHO_API_URL ZOHO_CLIENT_ID ZOHO_CLIENT_SECRET ZOHO_REFRESH_TOKEN ZOHO_BOOKS_ORG_ID; do
  grep -Eq "^${key}=.+" "$ENV_FILE" || { echo "$key is empty in $ENV_FILE"; exit 1; }
done

echo "==> Checking the Zoho login and what's already in your account (changes nothing)"
python3 scripts/zoho_bootstrap.py --env-file "$ENV_FILE" --dry-run

echo "==> Restarting n8n with your Zoho settings"
KIVI_ENV_FILE="$ENV_FILE" ./scripts/setup.sh

# A token cached while running against the mock is no good for real Zoho
docker compose exec -T postgres psql -U kivi -d kivi_ops -qc "DELETE FROM sync_state WHERE key = 'zoho.access_token'"

cat <<MSG

Workflows now call Zoho at $(grep -E '^ZOHO_API_URL=' "$ENV_FILE" | cut -d= -f2).
Next:
  1. Load the sample products, contacts and sales orders (asks before creating anything):
       python3 scripts/zoho_bootstrap.py --env-file $ENV_FILE
  2. Pull the CRM sales orders in:   curl -X POST -H "X-Kivi-Ops-Key: local-ops-key" http://localhost:5678/webhook/ops/run/crm-sync
  3. Invoice them in Zoho Books:     curl -X POST -H "X-Kivi-Ops-Key: local-ops-key" http://localhost:5678/webhook/ops/run/invoices
MSG
