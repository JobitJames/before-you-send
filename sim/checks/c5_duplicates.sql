-- C5 Duplicate scan: does any document ID appear more than once in the report schedule?
SELECT doc_id, doc_type, period, COUNT(*) AS occurrences, SUM(amount_pre_tax) AS total_listed,
       MIN(amount_pre_tax) AS amount_each, LIST(line_no ORDER BY line_no) AS schedule_lines
FROM report_schedule
WHERE case_id = $case_id
GROUP BY doc_id, doc_type, period
HAVING COUNT(*) > 1
ORDER BY doc_id;
