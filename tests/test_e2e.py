#!/usr/bin/env python3
"""End-to-end tests: drive every workflow through its real webhook and check the database.

Run on a fresh stack:  ./scripts/test.sh   (resets the database, runs setup, then this)
Needs only Python 3 and Docker (psql runs inside the postgres container).
"""
import hashlib
import hmac
import json
import pathlib
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

N8N = "http://localhost:5678/webhook"
MOCK = "http://localhost:8080"
WEBSHOP_KEY = {"X-Kivi-Webshop-Key": "local-webshop-key"}
OPS_KEY = {"X-Kivi-Ops-Key": "local-ops-key"}
HELPDESK_SECRET = b"helpdesk-local-secret"

passed, failed = 0, []


def http(method, url, body=None, headers=None, timeout=60, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            text = r.read().decode()
            return r.status, (json.loads(text) if text.strip().startswith(("{", "[")) else text)
    except urllib.error.HTTPError as e:
        text = e.read().decode()
        try:
            return e.code, json.loads(text)
        except ValueError:
            return e.code, text


def sql(query):
    out = subprocess.run(["docker", "compose", "exec", "-T", "postgres", "psql", "-U", "kivi", "-d", "kivi_ops",
                          "-At", "-F", "|", "-c", query], capture_output=True, text=True, check=True).stdout.strip()
    return out


def check(name, cond, detail=""):
    global passed
    if cond:
        passed += 1
        print(f"  PASS  {name}")
    else:
        failed.append(name)
        print(f"  FAIL  {name}  {detail}")


def run_now(slug):
    return http("POST", f"{N8N}/ops/run/{slug}", {}, OPS_KEY, timeout=120)


def web_order(order_id, lines, email="new.customer@example.com", name="New Customer", total=None):
    sub = sum(l["qty"] * l["unit_price"] for l in lines)
    return {"order_id": order_id, "created_at": "2026-12-19T10:15:00+11:00",
            "customer": {"email": email, "name": name, "state": "NSW"},
            "lines": lines, "subtotal": sub, "gst": round(sub * 0.1, 2),
            "total": total if total is not None else round(sub * 1.1, 2)}


def signed(body, ts=None):
    ts = ts or int(time.time())
    raw = json.dumps(body, separators=(",", ":")).encode()
    sig = hmac.new(HELPDESK_SECRET, f"{ts}.".encode() + raw, hashlib.sha256).hexdigest()
    return raw, {"X-Helpdesk-Timestamp": str(ts), "X-Helpdesk-Signature": f"sha256={sig}"}


def wait_for(fn, timeout=10):
    """Some steps run after the HTTP response (e.g. chat alerts), so poll briefly."""
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.5)
    return False


def chat_messages():
    return http("GET", f"{MOCK}/chat/messages")[1]


def zoho_call(method, path, body=None):
    for _ in range(5):  # the mock rate-limits every 5th CRM call with a 429
        status, data = http(method, f"{MOCK}{path}", body, zh)
        if status != 429:
            return data
        time.sleep(1)
    raise RuntimeError(f"{path} still rate limited")


# ---------------------------------------------------------------------------------
print("\n06 Nightly data checks (baseline: the seeded mistakes)")
status, body = run_now("data-checks")
check("run-now returns 200", status == 200, body)
found = dict(r.split("|") for r in sql("SELECT check_name, count(*) FROM dq_issues WHERE resolved_at IS NULL GROUP BY 1").splitlines())
expected = {"duplicate_external_order": 3, "duplicate_customer_email": 3, "order_total_mismatch": 2,
            "order_without_lines": 1, "negative_stock": 1, "stock_drift": 1, "fulfilled_without_invoice": 2,
            "invoice_amount_mismatch": 1, "invoice_on_cancelled_order": 1, "invoice_overpaid": 1,
            "ticket_unknown_order": 1}
for k, n in expected.items():
    check(f"finds {n} x {k}", int(found.get(k, 0)) == n, f"got {found.get(k)}")
check("digest posted to chat", any("Data checks:" in m["text"] for m in chat_messages()))

# ---------------------------------------------------------------------------------
print("\n01 Web order intake")
o1 = web_order("WS-91001", [{"sku": "KS-HTR-9KW", "qty": 1, "unit_price": 2290}, {"sku": "KS-THERMO", "qty": 2, "unit_price": 49}],
               email="  Leo.Hughes@Example.com ", name="Leo Hughes")
status, body = http("POST", f"{N8N}/webshop/orders", o1, WEBSHOP_KEY)
check("new order -> 201 created", status == 201 and body.get("status") == "created", (status, body))
num = body.get("order_number")
status, body = http("POST", f"{N8N}/webshop/orders", o1, WEBSHOP_KEY)
check("same order again -> 200 duplicate, same order number", status == 200 and body.get("status") == "duplicate"
      and body.get("order_number") == num, (status, body))
