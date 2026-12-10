"""The analyst-correct decision, written as a short hand rule over the case spec.

This file must never import or call the checks or sim.rules. It reads only the planted
scenario, so a bug shared by the reviewers and the rules engine cannot be scored as correct.

Rule, in words:
  * A planted report defect that the delivered records expose gives Hold
    (plus a request for any file that never arrived and has no substitute).
  * Otherwise, a missing or partial file with no substitute gives Need evidence,
    even when the designer knows the headline is wrong.
  * Otherwise, Publish.
"""
from __future__ import annotations

REPORT_DEFECTS = {"duplicate", "omit", "wrong_amount", "wrong_period"}


def _close_scope(spec: dict, period: str) -> str:
    for d in spec.get("defects", []):
        if d["where"] == "close" and d["kind"] == "close_scope" and d["period"] == period:
            return d["scope"]
    return "full"


def _close_covers(spec: dict, period: str, doc_type: str) -> bool:
    return _close_scope(spec, period) == "full" or doc_type == "INV"


def unrecoverable_files(spec: dict) -> list[tuple[str, str]]:
    """(source, period) for every delivery gap the close cannot stand in for."""
    out = []
    for d in spec.get("defects", []):
        if d["where"] == "delivery" and d["kind"] in {"missing_batch", "partial_batch"}:
            doc_type = "INV" if d["source"] == "invoices" else "CRN"
            if not _close_covers(spec, d["period"], doc_type):
                out.append((d["source"], d["period"]))
    return out


def exposed_defects(spec: dict) -> list[dict]:
    """Report defects that a careful analyst could prove from the records delivered to them."""
    out = []
    for d in spec.get("defects", []):
        if d["where"] != "report" or d["kind"] not in REPORT_DEFECTS:
            continue
        if "exposed" in d:  # explicit override written by the case designer
            if d["exposed"]:
                out.append(d)
            continue
        if _close_covers(spec, d["period"], d["doc_type"]):
            out.append(d)
    return out


def analyst_decision(spec: dict) -> str:
    if exposed_defects(spec):
        return "Hold"
    if unrecoverable_files(spec):
        return "Need evidence"
    return "Publish"
