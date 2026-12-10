-- Reviewer-visible tables. Every table carries case_id; every query filters on it.
-- Amounts are DECIMAL(12,2), never floats. Refunds are stored positive and subtracted in SQL.
-- period = the month a document is reported in ('YYYY-MM'), separate from its document date.

CREATE TABLE report_summary (
    case_id VARCHAR, customer_id VARCHAR, customer_name VARCHAR,
    period VARCHAR, reported_net_sales DECIMAL(12,2)
);
CREATE TABLE report_schedule (
    case_id VARCHAR, line_no INTEGER, doc_id VARCHAR, doc_type VARCHAR,  -- INV or CRN
    doc_date DATE, period VARCHAR, amount_pre_tax DECIMAL(12,2)
);
CREATE TABLE src_invoices (
    case_id VARCHAR, invoice_id VARCHAR, customer_id VARCHAR, invoice_date DATE,
    amount_pre_tax DECIMAL(12,2), tax DECIMAL(12,2), batch_id VARCHAR
);
CREATE TABLE src_refunds (
    case_id VARCHAR, credit_id VARCHAR, original_invoice_id VARCHAR, customer_id VARCHAR,
    credit_date DATE, amount_pre_tax DECIMAL(12,2), tax DECIMAL(12,2), batch_id VARCHAR
);
CREATE TABLE batch_log (
    case_id VARCHAR, batch_id VARCHAR, source VARCHAR,          -- invoices or refunds
    period VARCHAR, status VARCHAR,                              -- received, missing, partial
    record_count INTEGER, covers_from DATE, covers_to DATE
);
CREATE TABLE closing_export (
    case_id VARCHAR, doc_id VARCHAR, doc_type VARCHAR, doc_date DATE,
    period VARCHAR, amount_pre_tax DECIMAL(12,2)
);
CREATE TABLE closing_totals (                                   -- a close with monthly totals only
    case_id VARCHAR, period VARCHAR, invoiced DECIMAL(12,2), credits DECIMAL(12,2), net_sales DECIMAL(12,2)
);
CREATE TABLE closing_meta (
    case_id VARCHAR, period VARCHAR, scope VARCHAR,              -- full, invoices, totals (monthly totals only)
    cutoff_date DATE                                             -- or none (no close for that month)
);
CREATE TABLE case_signals (
    case_id VARCHAR, signal VARCHAR
);

-- One shared definition of "is this source component usable?", read by C1 and C2.
-- complete    : the batch arrived and covers the whole month
-- substituted : the batch is missing or partial, but the close covers that document type
-- gap         : missing or partial, and nothing can stand in for it
CREATE VIEW batch_availability AS
SELECT
    b.case_id, b.batch_id, b.source, b.period, b.status, b.record_count,
    b.covers_from, b.covers_to,
    CAST(b.period || '-01' AS DATE)            AS month_start,
    last_day(CAST(b.period || '-01' AS DATE))  AS month_end,
    m.scope AS close_scope, m.cutoff_date AS close_cutoff,
    CASE
        WHEN b.status = 'received'
             AND b.covers_from = CAST(b.period || '-01' AS DATE)
             AND b.covers_to   = last_day(CAST(b.period || '-01' AS DATE))
            THEN 'complete'
        WHEN m.cutoff_date >= last_day(CAST(b.period || '-01' AS DATE))
             AND (m.scope = 'full' OR (m.scope = 'invoices' AND b.source = 'invoices'))
            THEN 'substituted'
        ELSE 'gap'
    END AS verdict
FROM batch_log b
LEFT JOIN closing_meta m ON m.case_id = b.case_id AND m.period = b.period;