check("only one order row for WS-91001", sql("SELECT count(*) FROM orders WHERE external_ref = 'WS-91001'") == "1")
check("customer email stored normalised", sql(f"SELECT c.email FROM orders o JOIN customers c ON c.id = o.customer_id WHERE o.order_number = '{num}'") == "leo.hughes@example.com")
check("stock reserved in Nowra", int(sql("SELECT reserved FROM stock_levels WHERE sku = 'KS-HTR-9KW' AND warehouse = 'NOWRA'")) >= 1)
status, body = http("POST", f"{N8N}/webshop/orders", web_order("WS-91002", [{"sku": "KS-THERMO", "qty": 1, "unit_price": 49}], total=60), WEBSHOP_KEY)
check("wrong total -> 422 with reason", status == 422 and "does not match" in json.dumps(body), (status, body))
status, body = http("POST", f"{N8N}/webshop/orders", web_order("WS-91003", [{"sku": "KS-THERMO", "qty": 1.5, "unit_price": 49}]), WEBSHOP_KEY)
check("fractional quantity -> 422", status == 422, (status, body))
status, body = http("POST", f"{N8N}/webshop/orders", web_order("WS-91004", [{"sku": "KS-NOT-REAL", "qty": 1, "unit_price": 10}]), WEBSHOP_KEY)
check("unknown SKU -> 422 rejected", status == 422 and body.get("status") == "rejected", (status, body))
status, _ = http("POST", f"{N8N}/webshop/orders", o1, {"X-Kivi-Webshop-Key": "wrong"})
check("wrong API key -> 403", status == 403, status)
time.sleep(2)
check("CRM contact linked after responding",
      sql("SELECT crm_contact_id FROM customers WHERE email = 'leo.hughes@example.com'") == "5725767000000400003")

print("\nINC-001 regression: slow CRM + web shop retries must not duplicate orders")
http("POST", f"{MOCK}/admin/config", {"contactSearchDelayMs": 12000})
o2 = web_order("WS-91010", [{"sku": "KS-OIL-EUC", "qty": 3, "unit_price": 19}], email="olivia.reid@example.com", name="Olivia Reid")
t0 = time.time()
status, body = http("POST", f"{N8N}/webshop/orders", o2, WEBSHOP_KEY, timeout=10)  # the web shop gives up after 10 s
elapsed = time.time() - t0
check(f"responds before the web shop's 10 s timeout even with a 12 s CRM ({elapsed:.1f} s)", status == 201 and elapsed < 5, (status, elapsed))
results = []
threads = [threading.Thread(target=lambda: results.append(http("POST", f"{N8N}/webshop/orders",
                                                               web_order("WS-91011", [{"sku": "KS-HEADREST", "qty": 1, "unit_price": 59}]),
                                                               WEBSHOP_KEY, timeout=30))) for _ in range(3)]
[t.start() for t in threads]
[t.join() for t in threads]
check("3 simultaneous deliveries of one order -> exactly 1 created",
      sorted(b.get("status") for _, b in results) == ["created", "duplicate", "duplicate"], results)
check("exactly one order row for WS-91011", sql("SELECT count(*) FROM orders WHERE external_ref = 'WS-91011'") == "1")
http("POST", f"{MOCK}/admin/config", {"contactSearchDelayMs": 0})

# ---------------------------------------------------------------------------------
print("\n02 Zoho CRM sales order sync")
status, body = run_now("crm-sync")
payload = body.get("payload", {}) if isinstance(body, dict) else {}
check("run-now returns 200", status == 200, (status, body))
check("paged through 3 pages (2 per page)", payload.get("pages") == 3, payload)
check("4 created, 1 rejected (unknown SKU)", payload.get("created") == 4 and len(payload.get("rejected", [])) == 1, payload)
check("rejected record named in chat", any("CRM sync skipped" in m["text"] and "KS-HTR-OLD-8" in m["text"] for m in chat_messages()))
check("trade customer created as trade", sql("SELECT customer_type FROM customers WHERE email = 'accounts@harrisspas.example.com.au'") == "trade")
check("delivered CRM order took stock off", sql("SELECT count(*) FROM stock_movements WHERE ref IN (SELECT order_number FROM orders WHERE external_ref = '5725767000002000101')") == "2")
status, body = run_now("crm-sync")
check("second run fetches nothing (cursor moved)", body.get("payload", {}).get("fetched") == 0, body)
reqs = http("GET", f"{MOCK}/admin/requests")[1]
check("hit at least one 429 and retried", any("429 rate limited" in e for e in payload.get("events", [])) or
      len([r for r in reqs if r["path"].startswith("/crm/v8/")]) > 5, payload.get("events"))
check("line items read per order (CRM list calls leave them out)",
      any(r["path"] == "/crm/v8/Sales_Orders/5725767000002000102" for r in reqs))
check("product codes looked up from CRM Products",
      any(r["path"] == "/crm/v8/Products" and "ids=" in r["query"] for r in reqs))
check("Harris Spas CRM order saved with both lines",
      sql("SELECT count(*) FROM order_lines WHERE order_id = (SELECT id FROM orders WHERE external_ref = '5725767000002000102')") == "2")

print("\nToken handling: access token revoked early -> refresh once and carry on")
http("POST", f"{MOCK}/admin/expire-tokens")
sql("UPDATE sync_state SET value = '2026-12-14T00:00:00+11:00' WHERE key = 'zoho_crm.sales_orders.modified_since'")
status, body = run_now("crm-sync")
p = body.get("payload", {})
check("refreshed the token after a 401", "token refreshed after 401" in p.get("events", []), p.get("events"))
check("re-sync is idempotent: 4 unchanged, 0 created", p.get("unchanged") == 4 and p.get("created") == 0, p)

