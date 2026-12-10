"""Builds the case databases from case specs.

Generation runs in one fixed order so the independent close can never agree for the wrong reason:

1. Clean truth (seeded): invoices and credit notes that hit the target totals exactly.
2. Answer key, from the case spec by hand rules (never by running the checks).
3. Closing export, from the clean truth, then any closing-side limitation.
4. Report and its schedule, from the clean truth, then report-side defects.
5. Source files and batch log, from the clean truth, then delivery defects.
"""
from __future__ import annotations

import calendar
import json
import random
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

import duckdb

from sim.answer_key import analyst_decision

ROOT = Path(__file__).resolve().parent
CENT = Decimal("0.01")
TAX_RATE = Decimal("0.13")  # Ontario HST


@dataclass
class Doc:
    doc_id: str
    doc_type: str  # INV or CRN
    doc_date: date
    amount: Decimal
    period: str  # month it belongs to ('YYYY-MM')
    original_invoice_id: str | None = None


@dataclass
class CaseData:
    spec: dict
    truth: list[Doc] = field(default_factory=list)


def month_bounds(period: str) -> tuple[date, date]:
    y, m = map(int, period.split("-"))
    return date(y, m, 1), date(y, m, calendar.monthrange(y, m)[1])


def split_total(rng: random.Random, total: Decimal, n: int) -> list[Decimal]:
    """n positive cent amounts that sum to total exactly."""
    if n == 0:
        return []
    weights = [rng.uniform(0.6, 1.4) for _ in range(n)]
    s = sum(weights)
    amounts = [(total * Decimal(w / s)).quantize(CENT) for w in weights]
    amounts[-1] += total - sum(amounts)
    assert sum(amounts) == total and all(a > 0 for a in amounts)
    return [a.quantize(CENT) for a in amounts]


def build_truth(spec: dict) -> list[Doc]:
    """Seeded clean transactions. Fixed docs are placed first; random docs fill the rest of each target."""
    rng = random.Random(spec["seed"])
    docs: list[Doc] = []
    for period, targets in spec["truth"].items():
        start, end = month_bounds(period)
        for doc_type in ("INV", "CRN"):
            n, total = targets[doc_type]
            fixed = [d for d in spec.get("fixed_docs", []) if d["period"] == period and d["doc_type"] == doc_type]
            fixed_total = sum((Decimal(d["amount"]) for d in fixed), Decimal("0"))
            ids = iter(targets[f"{doc_type}_ids"])
            used = {d["doc_id"] for d in fixed}
            rand_amounts = split_total(rng, Decimal(total) - fixed_total, n - len(fixed))
            for d in fixed:
                docs.append(Doc(d["doc_id"], doc_type, date.fromisoformat(d["doc_date"]),
                                Decimal(d["amount"]).quantize(CENT), period))
            for amt in rand_amounts:
                doc_id = next(i for i in ids if i not in used)
                day = rng.randint(start.day, end.day)
                docs.append(Doc(doc_id, doc_type, start.replace(day=day), amt, period))
    # Extra docs belong only to this case's history (e.g. Report C's sixth credit note).
    for d in spec.get("extra_docs", []):
        docs.append(Doc(d["doc_id"], d["doc_type"], date.fromisoformat(d["doc_date"]),
                        Decimal(d["amount"]).quantize(CENT), d["period"]))
    # Link each credit note to an invoice from the same or earlier month.
    invoices = [d for d in docs if d.doc_type == "INV"]
    for d in docs:
        if d.doc_type == "CRN":
            pool = [i for i in invoices if i.period <= d.period]
            d.original_invoice_id = rng.choice(sorted(pool, key=lambda x: x.doc_id)).doc_id
    docs.sort(key=lambda d: (d.period, d.doc_type != "INV", d.doc_date, d.doc_id))
    return docs


def defects(spec: dict, where: str) -> list[dict]:
    return [d for d in spec.get("defects", []) if d["where"] == where]


def build_close(spec: dict, truth: list[Doc]) -> tuple[list[tuple], list[tuple]]:
    cid = spec["case_id"]
    scope = {p: "full" for p in spec["truth"]}
    for d in defects(spec, "close"):
        if d["kind"] == "close_scope":
            scope[d["period"]] = d["scope"]
    rows = [(cid, x.doc_id, x.doc_type, x.doc_date, x.period, x.amount) for x in truth
            if scope[x.period] == "full" or x.doc_type == "INV"]
    meta = [(cid, p, scope[p], month_bounds(p)[1]) for p in spec["truth"]]
    return rows, meta


def build_report(spec: dict, truth: list[Doc]) -> tuple[list[tuple], list[tuple]]:
    cid = spec["case_id"]
    lines = [[x.doc_id, x.doc_type, x.doc_date, x.period, x.amount] for x in truth]
    for d in defects(spec, "report"):
        idx = next((i for i, l in enumerate(lines) if l[0] == d.get("doc_id")), None)
        if d["kind"] == "duplicate":
            lines.insert(idx + 1, list(lines[idx]))
        elif d["kind"] == "omit":
            lines.pop(idx)
        elif d["kind"] == "wrong_amount":
            lines[idx][4] = Decimal(d["amount"]).quantize(CENT)
        elif d["kind"] == "wrong_period":
            lines[idx][3] = d["period"]
        else:
            raise ValueError(d)
    schedule = [(cid, n + 1, *l) for n, l in enumerate(lines)]
    summary = []
    for p in spec["truth"]:
        net = sum((l[4] if l[1] == "INV" else -l[4] for l in lines if l[3] == p), Decimal("0"))
        summary.append((cid, spec["customer_id"], spec["customer_name"], p, net))
    return schedule, summary


