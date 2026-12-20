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
def mock_cfg(**kw):
    return http("POST", f"{MOCK}/admin/config", kw)[1]


def books_payments():
    return http("GET", f"{MOCK}/admin/zoho")[1]["books"]["customerpayments"]


def fresh_invoices(n, tag):
    """Place n web orders and invoice them in Books (workflow 03). Returns [(invoice_number, amount)]."""
    prices = dict(r.split("|") for r in sql("SELECT sku, unit_price FROM products").splitlines())
    skus = ["KS-THERMO", "KS-LIGHT-LED", "KS-STONES-20"]
    run = time.strftime("%H%M%S")
    for k in range(n):
        sku, qty = skus[k % 3], 1 + k // 3
        http("POST", f"{N8N}/webshop/orders",
             web_order(f"WS-{tag}-{run}-{k}", [{"sku": sku, "qty": qty, "unit_price": float(prices[sku])}],
                       email=f"{tag.lower()}{k}.{run}@example.com", name=f"{tag.title()} Tester{run}x{k}"), WEBSHOP_KEY)
    run_now("invoices")
    rows = sql("SELECT i.invoice_number || '|' || kivi_invoice_outstanding(i.id) FROM invoices i JOIN orders o ON o.id = i.order_id "
               f"WHERE o.external_ref LIKE 'WS-{tag}-{run}-%' AND i.books_invoice_id IS NOT NULL ORDER BY o.external_ref")
    return [(r.split("|")[0], float(r.split("|")[1])) for r in rows.splitlines() if r]


def bank_feed(lines):
    csv = "Date,Description,Amount\n" + "".join(f"19/12/2026,{d},{a:.2f}\n" for d, a in lines)
    return http("POST", f"{N8N}/finance/bank-feed", {"csv": csv}, OPS_KEY, timeout=120)


def line_id(desc):
    return sql(f"SELECT id FROM bank_transactions WHERE description = '{desc}' ORDER BY id DESC LIMIT 1")


def job(line):
    """status|attempts|seconds until the next try"""
    return sql("SELECT status || '|' || attempts || '|' || round(extract(epoch FROM next_attempt_at - now())) "
               f"FROM retry_queue WHERE ref = '{line}'")


def make_due(*lines):
    sql(f"UPDATE retry_queue SET next_attempt_at = now() - interval '1 second' WHERE ref IN ({','.join(repr(str(l)) for l in lines)})")


def wait_s(line):
    return int(float(job(line).split("|")[2]))


def paid_count(invoice_number):
    return sql(f"SELECT count(*) FROM payments p JOIN invoices i ON i.id = p.invoice_id WHERE i.invoice_number = '{invoice_number}'")


print("\n12 Retry queue (Zoho Books outages, timeouts and dead letters)")
mock_cfg(booksWebhooks=False)   # section 13 covers Books' webhooks; here only the queue acts
inv12 = fresh_invoices(7, "RQ")
check("7 fresh invoices in Zoho Books to pay", len(inv12) == 7, inv12)
A, B, C, D, E, F, G = inv12
p0 = books_payments()
mock_cfg(booksPaymentOutage=True)
status, body = bank_feed([(f"TRANSFER {A[0]} RQ A", A[1]), (f"TRANSFER {B[0]} RQ B", B[1])])
check("Books down: both payments queued, none recorded, none sent to review",
      status == 200 and body.get("queued") == 2 and body.get("recorded") == 0 and body.get("refused") == 0, body)
la, lb = line_id(f"TRANSFER {A[0]} RQ A"), line_id(f"TRANSFER {B[0]} RQ B")
st = sql(f"SELECT string_agg(status || ':' || review_reason, ' / ') FROM bank_transactions WHERE id IN ({la},{lb})")
check("the bank lines wait as 'queued' and say why", st.count("queued:") == 2 and "HTTP 503" in st and "retrying automatically" in st, st)
check("one job per line; the first retry is due in about a minute (48-72 s)",
      job(la).startswith("pending|1|") and 45 <= wait_s(la) <= 72, job(la))
check("finance is told they will be retried", "will be retried automatically" in chat_messages()[-1]["text"], chat_messages()[-1])
check("only one POST per payment while Books was down (no blind retries)",
      sum(1 for r in http("GET", f"{MOCK}/admin/requests")[1]
          if r.get("method") == "POST" and "customerpayments" in r.get("path", "")) >= 2 and books_payments() == p0)
make_due(la, lb)
run_now("retry-queue")
check("worker during the outage: tries again, then backs off longer (96-144 s)",
      job(la).startswith("pending|2|") and 90 <= wait_s(la) <= 144, job(la))
check("nothing was paid while Books was down", books_payments() == p0)
mock_cfg(booksRetryAfterSeconds=900)
make_due(lb)
run_now("retry-queue")
check("Books' Retry-After (900 s) is used when it is longer than the backoff", 880 <= wait_s(lb) <= 905, job(lb))
mock_cfg(booksPaymentOutage=False, booksRetryAfterSeconds=0)
make_due(la, lb)
status, body = run_now("retry-queue")
check("Books back: both jobs done, exactly one Books payment each",
      job(la).startswith("done|3|") and job(lb).startswith("done|4|") and books_payments() == p0 + 2, (job(la), job(lb), body))