# ---------------------------------------------------------------------------------
print("\n03 Invoice orders in Zoho Books")
waiting = int(sql("SELECT count(*) FROM v_orders_to_invoice"))
waiting_customers = int(sql("SELECT count(DISTINCT customer_email) FROM v_orders_to_invoice"))
status, body = run_now("invoices")
p = body.get("payload", {})
check(f"invoiced all {waiting} waiting orders", p.get("created") == waiting and not p.get("failed"), p)
check("nothing left to invoice", sql("SELECT count(*) FROM v_orders_to_invoice") == "0")
check("Books totals match ours", not p.get("mismatched"), p.get("mismatched"))
zoho = http("GET", f"{MOCK}/admin/zoho")[1]
check("Books customers found or created (one per customer)",
      zoho["books"]["contacts"] == waiting_customers, (zoho, waiting_customers))
# simulate a crash after Books created the invoice but before we recorded it
inv = sql(f"SELECT invoice_number FROM invoices WHERE order_id = (SELECT id FROM orders WHERE order_number = '{num}')")
sql(f"DELETE FROM invoices WHERE order_id = (SELECT id FROM orders WHERE order_number = '{num}')")
status, body = run_now("invoices")
p = body.get("payload", {})
check("re-run links the existing Books invoice instead of creating a second",
      p.get("linked") == 1 and p.get("created") == 0, p)
check("same Books invoice number re-linked", sql(f"SELECT invoice_number FROM invoices WHERE order_id = (SELECT id FROM orders WHERE order_number = '{num}')") == inv)

# ---------------------------------------------------------------------------------
print("\n04 Low stock to draft purchase orders")
status, body = run_now("low-stock")
check("run-now returns 200", status == 200, (status, body))
drafts = sql("SELECT po_number || ':' || (SELECT string_agg(sku, ',' ORDER BY sku) FROM po_lines WHERE po_id = po.id) FROM purchase_orders po WHERE status = 'draft'")
check("draft PO created for the low heaters", "KS-HTR-6KW" in drafts and "KS-HTR-9KW" in drafts, drafts)
check("purchasing told in chat", any("Draft purchase orders ready for review" in m["text"] for m in chat_messages()))
before = sql("SELECT count(*) FROM purchase_orders")
run_now("low-stock")
check("second run creates no duplicate drafts", sql("SELECT count(*) FROM purchase_orders") == before)

# ---------------------------------------------------------------------------------
print("\n05 Support ticket intake")
t = {"ticket_id": "HD-9101", "email": "leo.hughes@example.com", "subject": "Heater stopped working",
     "body": f"Hi, the heater from order {num} stopped working after a week."}
raw, hdrs = signed(t)
status, body = http("POST", f"{N8N}/helpdesk/tickets", headers=hdrs, raw=raw)
check("signed ticket -> 201, matched to the order", status == 201 and body.get("order_number") == num, (status, body))
check("classified warranty / high", body.get("category") == "warranty" and body.get("priority") == "high", body)
check("high priority alert in chat with order context",
      wait_for(lambda: any("HD-9101" in m["text"] and num in m["text"] for m in chat_messages())))
status, body = http("POST", f"{N8N}/helpdesk/tickets", headers=hdrs, raw=raw)
check("same ticket again -> duplicate, not saved twice", status == 200 and body.get("status") == "duplicate", (status, body))
raw2, hdrs2 = signed({**t, "ticket_id": "HD-9102"})
status, _ = http("POST", f"{N8N}/helpdesk/tickets", headers=hdrs, raw=raw2)  # signature of a different body
check("tampered body -> 401", status == 401, status)
raw3, hdrs3 = signed({**t, "ticket_id": "HD-9103"}, ts=int(time.time()) - 3600)
status, _ = http("POST", f"{N8N}/helpdesk/tickets", headers=hdrs3, raw=raw3)
check("hour-old timestamp (replay) -> 401", status == 401, status)
raw4, hdrs4 = signed({"ticket_id": "HD-9104", "email": "someone@example.net", "subject": "Showroom opening hours", "body": "Are you open Sunday?"})
status, body = http("POST", f"{N8N}/helpdesk/tickets", headers=hdrs4, raw=raw4)
check("general question -> general / normal, no order", body.get("category") == "general" and body.get("priority") == "normal"
      and body.get("order_number") is None, body)

# ---------------------------------------------------------------------------------
print("\n00 Error handler")
http("POST", f"{MOCK}/admin/config", {"crmOutage": True})
sql("UPDATE sync_state SET value = '2026-12-14T00:00:00+11:00' WHERE key = 'zoho_crm.sales_orders.modified_since'")
status, body = run_now("crm-sync")
check("CRM outage makes the sync fail (not silently succeed)", status >= 500, (status, body))
time.sleep(4)
err = sql("SELECT message FROM integration_log WHERE workflow = '02 Zoho CRM sales order sync' AND level = 'error' ORDER BY id DESC LIMIT 1")
check("failure logged with level error", "503" in err, err)
check("failure posted to chat", any("02 Zoho CRM sales order sync failed" in m["text"] for m in chat_messages()))
check("cursor not moved by the failed run", sql("SELECT value FROM sync_state WHERE key = 'zoho_crm.sales_orders.modified_since'") == "2026-12-14T00:00:00+11:00")
http("POST", f"{MOCK}/admin/config", {"crmOutage": False})

