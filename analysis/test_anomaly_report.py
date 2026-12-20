"""Unit tests for anomaly_report.py, on small hand-made rows (no database needed).

    python3 -m unittest analysis/test_anomaly_report.py
"""
import os
import sys
import unittest
from decimal import Decimal

sys.path.insert(0, os.path.dirname(__file__))
import anomaly_report as ar  # noqa: E402


def row(line_id, unit_price, list_price="7490", cost="4200", qty=1, day="2026-10-01", status="paid", sku="KS-CABIN-2"):
    up = Decimal(unit_price)
    return {"line_id": str(line_id), "order_number": f"KS-1{line_id:05d}", "channel": "web", "status": status,
            "order_day": day, "sku": sku, "category": "sauna", "qty": qty, "unit_price": up,
            "list_price": Decimal(list_price), "unit_cost": Decimal(cost), "line_total": up * qty}


class PriceChecks(unittest.TestCase):
    def kinds(self, rows):
        return sorted(f.kind for f in ar.price_findings(rows))

    def test_list_price_is_fine(self):
        self.assertEqual(self.kinds([row(1, "7490")]), [])

    def test_trade_discount_is_fine(self):
        self.assertEqual(self.kinds([row(1, "6366.50")]), [])   # 15% off

    def test_missing_zero_is_a_typo_and_below_cost(self):
        self.assertEqual(self.kinds([row(1, "749.00")]), ["below_cost", "price_typo"])

    def test_extra_zero_is_a_typo(self):
        self.assertEqual(self.kinds([row(1, "890", list_price="89", cost="38", sku="KS-STONES-20")]), ["price_typo"])

    def test_big_discount_is_flagged_not_called_a_typo(self):
        self.assertEqual(self.kinds([row(1, "5000")]), ["unusual_price"])

    def test_cancelled_lines_are_ignored(self):
        self.assertEqual(self.kinds([row(1, "749", status="cancelled")]), [])


class DailyChecks(unittest.TestCase):
    def test_one_huge_day_stands_out(self):
        rows = [row(i, "3000", day=f"2026-10-{i:02d}") for i in range(1, 21)]
        rows += [row(i + 20, "3200", day=f"2026-10-{i:02d}") for i in range(1, 21, 2)]
        rows.append(row(99, "60000", list_price="60000", cost="1", day="2026-10-15"))
        spikes = [f.ref for f in ar.daily_findings(rows)]
        self.assertEqual(spikes, ["2026-10-15"])

    def test_robust_z_ignores_flat_data(self):
        self.assertEqual(ar.robust_z([5.0, 5.0, 5.0]), [0.0, 0.0, 0.0])


if __name__ == "__main__":
    unittest.main()
