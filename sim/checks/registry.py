"""Runs one check: its SQL file in DuckDB, then a thin wrapper that types the result.

A check never decides the release. It reports a status (pass, fail, unavailable),
a few named numbers, the document IDs involved, and the rows behind the finding.
"""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Callable

import duckdb

from sim.fmt import join_words, money, month, month_end_label, signed_money
from sim.models import CheckResult, Defect, MissingItem

SQL_DIR = Path(__file__).resolve().parent

CHECKS: dict[str, dict] = {
    "C1": {"name": "Source completeness", "sql": "c1_completeness.sql",
           "question": "Did every expected batch arrive and cover the whole month? Can the close stand in for anything missing?",
           "fails_when": "Never. A gap the close can fill is a pass with a substitution note.",
           "unavailable_when": "A batch is missing or partial and the close does not cover that type."},
    "C2": {"name": "Recompute net sales", "sql": "c2_recompute.sql",
           "question": "Do source invoices minus source refunds equal the reported headline each month? What explains the change?",
           "fails_when": "Recomputed net differs from reported by any amount (exact equality, so $0.01 fails).",
           "unavailable_when": "A component's source batch is not received and the close cannot substitute."},
    "C3": {"name": "Totals vs close", "sql": "c3_totals_vs_close.sql",
           "question": "Does the reported headline equal the closing export's net for each month?",
           "fails_when": "Totals differ.",
           "unavailable_when": "Close scope is invoices only."},
    "C4": {"name": "Document match", "sql": "c4_document_match.sql",
           "question": "Does every document in the report schedule match the close by ID, amount and reporting month?",
           "fails_when": "Any duplicate, omission, extra document, amount mismatch, or document in a different month than the close.",
           "unavailable_when": "The close does not cover a document type in the schedule."},
    "C5": {"name": "Duplicate scan", "sql": "c5_duplicates.sql",
           "question": "Does any document ID appear more than once in the report schedule?",
           "fails_when": "Any ID appears twice.",
           "unavailable_when": "Never."},
}

SOURCE_NAME = {"invoices": "invoice", "refunds": "refund"}
DOC_NAME = {"INV": "invoice", "CRN": "credit note"}


def _query(con: duckdb.DuckDBPyConnection, check_id: str, case_id: str) -> list[dict]:
    sql = (SQL_DIR / CHECKS[check_id]["sql"]).read_text()
    cur = con.execute(sql, {"case_id": case_id})
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def _missing_from_batch(row: dict) -> MissingItem:
    src, period = row["source"], row["period"]
    if row["status"] == "partial":
        detail = (f"{month(period)} {SOURCE_NAME[src]} batch {row['batch_id']} only covers to "
                  f"{row['covers_to']:%B} {row['covers_to'].day}")
    else:
        detail = f"{month(period)} {SOURCE_NAME[src]} batch {row['batch_id']} was not received"
    return MissingItem(source=src, period=period, batch_id=row["batch_id"], status=row["status"],
                       covers_to=str(row["covers_to"]) if row.get("covers_to") else None, detail=detail)


def _times(n: int) -> str:
    return {2: "twice", 3: "three times"}.get(n, f"{n} times")


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