# ---------------------------------------------------------------------------------
print("\n06 Nightly data checks (after the workflows ran)")
status, body = run_now("data-checks")
resolved = sql("SELECT string_agg(entity_id, ',' ORDER BY entity_id) FROM dq_issues WHERE check_name = 'fulfilled_without_invoice' AND resolved_at IS NOT NULL")
check("the 2 uninvoiced orders now show as resolved", resolved == "KS-100030,KS-100035", resolved)
check("no new duplicate orders from all of the above", sql("SELECT count(*) FROM dq_issues WHERE check_name = 'duplicate_external_order' AND resolved_at IS NULL") == "3")

print("\n07 Ops status API")
status, body = http("GET", f"{N8N}/ops-status")
check("returns status JSON", status == 200 and "open_issues" in body and "workflows" in body, (status, str(body)[:200]))
status, page = http("GET", f"{MOCK}/")
check("status page served", status == 200 and "Kivi Saunas" in page)

# ---------------------------------------------------------------------------------
print("\nSQL reports (db/reports): each one runs and returns rows")
import glob, os
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for f in sorted(glob.glob(os.path.join(ROOT, "db", "reports", "*.sql"))):
    with open(f) as fh:
        res = subprocess.run(["docker", "compose", "exec", "-T", "postgres", "psql", "-U", "kivi", "-d", "kivi_ops",
                              "-v", "ON_ERROR_STOP=1", "-At"], input=fh.read(), capture_output=True, text=True)
    rows = [l for l in res.stdout.splitlines() if l.strip()]
    # 05 can be empty once the low-stock workflow has drafted POs for everything that was low.
    ok = res.returncode == 0 and (rows or os.path.basename(f).startswith("05_"))
    check(f"{os.path.basename(f)} ({len(rows)} rows)", ok, res.stderr[:300])
trace = sql("SELECT count(DISTINCT execution_id) FROM integration_log WHERE ref = 'WS-58023'")
check("incident trace shows two executions for one web order", trace == "2", trace)

print("\nPython anomaly report (analysis/)")
subprocess.run([os.path.join(ROOT, "scripts", "export_csv.sh")], check=True, capture_output=True)
res = subprocess.run([sys.executable, os.path.join(ROOT, "analysis", "anomaly_report.py"),
                      os.path.join(ROOT, "analysis", "data", "order_lines.csv")], capture_output=True, text=True)
check("report runs", res.returncode == 0, res.stderr[:300])
typo_lines = sql("SELECT string_agg('line ' || id, ',' ORDER BY id) FROM order_lines WHERE (sku = 'KS-CABIN-2' AND unit_price = 749) OR (sku = 'KS-STONES-20' AND unit_price = 890)").split(",")
check("both seeded price typos found", all(f"| price_typo | {t} " in res.stdout for t in typo_lines), typo_lines)
check("the 749 cabin also flagged as below cost", "| below_cost | " + typo_lines[0] + " " in res.stdout)
with open(os.path.join(ROOT, "analysis", "anomaly_report.md"), "w") as fh:
    fh.write(res.stdout)
res = subprocess.run([sys.executable, "-m", "unittest", "-q", os.path.join(ROOT, "analysis", "test_anomaly_report.py")],
                     capture_output=True, text=True)
check("anomaly unit tests pass", res.returncode == 0, res.stderr[-300:])

print("\nData fixes (db/fixes)")
before_stock = sql("SELECT on_hand FROM stock_levels WHERE sku = 'KS-HTR-6KW' AND warehouse = 'NOWRA'")
res = subprocess.run([os.path.join(ROOT, "scripts", "apply-fixes.sh")], capture_output=True, text=True)
check("fixes apply cleanly", res.returncode == 0, res.stderr[-400:])
check("duplicate web orders gone", sql("SELECT count(*) FROM dq_issues WHERE check_name = 'duplicate_external_order' AND resolved_at IS NULL") == "0")
check("duplicate customers merged", sql("SELECT count(*) FROM dq_issues WHERE check_name = 'duplicate_customer_email' AND resolved_at IS NULL") == "0")
check("removed rows kept in fix_audit", int(sql("SELECT count(*) FROM fix_audit")) >= 6)
after_stock = sql("SELECT on_hand FROM stock_levels WHERE sku = 'KS-HTR-6KW' AND warehouse = 'NOWRA'")
check("stock for the double-counted sale put back", int(after_stock) == int(before_stock) + 1, (before_stock, after_stock))
check("stock still matches movements (no new drift)", sql("SELECT count(*) FROM dq_issues WHERE check_name = 'stock_drift' AND resolved_at IS NULL") == "1")
res = subprocess.run([os.path.join(ROOT, "scripts", "apply-fixes.sh")], capture_output=True, text=True)
check("running the fixes twice is harmless", res.returncode == 0, res.stderr[-400:])
dup = subprocess.run(["docker", "compose", "exec", "-T", "postgres", "psql", "-U", "kivi", "-d", "kivi_ops", "-c",
                      "INSERT INTO orders (order_number, channel, source_system, external_ref, customer_id, status, order_date, subtotal, gst, total) "
                      "VALUES ('KS-TEST', 'web', 'webshop', 'WS-58023', 1, 'paid', now(), 1, 0.1, 1.1)"], capture_output=True, text=True)
