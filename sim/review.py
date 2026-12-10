"""The review loop shared by every reviewer: choose a check, run it, call decide(), repeat."""
from __future__ import annotations

from typing import Protocol

import duckdb

from sim.checks.registry import CHECKS, run_check
from sim.models import CaseContext, Evidence, ReviewRun, Step
from sim.rules import decide, incomplete

BUDGET = 3


class Chooser(Protocol):
    name: str

    def choose(self, ev: Evidence, budget_left: int) -> tuple[str, str]:
        """Return (check_id or 'STOP', one-sentence reason)."""


def load_context(con: duckdb.DuckDBPyConnection, case_id: str) -> CaseContext:
    rows = con.execute("SELECT customer_id, customer_name, period, reported_net_sales FROM report_summary "
                       "WHERE case_id = ? ORDER BY period", [case_id]).fetchall()
    signals = [r[0] for r in con.execute("SELECT signal FROM case_signals WHERE case_id = ?", [case_id]).fetchall()]
    return CaseContext(case_id=case_id, customer_id=rows[0][0], customer_name=rows[0][1],
                       reported={r[2]: r[3] for r in rows}, signals=signals)


def run_review(con: duckdb.DuckDBPyConnection, case_id: str, chooser: Chooser, budget: int = BUDGET) -> ReviewRun:
    ev = Evidence(context=load_context(con, case_id))
    steps: list[Step] = []
    while len(steps) < budget:
        check_id, reason = chooser.choose(ev, budget - len(steps))
        if check_id == "STOP":
            return ReviewRun(case_id=case_id, reviewer=chooser.name, steps=steps, decision=incomplete(ev),
                             stopped_by="stop", model=getattr(chooser, "model", None))
        if check_id not in CHECKS or check_id in ev.ran:
            raise ValueError(f"Chooser returned invalid or repeated check {check_id!r}")
        result = run_check(con, check_id, case_id)
        ev.results.append(result)
        decision = decide(ev)
        steps.append(Step(n=len(steps) + 1, check_id=check_id, reason=reason, result=result, decision_after=decision))
        if decision is not None:
            return ReviewRun(case_id=case_id, reviewer=chooser.name, steps=steps, decision=decision,
                             stopped_by="decided", model=getattr(chooser, "model", None))
    return ReviewRun(case_id=case_id, reviewer=chooser.name, steps=steps, decision=incomplete(ev),
                     stopped_by="budget", model=getattr(chooser, "model", None))


ALL_CHECKS = ("C1", "C2", "C3", "C4", "C5")


def run_all_checks(con: duckdb.DuckDBPyConnection, case_id: str) -> ReviewRun:
    """Uploaded reports: run all five checks, then let the same rules decide once. A check that cannot run
    (say, a close with totals only) then never hides a failure another check would find."""
    ev = Evidence(context=load_context(con, case_id))
    steps: list[Step] = []
    for check_id in ALL_CHECKS:
        ev.results.append(run_check(con, check_id, case_id))
        steps.append(Step(n=len(steps) + 1, check_id=check_id, reason="Uploaded reports run every check.",
                          result=ev.results[-1], decision_after=None))
    decision = decide(ev) or incomplete(ev)
    steps[-1].decision_after = decision if decision.outcome != "Review incomplete" else None
    return ReviewRun(case_id=case_id, reviewer="All five checks", steps=steps, decision=decision,
                     stopped_by="decided" if decision.outcome != "Review incomplete" else "budget")
