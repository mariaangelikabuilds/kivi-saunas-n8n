#!/usr/bin/env python3
"""Generate db/seed.sql: 90 days of demo operations data for the fictional Kivi Saunas.

Deterministic (fixed random seed), so the same file comes out every time.
Most of the data is clean. A small number of realistic mistakes are planted on purpose;
docs/seeded-issues.md is the answer key, and the data checks / Python report must find them.

Usage: python3 scripts/generate_seed.py > db/seed.sql
"""
import random
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from decimal import Decimal, ROUND_HALF_UP

R = random.Random(42)
AEDT = ZoneInfo("Australia/Sydney")   # AEST until 4 Oct 2026, then AEDT
START = datetime(2026, 9, 16, 9, 0, tzinfo=AEDT)
DAYS = 90
GST = Decimal("0.10")


def money(x):
    return Decimal(x).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def q(v):
    """SQL literal."""
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, Decimal)):
        return str(v)
    if isinstance(v, datetime):
        return "'" + v.isoformat() + "'"
    return "'" + str(v).replace("'", "''") + "'"


def insert(table, cols, rows):
    out = [f"INSERT INTO {table} ({', '.join(cols)}) VALUES"]
    out.append(",\n".join("  (" + ", ".join(q(v) for v in r) + ")" for r in rows) + ";")
    return "\n".join(out)


suppliers = [
    (1, "Nordlund Saunatek Oy", "Finland", "orders@nordlund.example.com", 56),
    (2, "Baltic Timber Works", "Estonia", "sales@baltictimber.example.com", 70),
    (3, "Southern Sauna Supplies", "Australia", "trade@southernsauna.example.com.au", 7),
]

# sku, name, category, supplier, cost, price, reorder_point, reorder_qty
products = [
    ("KS-BARREL-4", "Barrel sauna, 4 person", "sauna", 2, "6800", "11990", 2, 4),
    ("KS-CABIN-2", "Indoor cabin sauna, 2 person", "sauna", 2, "4200", "7490", 3, 6),
    ("KS-CABIN-4", "Indoor cabin sauna, 4 person", "sauna", 2, "5600", "9990", 3, 6),
    ("KS-OUTDOOR-6", "Outdoor sauna cabin, 6 person", "sauna", 2, "9800", "16990", 1, 2),
    ("KS-INFRA-1", "Infrared sauna, 1 person", "sauna", 1, "1900", "3490", 3, 6),
    ("KS-HTR-6KW", "Electric sauna heater 6 kW", "heater", 1, "980", "1790", 6, 12),
    ("KS-HTR-9KW", "Electric sauna heater 9 kW", "heater", 1, "1250", "2290", 6, 12),
    ("KS-HTR-WOOD-16", "Wood-fired sauna heater 16 kW", "heater", 1, "1650", "2990", 3, 6),
    ("KS-CTRL-PRO", "Digital heater control panel", "heater", 1, "420", "790", 5, 10),
    ("KS-STONES-20", "Sauna stones 20 kg", "accessory", 3, "38", "89", 25, 60),
    ("KS-BUCKET-SET", "Bucket and ladle set", "accessory", 3, "32", "79", 15, 40),
    ("KS-THERMO", "Thermometer and hygrometer", "accessory", 3, "18", "49", 15, 40),
    ("KS-LIGHT-LED", "LED sauna light kit", "accessory", 3, "65", "149", 10, 25),
    ("KS-OIL-EUC", "Eucalyptus aroma oil 250 ml", "accessory", 3, "6", "19", 30, 100),
    ("KS-HEADREST", "Timber headrest", "accessory", 3, "22", "59", 10, 30),
]
P = {p[0]: p for p in products}
sku_weights = {
    "sauna": 1.0, "heater": 1.6, "accessory": 3.0,
}

first = ["Olivia", "Jack", "Charlotte", "Noah", "Amelia", "Liam", "Isla", "William", "Mia", "Oliver",
         "Ava", "Henry", "Grace", "Thomas", "Chloe", "Lucas", "Sophie", "Ethan", "Ruby", "Leo",
         "Zara", "Mason", "Harper", "James", "Ella", "Lachlan", "Matilda", "Hamish", "Evie", "Cooper"]
