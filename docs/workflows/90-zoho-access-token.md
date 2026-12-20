# 90 Zoho access token (sub-workflow)

**Purpose.** One place that gets a Zoho OAuth access token, so 01, 02 and 03 don't each
refresh it (Zoho limits how often you can).

**Trigger.** Execute Workflow from 01, 02 and 03. Optional input `force_refresh: true`.

**Steps.**
1. *Read cached token* from `sync_state['zoho.access_token']`.
2. *Still valid?* Use it if it has more than 60 seconds left.
3. Otherwise *Refresh access token*: `POST /oauth/v2/token` with
   `grant_type=refresh_token`, client id and secret (from environment variables here; n8n
   credentials or a secret manager in production), *Check token response*, and *Cache new
   token* with its expiry. Zoho answers a wrong client id, secret or refresh token with
   HTTP 200 and an `error` field, so the check fails the run with that error instead of
   caching an empty token.

**Shared cache rules.** 02 writes a token back here if it had to refresh after a 401;
03 deletes the cache when Books says 401. Both came from a bug the end-to-end tests caught:
02 refreshed its own token but didn't share it, so 03 kept using the revoked one.

**Writes.** `sync_state`.
