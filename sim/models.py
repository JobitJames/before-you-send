"""Typed shapes passed between checks, rules, reviewers and the UI."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

Status = Literal["pass", "fail", "unavailable"]
Outcome = Literal["Publish", "Hold", "Need evidence", "Review incomplete"]
CheckId = Literal["C1", "C2", "C3", "C4", "C5"]


class MissingItem(BaseModel):
    """Evidence the analyst does not have. Never treated as zero."""
    source: Literal["invoices", "refunds"]
    period: str
    batch_id: str | None = None
    status: str | None = None          # missing, partial, or not covered by the close
    covers_to: str | None = None
    detail: str


class Defect(BaseModel):
    """A proven error in the report."""
    kind: str                           # duplicate, omitted, extra, amount_mismatch, period_mismatch, net_mismatch
    doc_id: str | None = None
    period: str | None = None
    detail: str
    action: str


class CheckResult(BaseModel):
    check_id: str
    name: str
    status: Status
    finding: str
    numbers: dict[str, Any] = Field(default_factory=dict)
    doc_ids: list[str] = Field(default_factory=list)
    defects: list[Defect] = Field(default_factory=list)
    missing: list[MissingItem] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    rows: list[dict[str, Any]] = Field(default_factory=list)


class CaseContext(BaseModel):
    """What both reviewers see before any check runs."""
    case_id: str
    customer_id: str
    customer_name: str
    reported: dict[str, Any]           # period -> reported net sales
    signals: list[str] = Field(default_factory=list)


class Evidence(BaseModel):
    context: CaseContext
    results: list[CheckResult] = Field(default_factory=list)

    def get(self, check_id: str) -> CheckResult | None:
        return next((r for r in self.results if r.check_id == check_id), None)

    @property
    def ran(self) -> list[str]:
        return [r.check_id for r in self.results]


class Decision(BaseModel):
    outcome: Outcome
    headline: str                       # the sentence to send, or the problem in one line
    next_action: str
    evidence: list[tuple[str, str]] = Field(default_factory=list)  # (check_id, claim)


class Step(BaseModel):
    n: int
    check_id: str
    reason: str
    result: CheckResult
    decision_after: Decision | None = None


class ReviewRun(BaseModel):
    case_id: str
    reviewer: str
    steps: list[Step] = Field(default_factory=list)
    decision: Decision
    stopped_by: Literal["decided", "stop", "budget"]
    explanation: str | None = None      # AI wording, if it passed the fact guard
    explanation_rejected: list[str] = Field(default_factory=list)
    model: str | None = None