last = ["Nguyen", "Smith", "Wilson", "Brown", "Taylor", "Kelly", "Martin", "Anderson", "White", "Walker",
        "Harris", "Lee", "Thompson", "Ryan", "Campbell", "Young", "Mitchell", "Clarke", "Hughes", "Reid"]
states = ["NSW"] * 6 + ["VIC"] * 2 + ["QLD"] * 2 + ["ACT", "SA", "TAS", "WA"]

customers = []
used = set()
cid = 0
while len(customers) < 60:
    fn, ln = R.choice(first), R.choice(last)
    if (fn, ln) in used:
        continue
    used.add((fn, ln))
    cid += 1
    trade = cid % 8 == 0
    if trade:
        email = f"accounts@{ln.lower()}{['builds', 'spas', 'wellness'][cid % 3]}.example.com.au"
        name = f"{ln} {['Builds', 'Spas', 'Wellness'][cid % 3]} Pty Ltd"
    else:
        email = f"{fn.lower()}.{ln.lower()}@example.com"
        name = f"{fn} {ln}"
    phone = f"04{R.randint(10, 99)} {R.randint(100, 999)} {R.randint(100, 999)}"
    crm = f"5725767000000{R.randint(100000, 999999)}"
    created = START - timedelta(days=R.randint(5, 400))
    customers.append([cid, email, name, phone, R.choice(states), "trade" if trade else "retail", crm, created])

# SEEDED ISSUE 4: three customers created twice with the same email in different case / spacing
for src in (3, 11, 27):
    c = customers[src - 1]
    cid += 1
    dup_email = c[1].upper() if src == 3 else (" " + c[1] if src == 11 else c[1].replace(".", ".", 1).title())
    customers.append([cid, dup_email, c[2], c[3], c[4], c[5], None, START + timedelta(days=R.randint(20, 70))])
DUP_CUSTOMER_IDS = [61, 62, 63]

orders, lines, invoices, payments, movements, tickets, logs = [], [], [], [], [], [], []
oid = lid = iid = pid = mid = 0
order_by_number = {}

