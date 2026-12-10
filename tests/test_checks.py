import pytest

from sim.checks.registry import run_check

STATUS = {
    "A": {"C1": "pass", "C2": "pass", "C3": "pass", "C4": "pass", "C5": "pass"},
    "B": {"C1": "pass", "C2": "pass", "C3": "pass", "C4": "fail", "C5": "fail"},
    "C": {"C1": "unavailable", "C2": "unavailable", "C3": "unavailable", "C4": "unavailable", "C5": "pass"},
}


@pytest.mark.parametrize("case_id", STATUS)
@pytest.mark.parametrize("check_id", ["C1", "C2", "C3", "C4", "C5"])
def test_demo_status_matrix(con, case_id, check_id):
    assert run_check(con, check_id, case_id).status == STATUS[case_id][check_id]


def test_c2_bridge_on_a(con):
    n = run_check(con, "C2", "A").numbers
    assert (str(n["invoice_change"]), str(n["refund_change"]), str(n["net_change"])) == ("24000.00", "4000.00", "20000.00")


def test_c4_names_both_b_errors(con):
    r = run_check(con, "C4", "B")
    assert {(d.kind, d.doc_id) for d in r.defects} == {("duplicate", "INV-2041"), ("omitted", "INV-2088")}


def test_c5_sees_duplicate_but_not_omission(con):
    r = run_check(con, "C5", "B")
    assert r.doc_ids == ["INV-2041"]


def test_c2_never_treats_missing_as_zero(con):
    r = run_check(con, "C2", "C")
    assert r.numbers["2026-06_refunds"] is None
    assert r.numbers["2026-06_recomputed"] is None


def test_c4_on_c_matches_available_invoices(con):
    r = run_check(con, "C4", "C")
    assert r.numbers["count_match"] == 52  # 22 May invoices + 4 May credit notes + 26 June invoices
    assert r.numbers["documents_not_comparable"] == 5


def test_one_cent_fails(con):
    assert run_check(con, "C2", "CENT").status == "fail"
    r = run_check(con, "C4", "CENT")
    assert [(d.kind, d.doc_id) for d in r.defects] == [("amount_mismatch", "INV-2041")]


def test_wrong_month_is_caught_by_document_match(con):
    r = run_check(con, "C4", "MONTH")
    assert [(d.kind, d.doc_id) for d in r.defects] == [("period_mismatch", "INV-2088")]


def test_zero_refunds_is_a_pass(con):
    assert run_check(con, "C1", "ZERO").status == "pass"
    assert run_check(con, "C2", "ZERO").status == "pass"


def test_close_substitution_is_tagged(con):
    c1 = run_check(con, "C1", "SUBST")
    assert c1.status == "pass" and c1.numbers["batches_substituted"] == 1
    c2 = run_check(con, "C2", "SUBST")
    assert c2.status == "pass"
    june = next(r for r in c2.rows if r["period"] == "2026-06")
    assert june["refunds_from"] == "close" and june["invoiced_from"] == "source file"


def test_partial_batch_is_unavailable(con):
    r = run_check(con, "C1", "PARTIAL")
    assert r.status == "unavailable" and r.missing[0].status == "partial"