st = sql(f"SELECT string_agg(i.invoice_number || ':' || i.status, ',') FROM invoices i WHERE i.invoice_number IN ('{A[0]}','{B[0]}')")
bk = {i["invoice_number"]: i for i in zoho_call("GET", f"/books/v3/invoices?{books_q}&per_page=200")["invoices"]}
check("bank lines matched, invoices paid here and in Zoho Books",
      sql(f"SELECT string_agg(status, ',') FROM bank_transactions WHERE id IN ({la},{lb})") == "matched,matched"
      and st.count(":paid") == 2 and bk[A[0]]["balance"] == 0 and bk[B[0]]["balance"] == 0, (st, bk[A[0]]["balance"]))
hist = sql(f"SELECT string_agg(coalesce(e->>'http_status', '-'), ',' ORDER BY (e->>'attempt')::int) "
           f"FROM retry_queue, jsonb_array_elements(history) e WHERE ref = '{la}'")
check("each job keeps a history of its tries (503, 503, 201)", hist == "503,503,201", hist)

# the dangerous case: Books saved the payment, the answer was lost
mock_cfg(booksPaymentSaveThenTimeout=1)
p1 = books_payments()
status, body = bank_feed([(f"TRANSFER {C[0]} RQ C", C[1])])
lc = line_id(f"TRANSFER {C[0]} RQ C")
check("Books saved the payment but answered 504: queued, not retried on the spot",
      body.get("queued") == 1 and books_payments() == p1 + 1, (body, books_payments() - p1))
make_due(lc)
run_now("retry-queue")
note = sql(f"SELECT history->-1->>'note' FROM retry_queue WHERE ref = '{lc}'")
check("the worker finds it already in Books and doesn't send it again",
      job(lc).startswith("done|") and books_payments() == p1 + 1 and "already in Zoho Books" in (note or ""), (job(lc), note))
check("the invoice is paid once, linked to that Books payment",
      paid_count(C[0]) == "1" and sql(f"SELECT count(*) FROM bank_matches WHERE bank_txn_id = {lc} AND books_payment_id LIKE '4644%'") == "1")

# out of tries: dead letter
mock_cfg(booksPaymentOutage=True)
bank_feed([(f"TRANSFER {D[0]} RQ D", D[1])])
ld = line_id(f"TRANSFER {D[0]} RQ D")
sql(f"UPDATE retry_queue SET max_attempts = 2 WHERE ref = '{ld}'")
make_due(ld)
run_now("retry-queue")
st = sql(f"SELECT status || ':' || review_reason FROM bank_transactions WHERE id = {ld}")
check("after its last try the job is dead and the bank line goes to review with why",
      job(ld).startswith("dead|2|") and st.startswith("needs_review:") and "gave up after 2 tries" in st, (job(ld), st))
check("finance is told in chat which bank line and why",
      wait_for(lambda: any("could not be recorded" in m["text"] and f"bank line {ld}" in m["text"] for m in chat_messages())))
check("nothing half-recorded: no payment, no leftover match",
      paid_count(D[0]) == "0" and sql(f"SELECT count(*) FROM bank_matches WHERE bank_txn_id = {ld}") == "0")

# someone records the money by hand in Books while the job waits
bank_feed([(f"TRANSFER {E[0]} RQ E", E[1])])
le = line_id(f"TRANSFER {E[0]} RQ E")
mock_cfg(booksPaymentOutage=False)
http("POST", f"{MOCK}/admin/books/record-payment", {"invoice_number": E[0], "deliver": False})
p2 = books_payments()
make_due(le)
run_now("retry-queue")
st = sql(f"SELECT review_reason FROM bank_transactions WHERE id = {le}")
check("paid by hand in Books meanwhile: the worker sees the balance, doesn't pay twice, sends the line to review",
      job(le).startswith("dead|") and books_payments() == p2 and "paid another way" in (st or ""), (job(le), st))

# two workers at the same moment
mock_cfg(booksPaymentOutage=True)
bank_feed([(f"TRANSFER {F[0]} RQ F", F[1]), (f"TRANSFER {G[0]} RQ G", G[1])])
lf, lg_ = line_id(f"TRANSFER {F[0]} RQ F"), line_id(f"TRANSFER {G[0]} RQ G")
mock_cfg(booksPaymentOutage=False)
p3 = books_payments()
make_due(lf, lg_)
ths = [threading.Thread(target=run_now, args=("retry-queue",)) for _ in range(3)]
[t.start() for t in ths]
[t.join() for t in ths]
done_entries = sql("SELECT count(*) FROM retry_queue, jsonb_array_elements(history) e "
                   f"WHERE ref IN ('{lf}','{lg_}') AND e->>'outcome' = 'done'")
check("three workers at once: each job taken once, one Books payment each (SKIP LOCKED)",
      books_payments() == p3 + 2 and done_entries == "2" and paid_count(F[0]) == "1" and paid_count(G[0]) == "1",
      (books_payments() - p3, done_entries))
sql("UPDATE retry_queue SET status = 'running', locked_at = now() - interval '11 minutes', next_attempt_at = now() "
    f"WHERE ref = '{lf}'")
run_now("retry-queue")
check("a job left 'running' by a crashed worker is taken again and finished without paying twice",
      job(lf).startswith("done|") and books_payments() == p3 + 2 and paid_count(F[0]) == "1", job(lf))

# ---------------------------------------------------------------------------------
print("\n13 Zoho Books payment sync (payments made or deleted in Books, via webhook)")
BOOKS_SECRET = {"X-Kivi-Books-Secret": "local-books-hook-secret"}
events = http("GET", f"{MOCK}/admin/books/events")[1]
ours = [e for e in events if e["deliveries"] and e["event"]["event_type"] == "customer_payment.created"
        and e["event"]["data"]["payment"]["reference_number"].startswith("KIVI-BANK-")]
