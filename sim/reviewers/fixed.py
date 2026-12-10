"""Non-AI reviewers: a fixed checklist and a one-rule triage baseline."""
from __future__ import annotations

from sim.models import Evidence

DEFAULT_ORDER = ("C1", "C4", "C2")

FIXED_REASONS = {
    "C1": "Confirm every source file arrived before trusting any total built from them.",
    "C2": "Recompute net sales from the source files to test the headline and explain the change.",
    "C3": "Compare the headline totals with the independent month-end close.",
    "C4": "Compare every document in the schedule with the close, because matching totals can hide offsetting errors.",
    "C5": "Scan the schedule for document IDs listed more than once.",
}


class FixedChecklist:
    def __init__(self, order: tuple[str, ...] = DEFAULT_ORDER, name: str | None = None):
        self.order = tuple(order)
        self.name = name or f"Fixed checklist ({', '.join(self.order)})"

    def choose(self, ev: Evidence, budget_left: int) -> tuple[str, str]:
        for c in self.order:
            if c not in ev.ran:
                return c, f"Next in the fixed order. {FIXED_REASONS[c]}"
        return "STOP", "The fixed order is exhausted."


class RuleTriage:
    """One if-statement: a duplicate warning sends C4 first, otherwise C1 first; then the best fixed order."""

    def __init__(self, best_order: tuple[str, ...] = DEFAULT_ORDER):
        self.best_order = tuple(best_order)
        self.name = "Rule-based triage"

    def choose(self, ev: Evidence, budget_left: int) -> tuple[str, str]:
        if not ev.ran:
            if any("duplicate" in s.lower() for s in ev.context.signals):
                return "C4", "A pipeline note warns of a possible duplicate, so compare documents first."
            return "C1", "No warning in the pipeline notes, so check file completeness first."
        for c in self.best_order:
            if c not in ev.ran:
                return c, f"Next in the best fixed order. {FIXED_REASONS[c]}"
        return "STOP", "The fixed order is exhausted."
