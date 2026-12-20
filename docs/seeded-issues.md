# Seeded issues: the answer key

The demo data (`scripts/generate_seed.py` → `db/seed.sql`) is fictional and deterministic.
Most of it is clean. These mistakes were planted on purpose, each one a kind of problem that
really happens when a web shop, a CRM and an accounting system all write order data. The
tests check that each is found by the right tool.

| # | Planted mistake | Found by | What happens to it |
|---|---|---|---|
| 1 | Web orders WS-58023/24/25 saved twice (KS-100250/251/252 repeat KS-100023/24/25), with integration log lines from both executions | data check `duplicate_external_order`; traced in `db/reports/06` | Root cause in [INC-001](incidents/INC-001-duplicate-web-orders.md); fixed for the future in workflow 01; cleaned up by `db/fixes/001` |
| 2 | Same customer saved three times with the email typed differently (`JACK.NGUYEN@…`, ` mia.campbell@…`, `Cooper.Lee@Example.Com`) | `duplicate_customer_email` | Merged by `db/fixes/002`, plus a unique index |
| 3 | KS-100041: header total $100 more than lines + GST | `order_total_mismatch` | Left for a person: which figure was charged? |
| 4 | KS-100092: GST at 11% instead of 10% | `order_total_mismatch` | Left for a person: needs an adjustment note |
| 5 | KS-100253: an order with no lines | `order_without_lines` | Left for a person |
| 6 | KS-HTR-6KW is −4 in the Sydney showroom | `negative_stock` | Left for a stocktake |
| 7 | KS-LIGHT-LED in Nowra is 7 more than its movement history adds up to | `stock_drift` | Left for a stocktake |
| 8 | Fulfilled orders KS-100030 and KS-100035 never invoiced | `fulfilled_without_invoice` | Invoiced by workflow 03; the next data check marks them resolved |
| 9 | Invoice INV-20026 is $150 less than its order | `invoice_amount_mismatch` | Left for finance |
| 10 | Cancelled order KS-100021 still has invoice INV-20234 marked sent | `invoice_on_cancelled_order` | Left for finance: void it in Books |
| 11 | Payment PAY-700063 recorded twice | `invoice_overpaid` (and the "overpaid" row in `db/reports/04`) | Left for finance: a duplicate entry, or a refund owed |
| 12 | Order line 65: KS-CABIN-2 charged 749.00 instead of 7490.00 | `analysis/anomaly_report.py` (price typo and below cost); `db/reports/02` (below cost) | Left for sales to confirm with the customer |
| 13 | Order line 81: KS-STONES-20 charged 890.00 instead of 89.00 | `analysis/anomaly_report.py` (price typo) | Left for sales |
| 14 | Ticket HD-9025 mentions order KS-199999, which doesn't exist | `ticket_unknown_order` | Left for support |

Not planted but found anyway: the 6 kW and 9 kW heaters are below their reorder points with
nothing on order (`below_reorder_no_po`). Workflow 04 drafts a purchase order for them and
the next data check marks them resolved.

The fixes in `db/fixes` only touch the two problems where the right answer is certain (an
exact duplicate; the same email). Everything marked "left for a person" needs a business
decision or a look at the paperwork, so the checks keep reporting it until someone acts.