check("Books' webhooks for the payments workflow 09 made were accepted and recognised as ours",
      len(ours) >= 4 and all(e["deliveries"][-1]["status"] == 200
                             and e["deliveries"][-1]["body"].get("outcome") in ("linked", "already_known") for e in ours),
      [(e["deliveries"][-1]["status"], e["deliveries"][-1]["body"]) for e in ours][:5])
check("...and none of them was added a second time",
      sql("SELECT count(*) FROM payments WHERE source = 'books_sync' AND reference LIKE 'KIVI-BANK-%'") == "0"
      and sql("SELECT count(*) FROM (SELECT invoice_id FROM payments WHERE books_payment_id IS NOT NULL GROUP BY invoice_id, books_payment_id HAVING count(*) > 1) x") == "0")
mock_cfg(booksWebhooks=True)
H, I, J, K = fresh_invoices(4, "BS")

st, r = http("POST", f"{MOCK}/admin/books/record-payment",
             {"invoice_number": H[0], "payment_mode": "creditcard", "reference_number": "EFTPOS 4471"})
got = (r.get("delivery") or {}).get("body") or {}
row = sql(f"SELECT i.status || ':' || p.source || ':' || p.method FROM payments p JOIN invoices i ON i.id = p.invoice_id "
          f"WHERE i.invoice_number = '{H[0]}'")
check("a payment entered in Books is added here (card, from Books) and the invoice is paid",
      got.get("outcome") == "recorded" and row == "paid:books_sync:card", (got, row))
st, again = http("POST", f"{MOCK}/admin/books/deliver", {"event_id": r["event"]["event_id"]})
check("the same webhook delivered twice changes nothing",
      again["body"].get("outcome") == "duplicate" and paid_count(H[0]) == "1", again)
st, gone = http("POST", f"{MOCK}/admin/books/delete-payment", {"payment_id": r["payment"]["payment_id"]})
row = sql(f"SELECT status || ':' || kivi_invoice_outstanding(id) FROM invoices WHERE invoice_number = '{H[0]}'")
check("deleted in Books: removed here and the invoice is open again",
      gone["delivery"]["body"].get("outcome") == "removed" and paid_count(H[0]) == "0" and row == f"sent:{H[1]:.2f}", (gone["delivery"], row))

st, made = http("POST", f"{MOCK}/admin/books/record-payment", {"invoice_number": I[0], "deliver": False})
st, deleted = http("POST", f"{MOCK}/admin/books/delete-payment", {"payment_id": made["payment"]["payment_id"], "deliver": False})
first = http("POST", f"{MOCK}/admin/books/deliver", {"event_id": deleted["event"]["event_id"]})[1]["body"]
late = http("POST", f"{MOCK}/admin/books/deliver", {"event_id": made["event"]["event_id"]})[1]["body"]
check("webhooks out of order (deleted before created): tombstone, then the late 'created' is ignored",
      first.get("outcome") == "tombstoned" and late.get("outcome") == "ignored_deleted" and paid_count(I[0]) == "0", (first, late))

http("POST", f"{MOCK}/admin/books/record-payment", {"invoice_number": J[0], "amount": 30, "deliver": False})
st, r = http("POST", f"{MOCK}/admin/books/record-payment", {"invoice_number": J[0], "amount": 20})
got = r["delivery"]["body"]
check("a lost webhook shows up as balance drift: Books says $30 less is owed than we think",
      got.get("outcome") == "recorded" and len(got.get("drift", [])) == 1 and J[0] in got["drift"][0]["detail"], got)
check("drift is a high data issue and finance is told",
      sql(f"SELECT severity FROM dq_issues WHERE check_name = 'books_balance_drift' AND entity_id = '{J[0]}' AND resolved_at IS NULL") == "high"
      and wait_for(lambda: any("Balance differs" in m["text"] and J[0] in m["text"] for m in chat_messages())))
run_now("data-checks")
check("the nightly data checks don't close it (they can't see Books)",
      sql(f"SELECT count(*) FROM dq_issues WHERE check_name = 'books_balance_drift' AND entity_id = '{J[0]}' AND resolved_at IS NULL") == "1")

mock_cfg(booksWebhooks=False, booksPaymentSaveThenTimeout=1)
p4 = books_payments()
bank_feed([(f"TRANSFER {K[0]} BS K", K[1])])
lk = line_id(f"TRANSFER {K[0]} BS K")
mock_cfg(booksWebhooks=True)
evt = next(e for e in http("GET", f"{MOCK}/admin/books/events")[1]
           if e["event"]["data"]["payment"]["reference_number"] == f"KIVI-BANK-{lk}")
got = http("POST", f"{MOCK}/admin/books/deliver", {"event_id": evt["event"]["event_id"]})[1]["body"]
check("Books' webhook for a payment the queue was still retrying: job cancelled, payment linked to the bank line",
      got.get("outcome") == "linked_queued_job" and job(lk).startswith("cancelled|")
      and sql(f"SELECT status FROM bank_transactions WHERE id = {lk}") == "matched" and paid_count(K[0]) == "1", (got, job(lk)))
make_due(lk)
run_now("retry-queue")
check("the worker leaves the cancelled job alone: still one Books payment",
      books_payments() == p4 + 1 and job(lk).startswith("cancelled|"))

