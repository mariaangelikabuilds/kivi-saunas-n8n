# Run it against a real Zoho CRM and Zoho Books

By default the workflows talk to the local mock (`mock-apis/server.js`), so the project runs
offline and the tests can make Zoho misbehave on purpose. The same workflows run against a
real Zoho account: only the base URLs and credentials change. This page is the whole path,
about 20 minutes.

Use a **trial or test organisation**, not a live business. The sync reads CRM sales orders and
workflow 03 creates real customers and (draft) invoices in Books.

## What the workflows call

| Workflow | Zoho call |
|---|---|
| 90 token | `POST {accounts}/oauth/v2/token` with `grant_type=refresh_token` |
| 01 web intake | `GET /crm/v8/Contacts/search?email=` |
| 02 CRM sync | `GET /crm/v8/Sales_Orders?fields=…` (`If-Modified-Since`, paged), `GET /crm/v8/Sales_Orders/{id}` (line items), `GET /crm/v8/Contacts?ids=`, `GET /crm/v8/Products?ids=` |
| 03 Books invoices | `GET /books/v3/items`, `GET /books/v3/invoices?reference_number=`, `GET`/`POST /books/v3/contacts`, `POST /books/v3/invoices` |
| `scripts/zoho_bootstrap.py` | CRM search and insert for Products, Contacts, Sales_Orders; `GET /crm/v8/settings/fields`; Books taxes, items |

## 1. Accounts

Sign up for **Zoho CRM** and **Zoho Books** with the same Zoho login, in the same data centre.
For an Australian business that's the AU data centre (`zoho.com.au`). In the CRM, check that
the **Sales Orders** module shows up: it's part of the inventory modules, which not every
edition has. A trial of a paid edition has it.

Books needs a **10% GST tax** (Settings > Taxes). An Australian Books organisation normally
has one; without it Books totals come out without GST and workflow 03 reports every order as a
total mismatch.

## 2. Optional: a Sales Channel field in the CRM

Workflow 02 reads the channel (showroom, phone, trade) from a custom picklist. In the CRM:
Settings > Customization > Modules and Fields > Sales Orders > drag in a **Pick List** called
`Sales Channel` with the values Showroom, Phone, Trade and Web. Check its API name is
`Sales_Channel` (Settings > Developer Hub > APIs and SDKs > API Names). Without the field,
orders sync with the channel set to phone.

## 3. API credentials (a "Self Client")

1. Open the API console for your data centre, for example `https://api-console.zoho.com.au`.
2. **Add Client > Self Client > Create.** Copy the client id and secret.
3. `cp .env.zoho.example .env.zoho` and put them in `ZOHO_CLIENT_ID` and
   `ZOHO_CLIENT_SECRET`. Check `ZOHO_ACCOUNTS_URL` and `ZOHO_API_URL` match your data centre.
   `.env.zoho` is in `.gitignore`: never commit it.
4. In the Self Client, **Generate Code** with this scope (one line), a 10 minute duration
   and, when it asks, your Books organisation:

   ```
   ZohoCRM.modules.ALL,ZohoCRM.settings.fields.READ,ZohoBooks.contacts.ALL,ZohoBooks.invoices.ALL,ZohoBooks.settings.ALL
   ```

5. Within those 10 minutes, swap the code for a refresh token. The script saves it in
   `.env.zoho` and prints the API domain Zoho expects:

   ```bash
   python3 scripts/zoho_get_refresh_token.py --code 1000.xxxx
   ```

6. `ZOHO_BOOKS_ORG_ID`: Books > Settings > Organization Profile shows the Organization ID.
7. Optional: `CHAT_WEBHOOK_URL` = a Slack incoming webhook, to get the alerts in Slack.

## 4. Switch the workflows over

```bash
./scripts/use-real-zoho.sh
```

It checks `.env.zoho` is filled in, logs in to Zoho and shows what's already in your account
(without changing anything), restarts n8n with your settings and clears the token cached from
the mock.

## 5. Load the sample data and run it

```bash
python3 scripts/zoho_bootstrap.py --env-file .env.zoho        # lists what it will create, asks first
curl -X POST -H 'X-Kivi-Ops-Key: local-ops-key' localhost:5678/webhook/ops/run/crm-sync
curl -X POST -H 'X-Kivi-Ops-Key: local-ops-key' localhost:5678/webhook/ops/run/invoices
```

The bootstrap creates the 15 catalogue products (plus one discontinued heater that only exists
in the CRM), 3 contacts and 5 sales orders in the CRM, and the 15 products as items in Books.
It skips anything already there, so it's safe to run again.

What you should see:

- **crm-sync**: 4 orders created, 1 rejected (the discontinued heater isn't in our
  catalogue), and a chat alert naming it. `SELECT * FROM orders WHERE source_system = 'zoho_crm'`.
- **invoices**: a draft invoice in Books for every paid order with no invoice, each with our
  order number as the reference, and the Books invoice number saved in our `invoices` table.
  Running it again links, never duplicates.
- In n8n, each execution shows the exact request and Zoho's response; `integration_log` has
  one row per run.

## Back to the mock

```bash
./scripts/setup.sh
```

## If something goes wrong

| What you see | Usually means |
|---|---|
| `invalid_client` | Client id or secret wrong, or `ZOHO_ACCOUNTS_URL` is a different data centre from the one the client was made in |
| `invalid_code` | The refresh token (or grant code) is wrong, expired or already used |
| `OAUTH_SCOPE_MISMATCH` | The code was generated without one of the scopes above: generate a new code |
| Books `code 6041` / organisation errors | `ZOHO_BOOKS_ORG_ID` is wrong, or the code was made for another organisation |
| `No Zoho Books item with SKU …` | Run the bootstrap, or add the item in Books with that SKU |
| Total mismatch on every invoice | Books items have no 10% GST tax |
| `INVALID_DATA` on a field name | Your CRM layout differs from the standard one: compare with Settings > Developer Hub > APIs > API Names |

## What has and hasn't been checked

The calls, field names and envelopes follow Zoho's public API documentation (CRM v8, Books
v3), and the whole path, bootstrap included, is tested end to end against the mock, which
copies those shapes. It has **not** yet been run against a live Zoho account. Expect the first
real run to surface small differences (a field name in your CRM layout, an edition without a
module); the execution log in n8n shows Zoho's exact response when that happens.
