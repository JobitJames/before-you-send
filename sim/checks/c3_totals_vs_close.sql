-- C3 Totals vs close: does the reported headline equal the close's net each month?
-- A document-level close is summed; a close with monthly totals only (scope 'totals') is read as given.
WITH docs AS (
    SELECT period,
           SUM(CASE WHEN doc_type = 'INV' THEN amount_pre_tax ELSE 0 END) AS invoiced,
           SUM(CASE WHEN doc_type = 'CRN' THEN amount_pre_tax ELSE 0 END) AS refunds,
           SUM(CASE WHEN doc_type = 'INV' THEN amount_pre_tax ELSE -amount_pre_tax END) AS net
    FROM closing_export WHERE case_id = $case_id GROUP BY period
)
SELECT r.period, r.reported_net_sales, m.scope AS close_scope,
       CASE WHEN m.scope = 'totals' THEN t.invoiced ELSE COALESCE(d.invoiced, 0) END AS close_invoiced,
       CASE WHEN m.scope = 'totals' THEN t.credits ELSE COALESCE(d.refunds, 0) END AS close_refunds,
       CASE WHEN m.scope = 'totals' THEN t.net_sales ELSE COALESCE(d.net, 0) END AS close_net
FROM report_summary r
JOIN closing_meta m ON m.case_id = r.case_id AND m.period = r.period
LEFT JOIN docs d ON d.period = r.period
LEFT JOIN closing_totals t ON t.case_id = r.case_id AND t.period = r.period
WHERE r.case_id = $case_id
ORDER BY r.period;