# opening stock (day 0)
opening = {}
for sku, *_ in products:
    cat = P[sku][2]
    base = {"sauna": 8, "heater": 25, "accessory": 140}[cat]
    opening[(sku, "NOWRA")] = base + R.randint(0, base // 2)
    opening[(sku, "SYDNEY_SHOWROOM")] = 2 if cat == "sauna" else (4 if cat == "heater" else 20)
for (sku, wh), qty in opening.items():
    mid += 1
    movements.append([mid, sku, wh, qty, "opening", "OPENING-BAL", START - timedelta(days=1)])


def pick_lines(channel):
    n = R.choices([1, 2, 3], [0.55, 0.3, 0.15])[0]
    skus = R.sample([p[0] for p in products], k=n)
    skus = sorted(skus, key=lambda s: -sku_weights[P[s][2]] * R.random())[:n]
    out = []
    for s in skus:
        cat = P[s][2]
        qty = 1 if cat == "sauna" else R.choice([1, 1, 1, 2]) if cat == "heater" else R.choice([1, 1, 2, 3, 4])
        if channel == "trade" and cat != "sauna":
            qty *= R.choice([2, 3, 4])
        price = Decimal(P[s][5])
        if channel == "trade":
            price = money(price * Decimal("0.85"))  # 15% trade discount
        out.append([s, qty, price])
    return out


def add_order(dt, channel, cust, status, line_items, external_ref=None, source=None, number=None):
    global oid, lid, mid
    oid += 1
    number = number or f"KS-{100000 + oid}"
    source = source or {"web": "webshop", "showroom": "zoho_crm", "phone": "zoho_crm", "trade": "zoho_crm"}[channel]
    if external_ref is None:
        external_ref = f"WS-{58000 + oid}" if source == "webshop" else f"5725767000001{oid:06d}"
    sub = sum(money(Decimal(q_) * p) for _, q_, p in line_items)
    gst = money(sub * GST)
    orders.append([oid, number, channel, source, external_ref, cust, status, dt, sub, gst, sub + gst, dt + timedelta(seconds=R.randint(2, 40))])
    order_by_number[number] = oid
    for s, q_, p in line_items:
        lid += 1
        lines.append([lid, oid, s, q_, p, money(Decimal(q_) * p)])
        if status in ("fulfilled",):
            mid += 1
            wh = "SYDNEY_SHOWROOM" if channel == "showroom" and P[s][2] != "sauna" else "NOWRA"
            movements.append([mid, s, wh, -q_, "sale", number, dt + timedelta(days=R.randint(1, 4))])
    return oid


def add_invoice(o_id, total, status, dt):
    global iid
    iid += 1
    invoices.append([iid, o_id, f"4644900000{iid:07d}", f"INV-{20000 + iid}", total, status, dt])
    return iid


def add_payment(inv_id, amount, dt, method=None, ref=None):
    global pid
    pid += 1
    payments.append([pid, inv_id, amount, method or R.choice(["card", "card", "bank_transfer", "finance"]),
                     ref or f"PAY-{700000 + pid}", dt])


END = START + timedelta(days=DAYS)
day = START
while day < END:
    weekend = day.weekday() >= 5
    n = R.randint(1, 4) + (1 if weekend else 0)
    for _ in range(n):
        dt = day.replace(hour=R.randint(7, 21), minute=R.randint(0, 59), second=R.randint(0, 59))
        channel = R.choices(["web", "showroom", "phone", "trade"], [0.5, 0.2, 0.15, 0.15])[0]
        if channel == "showroom" and day.weekday() == 0:
            channel = "web"  # showroom closed Mondays
        pool = [c for c in customers[:60] if (c[5] == "trade") == (channel == "trade")]
        cust = R.choice(pool)[0]
        age = (END - dt).days
        if R.random() < 0.04:
            status = "cancelled"
        elif age > 10:
            status = "fulfilled"
        elif age > 3:
            status = R.choice(["paid", "fulfilled"])
        else:
            status = R.choice(["pending", "paid"])
        o = add_order(dt, channel, cust, status, pick_lines(channel))
        tot = orders[-1][10]
        if status in ("paid", "fulfilled"):
            inv_status = "paid" if (channel != "trade" or age > 30) else "sent"
            inv = add_invoice(o, tot, inv_status, dt + timedelta(hours=1))
            if inv_status == "paid":
                add_payment(inv, tot, dt + timedelta(hours=R.randint(1, 72)))
    day += timedelta(days=1)

# ---------------- Seeded issues ----------------
issues = []

# 1) Duplicate webshop orders: the webhook timed out, the webshop retried, n8n inserted the order twice.
dup_sources = [o for o in orders if o[3] == "webshop" and o[6] == "fulfilled"][10:13]
dup_ids = set()
for src in dup_sources:
    src_id, src_dt = src[0], src[7]
    src_lines = [[l[2], l[3], l[4]] for l in lines if l[1] == src_id]
    created = src[11] + timedelta(seconds=1.8)
    new_id = add_order(src_dt, "web", src[5], "fulfilled", src_lines, external_ref=src[4], source="webshop")
    orders[-1][11] = created
    dup_ids |= {src_id, new_id}
    add_invoice(new_id, orders[-1][10], "paid", src_dt + timedelta(hours=1))
    add_payment(iid, orders[-1][10], src_dt + timedelta(hours=2))
    issues.append(f"duplicate order {orders[-1][1]} repeats {src[1]} (webshop ref {src[4]})")
    # integration_log evidence, from the old workflow (CRM lookup -> insert -> respond):
    # the first delivery's CRM lookup took 9.6 s, so its reply came at 10.4 s, after the web
    # shop's 10 s timeout. The web shop retried at 10.2 s and the retry saved a second order.
    t0 = src[11] - timedelta(seconds=9.8)
    run_a, run_b = f"exec-{4100 + src_id}", f"exec-{4100 + src_id}-r"
    ref = src[4]
    sec = lambda x: t0 + timedelta(seconds=x)
    logs += [
        ["order-intake", run_a, "webhook", "info", "Order webhook received", ref, sec(0)],
        ["order-intake", run_a, "crm_lookup", "warn", "Zoho CRM contact lookup slow: 9.6 s", ref, sec(9.7)],
        ["order-intake", run_a, "insert_order", "info", f"Order {src[1]} created", ref, sec(9.8)],
        ["order-intake", run_b, "webhook", "info", "Order webhook received", ref, sec(10.2)],
        ["order-intake", run_a, "respond", "warn", "Responded 200 after 10.4 s", ref, sec(10.4)],
        ["order-intake", run_b, "crm_lookup", "info", "Zoho CRM contact lookup: 1.2 s", ref, sec(11.4)],
        ["order-intake", run_b, "insert_order", "info", f"Order {orders[-1][1]} created", ref, created],
        ["order-intake", run_b, "respond", "info", "Responded 200 after 1.5 s", ref, sec(11.7)],
    ]

# 2) Order totals that don't match their lines
o = orders[40]
o[10] = o[10] + Decimal("100.00")
issues.append(f"order {o[1]} total is 100.00 higher than its lines + GST")
o = next(o for o in orders[90:] if o[8] > 2000 and o[6] == "fulfilled")
o[9] = money(o[8] * Decimal("0.11"))  # wrong GST rate typed in CRM
o[10] = o[8] + o[9]
GST_ORDER = o[0]
issues.append(f"order {o[1]} has GST at 11% instead of 10%")

# 3) An order with no lines (CRM sync stopped half way through)
o_id = add_order(START + timedelta(days=61, hours=5), "phone", 14, "paid", [])
orders[-1][8], orders[-1][9], orders[-1][10] = Decimal("2290.00"), Decimal("229.00"), Decimal("2519.00")
issues.append(f"order {orders[-1][1]} has no order lines")

# 5) Negative stock: a showroom display heater sold without a transfer from Nowra
mid += 1
movements.append([mid, "KS-HTR-6KW", "SYDNEY_SHOWROOM", -6, "sale", "SHOWROOM-DISPLAY", START + timedelta(days=50)])
issues.append("KS-HTR-6KW is negative in SYDNEY_SHOWROOM")

# 7) Fulfilled orders with no invoice
no_inv = [o for o in orders if o[6] == "fulfilled" and o[2] == "phone"][3:5]
for o in no_inv:
    invoices[:] = [i for i in invoices if i[1] != o[0]]
    issues.append(f"fulfilled order {o[1]} has no invoice")
payments[:] = [p for p in payments if p[1] in {i[0] for i in invoices}]

# 8) Invoice total differs from order total
inv = next(i for i in invoices if i[4] > 1000 and i[0] > 25)
inv[4] = inv[4] - Decimal("150.00")
issues.append(f"invoice {inv[3]} is 150.00 less than its order")
for p in payments:
    if p[1] == inv[0]:
        p[2] = inv[4]

# 9) Cancelled order still has a live invoice
canc = next(o for o in orders if o[6] == "cancelled")
add_invoice(canc[0], canc[10], "sent", canc[7] + timedelta(hours=2))
issues.append(f"cancelled order {canc[1]} still has invoice {invoices[-1][3]} in status sent")

# 10) A payment recorded twice
p = payments[60]
pid += 1
payments.append([pid, p[1], p[2], p[3], p[4], p[5] + timedelta(minutes=3)])
issues.append(f"payment {p[4]} recorded twice on invoice id {p[1]}")

# 11) Price typos and a below-cost sale (for the Python anomaly report)
TYPO_LINES = []
RESERVED = {orders[40][0], GST_ORDER} | dup_ids   # keep the duplicate pairs identical
l = next(l for l in lines if l[2] == "KS-CABIN-2" and l[4] == Decimal("7490") and l[1] not in RESERVED)
TYPO_LINES.append(l[0])
l[4] = Decimal("749.00"); l[5] = money(l[3] * l[4])
issues.append(f"order line {l[0]}: KS-CABIN-2 charged 749.00 instead of 7490.00")
l = next(l for l in lines if l[2] == "KS-STONES-20" and l[4] == Decimal("89") and l[1] not in RESERVED)
TYPO_LINES.append(l[0])
l[4] = Decimal("890.00"); l[5] = money(l[3] * l[4])
issues.append(f"order line {l[0]}: KS-STONES-20 charged 890.00 instead of 89.00")
# keep those orders' headers consistent with lines, so only the price check catches them
for o in orders:
    ls = [x for x in lines if x[1] == o[0]]
    if ls and o[0] not in (orders[40][0], GST_ORDER):
        sub = sum(x[5] for x in ls)
        o[8], o[9] = sub, money(sub * GST)
        o[10] = o[8] + o[9]
# invoices were raised from the order header, so they carry the header's total
typo_orders = {next(l for l in lines if l[0] == lid_)[1] for lid_ in TYPO_LINES} | {orders[40][0], GST_ORDER}
for i in invoices:
    if i[1] in typo_orders:
        i[4] = next(o for o in orders if o[0] == i[1])[10]
        for p in payments:
            if p[1] == i[0]:
                p[2] = i[4]

# 6) Stock drift: a manual edit to stock_levels that has no movement behind it
DRIFT = ("KS-LIGHT-LED", "NOWRA", 7)
issues.append("KS-LIGHT-LED NOWRA stock_levels is 7 higher than its movements")

# ---- purchase orders: one open PO, one received ----
pos = [
    (1, "PO-3001", 2, "received", START + timedelta(days=5), (START + timedelta(days=40)).date(), "manual"),
    (2, "PO-3002", 1, "sent", START + timedelta(days=75), (START + timedelta(days=131)).date(), "manual"),
]
po_lines = [
    (1, 1, "KS-CABIN-4", 4, Decimal("5600")),
    (2, 1, "KS-BARREL-4", 2, Decimal("6800")),
    (3, 2, "KS-HTR-WOOD-16", 6, Decimal("1650")),
]
for _, po_id, sku, qty_, _c in po_lines:
    if po_id == 1:
        mid += 1
        movements.append([mid, sku, "NOWRA", qty_, "po_receipt", "PO-3001", START + timedelta(days=40)])

# opening stock: enough to cover what was sold plus a buffer, so most items end near their reorder point
sold = {}
for m in movements:
    if m[4] == "sale":
        sold[(m[1], m[2])] = sold.get((m[1], m[2]), 0) - m[3]
sold[("KS-HTR-6KW", "SYDNEY_SHOWROOM")] -= 6  # the seeded display sale is not covered
for m in movements:
    if m[4] == "opening":
        sku, wh = m[1], m[2]
        rp, rq = P[sku][6], P[sku][7]
        buf = R.randint(max(0, rp - 3), rp + rq // 2) if wh == "NOWRA" else (1 if P[sku][2] == "sauna" else R.randint(1, 4))
        m[3] = sold.get((sku, wh), 0) + buf

# stock levels = sum of movements (plus the drift)
levels = {}
for m in movements:
    levels[(m[1], m[2])] = levels.get((m[1], m[2]), 0) + m[3]
levels[(DRIFT[0], DRIFT[1])] += DRIFT[2]

# ---- support tickets ----
subjects = {
    "delivery": ["Where is my order?", "Delivery date for {n}", "Freight update please"],
    "warranty": ["Heater stopped working", "Crack in timber panel", "Control panel error E3"],
    "installation": ["Installer recommendation", "Electrical requirements for heater", "Assembly question"],
    "billing": ["Invoice query for {n}", "Charged twice?", "Need a tax invoice"],
    "general": ["Do you have the 4 person cabin in stock?", "Showroom opening hours"],
}
tid = 0
recent = [o for o in orders if o[7] > START + timedelta(days=45)]
for i in range(24):
    tid += 1
    o = R.choice(recent)
    cust = next(c for c in customers if c[0] == o[5])
    cat = R.choice(list(subjects))
    subj = R.choice(subjects[cat]).format(n=o[1])
    body = f"Hi, regarding order {o[1]}. " + {"delivery": "Can you tell me when it will arrive?",
                                              "warranty": "It was working fine and now it isn't.",
                                              "installation": "What do I need before the installer comes?",
                                              "billing": "Could you check the amount on my invoice?",
                                              "general": "Thanks."}[cat]
    tickets.append([tid, f"HD-{9000 + tid}", cust[1], subj, body, cat, "normal", o[0], cust[0], "open" if i > 14 else "closed",
                    o[7] + timedelta(days=R.randint(1, 9))])
# tickets that mention an order number that doesn't exist / from an unknown email
tid += 1
tickets.append([tid, f"HD-{9000 + tid}", "pat.unknown@example.net", "Where is order KS-199999?", "Hi, I paid for order KS-199999 last week.",
                "delivery", "normal", None, None, "open", END - timedelta(days=2)])
issues.append(f"ticket HD-{9000 + tid} mentions order KS-199999, which doesn't exist")

# ---------------- emit SQL ----------------
print("-- GENERATED by scripts/generate_seed.py. Do not edit by hand.")
print("-- Fictional demo data for Kivi Saunas. Contains deliberate mistakes: see docs/seeded-issues.md")
print("SET TIME ZONE 'Australia/Sydney';\nBEGIN;")
print(insert("suppliers", ["id", "name", "country", "email", "lead_time_days"], suppliers))
print(insert("products", ["sku", "name", "category", "supplier_id", "unit_cost", "unit_price", "reorder_point", "reorder_qty"],
             [[p[0], p[1], p[2], p[3], Decimal(p[4]), Decimal(p[5]), p[6], p[7]] for p in products]))
print(insert("customers", ["id", "email", "full_name", "phone", "state", "customer_type", "crm_contact_id", "created_at"], customers))
print(insert("orders", ["id", "order_number", "channel", "source_system", "external_ref", "customer_id", "status", "order_date",
                        "subtotal", "gst", "total", "created_at"], orders))
print(insert("order_lines", ["id", "order_id", "sku", "qty", "unit_price", "line_total"], lines))
print(insert("purchase_orders", ["id", "po_number", "supplier_id", "status", "created_at", "expected_at", "created_by"],
             [list(p[:5]) + [p[5].isoformat(), p[6]] for p in pos]))
print(insert("po_lines", ["id", "po_id", "sku", "qty", "unit_cost"], po_lines))
print(insert("stock_movements", ["id", "sku", "warehouse", "qty", "reason", "ref", "created_at"], movements))
print(insert("stock_levels", ["sku", "warehouse", "on_hand", "reserved"], [[k[0], k[1], v, 0] for k, v in sorted(levels.items())]))
print(insert("invoices", ["id", "order_id", "books_invoice_id", "invoice_number", "total", "status", "issued_at"], invoices))
print(insert("payments", ["id", "invoice_id", "amount", "method", "reference", "paid_at"], payments))
print(insert("support_tickets", ["id", "ticket_ref", "customer_email", "subject", "body", "category", "priority", "order_id",
                                 "customer_id", "status", "created_at"], tickets))
print(insert("integration_log", ["workflow", "execution_id", "step", "level", "message", "ref", "created_at"], logs))
for t, col in [("suppliers", "id"), ("customers", "id"), ("orders", "id"), ("order_lines", "id"), ("purchase_orders", "id"),
               ("po_lines", "id"), ("stock_movements", "id"), ("invoices", "id"), ("payments", "id"), ("support_tickets", "id")]:
    print(f"SELECT setval(pg_get_serial_sequence('{t}', '{col}'), (SELECT max({col}) FROM {t}));")
print("INSERT INTO sync_state (key, value) VALUES ('zoho_crm.sales_orders.modified_since', '2026-12-14T00:00:00+11:00');")
print("COMMIT;")
print("\n-- Seeded issues:\n" + "\n".join("--  * " + i for i in issues))
