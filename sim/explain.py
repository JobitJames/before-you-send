"""Template explanations and the fact guard for AI wording.

The fact guard checks, in code, that every dollar amount, percentage, document ID and batch ID
in a piece of text appears in the evidence. If anything fails, the template sentence is shown instead.
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any

from sim.fmt import money
from sim.models import Decision, ReviewRun

MONEY_RE = re.compile(r"[-+−]?\$\s?(\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?)")
PCT_RE = re.compile(r"(\d+(?:\.\d+)?)\s?%")
ID_RE = re.compile(r"\b(?:INV-\d+|CRN-\d+|BATCH-[A-Z]+-\d{4}-\d{2}|C-\d{4})\b")


def template_explanation(d: Decision) -> str:
    return f"{d.outcome}. {d.headline} {d.next_action}"


def _walk(x: Any, out_nums: set[Decimal], out_text: list[str]) -> None:
    if isinstance(x, dict):
        for v in x.values():
            _walk(v, out_nums, out_text)
    elif isinstance(x, (list, tuple)):
        for v in x:
            _walk(v, out_nums, out_text)
    elif isinstance(x, bool) or x is None:
        return
    elif isinstance(x, (int, float, Decimal)):
        try:
            out_nums.add(abs(Decimal(str(x))).quantize(Decimal("0.01")))
        except InvalidOperation:
            pass
    else:
        out_text.append(str(x))


def allowed_facts(run: ReviewRun) -> tuple[set[Decimal], set[Decimal], set[str]]:
    nums: set[Decimal] = set()
    texts: list[str] = []
    _walk(run.model_dump(mode="python", exclude={"explanation", "explanation_rejected"}), nums, texts)
    joined = "\n".join(texts)
    for m in MONEY_RE.finditer(joined):
        nums.add(Decimal(m.group(1).replace(",", "")).quantize(Decimal("0.01")))
    ids = set(ID_RE.findall(joined))
    # Percentages: changes between any two reported or recomputed figures, plus any in the evidence text.
    pcts = {Decimal(m.group(1)).quantize(Decimal("0.1")) for m in PCT_RE.finditer(joined)}
    return nums, pcts, ids


def fact_guard(text: str, run: ReviewRun, reported: dict[str, Decimal]) -> list[str]:
    """Return a list of problems; empty means every fact in the text is backed by the evidence."""
    nums, pcts, ids = allowed_facts(run)
    vals = [Decimal(v) for v in reported.values()]
    nums |= {abs(v).quantize(Decimal("0.01")) for v in vals}
    nums |= {abs(b - a).quantize(Decimal("0.01")) for a in vals for b in vals}
    for a in vals:
        for b in vals:
            if a != 0 and a != b:
                pcts.add(abs((b - a) / a * 100).quantize(Decimal("0.1")))
    problems = []
    for m in MONEY_RE.finditer(text):
        v = Decimal(m.group(1).replace(",", "")).quantize(Decimal("0.01"))
        if v not in nums:
            problems.append(f"amount {m.group(0)} is not in the evidence")
    for m in PCT_RE.finditer(text):
        if Decimal(m.group(1)).quantize(Decimal("0.1")) not in pcts:
            problems.append(f"percentage {m.group(0)} is not in the evidence")
    for i in ID_RE.findall(text):
        if i not in ids:
            problems.append(f"ID {i} is not in the evidence")
    return problems


__all__ = ["template_explanation", "fact_guard", "money"]
