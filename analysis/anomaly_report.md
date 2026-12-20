# Order line anomaly report

Checked 404 order lines over 94 days.
Found 3 thing(s) to look at: 3 high, 0 medium, 0 low.

Low items are worth a glance, not a fix: a big day can simply be two cabins sold.

| Severity | Check | Where | Detail |
|---|---|---|---|
| high | below_cost | line 65 (KS-100040, KS-CABIN-2) | charged 749.00, landed cost 4200.00: lost 3451.00 |
| high | price_typo | line 65 (KS-100040, KS-CABIN-2) | charged 749.00 against list 7490.00: looks like a decimal-point slip, probably meant 7490.00 |
| high | price_typo | line 81 (KS-100048, KS-STONES-20) | charged 890.00 against list 89.00: looks like a decimal-point slip, probably meant 89.00 |
