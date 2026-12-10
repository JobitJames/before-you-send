import itertools

import pytest

from conftest import EXPECTED
from sim.checks.registry import run_check
from sim.models import Evidence
from sim.review import load_context, run_review
from sim.reviewers.fixed import FixedChecklist, RuleTriage
from sim.rules import decide


@pytest.mark.parametrize("case_id,outcome,checks", [("A", "Publish", 3), ("B", "Hold", 2), ("C", "Need evidence", 2)])
def test_default_fixed_order(con, case_id, outcome, checks):
    run = run_review(con, case_id, FixedChecklist(("C1", "C4", "C2")))
    assert (run.decision.outcome, len(run.steps)) == (outcome, checks)


def test_order_matters(con):
    assert len(run_review(con, "C", FixedChecklist(("C1", "C2", "C4"))).steps) == 3
    assert len(run_review(con, "B", FixedChecklist(("C1", "C2", "C4"))).steps) == 3


def test_demo_messages(con):
    a = run_review(con, "A", FixedChecklist()).decision
    assert "rose $20,000.00, from $100,000.00 to $120,000.00" in a.headline
    assert "All 57 supporting documents agree" in a.headline
    b = run_review(con, "B", FixedChecklist()).decision
    assert "INV-2041" in b.headline and "INV-2088" in b.headline
    assert b.next_action == "Remove the duplicate INV-2041 and add INV-2088, then rerun the review."
    c = run_review(con, "C", FixedChecklist()).decision
    assert c.next_action.startswith("Obtain the June refund register for C-1047 through the June 30 month-end cutoff")


def test_missing_file_plus_defect_holds_and_names_both(con):
    run = run_review(con, "MIXED", FixedChecklist())
    d = run.decision
    assert d.outcome == "Hold"
    assert "INV-2041" in d.next_action and "INV-2088" in d.next_action
    assert "June refund register" in d.next_action


def test_need_evidence_requires_document_match(con):
    ev = Evidence(context=load_context(con, "C"), results=[run_check(con, "C1", "C")])
    assert decide(ev) is None  # unavailable alone does not end the review


def test_stopping_early_is_incomplete_not_need_evidence(con):
    run = run_review(con, "A", FixedChecklist(("C3", "C5")))
    assert run.decision.outcome == "Review incomplete"
    assert "run C1, C2, and C4" in run.decision.next_action
    run = run_review(con, "C", FixedChecklist(("C1", "C3", "C5")))
    assert run.decision.outcome == "Review incomplete"
    assert "run C4" in run.decision.next_action


def test_publish_needs_all_three_required_checks(con):
    ctx = load_context(con, "A")
    for combo in itertools.combinations(["C1", "C2", "C3", "C4", "C5"], 2):
        ev = Evidence(context=ctx, results=[run_check(con, c, "A") for c in combo])
        assert decide(ev) is None


@pytest.mark.parametrize("case_id", list(EXPECTED))
def test_no_fixed_order_or_triage_approves_a_bad_report(con, case_id):
    reviewers = [FixedChecklist(p) for p in itertools.permutations(["C1", "C2", "C3", "C4", "C5"], 3)] + [RuleTriage()]
    for r in reviewers:
        out = run_review(con, case_id, r).decision.outcome
        if EXPECTED[case_id] != "Publish":
            assert out != "Publish", (r.name, case_id)


def test_triage_reacts_to_warning(con):
    run = run_review(con, "ALARM", RuleTriage())
    assert run.steps[0].check_id == "C4" and run.decision.outcome == "Publish"
