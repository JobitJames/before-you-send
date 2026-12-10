-- Lives in a separate DuckDB file. Only bench/score.py and the answer-key expander open it.
CREATE TABLE answer_key (
    case_id VARCHAR PRIMARY KEY,
    true_decision VARCHAR,            -- Publish, Hold, Need evidence
    true_net_sales JSON,              -- {"2026-05": "100000.00", ...}
    planted_defects JSON,             -- list of defect dicts
    designer_note VARCHAR,
    withheld_documents JSON           -- rows the analyst never saw (missing batches, omitted docs)
);