# ---------------------------------------------------------------- C1
def c1(rows: list[dict]) -> CheckResult:
    gaps = [r for r in rows if r["verdict"] == "gap"]
    subs = [r for r in rows if r["verdict"] == "substituted"]
    notes = [f"{r['batch_id']} is {r['status']}; the close covers {SOURCE_NAME[r['source']]}s for "
             f"{month(r['period'])}, so C2 reads that component from the close." for r in subs]
    if gaps:
        parts = []
        for r in gaps:
            m = _missing_from_batch(r)
            scope = r["close_scope"] or "nothing"
            close_txt = {"invoices": "the close covers invoices only",
                         "totals": "the close has monthly totals only, so it cannot stand in for it",
                         "none": "no close was uploaded to stand in for it",
                         "nothing": "no close was uploaded to stand in for it"}.get(scope, f"the close scope is {scope}")
            parts.append(f"{m.detail}; {close_txt}")
        finding = "; ".join(parts) + "."
        finding = finding[0].upper() + finding[1:]
        return CheckResult(check_id="C1", name=CHECKS["C1"]["name"], status="unavailable", finding=finding,
                           numbers={"batches_expected": len(rows), "batches_complete": len(rows) - len(gaps) - len(subs),
                                    "batches_substituted": len(subs), "batches_with_gap": len(gaps)},
                           doc_ids=[r["batch_id"] for r in gaps],
                           missing=[_missing_from_batch(r) for r in gaps], notes=notes, rows=rows)
    finding = f"All {len(rows)} expected batches arrived and cover their full months."
    if subs:
        finding = (f"{len(rows) - len(subs)} of {len(rows)} batches arrived complete; "
                   f"{join_words([r['batch_id'] for r in subs])} can be replaced by the close.")
    return CheckResult(check_id="C1", name=CHECKS["C1"]["name"], status="pass", finding=finding,
                       numbers={"batches_expected": len(rows), "batches_complete": len(rows) - len(subs),
                                "batches_substituted": len(subs), "batches_with_gap": 0},
                       doc_ids=[r["batch_id"] for r in subs], notes=notes, rows=rows)


# ---------------------------------------------------------------- C2
def c2(rows: list[dict]) -> CheckResult:
    missing, defects, notes = [], [], []
    numbers: dict = {}
    for r in rows:
        p = r["period"]
        numbers[f"{p}_reported"] = r["reported_net_sales"]
        numbers[f"{p}_invoiced"] = r["invoiced"]
        numbers[f"{p}_refunds"] = r["refunds"]
        numbers[f"{p}_recomputed"] = r["recomputed_net"]
        for comp, src in (("invoiced", "invoices"), ("refunds", "refunds")):
            pre = "inv" if src == "invoices" else "ref"
            if r[comp] is None:
                missing.append(MissingItem(
                    source=src, period=p, batch_id=r[f"{pre}_batch"], status=r[f"{pre}_status"],
                    covers_to=str(r[f"{pre}_covers_to"]) if r[f"{pre}_covers_to"] else None,
                    detail=f"{month(p)} {SOURCE_NAME[src]}s are unavailable ({r[f'{pre}_batch']} "
                           f"{'partial' if r[f'{pre}_status'] == 'partial' else 'not received'})"))
            elif r[f"{comp}_from"] == "close":
                notes.append(f"{month(p)} {comp} ({money(r[comp])}) read from the closing export.")
        if r["recomputed_net"] is not None and r["difference"] != 0:
            defects.append(Defect(
                kind="net_mismatch", period=p,
                detail=(f"{month(p)} net sales recompute to {money(r['recomputed_net'])}, but the report says "
                        f"{money(r['reported_net_sales'])} (difference {signed_money(r['difference'])})"),
                action=f"find the documents behind the {money(abs(r['difference']))} difference in {month(p)}"))
    if len(rows) == 2 and all(r["recomputed_net"] is not None for r in rows):
        a, b = rows
        numbers.update({"invoice_change": b["invoiced"] - a["invoiced"],
                        "refund_change": b["refunds"] - a["refunds"],
                        "net_change": b["recomputed_net"] - a["recomputed_net"]})
    if defects:
        status, finding = "fail", "; ".join(d.detail for d in defects) + "."
    elif missing:
        status = "unavailable"
        ok = [r for r in rows if r["recomputed_net"] is not None]
        finding = "; ".join(m.detail for m in missing) + ", so " + join_words(
            [f"{month(m.period)} net sales cannot be recomputed" for m in missing]) + "."
        if ok:
            finding += " " + " ".join(f"{month(r['period'])} recomputes exactly to {money(r['recomputed_net'])}."
                                      for r in ok)
        finding = finding[0].upper() + finding[1:]
    else:
        status = "pass"
        a, b = rows[0], rows[-1]
        finding = (f"Both months recompute exactly: {money(a['recomputed_net'])} and {money(b['recomputed_net'])}. "
                   f"Invoices {signed_money(numbers['invoice_change'])}, refunds {signed_money(numbers['refund_change'])}, "
                   f"net {signed_money(numbers['net_change'])}.")
    return CheckResult(check_id="C2", name=CHECKS["C2"]["name"], status=status, finding=finding,
                       numbers=numbers, doc_ids=[m.batch_id for m in missing if m.batch_id],
                       defects=defects, missing=missing, notes=notes, rows=rows)