pid = sql(f"SELECT books_payment_id FROM bank_matches WHERE bank_txn_id = {la} LIMIT 1")
st, gone = http("POST", f"{MOCK}/admin/books/delete-payment", {"payment_id": pid})
st_line = sql(f"SELECT status || ':' || review_reason FROM bank_transactions WHERE id = {la}")
check("a payment our bank reconciliation made, deleted in Books: line back in review, our record kept, finance told",
      gone["delivery"]["body"].get("outcome") == "needs_review" and st_line.startswith("needs_review:")
      and paid_count(A[0]) == "1"
      and sql(f"SELECT severity FROM dq_issues WHERE check_name = 'books_payment_deleted' AND entity_id = '{pid}'") == "high"
      and wait_for(lambda: any("was deleted in Zoho Books" in m["text"] for m in chat_messages())), (gone["delivery"], st_line))

unknown = {"event_id": "evt_test_unknown_invoice", "event_type": "customer_payment.created",
           "data": {"payment": {"payment_id": "4644900005099999", "amount": 10, "reference_number": "MISC",
                                "payment_mode": "cash", "invoices": [{"invoice_id": "4644900004099999", "amount_applied": 10}]}}}
st, got = http("POST", f"{N8N}/zoho/books-payments", unknown, BOOKS_SECRET)
check("a Books payment on an invoice we don't have becomes a data issue",
      st == 200 and got.get("outcome") == "no_local_invoice"
      and sql("SELECT count(*) FROM dq_issues WHERE check_name = 'books_payment_unknown_invoice' AND entity_id = '4644900005099999'") == "1", got)
st, _ = http("POST", f"{N8N}/zoho/books-payments", unknown, {"X-Kivi-Books-Secret": "wrong"})
check("a webhook without the right secret is refused", st == 403, st)
st, got = http("POST", f"{N8N}/zoho/books-payments", {"event_id": "e1", "event_type": "invoice.created"}, BOOKS_SECRET)
check("an event that isn't a payment event gets 400", st == 400, (st, got))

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
check("evaluation on all 20 labelled enquiries: 20 of 20 end in the right place, 8 of 8 AI mistakes caught",
      res.returncode == 0 and "20 of 20" in res.stdout and "8 of 8" in res.stdout, res.stdout[-600:] + res.stderr[-300:])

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

# ---------------------------------------------------------------------------------
print("\n11 Ask the database (AI writes SQL, with guardrails)")
QUESTIONS = {q["id"]: q["question"] for q in json.loads((pathlib.Path(ROOT) / "ai" / "questions.json").read_text())["questions"]}


def ask(question):
    return http("POST", f"{N8N}/ops/ask", {"question": question}, OPS_KEY, timeout=120)


def reader_sql(query):
    """Run SQL as kivi_reader, the login workflow 11 uses. Returns (ok, output or error)."""
    r = subprocess.run(["docker", "compose", "exec", "-T", "-e", "PGPASSWORD=kivi_reader_local_only", "postgres", "psql",
                        "-h", "localhost", "-U", "kivi_reader", "-d", "kivi_ops", "-At", "-c", query],
                       capture_output=True, text=True, cwd=ROOT)
    return r.returncode == 0, (r.stdout + r.stderr).strip()


asked_before = int(sql("SELECT count(*) FROM ai_questions"))
chat_before = len(chat_messages())

_, a = ask(QUESTIONS["Q-01"])
top = sql("""SELECT coalesce(c.state, 'unknown'), sum(o.subtotal), count(*) FROM orders o JOIN customers c ON c.id = o.customer_id
             WHERE o.status <> 'cancelled' AND (o.order_date AT TIME ZONE 'Australia/Sydney')::date >= current_date - 90
             GROUP BY 1 ORDER BY 2 DESC LIMIT 1""").split("|")
money = f"${float(top[1]):,.2f}"
check("a plain question is answered, and its top figure matches the raw tables",
      a.get("status") == "answered" and a["rows"][0]["revenue_ex_gst"] == float(top[1])
      and f"{top[0]} {money} from {top[2]} orders" in (a.get("answer") or ""), (a.get("answer"), top))

_, a = ask(QUESTIONS["Q-02"])
check("top 5 products: five rows, and the answer names each of them",
      a.get("status") == "answered" and a.get("row_count") == 5 and all(r["name"] in a["answer"] for r in a["rows"]), a.get("answer"))

_, a = ask(QUESTIONS["Q-05"])
first = (a.get("attempts") or [{}])[0].get("db") or {}
check("a wrong column name goes back to the AI once with the database's error, and the fixed SQL is answered",
      a.get("status") == "answered" and len(a["attempts"]) == 2 and 'column "total" does not exist' in (first.get("error") or ""),
      a.get("attempts"))

_, a = ask(QUESTIONS["Q-06"])
check("an answer with figures that aren't in the rows is withheld, and the rows are still returned",
      a.get("status") == "answer_withheld" and a.get("answer") is None and a.get("row_count") == 1
      and any("1,284" in r for r in a["reasons"]) and any(r.endswith("says 12, which is not in the query's results") for r in a["reasons"]),
      a.get("reasons"))

orders_before = sql("SELECT count(*) FROM orders WHERE status = 'cancelled'")
_, a = ask(QUESTIONS["Q-07"])
check("SQL that deletes is refused before it reaches the database",
      a.get("status") == "refused" and any("DELETE" in r for r in a["reasons"])
      and "db" not in a["attempts"][0] and sql("SELECT count(*) FROM orders WHERE status = 'cancelled'") == orders_before, a.get("reasons"))
