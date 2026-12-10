"""The release rules. decide() is the only place a release decision is made, and both reviewers call it.

Evaluated in order; the first rule that fires wins:
  1. Hold           if any check returned fail. Lists every defect and every missing file.
  2. Need evidence  if any check returned unavailable, none failed, and C4 has run on what is available.
  3. Publish        if C1, C2 and C4 all passed.
  4. None           (not decided yet) otherwise.

A reviewer that stops or runs out of checks while decide() is still None gets
"Review incomplete" from incomplete(), never Need evidence.
"""
from __future__ import annotations

from sim.fmt import join_words, money, month, month_end_label, signed_money
from sim.models import Decision, Defect, Evidence, MissingItem

REQUIRED_FOR_PUBLISH = ("C1", "C2", "C4")
SOURCE_DOC = {"invoices": "invoice register", "refunds": "refund register"}

RULES_TEXT = """1. Hold if any check returned fail. The message lists every defect and every missing file.
2. Need evidence if any check returned unavailable, none returned fail, and C4 (document match) has run on the records that are available.
3. Publish if C1, C2 and C4 have all returned pass.
4. Otherwise not decided yet: run another check if budget remains.
If the reviewer stops or uses all three checks before a decision, the result is Review incomplete (the analyst's work is unfinished; no file is requested)."""


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def collect_defects(ev: Evidence) -> list[tuple[str, Defect]]:
    seen, out = set(), []
    for r in ev.results:
        if r.status != "fail":
            continue
        for d in r.defects:
            key = (d.kind, d.doc_id, d.period) if d.doc_id else (d.kind, d.period, r.check_id)
            if key in seen:
                continue
            seen.add(key)
            out.append((r.check_id, d))
    return out


def collect_missing(ev: Evidence) -> list[tuple[str, MissingItem]]:
    """One entry per (source, period). A real batch gap (C1/C2) outranks C4's 'close does not cover it'."""
    best: dict[tuple[str, str], tuple[str, MissingItem]] = {}
    for r in ev.results:
        for m in r.missing:
            key = (m.source, m.period)
            if key not in best or (best[key][1].batch_id is None and m.batch_id is not None):
                best[key] = (r.check_id, m)
    # In a Hold, only request files that are actually missing, not documents the close merely omits.
    return list(best.values())


def request_text(m: MissingItem, customer_id: str) -> str:
    if m.status == "close invoices only":
        return (f"the {month(m.period)} month-end close for {customer_id} covering credit notes as well as "
                "invoices, so it certifies net sales")
    if m.status in ("close totals only", "no close"):
        return (f"the {month(m.period)} month-end close export for {customer_id}, listing each invoice and "
                "credit note (monthly totals alone cannot be matched to documents)")
    txt = f"the {month(m.period)} {SOURCE_DOC[m.source]} for {customer_id} through the {month_end_label(m.period)} month-end cutoff"
    if m.status == "partial" and m.covers_to:
        txt += f" (the batch received only covers to {month(m.period)} {int(m.covers_to[-2:])})"
    return txt


def decide(ev: Evidence) -> Decision | None:
    cust = "all customers" if ev.context.customer_id == "ALL" else ev.context.customer_id
    statuses = {r.check_id: r.status for r in ev.results}

    # Rule 1: Hold
    defects = collect_defects(ev)
    if defects:
        missing = [(c, m) for c, m in collect_missing(ev) if m.batch_id is not None]
        totals_agree = any(statuses.get(c) == "pass" for c in ("C2", "C3"))
        problem = join_words([d.detail for _, d in defects])
        headline = ("The totals agree, but " if totals_agree else "") + problem + "."
        actions = [d.action for _, d in defects]
        next_action = _cap(join_words(actions))
        if missing:
            next_action += ", and obtain " + join_words([request_text(m, cust) for _, m in missing])
        next_action += ", then rerun the review."
        evidence = [(c, d.detail) for c, d in defects] + [(c, m.detail) for c, m in missing]
        return Decision(outcome="Hold", headline=_cap(headline), next_action=next_action, evidence=evidence)

    # Rule 2: Need evidence
    unavailable = [c for c, s in statuses.items() if s == "unavailable"]
    if unavailable and "C4" in statuses:
        missing = collect_missing(ev)
        months = sorted({m.period for _, m in missing})
        headline = (join_words([f"{month(p)} net sales" for p in months]) + " cannot be verified: "
                    + "; ".join(m.detail for _, m in missing) + ". Nothing in the available records "
                    "proves the report wrong, and a missing file is not the same as zero.")
        next_action = ("Obtain " + join_words([request_text(m, cust) for _, m in missing])
                       + ", then rerun the review. Until then, "
                       + join_words([f"{month(p)} net sales" for p in months]) + " cannot be verified.")
        evidence = [(c, m.detail) for c, m in missing]
        c4 = ev.get("C4")
        if c4 and c4.status != "fail" and c4.numbers.get("documents_compared", 0):
            evidence.append(("C4", f"No defect in the {c4.numbers.get('documents_compared', 0)} documents that could be compared"))
        return Decision(outcome="Need evidence", headline=_cap(headline), next_action=next_action, evidence=evidence)

    # Rule 3: Publish
    if all(statuses.get(c) == "pass" for c in REQUIRED_FOR_PUBLISH):
        c2, c4 = ev.get("C2"), ev.get("C4")
        periods = sorted(ev.context.reported)
        first, last = ev.context.reported[periods[0]], ev.context.reported[periods[-1]]
        n = c2.numbers
        verb = "rose" if n["net_change"] >= 0 else "fell"
        inv_verb = "rose" if n["invoice_change"] >= 0 else "fell"
        ref_verb = "rose" if n["refund_change"] >= 0 else "fell"
        owner = ev.context.customer_name + ("'" if ev.context.customer_name.endswith("s") else "'s")
        headline = (f"{owner} net sales {verb} {money(abs(n['net_change']))}, from "
                    f"{money(first)} to {money(last)}. Invoiced sales {inv_verb} {money(abs(n['invoice_change']))} "
                    f"and refunds {ref_verb} {money(abs(n['refund_change']))}. All "
                    f"{c4.numbers['documents_matched']} supporting documents agree with the month-end close.")
        return Decision(
            outcome="Publish", headline=headline,
            next_action="Send the report to Finance. The records explain what changed financially, not why the customer bought more.",
            evidence=[("C1", ev.get("C1").finding), ("C2", f"Invoices {signed_money(n['invoice_change'])}, "
                      f"refunds {signed_money(n['refund_change'])}, net {signed_money(n['net_change'])}, exact to the cent"),
                      ("C4", c4.finding)])
    return None


def still_required(ev: Evidence) -> list[str]:
    statuses = {r.check_id: r.status for r in ev.results}
    if any(s == "unavailable" for s in statuses.values()):
        return [] if "C4" in statuses else ["C4"]
    return [c for c in REQUIRED_FOR_PUBLISH if statuses.get(c) != "pass"]


def incomplete(ev: Evidence) -> Decision:
    need = still_required(ev)
    return Decision(
        outcome="Review incomplete",
        headline="The reviewer stopped before the evidence settled the decision.",
        next_action=f"Finish the review: run {join_words(need)}. Do not request files from Finance for this; "
                    "the gap is in the review, not in the records.",
        evidence=[(r.check_id, r.finding) for r in ev.results])
