#!/usr/bin/env bash
# Point workflow 08 at the real Claude API (settings in .env.ai), then measure it on the
# 20 labelled enquiries. Each run sends 20 short requests to the API, billed to your key.
# Go back to the mock with ./scripts/setup.sh
set -euo pipefail
cd "$(dirname "$0")/.."
ENV_FILE="${1:-.env.ai}"
[ -f "$ENV_FILE" ] || { echo "$ENV_FILE not found: copy .env.ai.example and fill it in"; exit 1; }
for key in LLM_API_URL ANTHROPIC_API_KEY LLM_MODEL; do
  grep -Eq "^${key}=.+" "$ENV_FILE" || { echo "$key is empty in $ENV_FILE"; exit 1; }
done
# keep real Zoho too if it's set up
FILES="$ENV_FILE"; [ -f .env.zoho ] && [ "${2:-}" = "--with-zoho" ] && FILES=".env.zoho,$ENV_FILE"

echo "==> Restarting n8n with the real Claude API"
KIVI_ENV_FILE="$FILES" ./scripts/setup.sh
echo "==> Measuring it on ai/enquiries.json"
python3 scripts/ai_eval.py
echo "Full report: analysis/ai_eval_report.md"