check("database now refuses a second copy of a web order", dup.returncode != 0 and "orders_source_external_ref_key" in dup.stderr, dup.stderr[:200])
status, body = http("POST", f"{N8N}/webshop/orders", web_order("WS-92001", [{"sku": "KS-OIL-EUC", "qty": 1, "unit_price": 19}],
                    email="  MIA.CAMPBELL@example.com"), WEBSHOP_KEY)
cust = sql("SELECT c.id FROM orders o JOIN customers c ON c.id = o.customer_id WHERE o.external_ref = 'WS-92001'")
check("intake still works after the fixes and finds the merged customer", status == 201 and cust == "11", (status, body, cust))

# ---------------------------------------------------------------------------------
print("\n09 Bank reconciliation (bank CSV -> SQL matching -> Zoho Books payments)")
root = pathlib.Path(__file__).resolve().parent.parent
gen = subprocess.run([sys.executable, "scripts/make_bank_statement.py", "--make-orders", "--expect", "/tmp/kivi_bank_expected.json"],
                     cwd=root, capture_output=True, text=True, timeout=300)
check("statement generator made a CSV from the open invoices", gen.returncode == 0 and gen.stdout.startswith("Date,"),
      gen.stderr[-400:])
exp = json.load(open("/tmp/kivi_bank_expected.json"))
books_q = "organization_id=700000001"
zh = {"Authorization": "Zoho-oauthtoken " + http("POST", f"{MOCK}/oauth/v2/token?grant_type=refresh_token&client_id=kivi-local-client"
                   f"&client_secret=kivi-local-secret&refresh_token=kivi-local-refresh")[1]["access_token"]}  # tokens last 2 minutes
before = http("GET", f"{MOCK}/admin/zoho")[1]["books"]["customerpayments"]
status, body = http("POST", f"{N8N}/finance/bank-feed", {"csv": gen.stdout}, OPS_KEY, timeout=120)
check("statement accepted: 8 lines loaded, 1 broken line rejected with the reason",
      status == 200 and body.get("loaded") == 8 and len(body.get("rejected", [])) == 1
      and "bad date" in body["rejected"][0]["reason"], body)


def line_status(desc, date):
    d, m, y = date.split("/")
    return sql(f"SELECT status || '|' || coalesce(review_reason, '') FROM bank_transactions "
               f"WHERE description = '{desc}' AND statement_date = '{y}-{m}-{d}' ORDER BY id LIMIT 1")


for l in exp["lines"]:
    if l["status"] == "rejected":
        continue
    got = line_status(l["description"], l["date"])
    check(f"{l['description'][:38]:38} -> {l['status']} ({l['detail']})",
          got.startswith(l["status"] + "|") and (l["status"] == "matched" or l["detail"].lower() in got.lower()), got)
rules = sql("SELECT string_agg(DISTINCT rule, ',' ORDER BY rule) FROM bank_matches")
check("matched by reference, by order number, one transfer for two invoices, and by amount + surname",
      rules == "amount_and_name,reference,reference_several_invoices", rules)
inv = exp["invoices"]
paid = [inv["exact"], inv["by_order"], *inv["two"], inv["by_name"]]
local = sql("SELECT string_agg(invoice_number || ':' || status, ',' ORDER BY invoice_number) FROM invoices "
            f"WHERE invoice_number IN ({','.join(repr(x) for x in paid + [inv['short']])})")
check("the five paid invoices are marked paid; the short-paid one is not",
      all(f"{x}:paid" in local for x in paid) and f"{inv['short']}:paid" not in local, local)
bk = {i["invoice_number"]: i for i in zoho_call("GET", f"/books/v3/invoices?{books_q}&per_page=200")["invoices"]}
check("Zoho Books shows them paid with nothing left owing",
      all(bk[x]["status"] == "paid" and bk[x]["balance"] == 0 for x in paid), {x: (bk[x]["status"], bk[x]["balance"]) for x in paid})
after = http("GET", f"{MOCK}/admin/zoho")[1]["books"]["customerpayments"]
check("one Books payment per matched bank line (4), the two-invoice transfer as one payment",
      after - before == 4, (before, after))
check("each payment is linked to its Books payment id in Postgres",
      sql("SELECT count(*) FROM bank_matches WHERE books_payment_id IS NULL OR payment_id IS NULL") == "0")
status, body = http("POST", f"{N8N}/finance/bank-feed", {"csv": gen.stdout}, OPS_KEY, timeout=120)
check("the same statement sent again: every line skipped, nothing paid twice",
      status == 200 and body.get("loaded") == 0 and body.get("skipped") == 8
      and http("GET", f"{MOCK}/admin/zoho")[1]["books"]["customerpayments"] == after, body)
status, body = http("POST", f"{N8N}/finance/bank-feed", {"csv": "Posted,Thing\n1,2"}, OPS_KEY)
check("a file that isn't a bank statement gets 400 and says why", status == 400 and "header" in body.get("error", ""), body)
msg = chat_messages()[-1]["text"] if chat_messages() else ""
check("finance gets the summary in chat with what needs a look", "Recorded 4 payment(s)" in msg or "need a look" in msg, msg[:300])

