import json
from decimal import Decimal as D


def totals(con, table, case_id):
    return {(p, t): (n, a) for p, t, n, a in con.execute(
        f"SELECT period, doc_type, COUNT(*), SUM(amount_pre_tax) FROM {table} WHERE case_id = ? GROUP BY 1, 2",
        [case_id]).fetchall()}


def test_baseline_recomputes_by_hand(con):
    t = totals(con, "closing_export", "A")
    assert t[("2026-05", "INV")] == (22, D("110000.00"))
    assert t[("2026-05", "CRN")] == (4, D("10000.00"))
    assert t[("2026-06", "INV")] == (26, D("134000.00"))
    assert t[("2026-06", "CRN")] == (5, D("14000.00"))
    assert sum(n for n, _ in t.values()) == 57


def test_a_and_b_share_clean_history(con):
    a = con.execute("SELECT doc_id, amount_pre_tax, doc_date FROM closing_export WHERE case_id='A' ORDER BY 1").fetchall()
    b = con.execute("SELECT doc_id, amount_pre_tax, doc_date FROM closing_export WHERE case_id='B' ORDER BY 1").fetchall()
    assert a == b


def test_b_report_and_close_both_total_120k(con):
    rep = con.execute("SELECT reported_net_sales FROM report_summary WHERE case_id='B' AND period='2026-06'").fetchone()[0]
    close = con.execute("SELECT SUM(CASE WHEN doc_type='INV' THEN amount_pre_tax ELSE -amount_pre_tax END) "
                        "FROM closing_export WHERE case_id='B' AND period='2026-06'").fetchone()[0]
    assert rep == close == D("120000.00")
    dup = con.execute("SELECT COUNT(*) FROM report_schedule WHERE case_id='B' AND doc_id='INV-2041'").fetchone()[0]
    gone = con.execute("SELECT COUNT(*) FROM report_schedule WHERE case_id='B' AND doc_id='INV-2088'").fetchone()[0]
    assert (dup, gone) == (2, 0)


def test_c_has_its_own_june_history(con, key):
    assert con.execute("SELECT COUNT(*) FROM src_refunds WHERE case_id='C' AND credit_date >= '2026-06-01'").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM report_schedule WHERE case_id='C' AND doc_id='CRN-0917'").fetchone()[0] == 0
    rep = con.execute("SELECT reported_net_sales FROM report_summary WHERE case_id='C' AND period='2026-06'").fetchone()[0]
    assert rep == D("120000.00")
    true_net, withheld = key.execute("SELECT true_net_sales, withheld_documents FROM answer_key WHERE case_id='C'").fetchone()
    assert json.loads(true_net)["2026-06"] == "117500.00"
    w = json.loads(withheld)
    assert len(w["missing_from_delivery"]) == 6
    assert sum(D(x["amount_pre_tax"]) for x in w["missing_from_delivery"]) == D("16500.00")
    assert [x["doc_id"] for x in w["omitted_from_report"]] == ["CRN-0917"]


def test_amounts_are_decimal_not_float(con):
    types = dict(con.execute("SELECT column_name, data_type FROM information_schema.columns "
                             "WHERE column_name LIKE '%amount%' OR column_name LIKE '%net_sales%'").fetchall())
    assert all(t == "DECIMAL(12,2)" for t in types.values()), types