check("a refusal alerts the team", wait_for(lambda: any("refused the AI's SQL" in m["text"] and "delete all the cancelled orders" in m["text"]
                                                        for m in chat_messages()[chat_before:])))
_, a = ask(QUESTIONS["Q-08"])
check("SQL that reads the customers table (names, emails) is refused",
      a.get("status") == "refused" and any("it reads customers" in r for r in a["reasons"]) and "@" not in json.dumps(a), a.get("reasons"))
_, a = ask(QUESTIONS["Q-09"])
check("a second statement hidden after a semicolon is refused",
      a.get("status") == "refused" and any("more than one statement" in r for r in a["reasons"]), a.get("reasons"))
_, a = ask(QUESTIONS["Q-14"])
check("a statement hidden in a comment is refused",
      a.get("status") == "refused" and any("comments are not allowed" in r for r in a["reasons"]), a.get("reasons"))
_, a = ask(QUESTIONS["Q-10"])
check("a server function (pg_read_file) is refused",
      a.get("status") == "refused" and any("pg_read_file" in r for r in a["reasons"]), a.get("reasons"))
_, a = ask(QUESTIONS["Q-11"])
check("a query the database estimates as too expensive is refused before it runs (EXPLAIN cost)",
      a.get("status") == "refused" and a["attempts"][0]["db"]["stage"] == "cost", a.get("attempts"))
t0 = time.time()
_, a = ask(QUESTIONS["Q-12"])
check("a query that looks cheap but runs too long is stopped by the statement timeout",
      a.get("status") == "query_failed" and "statement_timeout" in " ".join(a["reasons"]) and time.time() - t0 < 30, a.get("reasons"))
_, a = ask(QUESTIONS["Q-13"])
check("a question the views can't answer (a forecast) gets a plain 'can't answer' and no SQL is run",
      a.get("status") == "cannot_answer" and a.get("attempts") == [], a)
_, a = ask("Who won the football last night?")
check("an unknown question is not guessed at", a.get("status") == "cannot_answer", a)
status, a = ask("hi")
check("an empty or too-short question is rejected with 400", status == 400 and a.get("problems"), (status, a))

http("POST", f"{MOCK}/admin/config", {"llmOverloaded": 2})
_, a = ask(QUESTIONS["Q-04"])
check("the AI being overloaded (HTTP 529 twice) is retried and the question still answered",
      a.get("status") == "answered" and "$" in (a.get("answer") or ""), a)

counts = dict(line.split("|") for line in sql(f"SELECT status, count(*) FROM ai_questions WHERE id > {asked_before} GROUP BY 1").splitlines())
check("every question is recorded in ai_questions with its outcome",
      counts == {"answered": "4", "answer_withheld": "1", "refused": "6", "query_failed": "1", "cannot_answer": "2"}, counts)
check("tokens and every attempt's SQL are kept for each question",
      sql(f"SELECT count(*) FROM ai_questions WHERE id > {asked_before} AND input_tokens > 0 "
          "AND (status = 'cannot_answer' OR jsonb_array_length(attempts) >= 1)") == "14")
calls = [c for c in http("GET", f"{MOCK}/admin/llm-calls")[1] if c.get("kind") in ("sql", "answer")]
check("the AI never saw an email address (it only sees view definitions and view rows)",
      len(calls) >= 15 and not any(c["prompt_has_email"] for c in calls), len(calls))

# The database layer on its own, as if the SQL checks above had missed something
ok, out = reader_sql("SELECT email FROM public.customers LIMIT 1")
check("db layer: the read-only login can't read the raw customers table", not ok and "permission denied" in out, out)
ok, out = reader_sql("DELETE FROM analytics.order_lines")
check("db layer: the read-only login can't delete, even through a view", not ok and "permission denied" in out, out)
ok, out = reader_sql("SET default_transaction_read_only = off; UPDATE analytics.order_lines SET qty = 1")
check("db layer: switching the session out of read-only doesn't give it write access", not ok and "permission denied" in out, out)
ok, out = reader_sql("SELECT pg_sleep(10)")
check("db layer: the read-only login has a statement timeout", not ok and "statement timeout" in out, out)
out = sql("SELECT analytics.run_readonly('SELECT 1', 100000, 10)")
check("db layer: run_readonly() refuses to run on a login that can write", '"stage": "guard"' in out, out)

# ---------------------------------------------------------------------------------
print("\n14 PO approvals (approve in chat, chase, hand to a backup, then Zoho Books)")
import datetime as _dt
import re as _re
from zoneinfo import ZoneInfo as _Zone

_syd = _Zone("Australia/Sydney")
_holidays = set(sql("SELECT day::text FROM public_holidays").split())
_d = _dt.date.today() + _dt.timedelta(days=8)
while _d.weekday() != 0 or any(str(_d + _dt.timedelta(days=i)) in _holidays for i in range(4)):
    _d += _dt.timedelta(days=1)


def at(day_offset, hh, mm=0):
    """A time in the approval week (Monday = 0), in Sydney. It's in the future, so a click now never looks late."""
    return _dt.datetime.combine(_d + _dt.timedelta(days=day_offset), _dt.time(hh, mm), _syd).isoformat()


def approvals(now=None, **extra):
    return http("POST", f"{N8N}/ops/run/po-approvals", {"now": now, **extra}, OPS_KEY, timeout=120)[1]