def batch_id(source: str, period: str) -> str:
    return f"BATCH-{'INV' if source == 'invoices' else 'REF'}-{period}"


def build_sources(spec: dict, truth: list[Doc]):
    cid, cust = spec["case_id"], spec["customer_id"]
    delivery = {(d["source"], d["period"]): d for d in defects(spec, "delivery")}
    inv, ref, log, withheld = [], [], [], []
    for p in spec["truth"]:
        start, end = month_bounds(p)
        for source, doc_type in (("invoices", "INV"), ("refunds", "CRN")):
            bid = batch_id(source, p)
            docs = [x for x in truth if x.period == p and x.doc_type == doc_type]
            d = delivery.get((source, p))
            status, covers_to = "received", end
            if d and d["kind"] == "missing_batch":
                status = "missing"
            elif d and d["kind"] == "partial_batch":
                status, covers_to = "partial", date.fromisoformat(d["covers_to"])
            kept = [] if status == "missing" else [x for x in docs if x.doc_date <= covers_to]
            withheld += [x for x in docs if x not in kept]
            for x in kept:
                tax = (x.amount * TAX_RATE).quantize(CENT)
                if doc_type == "INV":
                    inv.append((cid, x.doc_id, cust, x.doc_date, x.amount, tax, bid))
                else:
                    ref.append((cid, x.doc_id, x.original_invoice_id, cust, x.doc_date, x.amount, tax, bid))
            if status == "missing":
                log.append((cid, bid, source, p, status, None, None, None))
            else:
                log.append((cid, bid, source, p, status, len(kept), start, covers_to))
    return inv, ref, log, withheld


def doc_json(x: Doc) -> dict:
    return {"doc_id": x.doc_id, "doc_type": x.doc_type, "doc_date": x.doc_date.isoformat(),
            "period": x.period, "amount_pre_tax": str(x.amount)}


def build_answer_key(spec: dict, truth: list[Doc], withheld: list[Doc]) -> tuple:
    """Designer's truth plus the analyst-correct decision, from the spec and hand rules only."""
    true_net = {}
    for p in spec["truth"]:
        true_net[p] = str(sum((x.amount if x.doc_type == "INV" else -x.amount
                               for x in truth if x.period == p), Decimal("0")))
    omitted = [doc_json(x) for x in truth
               if any(d["kind"] == "omit" and d["doc_id"] == x.doc_id for d in defects(spec, "report"))]
    decision = analyst_decision(spec)
    expected = spec.get("expected_decision")
    if expected is not None and expected != decision:
        raise AssertionError(f"{spec['case_id']}: hand rule says {decision}, spec says {expected}")
    return (spec["case_id"], decision, json.dumps(true_net), json.dumps(spec.get("defects", [])),
            spec.get("designer_note", ""),
            json.dumps({"missing_from_delivery": [doc_json(x) for x in withheld],
                        "omitted_from_report": omitted}))


def build(specs: list[dict], db_path: Path, key_path: Path) -> None:
    for p in (db_path, key_path):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.unlink(missing_ok=True)
    con = duckdb.connect(str(db_path))
    con.execute((ROOT / "schema.sql").read_text())
    kcon = duckdb.connect(str(key_path))
    kcon.execute((ROOT / "answer_key_schema.sql").read_text())
    for spec in specs:
        cid = spec["case_id"]
        truth = build_truth(spec)                                    # 1
        close_rows, close_meta = build_close(spec, truth)            # 3 (2 needs withheld, written below)
        schedule, summary = build_report(spec, truth)                # 4
        inv, ref, log, withheld = build_sources(spec, truth)         # 5
        key = build_answer_key(spec, truth, withheld)                # 2 (inputs: spec + truth only)
        con.executemany("INSERT INTO closing_export VALUES (?,?,?,?,?,?)", close_rows)
        con.executemany("INSERT INTO closing_meta VALUES (?,?,?,?)", close_meta)
        con.executemany("INSERT INTO report_schedule VALUES (?,?,?,?,?,?,?)", schedule)
        con.executemany("INSERT INTO report_summary VALUES (?,?,?,?,?)", summary)
        if inv:
            con.executemany("INSERT INTO src_invoices VALUES (?,?,?,?,?,?,?)", inv)
        if ref:
            con.executemany("INSERT INTO src_refunds VALUES (?,?,?,?,?,?,?,?)", ref)
        con.executemany("INSERT INTO batch_log VALUES (?,?,?,?,?,?,?,?)", log)
        for s in spec.get("signals", []):
            con.execute("INSERT INTO case_signals VALUES (?,?)", [cid, s])
        kcon.execute("INSERT INTO answer_key VALUES (?,?,?,?,?,?)", list(key))
    con.close()
    kcon.close()
