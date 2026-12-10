"""Document extraction: file preparation, the Claude call (with a stand-in client), and table assembly."""
import io
from types import SimpleNamespace

import pandas as pd
import pytest

from sim.extract import Extracted, Line, MonthTotal, DocResult, assemble, frames_to_files
from sim.review import run_review
from sim.reviewers.fixed import FixedChecklist
from sim.upload import UPLOAD_CASE, UploadError, parse, to_duckdb


class FakeClient:
    """Answers beta.messages.parse with a canned Extracted, and records what was sent."""

    def __init__(self, out=None, stop_reason="end_turn", exc=None):
        self.out, self.stop_reason, self.exc, self.calls = out, stop_reason, exc, []
        self.beta = SimpleNamespace(messages=SimpleNamespace(parse=self._parse))

    def _parse(self, **kw):
        self.calls.append(kw)
        if self.exc:
            raise self.exc
        return SimpleNamespace(parsed_output=self.out, stop_reason=self.stop_reason)


def docs_from_case(con, case_id):
    """What a perfect read of a demo case's documents would return."""
    q = lambda sql: con.execute(sql, [case_id]).fetchall()  # noqa: E731
    cust_id, cust_name = q("SELECT customer_id, customer_name FROM report_summary WHERE case_id = ? LIMIT 1")[0]
    report = Extracted(kind="sales_report", customer_id=cust_id, customer_name=cust_name,
                       month_totals=[MonthTotal(period=p, reported_net_sales=f"{v:.2f}") for p, v in
                                     q("SELECT period, reported_net_sales FROM report_summary WHERE case_id = ? ORDER BY period")],
                       lines=[Line(doc_id=d, doc_type=t, doc_date=str(dt), period=p, amount_pre_tax=f"{a:.2f}") for d, t, dt, p, a in
                              q("SELECT doc_id, doc_type, doc_date, period, amount_pre_tax FROM report_schedule WHERE case_id = ? ORDER BY line_no")])
    inv = Extracted(kind="invoices", lines=[Line(doc_id=d, doc_type="INV", doc_date=str(dt), amount_pre_tax=f"{a:.2f}") for d, dt, a in
                                            q("SELECT invoice_id, invoice_date, amount_pre_tax FROM src_invoices WHERE case_id = ?")])
    crn = Extracted(kind="credit_notes", lines=[Line(doc_id=d, doc_type="CRN", doc_date=str(dt), amount_pre_tax=f"{a:.2f}",
                                                     original_invoice_id=o) for d, o, dt, a in
                                                q("SELECT credit_id, original_invoice_id, credit_date, amount_pre_tax FROM src_refunds WHERE case_id = ?")])
    close = Extracted(kind="month_end_close", lines=[Line(doc_id=d, doc_type=t, doc_date=str(dt), period=p, amount_pre_tax=f"{a:.2f}")
                                                     for d, t, dt, p, a in
                                                     q("SELECT doc_id, doc_type, doc_date, period, amount_pre_tax FROM closing_export WHERE case_id = ?")])
    return [DocResult("report.pdf", "sales_report", report), DocResult("invoices.pdf", "invoices", inv),
            DocResult("credits.pdf", "credit_notes", crn), DocResult("ledger.xlsx", "month_end_close", close)]


@pytest.mark.parametrize("case_id,want", [("A", "Publish"), ("B", "Hold"), ("CENT", "Hold"), ("MONTH", "Hold")])
def test_extracted_documents_reach_the_same_decision(con, case_id, want):
    frames, _ = assemble(docs_from_case(con, case_id))
    up = parse(frames_to_files(frames))
    assert run_review(to_duckdb(up), UPLOAD_CASE, FixedChecklist()).decision.outcome == want


def test_close_without_credit_notes_is_invoices_only_and_warned(con):
    docs = docs_from_case(con, "C")   # Report C's close covers invoices only and the June refund file is missing
    frames, warn = assemble(docs)
    scope = frames["closing_meta"].set_index("period")["scope"]
    assert scope["2026-05"] == "full" and scope["2026-06"] == "invoices"
    assert any("invoices only" in w for w in warn)


def test_missing_documents_are_warned():
    frames, warn = assemble([DocResult("x.pdf", "sales_report", Extracted(kind="sales_report"))])
    assert any("No month-end close" in w for w in warn) and any("No invoices or credit notes" in w for w in warn)
    with pytest.raises(UploadError):
        parse(frames_to_files(frames))


def test_bad_edit_is_caught_by_validation(con):
    frames, _ = assemble(docs_from_case(con, "A"))
    frames["report_schedule"].loc[0, "amount_pre_tax"] = "five thousand"
    with pytest.raises(UploadError) as e:
        parse(frames_to_files(frames))
    assert any("five thousand" in p for p in e.value.problems)


def test_missing_refund_file_is_need_evidence_not_hold(con):
    docs = docs_from_case(con, "C")
    frames, warn = assemble(docs)
    log = frames["batch_log"].set_index(["source", "period"])["status"]
    assert log[("refunds", "2026-06")] == "missing" and log[("refunds", "2026-05")] == "received"
    assert any("marked missing" in w for w in warn)
    up = parse(frames_to_files(frames))
    assert run_review(to_duckdb(up), UPLOAD_CASE, FixedChecklist()).decision.outcome == "Need evidence"
