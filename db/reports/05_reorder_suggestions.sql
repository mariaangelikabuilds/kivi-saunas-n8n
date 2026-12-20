-- What purchasing should order now (the same view workflow 04 uses), with the sums shown.
SELECT supplier,
       sku,
       available,
       on_order,
       sold_per_day,
       days_of_cover,
       lead_time_days,
       suggested_qty,
       suggested_qty * unit_cost AS est_cost_ex_gst
FROM v_reorder_suggestions
ORDER BY supplier, days_of_cover NULLS FIRST;