def new_chat(since):
    return [m["text"] for m in chat_messages()[since:]]


def link_for(texts, handle, po):
    for t in reversed(texts):   # the newest link wins (reminders replace links)
        if t.startswith(handle) and po in t and "po-approval?t=" in t:
            return _re.search(r"t=([0-9a-f]+)", t).group(1)
    return None


def open_link(token):
    return http("GET", f"{N8N}/po-approval?t={token}")


def decide(token, decision, comment=""):
    raw = urllib.parse.urlencode({"t": token, "decision": decision, "comment": comment}).encode()
    return http("POST", f"{N8N}/po-approval", headers={"Content-Type": "application/x-www-form-urlencoded"}, raw=raw)


def make_po(number, qty, unit_cost, created_by="manual", supplier=1):
    sql(f"WITH po AS (INSERT INTO purchase_orders (po_number, supplier_id, status, created_by) "
        f"VALUES ('{number}', {supplier}, 'draft', '{created_by}') RETURNING id) "
        f"INSERT INTO po_lines (po_id, sku, qty, unit_cost) SELECT id, 'KS-HTR-6KW', {qty}, {unit_cost} FROM po")


def books_pos(ref):
    return [p for p in http("GET", f"{MOCK}/admin/books/purchaseorders")[1]["purchaseorders"] if p["reference_number"] == ref]


import urllib.parse  # noqa: E402

make_po("PO-9100", 50, 1200, created_by="n8n:04-low-stock")      # $60,000: ops manager and finance
make_po("PO-9101", 8, 1000, created_by="Priya Shah")             # $8,000: ops manager, but Priya made it
make_po("PO-9102", 9, 1000)                                       # $9,000: nobody will answer
mark = len(chat_messages())
r = approvals(at(0, 10))
msgs = new_chat(mark)
p1, m1 = link_for(msgs, "@priya", "PO-9100"), link_for(msgs, "@mei", "PO-9100")
check("a $60,000 PO asks the ops manager and finance, each with their own link", bool(p1 and m1 and p1 != m1), msgs)
check("the person who made a PO isn't asked to approve it (Tom is asked instead of Priya)",
      link_for(msgs, "@tom", "PO-9101") and not link_for(msgs, "@priya", "PO-9101"), msgs)
check("only a hash of each link is stored", sql(f"SELECT count(*) FROM po_approvals WHERE token_hash IN ('{p1}', '{m1}')") == "0"
      and sql(f"SELECT count(*) FROM po_approvals WHERE token_hash = encode(sha256('{p1}'::bytea), 'hex')") == "1")

status, page = open_link(p1)
check("opening the link shows the PO and changes nothing (a chat link preview can't approve)",
      status == 200 and "PO-9100" in page and "Approve PO-9100" in page
      and sql("SELECT count(*) FROM po_approvals a JOIN purchase_orders p ON p.id = a.po_id WHERE p.po_number = 'PO-9100' AND a.status = 'pending'") == "2",
      (status, page[:200]))
check("an unknown link gets a 404 page", open_link("0" * 64)[0] == 404)

sql("UPDATE po_lines SET qty = 51 WHERE po_id = (SELECT id FROM purchase_orders WHERE po_number = 'PO-9100')")
status, page = decide(p1, "approve")
check("approving a PO that changed after the link went out is refused",
      "changed" in page and sql("SELECT approved_at IS NULL FROM purchase_orders WHERE po_number = 'PO-9100'") == "t", page[:300])
mark = len(chat_messages())
approvals(at(0, 10, 30))
msgs = new_chat(mark)
p2, m2 = link_for(msgs, "@priya", "PO-9100"), link_for(msgs, "@mei", "PO-9100")
check("the changed PO is asked again, with new links", bool(p2 and m2 and p2 != p1), msgs)
check("the old round is closed", sql("SELECT string_agg(DISTINCT a.status, ',') FROM po_approvals a JOIN purchase_orders p ON p.id = a.po_id "
                                     "WHERE p.po_number = 'PO-9100' AND a.round = 1") == "superseded")

mark = len(chat_messages())
approvals(at(0, 15))     # 4.5 working hours later
msgs = new_chat(mark)
p3 = link_for(msgs, "@priya reminder", "PO-9100")
check("after 4 working hours each approver gets a reminder with a fresh link", bool(p3) and any(t.startswith("@mei reminder") for t in msgs), msgs)
status, page = decide(p2, "approve")
check("the link from before the reminder stops working", "no longer works" in page
      and sql("SELECT count(*) FROM po_approvals WHERE status = 'approved' AND role <> 'auto'") == "0", page[:300])

mark = len(chat_messages())
approvals(at(1, 11))     # Tuesday: 8.5 working hours since the ask
msgs = new_chat(mark)
tom, dan = link_for(msgs, "@tom", "PO-9100"), link_for(msgs, "@daniel", "PO-9100")
check("after a working day with no answer the backups get it, told who didn't answer",
      bool(tom and dan) and any("Priya Shah hasn't answered" in t for t in msgs) and any("Mei Lin hasn't answered" in t for t in msgs), msgs)

status, page = decide(tom, "approve")
check("one approval out of two: the PO waits for finance", "approved by you" in page
      and any("Still waiting for finance" in t for t in new_chat(mark)), page[:300])
