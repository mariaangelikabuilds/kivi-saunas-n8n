#!/usr/bin/env bash
# Start the stack and load credentials + workflows into n8n. Safe to run again.
set -euo pipefail
cd "$(dirname "$0")/.."

# KIVI_ENV_FILE=.env.zoho points the workflows at a real Zoho account (scripts/use-real-zoho.sh);
# KIVI_ENV_FILE=.env.ai at the real Claude API (scripts/use-real-ai.sh). Several: ".env.zoho,.env.ai"
ENV_ARGS=()
IFS=',' read -ra _files <<< "${KIVI_ENV_FILE:-}"
for f in "${_files[@]}"; do [ -n "$f" ] && ENV_ARGS+=(--env-file "$f"); done
compose() { docker compose "${ENV_ARGS[@]}" "$@"; }

if [ ! -f gcp/local-service-account.json ]; then
  echo "==> Making a throwaway service-account key for the local Google Cloud emulator"
  docker run --rm -v "$PWD/gcp:/gcp" node:22-alpine node /gcp/make-local-key.js /gcp/local-service-account.json
fi

echo "==> Starting Postgres, mock APIs, the storage emulator and n8n${KIVI_ENV_FILE:+ (settings from $KIVI_ENV_FILE)}"
compose up -d

echo "==> Waiting for n8n"
for i in $(seq 1 90); do
  curl -sf http://localhost:5678/healthz/readiness >/dev/null && \
    docker compose logs n8n 2>/dev/null | grep -q "Editor is now accessible" && break
  sleep 2
done

n8n() { docker compose exec -T n8n n8n "$@" 2>&1 | grep -Ev 'license SDK|^\s*$' || true; }

echo "==> Importing credentials (local demo values only)"
n8n import:credentials --input=/n8n-setup/credentials.json

echo "==> Importing workflows"
n8n import:workflow --separate --input=/workflows

echo "==> Publishing (activating) workflows"
for id in kivi00errorhndlr kivi90zohotoken0 kivi01orderintke kivi02crmsync000 kivi03booksinvce \
          kivi04lowstockpo kivi05tickets000 kivi06datachecks kivi07opsstatus0 kivi08aienquiry0 \
          kivi09bankrecon0 kivi10gcsexport0 kivi11askthedb00 kivi12retryqueue kivi13bookssync0 \
          kivi14poapproval kivi15deliveries; do
  n8n publish:workflow --id="$id" | tail -1
done

echo "==> Waiting for webhooks to register"
for i in $(seq 1 30); do
  code=$(curl -s -o /dev/null -w '%{http_code}' http://localhost:5678/webhook/ops-status || true)
  [ "$code" = "200" ] && break
  sleep 2
done
if [[ "${KIVI_ENV_FILE:-}" != *zoho* ]]; then
  echo "==> Loading the catalogue into the mock Zoho Books (same script you'd run on a real account)"
  python3 scripts/zoho_bootstrap.py --yes | sed 's/^/    /'
fi
if [[ "${KIVI_ENV_FILE:-}" != *gcp* ]]; then
  echo "==> Creating the export bucket in the storage emulator"
  curl -s -o /dev/null -X POST http://localhost:4443/storage/v1/b -H 'Content-Type: application/json' \
    -d '{"name":"kivi-exports"}' || true
fi
echo "Ready."
echo "  n8n editor:   http://localhost:5678  (create the owner account on first visit)"
echo "  status page:  http://localhost:8080"
echo "  storage:      http://localhost:4443/storage/v1/b/kivi-exports/o  (Google Cloud Storage emulator)"
echo "  database:     postgresql://kivi:kivi_local_only@localhost:5433/kivi_ops"
