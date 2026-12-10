-- C1 Source completeness: did every expected batch arrive and cover the whole month?
-- Can the close stand in for anything missing? (verdict logic lives in the batch_availability view)
SELECT batch_id, source, period, status, record_count, covers_from, covers_to,
       month_end, close_scope, close_cutoff, verdict
FROM batch_availability
WHERE case_id = $case_id
ORDER BY period, source;