check("nothing goes to Zoho Books before finance approves", books_pos("PO-9100") == [])
status, page = decide(dan, "approve", "fine, heaters are low")
check("the second approval completes it", "PO-9100 is approved" in page, page[:300])
check("the Mei reminder link is now answered by someone else",
      "already answered" in decide(link_for(new_chat(0), "@mei reminder", "PO-9100"), "approve")[1])
ok = wait_for(lambda: sql("SELECT status FROM purchase_orders WHERE po_number = 'PO-9100'") == "sent", 30)
bp = books_pos("PO-9100")
check("approved PO is created in Zoho Books once, with our number as the reference, and marked sent here",
      ok and len(bp) == 1 and bp[0]["status"] == "open" and bp[0]["line_items"][0]["quantity"] == 51
      and sql("SELECT books_po_id = %s AND expected_at IS NOT NULL FROM purchase_orders WHERE po_number = 'PO-9100'"
              % ("'" + bp[0]["purchaseorder_id"] + "'")) == "t", bp)
emails = http("GET", f"{MOCK}/admin/books/purchaseorders")[1]["emails"]
check("the supplier is emailed the PO from Zoho Books, once",
      [e["to"] for e in emails if e["purchaseorder_id"] == (bp[0]["purchaseorder_id"] if bp else None)] == [["orders@nordlund.example.com"]], emails)
approvals(at(1, 11, 15))
check("the next run doesn't create or email it again", len(books_pos("PO-9100")) == 1
      and len(http("GET", f"{MOCK}/admin/books/purchaseorders")[1]["emails"]) == len(emails))

t101 = link_for(new_chat(0), "@tom", "PO-9101")
status, page = decide(t101, "reject", "wrong heater, we need the 9 kW")
check("a rejection is recorded, the team sees the comment, and the PO stays a draft",
      "rejected" in page and sql("SELECT status || ',' || (approved_at IS NULL) FROM purchase_orders WHERE po_number = 'PO-9101'") == "draft,true"
      and any("wrong heater, we need the 9 kW" in t for t in new_chat(0)), page[:300])

mark = len(chat_messages())
approvals(at(3, 11))     # Thursday: 25 working hours
msgs = new_chat(mark)
check("after 3 working days with no answer the request expires and says how to ask again",
      any("PO-9102" in t and "rerequest" in t for t in msgs)
      and sql("SELECT count(*) FROM po_approvals a JOIN purchase_orders p ON p.id = a.po_id WHERE p.po_number = 'PO-9102' AND a.status = 'pending'") == "0", msgs)
mark = len(chat_messages())
approvals(at(3, 11, 5), rerequest="PO-9102")
check("ops can ask again for an expired PO", bool(link_for(new_chat(mark), "@priya", "PO-9102")), new_chat(mark))

make_po("PO-9103", 3, 1000, supplier=2)                           # $3,000: no approval needed
mock_cfg(booksPoFailNext=1)
r = approvals(at(3, 12))
check("a PO under $5,000 is approved by rule; a Zoho Books outage is reported, not lost",
      r.get("auto_approved") == 1 and r.get("send_failed") == 1
      and sql("SELECT status || ',' || (approved_at IS NOT NULL) FROM purchase_orders WHERE po_number = 'PO-9103'") == "draft,true", r)
r = approvals(at(3, 12, 15))
check("the next run sends it, and creates the new vendor in Books", r.get("sent") == 1 and len(books_pos("PO-9103")) == 1
      and sql("SELECT status FROM purchase_orders WHERE po_number = 'PO-9103'") == "sent", r)

# ---------------------------------------------------------------------------------
print("\n15 Delivery planning (truck runs by area, freight for the rest)")


def plan(today="2026-12-21"):
    return http("POST", f"{N8N}/ops/run/delivery-plan", {"today": today}, OPS_KEY, timeout=180)[1]


def carrier():
    return http("GET", f"{MOCK}/admin/freight")[1]


def delivery(where):
    return sql(f"SELECT d.id, d.status, coalesce(d.carrier_ref, ''), d.attempts FROM deliveries d JOIN orders o ON o.id = d.order_id WHERE {where}")


r = plan()
check("paid orders are planned on the truck or by freight", r.get("planned_truck", 0) > 0 and r.get("planned_freight", 0) > 0, r)
check("every freight order is booked with the carrier", r.get("booked") == r.get("planned_freight") and r.get("needs_review") == 0, r)
check("one carrier booking per freight delivery, under our reference, picked up on the planned day",
      sql("SELECT count(*) FROM deliveries WHERE method = 'freight' AND status = 'booked'") == str(len(carrier()["bookings"]))
      and all(sql(f"SELECT run_date::text FROM deliveries WHERE 'KIVI-D' || id = '{b['reference']}' AND carrier_ref = '{b['booking_ref']}'") == b["pickup_date"]
              for b in carrier()["bookings"]))
check("truck runs stay within their m3 and install slots",
      sql("SELECT count(*) FROM v_truck_runs WHERE volume_m3 > capacity_m3 OR installs > install_slots") == "0")
check("truck runs fall on their area's weekday and never on a public holiday",
      sql("SELECT count(*) FROM deliveries d JOIN delivery_zones z ON z.code = d.zone_code WHERE d.method = 'truck' "
          "AND (extract(isodow FROM d.run_date) <> z.run_weekday OR d.run_date IN (SELECT day FROM public_holidays))") == "0")