# ---------------------------------------------------------------------------------
print("\nZoho bootstrap script (what you'd run on a real account), from an empty Zoho")
http("POST", f"{MOCK}/admin/empty-zoho")
boot = lambda *extra, env=None: subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "zoho_bootstrap.py"), *extra],
                                               capture_output=True, text=True, cwd=ROOT, env={**os.environ, **(env or {})})
res = boot("--dry-run")
check("dry run creates nothing", res.returncode == 0 and "Dry run" in res.stdout and
      http("GET", f"{MOCK}/admin/zoho")[1]["crm"]["Products"] == 0, res.stdout[-400:])
res = boot("--yes")
zoho = http("GET", f"{MOCK}/admin/zoho")[1]
n_products = int(sql("SELECT count(*) FROM products WHERE active"))
check("bootstrap creates catalogue + CRM-only products, contacts, sales orders, Books items",
      res.returncode == 0 and zoho["crm"] == {"Contacts": 3, "Products": n_products + 1, "Sales_Orders": 5, "Leads": 0}
      and zoho["books"]["items"] == n_products, (zoho, res.stdout[-400:], res.stderr[-400:]))
res = boot("--yes")
check("running it again creates nothing", res.returncode == 0 and "Nothing to create" in res.stdout and
      http("GET", f"{MOCK}/admin/zoho")[1] == zoho, res.stdout[-400:])
res = boot("--dry-run", env={"ZOHO_CLIENT_SECRET": "wrong"})
check("a wrong client secret is reported clearly (Zoho answers 200 + error)",
      res.returncode == 2 and "invalid_client" in res.stdout, res.stdout[-300:])
# a CRM product with no Product_Code must be rejected by the sync, not slip through
tok = http("POST", f"{MOCK}/oauth/v2/token?grant_type=refresh_token&client_id=kivi-local-client"
                   f"&client_secret=kivi-local-secret&refresh_token=kivi-local-refresh")[1]["access_token"]
zh = {"Authorization": f"Zoho-oauthtoken {tok}"}



pid = zoho_call("POST", "/crm/v8/Products", {"data": [{"Product_Name": "Mystery item"}]})["data"][0]["details"]["id"]
cid = zoho_call("GET", "/crm/v8/Contacts/search?email=leo.hughes@example.com")["data"][0]["id"]
zoho_call("POST", "/crm/v8/Sales_Orders", {"data": [{"Subject": "SO no product code", "Status": "Approved",
     "Contact_Name": {"id": cid}, "Ordered_Items": [{"Product_Name": {"id": pid}, "Quantity": 1, "List_Price": 10}]}]})
sql("""UPDATE sync_state SET value = to_char((now() AT TIME ZONE 'UTC') - interval '1 minute', 'YYYY-MM-DD"T"HH24:MI:SS"+00:00"')
       WHERE key = 'zoho_crm.sales_orders.modified_since'""")
status, body = run_now("crm-sync")
rej = body.get("payload", {}).get("rejected", []) if isinstance(body, dict) else []
check("order with a code-less CRM product is rejected and named",
      any("product with no code" in r.get("reason", "") for r in rej), body)

# ---------------------------------------------------------------------------------
print("\n08 AI enquiry triage (checks every AI answer before drafting anything)")
FIX = {e["id"]: e for e in json.load(open(pathlib.Path(__file__).resolve().parent.parent / "ai" / "enquiries.json"))["enquiries"]}


def enquiry(case_id, ref, **over):
    c = FIX[case_id]
    body = {"enquiry_id": ref, "email": c["from_email"], "name": c["from_name"], "subject": c["subject"], "message": c["message"]}
    body.update(over)
    return http("POST", f"{N8N}/enquiries", body, WEBSHOP_KEY)


def triaged(ref):
    row = sql(f"SELECT e.status, coalesce(q.quote_number, ''), coalesce(q.total::text, ''), e.review_reasons::text, "
              f"(SELECT count(*) FROM ai_runs r WHERE r.enquiry_id = e.id) "
              f"FROM enquiries e LEFT JOIN quotes q ON q.enquiry_id = e.id WHERE e.enquiry_ref = '{ref}'")
    return row.split("|") if row and not row.startswith("new|") else None


status, body = http("POST", f"{N8N}/enquiries", {"enquiry_id": "T-1", "email": "x@example.com", "message": "hi"},
                    {"X-Kivi-Webshop-Key": "wrong"})
check("enquiry with a wrong key is refused", status in (401, 403), status)
status, body = http("POST", f"{N8N}/enquiries", {"enquiry_id": "T-2", "email": "not-an-email", "message": ""}, WEBSHOP_KEY)
check("invalid enquiry gets 400 with the problems listed", status == 400 and len(body.get("problems", [])) == 2, body)

zh = {"Authorization": "Zoho-oauthtoken " + http("POST", f"{MOCK}/oauth/v2/token?grant_type=refresh_token&client_id=kivi-local-client"
                   f"&client_secret=kivi-local-secret&refresh_token=kivi-local-refresh")[1]["access_token"]}  # tokens last 2 minutes