# ---------------------------------------------------------------- C3
def c3(rows: list[dict]) -> CheckResult:
    usable = ("full", "totals")
    partial = [r for r in rows if r["close_scope"] not in usable or r["close_net"] is None]
    numbers = {f"{r['period']}_close_net": r["close_net"] for r in rows if r not in partial}

    def why(r):
        if r["close_scope"] == "invoices":
            return (f"The {month(r['period'])} close covers invoices only, so its net cannot be compared "
                    f"with the reported {money(r['reported_net_sales'])}.")
        return (f"No month-end close was uploaded for {month(r['period'])}, so the reported "
                f"{money(r['reported_net_sales'])} cannot be compared with it.")
    if partial:
        missing = [MissingItem(source="refunds", period=r["period"],
                               status="close invoices only" if r["close_scope"] == "invoices" else "no close",
                               detail=(f"the {month(r['period'])} close covers invoices only, so it does not "
                                       f"certify {month(r['period'])} net sales" if r["close_scope"] == "invoices"
                                       else f"no {month(r['period'])} month-end close was uploaded"))
                   for r in partial]
        return CheckResult(
            check_id="C3", name=CHECKS["C3"]["name"], status="unavailable", missing=missing,
            finding=" ".join(why(r) for r in partial),
            numbers=numbers, notes=["Unavailable here means the close cannot answer, not that a file is missing."],
            rows=rows)
    diffs = [r for r in rows if r["close_net"] != r["reported_net_sales"]]
    if diffs:
        defects = [Defect(kind="net_mismatch", period=r["period"],
                          detail=f"{month(r['period'])} reported {money(r['reported_net_sales'])} vs close {money(r['close_net'])}",
                          action=f"reconcile {month(r['period'])} to the close") for r in diffs]
        return CheckResult(check_id="C3", name=CHECKS["C3"]["name"], status="fail",
                           finding="; ".join(d.detail for d in defects) + ".", numbers=numbers,
                           defects=defects, rows=rows)
    return CheckResult(check_id="C3", name=CHECKS["C3"]["name"], status="pass",
                       finding=" ".join(f"{month(r['period'])}: report and close both {money(r['close_net'])}."
                                        for r in rows),
                       numbers=numbers, rows=rows)


# ---------------------------------------------------------------- C4
def _c4_defect(r: dict) -> Defect:
    d, t, p = r["doc_id"], DOC_NAME[r["doc_type"]], r["period"]
    if r["outcome"] == "duplicate":
        return Defect(kind="duplicate", doc_id=d, period=p,
                      detail=f"{d} ({money(r['report_amount'])}) is listed {_times(r['n_report'])} in the report",
                      action=f"remove the duplicate {d}")
    if r["outcome"] == "omitted":
        return Defect(kind="omitted", doc_id=d, period=p,
                      detail=f"{d} ({money(r['close_amount'])}) is in the close but missing from the report",
                      action=f"add {d}")
    if r["outcome"] == "extra":
        return Defect(kind="extra", doc_id=d, period=p,
                      detail=f"{d} ({money(r['report_amount'])}) is in the report but not in the {month(p)} close",
                      action=f"remove {d} or show why it belongs in {month(p)}")
    if r["outcome"] == "amount_mismatch":
        return Defect(kind="amount_mismatch", doc_id=d, period=p,
                      detail=f"{d} is {money(r['report_amount'])} in the report and {money(r['close_amount'])} in the close",
                      action=f"correct {d} to {money(r['close_amount'])}")
    return Defect(kind="period_mismatch", doc_id=d, period=p,
                  detail=f"{d} {t} is reported in {month(r['report_period'])} but closed in {month(r['close_period'])}",
                  action=f"move {d} to {month(r['close_period'])}")