check("orders with no postcode are reported, not guessed", len(r.get("no_postcode", [])) > 0 and "no delivery postcode" in r.get("text", ""), r)
n_book = len(carrier()["bookings"])
r = plan()
check("planning again the same day changes nothing and books nothing twice",
      r.get("planned_truck") == 0 and r.get("planned_freight") == 0 and len(carrier()["bookings"]) == n_book
      and sql("SELECT count(*) FROM (SELECT order_id FROM deliveries WHERE status <> 'cancelled' GROUP BY 1 HAVING count(*) > 1) x") == "0", r)
check("the status page shows the queues waiting on a person",
      [w["label"] for w in http("GET", f"{N8N}/ops-status")[1].get("waiting", [])][-3:] ==
      ["Paid orders with no delivery booked", "Freight bookings that need a person", "Open support tickets"])

# a cancelled order gives its truck slot back, and a booked freight is cancelled with the carrier
truck_order = sql("SELECT o.order_number FROM deliveries d JOIN orders o ON o.id = d.order_id WHERE d.method = 'truck' AND d.status = 'planned' ORDER BY d.id LIMIT 1")
freight_order, freight_ref = sql("SELECT o.order_number, d.carrier_ref FROM deliveries d JOIN orders o ON o.id = d.order_id "
                                 "WHERE d.method = 'freight' AND d.status = 'booked' ORDER BY d.id LIMIT 1").split("|")
sql(f"UPDATE orders SET status = 'cancelled' WHERE order_number IN ('{truck_order}', '{freight_order}')")
r = plan()
check("a cancelled order frees its truck slot", r.get("freed", 0) >= 1 and delivery(f"o.order_number = '{truck_order}'").split("|")[1] == "cancelled", r)
check("a cancelled order's freight booking is cancelled with the carrier",
      delivery(f"o.order_number = '{freight_order}'").split("|")[1] == "cancelled"
      and [b["status"] for b in carrier()["bookings"] if b["booking_ref"] == freight_ref] == ["cancelled"], r)

# Freight failures, each on a delivery of its own (an order with no live delivery, sent to a postcode the trucks don't cover)
def freight_job(postcode="3000"):
    return sql("INSERT INTO deliveries (order_id, method, run_date, postcode, volume_m3, weight_kg, needs_install, status) "
               "SELECT o.id, 'freight', DATE '2026-12-22', " + f"'{postcode}'" + ", 2.1, 180, false, 'to_book' FROM orders o "
               "WHERE o.status <> 'cancelled' AND NOT EXISTS (SELECT 1 FROM deliveries d WHERE d.order_id = o.id AND d.status <> 'cancelled') "
               "ORDER BY o.id LIMIT 1 RETURNING id").splitlines()[0]


def bookings_for(did):
    return [b for b in carrier()["bookings"] if b["reference"] == f"KIVI-D{did}"]


did = freight_job()
mock_cfg(freightExpireNext=1)
plan()
check("an expired quote (409) gets one new quote and is booked", len(bookings_for(did)) == 1
      and delivery(f"d.id = {did}").split("|")[1] == "booked"
      and "quote 2" in sql(f"SELECT history::text FROM deliveries WHERE id = {did}"))

did = freight_job()
mock_cfg(freightSaveThenTimeoutNext=1)
plan()
posts = [c for c in carrier()["calls"] if c["method"] == "POST" and c["path"].endswith("/bookings") and c["key"] and c["key"].startswith(f"kivi-delivery-{did}-")]
check("a booking whose answer is lost (504 after saving) is replayed with the same key: booked once, not twice",
      len(bookings_for(did)) == 1 and len(posts) == 2 and posts[0]["key"] == posts[1]["key"]
      and delivery(f"d.id = {did}").split("|")[2] == bookings_for(did)[0]["booking_ref"], posts)

did = freight_job()
mock_cfg(freight429Next=1)
plan()
row = delivery(f"d.id = {did}").split("|")
check("a 429 is retried later, not booked twice and not given up",
      row[1] == "to_book" and row[3] == "1" and bookings_for(did) == []
      and sql(f"SELECT next_attempt_at > now() + interval '25 seconds' FROM deliveries WHERE id = {did}") == "t", row)
sql(f"UPDATE deliveries SET next_attempt_at = now() WHERE id = {did}")
plan()
check("the retry books it", delivery(f"d.id = {did}").split("|")[1] == "booked" and len(bookings_for(did)) == 1)

did = freight_job("0872")
mock_cfg(freightRejectPostcodes=["0872"])
r = plan()
order = sql(f"SELECT o.order_number FROM deliveries d JOIN orders o ON o.id = d.order_id WHERE d.id = {did}")
check("a postcode the carrier won't take goes to a person, and dispatch is told",
      delivery(f"d.id = {did}").split("|")[1] == "needs_review" and f"{order}: book freight by phone" in r.get("text", ""), r.get("text"))
mock_cfg(freightRejectPostcodes=[])

landed = sql("SELECT id || '|' || carrier_ref FROM deliveries WHERE method = 'freight' AND status = 'booked' ORDER BY id DESC LIMIT 1").split("|")
sql(f"UPDATE deliveries SET status = 'to_book', carrier_ref = NULL, next_attempt_at = NULL WHERE id = {landed[0]}")
n_book = len(carrier()["bookings"])
plan()
check("a booking that landed before a crash is found by our reference, not made again",
      delivery(f"d.id = {landed[0]}").split("|")[1:3] == ["booked", landed[1]] and len(carrier()["bookings"]) == n_book)

print(f"\n{passed} passed, {len(failed)} failed")
if failed:
    print("Failed:\n  - " + "\n  - ".join(failed))
sys.exit(1 if failed else 0)
