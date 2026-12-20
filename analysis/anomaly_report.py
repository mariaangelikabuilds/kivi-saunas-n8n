"""Find suspicious order lines and days in an export of Kivi Saunas order lines.

Standard library only, so it runs anywhere Python 3.9+ is installed.

    python3 analysis/anomaly_report.py analysis/data/order_lines.csv > analysis/anomaly_report.md

Three checks, each chosen because a simple threshold would miss or over-report:

1. Price vs list price. Trade customers get up to 15% off, so anything within that band is
   normal. A line charged at about a tenth or ten times the list price is almost always a
   decimal-point typo; the report says which.
2. Sold below cost. Even a heavy discount should not go under landed cost.
3. Daily revenue spikes. Sauna orders are lumpy (one outdoor cabin is $17k), so a mean and
   standard deviation get dragged around by the very days we want to find. The median and
   the median absolute deviation (MAD) are not, so the robust z-score uses those.
"""
from __future__ import annotations

import csv
import statistics
import sys
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

NORMAL_DISCOUNT = Decimal("0.15")   # trade discount ceiling
ROBUST_Z_LIMIT = 3.5                # Iglewicz and Hoaglin's usual cut-off


@dataclass
class Finding:
    kind: str
    ref: str
    detail: str
    severity: str


def load(path: str) -> list[dict]:
    with open(path, newline="") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        for k in ("unit_price", "list_price", "unit_cost", "line_total"):
            r[k] = Decimal(r[k])
        r["qty"] = int(r["qty"])
    return rows


def price_findings(rows: list[dict]) -> list[Finding]:
    out = []
    for r in rows:
        if r["status"] == "cancelled":
            continue
        ratio = r["unit_price"] / r["list_price"]
        ref = f"line {r['line_id']} ({r['order_number']}, {r['sku']})"
        if Decimal("0.08") <= ratio <= Decimal("0.12") or Decimal("8") <= ratio <= Decimal("12"):
            likely = r["list_price"]
            out.append(Finding("price_typo", ref,
                               f"charged {r['unit_price']} against list {r['list_price']}: "
                               f"looks like a decimal-point slip, probably meant {likely}", "high"))
        elif ratio < 1 - NORMAL_DISCOUNT or ratio > Decimal("1.05"):
            out.append(Finding("unusual_price", ref,
                               f"charged {r['unit_price']} against list {r['list_price']} "
                               f"({(ratio - 1) * 100:+.0f}%)", "medium"))
        if r["unit_price"] < r["unit_cost"]:
            out.append(Finding("below_cost", ref,
                               f"charged {r['unit_price']}, landed cost {r['unit_cost']}: "
                               f"lost {(r['unit_cost'] - r['unit_price']) * r['qty']:.2f}", "high"))
    return out


def robust_z(values: list[float]) -> list[float]:
    med = statistics.median(values)
    mad = statistics.median(abs(v - med) for v in values)
    if mad == 0:
        return [0.0 for _ in values]
    return [0.6745 * (v - med) / mad for v in values]


def daily_findings(rows: list[dict]) -> list[Finding]:
    revenue: dict[str, Decimal] = defaultdict(Decimal)
    for r in rows:
        if r["status"] != "cancelled":
            revenue[r["order_day"]] += r["line_total"]
    days = sorted(revenue)
    if len(days) < 10:
        return []
    zs = robust_z([float(revenue[d]) for d in days])
    median = statistics.median(float(revenue[d]) for d in days)
    return [Finding("revenue_spike", d, f"revenue {revenue[d]:.2f} ex GST vs a typical day of {median:.2f} "
                    f"(robust z {z:.1f})", "low")
            for d, z in zip(days, zs) if z > ROBUST_Z_LIMIT]


def report(rows: list[dict]) -> tuple[str, list[Finding]]:
    findings = price_findings(rows) + daily_findings(rows)
    order = {"high": 0, "medium": 1, "low": 2}
    findings.sort(key=lambda f: (order[f.severity], f.kind, f.ref))
    lines = [
        "# Order line anomaly report",
        "",
        f"Checked {len(rows)} order lines over {len({r['order_day'] for r in rows})} days.",
        f"Found {len(findings)} thing(s) to look at: "
        f"{sum(f.severity == 'high' for f in findings)} high, "
        f"{sum(f.severity == 'medium' for f in findings)} medium, "
        f"{sum(f.severity == 'low' for f in findings)} low.",
        "",
        "Low items are worth a glance, not a fix: a big day can simply be two cabins sold.",
        "",
        "| Severity | Check | Where | Detail |",
        "|---|---|---|---|",
    ]
    lines += [f"| {f.severity} | {f.kind} | {f.ref} | {f.detail} |" for f in findings]
    return "\n".join(lines) + "\n", findings


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: anomaly_report.py ORDER_LINES.csv")
    text, _ = report(load(sys.argv[1]))
    sys.stdout.write(text)