def c4(rows: list[dict]) -> CheckResult:
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["outcome"]] = counts.get(r["outcome"], 0) + 1
    bad = [r for r in rows if r["outcome"] not in ("match", "not_comparable")]
    nc = [r for r in rows if r["outcome"] == "not_comparable"]
    compared = len(rows) - len(nc)
    numbers = {"documents_compared": compared, "documents_matched": counts.get("match", 0),
               "documents_not_comparable": len(nc), **{f"count_{k}": v for k, v in counts.items()}}
    missing = []
    no_list = sorted({r["period"] for r in nc if r["close_scope"] in (None, "none", "totals")})
    for p in no_list:
        scope = next(r["close_scope"] for r in nc if r["period"] == p)
        n = sum(1 for r in nc if r["period"] == p)
        gap = (f"the {month(p)} close has monthly totals only, with no document list" if scope == "totals"
               else f"no {month(p)} month-end close was uploaded")
        missing.append(MissingItem(source="invoices", period=p,
                                   status="close totals only" if scope == "totals" else "no close",
                                   detail=f"{gap}, so {n} documents in the schedule cannot be matched"))
    for key in sorted({(r["period"], r["doc_type"]) for r in nc if r["period"] not in no_list}):
        p, t = key
        n = sum(1 for r in nc if (r['period'], r['doc_type']) == key)
        missing.append(MissingItem(source="invoices" if t == "INV" else "refunds", period=p, status="not covered by close",
                                   detail=f"the {month(p)} close does not cover {DOC_NAME[t]}s, so "
                                          f"{n} {DOC_NAME[t]}s in the schedule cannot be matched"))
    if bad:
        defects = [_c4_defect(r) for r in bad]
        finding = (f"{len(defects)} document problem{'s' if len(defects) > 1 else ''}: "
                   + "; ".join(d.detail for d in defects) + ".")
        return CheckResult(check_id="C4", name=CHECKS["C4"]["name"], status="fail", finding=finding,
                           numbers=numbers, doc_ids=[r["doc_id"] for r in bad], defects=defects,
                           missing=missing, rows=rows)
    if nc:
        finding = ((f"All {compared} comparable documents match the close by ID, amount and month. " if compared
                    else "No document could be compared with the close. ")
                   + _cap("; ".join(m.detail for m in missing)) + ".")
        return CheckResult(check_id="C4", name=CHECKS["C4"]["name"], status="unavailable", finding=finding,
                           numbers=numbers, doc_ids=[r["doc_id"] for r in nc], missing=missing, rows=rows)
    return CheckResult(check_id="C4", name=CHECKS["C4"]["name"], status="pass",
                       finding=f"All {compared} of {compared} documents match the close by ID, amount and month.",
                       numbers=numbers, rows=rows)


# ---------------------------------------------------------------- C5
def c5(rows: list[dict]) -> CheckResult:
    if rows:
        defects = [Defect(kind="duplicate", doc_id=r["doc_id"], period=r["period"],
                          detail=f"{r['doc_id']} ({money(r['amount_each'])}) appears {_times(r['occurrences'])}",
                          action=f"remove the duplicate {r['doc_id']}") for r in rows]
        return CheckResult(check_id="C5", name=CHECKS["C5"]["name"], status="fail",
                           finding="; ".join(d.detail for d in defects) + " in the report schedule. "
                                   "(This scan cannot see documents that are missing.)",
                           numbers={"duplicate_ids": len(rows)}, doc_ids=[r["doc_id"] for r in rows],
                           defects=defects, rows=rows)
    return CheckResult(check_id="C5", name=CHECKS["C5"]["name"], status="pass",
                       finding="No document ID appears more than once in the report schedule. "
                               "(This scan cannot see documents that are missing.)",
                       numbers={"duplicate_ids": 0}, rows=rows)


WRAPPERS: dict[str, Callable[[list[dict]], CheckResult]] = {"C1": c1, "C2": c2, "C3": c3, "C4": c4, "C5": c5}


def run_check(con: duckdb.DuckDBPyConnection, check_id: str, case_id: str) -> CheckResult:
    if check_id not in CHECKS:
        raise ValueError(f"Unknown check {check_id}")
    return WRAPPERS[check_id](_query(con, check_id, case_id))


def menu_text() -> str:
    return "\n".join(f"{cid} {c['name']}: {c['question']} Fails when: {c['fails_when']} "
                     f"Unavailable when: {c['unavailable_when']}" for cid, c in CHECKS.items())
