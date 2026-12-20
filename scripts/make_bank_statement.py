#!/usr/bin/env python3
"""Make a realistic bank statement CSV for testing workflow 09 (bank reconciliation).

It reads the open invoices that workflow 03 created in Zoho Books and writes the deposits a
real business account would show for them, the way Australian banks export them
(Date dd/mm/yyyy, Description, Amount, Reference), including the awkward cases:

  * a payment quoting the invoice number, one quoting the order number instead
  * one transfer paying two invoices
  * no reference at all, just the customer's surname and the right amount
  * the right invoice number but $50 short
  * the same invoice paid twice
  * a deposit that matches nothing, a money-out line, and a line with a broken date

    python3 scripts/make_bank_statement.py > statement.csv
    python3 scripts/make_bank_statement.py --expect expected.json > statement.csv
    python3 scripts/make_bank_statement.py --make-orders > statement.csv   # on a fresh stack:
        # first places 7 web orders (workflow 01) and invoices them in Zoho Books (workflow 03)
"""
import argparse
import csv
import datetime
import io
import json
import pathlib
import subprocess
import sys
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent


def psql(query):
    out = subprocess.run(["docker", "compose", "exec", "-T", "postgres", "psql", "-U", "kivi", "-d", "kivi_ops",
                          "-At", "-F", "\t", "-c", query], cwd=ROOT, capture_output=True, text=True, check=True)
    return [line.split("\t") for line in out.stdout.strip().splitlines() if line]


def call(url, body, headers):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read() or b"{}")


def make_orders(n8n="http://localhost:5678/webhook"):
    """Seven paid web orders (two from one customer) with different amounts, then invoice them in Zoho Books."""
    people = [("Grace Nguyen", "KS-CABIN-2"), ("Grace Nguyen", "KS-THERMO"), ("Tom Walker", "KS-HTR-6KW"),
              ("Aisha Reid", "KS-LIGHT-LED"),
              ("Ben Kowalski", "KS-INFRA-1"), ("Mia Fernando", "KS-HTR-9KW"), ("Sam Okafor", "KS-STONES-20")]
    prices = dict(psql("SELECT sku, unit_price FROM products"))
    run = time.strftime("%H%M%S")
    for n, (name, sku) in enumerate(people):
        qty = n % 3 + 1
        sub = round(float(prices[sku]) * qty, 2)
        call(f"{n8n}/webshop/orders", {
            "order_id": f"WS-BANK-{run}-{n}", "created_at": datetime.datetime.now().astimezone().isoformat(),
            "customer": {"email": f"{name.split()[0].lower()}.{run}@example.com", "name": name, "state": "NSW"},
            "lines": [{"sku": sku, "qty": qty, "unit_price": float(prices[sku])}],
            "subtotal": sub, "gst": round(sub * 0.1, 2), "total": round(sub * 1.1, 2)}, {"X-Kivi-Webshop-Key": "local-webshop-key"})
    call(f"{n8n}/ops/run/invoices", {}, {"X-Kivi-Ops-Key": "local-ops-key"})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--expect", help="also write what each line should end as (for tests)")
    ap.add_argument("--make-orders", action="store_true", help="place and invoice 7 web orders first")
    args = ap.parse_args()
    if args.make_orders:
        make_orders()

    # Open invoices created by workflow 03 (Books numbering INV-000001...), with nothing paid yet
    rows = psql("""
        SELECT i.invoice_number, o.order_number, c.full_name, kivi_invoice_outstanding(i.id), c.id
        FROM invoices i JOIN orders o ON o.id = i.order_id JOIN customers c ON c.id = o.customer_id
        WHERE i.status IN ('draft', 'sent') AND i.invoice_number ~ '^INV-0' AND i.books_invoice_id IS NOT NULL
          AND kivi_invoice_outstanding(i.id) = i.total
          AND (SELECT count(*) FROM invoices i2 WHERE i2.invoice_number = i.invoice_number) = 1
        ORDER BY i.id""")
    # Each test case needs an amount no other open invoice has, so a match can't be luck
    counts = {}
    for r in rows:
        counts[r[3]] = counts.get(r[3], 0) + 1
    usable = [r for r in rows if counts[r[3]] == 1]
    # one transfer paying two invoices needs two invoices of the same customer
    pair = next(([x, y] for i, x in enumerate(usable) for y in usable[i + 1:] if x[4] == y[4]), None)
    rest = [r for r in usable if not pair or r not in pair]
    if not pair or len(rest) < 4:
        sys.exit(f"need 6 open invoices with distinct amounts (two from one customer) from workflow 03: use --make-orders")
    (c, d), (a, b, e, f) = pair, rest[:4]
    surname = lambda name: name.split()[-1].upper()
    initial = lambda name: name.split()[0][0].upper()
    day = datetime.date.today() - datetime.timedelta(days=3)
    dmy = lambda n: (day + datetime.timedelta(days=n)).strftime("%d/%m/%Y")
    money = lambda x: f"{float(x):,.2f}"
    short = round(float(f[3]) - 50, 2)

    lines = [
        (dmy(0), f"PAYMENT FROM {surname(a[2])} {initial(a[2])}", money(a[3]), a[0], "matched", "reference"),
        (dmy(0), f"OSKO {initial(b[2])} {surname(b[2])} ORDER {b[1]}", money(b[3]), "", "matched", "reference"),
        (dmy(1), f"TRANSFER {surname(c[2])} {c[0]} {d[0]}", money(float(c[3]) + float(d[3])), "", "matched",
         "reference_several_invoices"),
        (dmy(1), f"DIRECT CREDIT {initial(e[2])} {surname(e[2])}", money(e[3]), "", "matched", "amount_and_name"),
        (dmy(1), f"PAYMENT {surname(f[2])}", money(short), f[0], "needs_review", "paid $"),
        (dmy(2), f"PAYMENT FROM {surname(a[2])} {initial(a[2])}", money(a[3]), a[0], "needs_review", "already paid"),
        (dmy(2), "DIRECT CREDIT ATO REFUND 4471", "512.30", "", "needs_review", "No open invoice"),
        (dmy(2), "MERCHANT FEES NOV", "-45.10", "", "ignored", "Money out"),
        ("31/02/2026", "BROKEN LINE FROM EXPORT", "10.00", "", "rejected", "date"),
    ]
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(["Date", "Description", "Amount", "Reference"])
    for line in lines:
        w.writerow(line[:4])
    sys.stdout.write(out.getvalue())
    if args.expect:
        pathlib.Path(args.expect).write_text(json.dumps(
            {"lines": [{"date": l[0], "description": l[1], "amount": l[2], "reference": l[3], "status": l[4], "detail": l[5]}
                       for l in lines],
             "invoices": {"exact": a[0], "by_order": b[0], "two": [c[0], d[0]], "by_name": e[0], "short": f[0]}}, indent=1))


if __name__ == "__main__":
    main()
