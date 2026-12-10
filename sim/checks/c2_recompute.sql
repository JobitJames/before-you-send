-- C2 Recompute net sales from source: invoices minus refunds, by document date.
-- A component whose batch never arrived is NULL, never 0. A component the close can
-- substitute for is read from the closing export and tagged 'close'.
WITH av AS (
    SELECT period, source, batch_id, status, covers_to, verdict
    FROM batch_availability WHERE case_id = $case_id
),
inv_src AS (
    SELECT strftime(invoice_date, '%Y-%m') AS period, SUM(amount_pre_tax) AS amt, COUNT(*) AS n
    FROM src_invoices WHERE case_id = $case_id GROUP BY 1
),
ref_src AS (
    SELECT strftime(credit_date, '%Y-%m') AS period, SUM(amount_pre_tax) AS amt, COUNT(*) AS n
    FROM src_refunds WHERE case_id = $case_id GROUP BY 1
),
close_tot AS (
    SELECT period, doc_type, SUM(amount_pre_tax) AS amt, COUNT(*) AS n
    FROM closing_export WHERE case_id = $case_id GROUP BY 1, 2
),
comp AS (
    SELECT r.period, r.reported_net_sales,
           ai.verdict AS inv_verdict, ai.batch_id AS inv_batch, ai.status AS inv_status, ai.covers_to AS inv_covers_to,
           ar.verdict AS ref_verdict, ar.batch_id AS ref_batch, ar.status AS ref_status, ar.covers_to AS ref_covers_to,
           CASE ai.verdict WHEN 'complete' THEN COALESCE(i.amt, 0)
                           WHEN 'substituted' THEN COALESCE(ci.amt, 0) END AS invoiced,
           CASE ai.verdict WHEN 'complete' THEN COALESCE(i.n, 0)
                           WHEN 'substituted' THEN COALESCE(ci.n, 0) END AS invoice_count,
           CASE ai.verdict WHEN 'complete' THEN 'source file'
                           WHEN 'substituted' THEN 'close' END AS invoiced_from,
           CASE ar.verdict WHEN 'complete' THEN COALESCE(f.amt, 0)
                           WHEN 'substituted' THEN COALESCE(cr.amt, 0) END AS refunds,
           CASE ar.verdict WHEN 'complete' THEN COALESCE(f.n, 0)
                           WHEN 'substituted' THEN COALESCE(cr.n, 0) END AS refund_count,
           CASE ar.verdict WHEN 'complete' THEN 'source file'
                           WHEN 'substituted' THEN 'close' END AS refunds_from
    FROM report_summary r
    LEFT JOIN av ai ON ai.period = r.period AND ai.source = 'invoices'
    LEFT JOIN av ar ON ar.period = r.period AND ar.source = 'refunds'
    LEFT JOIN inv_src i ON i.period = r.period
    LEFT JOIN ref_src f ON f.period = r.period
    LEFT JOIN close_tot ci ON ci.period = r.period AND ci.doc_type = 'INV'
    LEFT JOIN close_tot cr ON cr.period = r.period AND cr.doc_type = 'CRN'
    WHERE r.case_id = $case_id
)
SELECT *, invoiced - refunds AS recomputed_net,
       (invoiced - refunds) - reported_net_sales AS difference
FROM comp
ORDER BY period;
