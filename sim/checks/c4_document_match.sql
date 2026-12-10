-- C4 Document match: full outer join on doc_id after counting occurrences on each side.
-- Catches duplicates, omissions, extras, amount mismatches and reporting-month mismatches.
-- Documents of a type the close does not cover for that month are 'not_comparable'.
WITH r AS (
    SELECT doc_id, MIN(doc_type) AS doc_type, COUNT(*) AS n_report,
           MIN(amount_pre_tax) AS report_amount, MAX(amount_pre_tax) AS report_amount_max,
           MIN(period) AS report_period, MIN(doc_date) AS doc_date
    FROM report_schedule WHERE case_id = $case_id GROUP BY doc_id
),
c AS (
    SELECT doc_id, MIN(doc_type) AS doc_type, COUNT(*) AS n_close,
           MIN(amount_pre_tax) AS close_amount, MIN(period) AS close_period, MIN(doc_date) AS doc_date
    FROM closing_export WHERE case_id = $case_id GROUP BY doc_id
),
j AS (
    SELECT COALESCE(r.doc_id, c.doc_id) AS doc_id,
           COALESCE(r.doc_type, c.doc_type) AS doc_type,
           COALESCE(r.doc_date, c.doc_date) AS doc_date,
           COALESCE(r.n_report, 0) AS n_report, COALESCE(c.n_close, 0) AS n_close,
           r.report_amount, r.report_amount_max, c.close_amount,
           r.report_period, c.close_period,
           COALESCE(r.report_period, c.close_period) AS period
    FROM r FULL OUTER JOIN c ON r.doc_id = c.doc_id
)
SELECT j.*, m.scope AS close_scope,
       CASE
           WHEN m.scope IS NULL OR NOT (m.scope = 'full' OR (m.scope = 'invoices' AND j.doc_type = 'INV'))
               THEN 'not_comparable'
           WHEN j.n_report > 1 THEN 'duplicate'
           WHEN j.n_report = 0 THEN 'omitted'
           WHEN j.n_close = 0 THEN 'extra'
           WHEN j.report_amount <> j.close_amount OR j.report_amount_max <> j.close_amount THEN 'amount_mismatch'
           WHEN j.report_period <> j.close_period THEN 'period_mismatch'
           ELSE 'match'
       END AS outcome
FROM j
LEFT JOIN closing_meta m ON m.case_id = $case_id AND m.period = j.period
ORDER BY CASE WHEN outcome = 'match' THEN 1 ELSE 0 END, j.period, j.doc_type, j.doc_id;