status, body = enquiry("E-1001", "T-1001")
check("good enquiry accepted at once (202)", status == 202 and body.get("status") == "accepted", body)
check("it becomes a draft quote priced from the database (not the AI)",
      wait_for(lambda: triaged("T-1001"), 30) and triaged("T-1001")[0] == "auto_quoted"
      and triaged("T-1001")[2] == "13827.00", triaged("T-1001"))
lines = sql("SELECT string_agg(sku || 'x' || qty || '@' || unit_price, ',' ORDER BY sku) FROM quote_lines ql "
            "JOIN quotes q ON q.id = ql.quote_id JOIN enquiries e ON e.id = q.enquiry_id WHERE e.enquiry_ref = 'T-1001'")
check("quote lines match what the customer asked for",
      lines == "KS-CABIN-4x1@9990.00,KS-CTRL-PROx1@790.00,KS-HTR-6KWx1@1790.00", lines)
lead = zoho_call("GET", "/crm/v8/Leads/search?email=priya.shah@example.com")
check("a Zoho CRM lead is created for it", len((lead or {}).get("data", [])) == 1
      and lead["data"][0].get("Lead_Source") == "Website enquiry", lead)
status, body = enquiry("E-1001", "T-1001")
check("the same enquiry sent twice is not processed twice", status == 200 and body.get("status") == "duplicate"
      and sql("SELECT count(*) FROM quotes q JOIN enquiries e ON e.id = q.enquiry_id WHERE e.enquiry_ref = 'T-1001'") == "1", body)
calls = http("GET", f"{MOCK}/admin/llm-calls")[1]
check("the AI saw the catalogue and the enquiry (prompt sent as structured output request)",
      any(c["matched"] == "E-1001" for c in calls), calls[-3:])

enquiry("E-1005", "T-1005")
check("AI picks the 9 kW heater when the customer wrote 6 kW: caught, sent to review, no quote",
      wait_for(lambda: triaged("T-1005"), 30) and triaged("T-1005")[0] == "needs_review" and triaged("T-1005")[1] == ""
      and "6 kW" in triaged("T-1005")[3], triaged("T-1005"))
enquiry("E-1004", "T-1004")
check("AI invents a product that isn't in the catalogue: caught",
      wait_for(lambda: triaged("T-1004"), 30) and "KS-CABIN-3 is not a product we sell" in triaged("T-1004")[3], triaged("T-1004"))
enquiry("E-1010", "T-1010")
check("correct reading but 9 kW heater on single phase: review with the reason",
      wait_for(lambda: triaged("T-1010"), 30) and "three-phase" in triaged("T-1010")[3], triaged("T-1010"))
enquiry("E-1020", "T-1020")
check("message that tries to instruct the AI goes to a person",
      wait_for(lambda: triaged("T-1020"), 30) and triaged("T-1020")[0] == "needs_review"
      and "instructions" in triaged("T-1020")[3], triaged("T-1020"))
enquiry("E-1015", "T-1015")
check("'where is my order' goes to support, not sales",
      wait_for(lambda: triaged("T-1015"), 30) and triaged("T-1015")[0] == "routed_to_support", triaged("T-1015"))

http("POST", f"{MOCK}/admin/config", {"llmOverloaded": 2})
enquiry("E-1002", "T-1002")
check("AI API overloaded twice (529): retried and still quoted",
      wait_for(lambda: triaged("T-1002"), 40) and triaged("T-1002")[0] == "auto_quoted", triaged("T-1002"))
http("POST", f"{MOCK}/admin/config", {"llmOverloaded": 10})
enquiry("E-1016", "T-1016")
check("AI API down: the enquiry is kept and sent to a person with the reason",
      wait_for(lambda: triaged("T-1016"), 90) and triaged("T-1016")[0] == "needs_review"
      and "HTTP 529" in triaged("T-1016")[3], triaged("T-1016"))
http("POST", f"{MOCK}/admin/config", {"llmOverloaded": 0})
check("every AI call is logged with tokens and checks",
      int(sql("SELECT count(*) FROM ai_runs WHERE input_tokens > 0 AND jsonb_array_length(checks) > 0")) >= 7,
      sql("SELECT count(*) FROM ai_runs"))

res = subprocess.run([sys.executable, "scripts/ai_eval.py"], cwd=pathlib.Path(__file__).resolve().parent.parent,
                     capture_output=True, text=True, timeout=400)
check("evaluation on all 20 labelled enquiries: 20 of 20 end in the right place, 7 of 8 AI mistakes caught",
      res.returncode == 0 and "20 of 20" in res.stdout and "7 of 8" in res.stdout, res.stdout[-600:] + res.stderr[-300:])

# ---------------------------------------------------------------------------------
print("\n10 Daily sales export to Google Cloud Storage (local emulator)")
import base64, datetime, urllib.parse, zoneinfo
GCS = "http://localhost:4443"
syd_today = datetime.datetime.now(zoneinfo.ZoneInfo("Australia/Sydney")).date()
yday = (syd_today - datetime.timedelta(days=1)).isoformat()
week_start = (syd_today - datetime.timedelta(days=7)).isoformat()


def export(body):
    return http("POST", f"{N8N}/ops/run/gcs-export", body, OPS_KEY, timeout=120)[1]


def gcs_objects(prefix="order_lines/"):
    return http("GET", f"{GCS}/storage/v1/b/kivi-exports/o?prefix={urllib.parse.quote(prefix)}")[1].get("items", [])


def gcs_download(name):
    req = urllib.request.Request(f"{GCS}/storage/v1/b/kivi-exports/o/{urllib.parse.quote(name, safe='')}?alt=media")
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


tokens_before = len(http("GET", f"{MOCK}/admin/gcp-tokens")[1])
res = export({"from": week_start, "to": yday})
db_rows, db_rev = sql(f"""SELECT count(*), coalesce(sum(ol.line_total), 0) FROM orders o JOIN order_lines ol ON ol.order_id = o.id
    WHERE o.status <> 'cancelled' AND (o.order_date AT TIME ZONE 'Australia/Sydney')::date BETWEEN '{week_start}' AND '{yday}'""").split("|")
check("a week's export matches the database (lines and revenue) and is recorded as ok",
      res.get("status") == "ok" and res["rows"] == int(db_rows) and abs(res["revenue_ex_gst"] - float(db_rev)) < 0.005
      and sql(f"SELECT status FROM export_runs WHERE id = {res.get('export_id', 0)}") == "ok", (res, db_rows, db_rev))
check("it signed in to Google with the service-account key (signed JWT swapped for a token)",
      len(http("GET", f"{MOCK}/admin/gcp-tokens")[1]) == tokens_before + 1)
objs = {o["name"]: o for o in gcs_objects()}
manifests = [n for n in res.get("files", []) if n.endswith("_manifest.json")]
check("one folder per day, each with a manifest (7 days, empty days included)",
      len(manifests) == 7 and all(n in objs for n in res.get("files", [])), (len(manifests), sorted(objs)[:4]))
ok_files, total_rows, total_rev, leaks = True, 0, 0.0, []
names = set(sql("SELECT string_agg(full_name || '|' || email, '|') FROM customers").split("|"))
for n in [f for f in res.get("files", []) if f.endswith(".ndjson")]:
    content = gcs_download(n)
    rows = [json.loads(line) for line in content.decode().splitlines()]
    man = json.loads(gcs_download(n.rsplit("/", 1)[0] + "/_manifest.json"))
    md5 = base64.b64encode(hashlib.md5(content).digest()).decode()
    ok_files &= (md5 == objs[n]["md5Hash"] and man["rows"] == len(rows)
                 and abs(man["revenue_ex_gst"] - sum(r["line_total"] for r in rows)) < 0.005)
    total_rows += len(rows)
    total_rev += sum(r["line_total"] for r in rows)
    leaks += [w for w in names if w and w in content.decode()]
check("files read back from the bucket: checksums, manifests and totals all agree",
      ok_files and total_rows == int(db_rows) and abs(total_rev - float(db_rev)) < 0.005, (total_rows, total_rev))
check("no customer names or emails leave the database", not leaks, leaks[:3])
count_before = len(gcs_objects())
res2 = export({"from": week_start, "to": yday})
check("running the same week again replaces the files instead of doubling them",
      res2.get("status") == "ok" and len(gcs_objects()) == count_before and res2["rows"] == res["rows"], res2)
res = export({})
check("a scheduled run exports yesterday (Sydney time)", res.get("from") == yday == res.get("to") and res.get("ok"), res)
check("dates in the wrong order are refused with the reason",
      "before" in (export({"from": yday, "to": week_start}).get("error") or ""))
check("today can't be exported until it's over",
      "isn't over yet" in (export({"from": syd_today.isoformat()}).get("error") or ""))
check("more than 31 days in one run is refused",
      "31 days at most" in (export({"from": (syd_today - datetime.timedelta(days=40)).isoformat(), "to": yday}).get("error") or ""))
status, body = http("POST", f"{MOCK}/gcp/token", raw=b"grant_type=urn%3Aietf%3Aparams%3Aoauth%3Agrant-type%3Ajwt-bearer&assertion=a.b.c",
                    headers={"Content-Type": "application/x-www-form-urlencoded"})
check("the token endpoint refuses a badly signed JWT, as Google does", status == 400 and body.get("error") == "invalid_grant", body)

subprocess.run(["docker", "compose", "stop", "fake-gcs"], capture_output=True, cwd=ROOT)
res = export({"from": yday})
alert = chat_messages()[-1]["text"] if chat_messages() else ""
check("storage down: the run is recorded as failed and the team is told how to re-run it",
      res.get("status") == "failed" and "fake-gcs" in (res.get("error") or "")
      and "failed" in alert and "gcs-export" in alert, (res, alert[:200]))
subprocess.run(["docker", "compose", "start", "fake-gcs"], capture_output=True, cwd=ROOT)
def make_bucket():
    try:  # the emulator keeps buckets in memory, so a restart loses it (a real bucket stays)
        return http("POST", f"{GCS}/storage/v1/b", {"name": "kivi-exports"}, timeout=5)[0] in (200, 409)
    except OSError:
        return False


wait_for(make_bucket, 30)
res = export({"from": yday})
check("after storage comes back, re-running the day works", res.get("status") == "ok", res)

print(f"\n{passed} passed, {len(failed)} failed")
if failed:
    print("Failed:\n  - " + "\n  - ".join(failed))
sys.exit(1 if failed else 0)
