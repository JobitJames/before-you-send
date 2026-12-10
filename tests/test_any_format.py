"""Upload your files: any format, loose names and columns, tables inside PDFs and Word files, no AI."""
import io
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).parent))

from sim.extract import DocResult, assemble  # noqa: E402
from sim.review import run_review  # noqa: E402
from sim.reviewers.fixed import FixedChecklist  # noqa: E402
from sim.upload import (UPLOAD_CASE, UploadError, column_map, find_sources, guess_table, parse,  # noqa: E402
                        template_frames, to_duckdb, to_template_frame)
import synthetic as syn  # noqa: E402


def pdf_table(frame: pd.DataFrame, title="Month-end close export") -> bytes:
    """A text PDF holding one ruled table that runs over several pages (header repeated)."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Table, TableStyle
    buf = io.BytesIO()
    rows = [list(frame.columns)] + frame.astype(str).values.tolist()
    t = Table(rows, repeatRows=1)
    t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.black)]))
    SimpleDocTemplate(buf, pagesize=letter).build([Paragraph(title, getSampleStyleSheet()["Title"]), t])
    return buf.getvalue()


def docx_table(frame: pd.DataFrame) -> bytes:
    import docx
    d = docx.Document()
    d.add_paragraph("Credit note register")
    t = d.add_table(rows=1, cols=len(frame.columns))
    for c, h in zip(t.rows[0].cells, frame.columns):
        c.text = str(h)
    for rec in frame.astype(str).values.tolist():
        cells = t.add_row().cells
        for c, v in zip(cells, rec):
            c.text = v
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


PROSE = ["Monthly sales commentary", "Sales were strong this month across all regions.",
         "Our largest customer placed two large orders in the second half."]


def month_end_style_files(con, case_id="A"):
    """Report A spread over files named and laid out like a real month-end folder."""
    f = template_frames(con, case_id)
    wb = io.BytesIO()
    with pd.ExcelWriter(wb, engine="openpyxl") as xw:
        f["report_summary"].to_excel(xw, sheet_name="Headline", index=False)
        f["report_schedule"].rename(columns={"doc_id": "Document No", "amount_pre_tax": "Amount"}) \
            .to_excel(xw, sheet_name="Report invoice schedule", index=False)
    inv = f["src_invoices"].rename(columns={"invoice_id": "Invoice No", "invoice_date": "Date",
                                            "amount_pre_tax": "Net amount", "tax": "HST"})
    crn = f["src_refunds"].rename(columns={"credit_id": "Credit note no", "credit_date": "Date",
                                           "amount_pre_tax": "Amount"}).fillna("")
    return [
        ("01_monthly_report.pdf", syn.text_pdf(PROSE)),                  # prose only: needs Claude
        ("02_report_invoice_schedule.xlsx", wb.getvalue()),
        ("03_source_invoice_register.csv", inv.to_csv(index=False).encode()),
        ("04_index_close.pdf", pdf_table(f["closing_export"])),
        ("05_credit_note_register.docx", docx_table(crn)),
        ("06_close_coverage.csv", f["closing_meta"].to_csv(index=False).encode()),
        ("scan.jpg", syn.photo_png()),
    ]


@pytest.mark.parametrize("name,want", [
    ("Report invoice schedule", "report_schedule"), ("03_source_invoice_register.csv", "src_invoices"),
    ("05_credit_note_register.pdf", "src_refunds"), ("04_index_close.docx", "closing_export"),
    ("Month-end close coverage", "closing_meta"), ("Headline", "report_summary"), ("credit notes", "src_refunds"),
    ("delivery log", "batch_log"), ("src_invoices_june", "src_invoices"), ("Report schedule", "report_schedule"),
])
def test_loose_names(name, want):
    assert guess_table(name)[0] == want


def test_columns_decide_when_the_name_says_nothing():
    assert guess_table("Sheet1", ["period", "scope", "cutoff_date"]) == ("closing_meta", "its columns")
    assert guess_table("Sheet1", ["foo", "bar"]) == (None, "")


def test_column_aliases():
    m = column_map("src_invoices", ["Invoice No", "Date", "Net amount", "HST"])
    assert m == {"invoice_id": "Invoice No", "invoice_date": "Date", "amount_pre_tax": "Net amount", "tax": "HST"}


def test_real_folder_is_matched_and_leftovers_listed(con):
    sources, problems, leftovers = find_sources(month_end_style_files(con))
    got = {s.key: s.table for s in sources}
    assert got["02_report_invoice_schedule.xlsx › Headline"] == "report_summary"
    assert got["02_report_invoice_schedule.xlsx › Report invoice schedule"] == "report_schedule"
    assert got["03_source_invoice_register.csv"] == "src_invoices"
    assert got["05_credit_note_register.docx › table 1"] == "src_refunds"
    assert got["06_close_coverage.csv"] == "closing_meta"
    close = [s for s in sources if s.file == "04_index_close.pdf"]
    assert len(close) == 1 and close[0].table == "closing_export"       # pages joined into one table
    assert len(close[0].frame) == 57
    assert {lf.name for lf in leftovers} == {"01_monthly_report.pdf", "scan.jpg"} and problems == []


def test_real_folder_reaches_the_same_verdict_without_ai(con, monkeypatch):
    import anthropic
    monkeypatch.setattr(anthropic, "Anthropic", lambda *a, **k: (_ for _ in ()).throw(AssertionError("AI called")))
    files = [f for f in month_end_style_files(con) if f[0] not in ("01_monthly_report.pdf", "scan.jpg")]
    up = parse(files)
    assert run_review(to_duckdb(up), UPLOAD_CASE, FixedChecklist()).decision.outcome == "Publish"


def test_leftovers_block_parse_with_a_pointer_to_claude(con):
    with pytest.raises(UploadError) as e:
        parse(month_end_style_files(con))
    assert any("01_monthly_report.pdf could not be read without AI" in p and "Read documents with Claude" in p
               for p in e.value.problems)


def test_overrides_skip_and_remap(con):
    files = [f for f in month_end_style_files(con) if f[0] not in ("01_monthly_report.pdf", "scan.jpg")]
    up = parse(files, {"06_close_coverage.csv": None})          # skipped: worked out from the close instead
    assert any("No close coverage table" in n for n in up.notes)
    assert {r["scope"] for r in up.tables["closing_meta"]} == {"full"}
    with pytest.raises(UploadError) as e:      # invoices pointed at the refunds table: their rows don't fit
        parse(files, {"03_source_invoice_register.csv": "src_refunds"})
    assert any("(src_refunds)" in p and "credit_id is blank" in p for p in e.value.problems)


def test_old_formats_get_clear_messages():
    _, problems, _ = find_sources([("a.xls", b""), ("b.doc", b""), ("c.zip", b"")])
    assert any("old .xls" in p for p in problems) and any("old Word .doc" in p for p in problems)
    assert any("can't be read" in p for p in problems)


def test_bad_rows_in_a_pdf_table_name_the_table_and_row(con):
    f = template_frames(con, "A")
    f["closing_export"].loc[2, "amount_pre_tax"] = "12.345"
    files = [(n, b) for n, b in month_end_style_files(con) if n not in ("01_monthly_report.pdf", "scan.jpg", "04_index_close.pdf")]
    files.append(("04_index_close.pdf", pdf_table(f["closing_export"])))
    with pytest.raises(UploadError) as e:
        parse(files)
    assert any("closing_export" in p and "row 4" in p and "12.345" in p for p in e.value.problems)


def test_local_tables_are_kept_when_claude_reads_the_rest(con):
    """Handoff: tables read without AI win; Claude's rows fill only what is missing."""
    sys.path.insert(0, str(Path(__file__).parent))
    from test_extract import docs_from_case
    sources, _, _ = find_sources(month_end_style_files(con))
    local = {s.table: to_template_frame(s.table, s.frame) for s in sources if s.table}
    claude_only_report = [d for d in docs_from_case(con, "A") if d.role == "sales_report"]
    frames, warn = assemble(claude_only_report, local)
    assert len(frames["closing_export"]) == 57 and any("kept the" in w for w in warn)
    up = parse([(f"{t}.csv", fr.to_csv(index=False).encode()) for t, fr in frames.items()])
    assert run_review(to_duckdb(up), UPLOAD_CASE, FixedChecklist()).decision.outcome == "Publish"


def test_missing_package_named_with_install_command(monkeypatch):
    import builtins
    from sim.upload import find_sources
    real = builtins.__import__
    files = [("close.pdf", syn.text_pdf()), ("crn.docx", syn.word_doc())]

    def fake(name, *a, **k):
        if name in ("pdfplumber", "docx"):
            raise ModuleNotFoundError(f"No module named '{name}'", name=name)
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", fake)
    _, problems, _ = find_sources(files)
    assert any('"pdfplumber" is not installed' in p and "pip install -r requirements.txt" in p for p in problems)
    assert any('"python-docx" is not installed' in p for p in problems)
    assert not any("ModuleNotFoundError" in p for p in problems)



# ---------------------------------------------------------------- files laid out like a real month-end folder
from reportlab.lib.pagesizes import letter  # noqa: E402
from reportlab.pdfgen import canvas  # noqa: E402


def borderless_pdf(header, rows, title="Credit note register") -> bytes:
    """Columns placed by position with no lines at all, like most exported registers."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    c.setFont("Helvetica", 9)
    c.drawString(40, 750, title)
    xs = [40 + 95 * k for k in range(len(header))]
    y = 720
    for row in [header] + rows:
        for x, v in zip(xs, row):
            c.drawString(x, y, str(v))
        y -= 14
    c.save()
    return buf.getvalue()


def real_layout_files(con, case_id="A", credit_pdf="borderless"):
    f = template_frames(con, case_id)
    inv_src = f["src_invoices"]
    sched = f["report_schedule"]
    def as_register(frame, id_col, date_col, period_col=None):
        out = pd.DataFrame({
            "Period": frame[period_col] if period_col else frame[date_col].str[:7],
            "Invoice date": frame[date_col], "Invoice ID": frame[id_col],
            "Customer ID": "C-1047", "Amount before tax (CAD)": frame["amount_pre_tax"]})
        return out
    sched_inv = sched[sched.doc_type == "INV"]
    sched_crn = sched[sched.doc_type == "CRN"]
    wb = io.BytesIO()
    with pd.ExcelWriter(wb, engine="openpyxl") as xw:
        as_register(sched_inv, "doc_id", "doc_date", "period").to_excel(xw, sheet_name="Report invoice schedule", index=False)
    # the monthly report: headline lines, then its credit note lines as plain text
    rs = f["report_summary"]
    lines = ["Riverfront Supply Co. Monthly sales report", "Customer: Huron Line Hardware (C-1047)"]
    lines += [f"Net sales {pd.Period(p).strftime('%B %Y')}: {float(v):,.2f}" for p, v in zip(rs.period, rs.reported_net_sales)]
    lines += ["Credit notes in this report"]
    lines += [f"{r.doc_id}   {r.doc_date}   {r.period}   {float(r.amount_pre_tax):,.2f}" for r in sched_crn.itertuples()]
    report_pdf = syn.text_pdf(lines)
    # independent close: monthly totals only, in a Word table
    ce = f["closing_export"].copy()
    ce["amt"] = ce.amount_pre_tax.astype(float)
    tot = []
    for p, g in ce.groupby("period"):
        gi, cn = g[g.doc_type == "INV"].amt.sum(), g[g.doc_type == "CRN"].amt.sum()
        tot.append([p, f"{gi:,.2f}", f"{cn:,.2f}", f"{gi - cn:,.2f}"])
    close_docx = docx_table(pd.DataFrame(tot, columns=["Period", "Gross invoices", "Credit notes", "Net sales"]))
    refunds = f["src_refunds"]
    header = ["Credit note no", "Original invoice", "Date", "Amount (CAD)"]
    rows = [[r.credit_id, r.original_invoice_id, r.credit_date, f"{float(r.amount_pre_tax):,.2f}"] for r in refunds.itertuples()]
    if credit_pdf == "borderless":
        crn_pdf = borderless_pdf(header, rows)
    else:
        crn_pdf = syn.text_pdf(["Credit note register"] + [" ".join(map(str, r)) for r in rows])
    return [
        ("01_monthly_sales_report.pdf", report_pdf),
        ("02_report_invoice_schedule.xlsx", wb.getvalue()),
        ("03_source_invoice_register.csv", as_register(inv_src, "invoice_id", "invoice_date").to_csv(index=False).encode()),
        ("04_independent_month_end_close.docx", close_docx),
        ("05_credit_note_register.pdf", crn_pdf),
    ]


@pytest.mark.parametrize("credit_pdf", ["borderless", "plain"])
def test_real_layout_shaped_folder_is_read_without_ai(con, credit_pdf):
    sources, problems, leftovers = find_sources(real_layout_files(con, credit_pdf=credit_pdf))
    assert problems == [] and leftovers == []
    got = {s.key: s.table for s in sources}
    assert got["01_monthly_sales_report.pdf › headline figures"] == "report_summary"
    assert got["02_report_invoice_schedule.xlsx › Report invoice schedule"] == "report_schedule"
    assert got["03_source_invoice_register.csv"] == "src_invoices"
    assert got["04_independent_month_end_close.docx › table 1"] == "closing_totals"
    crn = [s for s in sources if s.file == "05_credit_note_register.pdf"]
    assert len(crn) == 1 and crn[0].table == "src_refunds"


def test_real_layout_columns_and_doc_type_from_the_id():
    m = column_map("report_schedule", ["Period", "Invoice date", "Invoice ID", "Customer ID", "Amount before tax (CAD)"])
    assert m == {"period": "Period", "doc_id": "Invoice ID", "doc_date": "Invoice date",
                 "amount_pre_tax": "Amount before tax (CAD)"}
    from sim.upload import doc_type_of
    assert doc_type_of("INV-5001") == "INV" and doc_type_of("CRN-0917") == "CRN"
    assert doc_type_of("5001", "Invoice ID") == "INV" and doc_type_of("17", "Credit note no") == "CRN"


def test_real_layout_shaped_folder_reviews_to_need_evidence(con):
    """A totals-only close can check the headline but cannot match documents, so the best answer is
    Needs more evidence, never a blocked page. The report's credit note lines (PDF) join its invoice
    schedule (Excel)."""
    up = parse(real_layout_files(con))
    assert any(n.startswith("Report schedule (report_schedule) combines") for n in up.notes)
    assert any("monthly totals only" in n for n in up.notes)
    sched = up.tables["report_schedule"]
    assert {r["doc_type"] for r in sched} == {"INV", "CRN"}
    assert up.tables["report_summary"][0]["customer_name"] == "Huron Line Hardware"
    d = run_review(to_duckdb(up), UPLOAD_CASE, FixedChecklist()).decision
    assert d.outcome == "Need evidence"
    assert "monthly totals only" in d.headline


@pytest.mark.parametrize("case_id", ["B", "CENT", "MIXED"])
def test_totals_close_still_lets_the_checks_find_a_wrong_report(con, case_id):
    from sim.checks.registry import run_check
    c = to_duckdb(parse(real_layout_files(con, case_id)))
    assert any(run_check(c, k, UPLOAD_CASE).status == "fail" for k in ("C2", "C3", "C5"))


def test_column_choices_override_the_guess(con):
    files = real_layout_files(con)
    with pytest.raises(UploadError) as e:      # drop the amount column: the table names what is missing
        parse(files, columns={"03_source_invoice_register.csv": {"amount_pre_tax": None}})
    assert any("(src_invoices) is missing column amount_pre_tax" in p and "Amount before tax (CAD)" in p
               for p in e.value.problems)
    up = parse(files, columns={"03_source_invoice_register.csv": {"customer_id": "Customer ID"}})
    assert up.tables["src_invoices"][0]["customer_id"] == "C-1047"



@pytest.mark.parametrize("case_id,want", [("A", "Need evidence"), ("B", "Hold"), ("CENT", "Hold"), ("MIXED", "Hold")])
def test_uploads_run_all_five_so_a_totals_close_never_hides_a_defect(con, case_id, want):
    from sim.review import run_all_checks
    run = run_all_checks(to_duckdb(parse(real_layout_files(con, case_id))), UPLOAD_CASE)
    assert [s.check_id for s in run.steps] == ["C1", "C2", "C3", "C4", "C5"]
    assert run.decision.outcome == want


@pytest.mark.parametrize("case_id", ["A", "B", "C", "CENT", "MONTH", "SUBST", "PARTIAL"])
def test_run_all_checks_agrees_with_the_answer_key_on_template_uploads(con, case_id):
    from conftest import EXPECTED
    from sim.review import run_all_checks
    f = template_frames(con, case_id)
    files = [(f"{t}.csv", fr.to_csv(index=False).encode()) for t, fr in f.items()]
    assert run_all_checks(to_duckdb(parse(files)), UPLOAD_CASE).decision.outcome == EXPECTED[case_id]


# ---------------------------------------------------------------- sample month-end files (fictional test data)
SAMPLE_FILES = Path(__file__).resolve().parent / "fixtures" / "sample_files"


def sample_files():
    return [(p.name, p.read_bytes()) for p in sorted(SAMPLE_FILES.iterdir())]


@pytest.mark.parametrize("v,want", [("May 2026", "2026-05"), ("June 2026", "2026-06"), ("Jun-26", "2026-06"),
                                    ("05/2026", "2026-05"), ("2026/5", "2026-05"), ("Sept 2026", "2026-09"),
                                    ("2026-06", "2026-06"), ("2026 Jun", "2026-06")])
def test_month_formats(v, want):
    from sim.upload import _period
    assert _period(v) == want


def test_sample_files_match_without_ai():
    sources, problems, leftovers = find_sources(sample_files())
    assert problems == [] and leftovers == []
    assert {s.file: s.table for s in sources} == {
        "01_monthly_sales_report.pdf": "report_summary", "02_report_invoice_schedule.xlsx": "report_schedule",
        "03_source_invoice_register.csv": "src_invoices", "04_independent_month_end_close.docx": "closing_totals",
        "05_credit_note_register.pdf": "src_refunds"}


def test_sample_files_verdict(monkeypatch):
    import anthropic
    from sim.review import run_all_checks
    monkeypatch.setattr(anthropic, "Anthropic", lambda *a, **k: (_ for _ in ()).throw(AssertionError("AI called")))
    up = parse(sample_files())
    assert [(r["period"], str(r["reported_net_sales"])) for r in up.tables["report_summary"]] == \
        [("2026-05", "100000.00"), ("2026-06", "120000.00")]
    assert [r["period"] for r in up.tables["closing_totals"]] == ["2026-05", "2026-06"]
    assert len(up.tables["src_refunds"]) == 3 and all(r["credit_id"].startswith("CN-") for r in up.tables["src_refunds"])
    run = run_all_checks(to_duckdb(up), UPLOAD_CASE)
    status = {s.check_id: s.result.status for s in run.steps}
    assert status == {"C1": "pass", "C2": "pass", "C3": "pass", "C4": "unavailable", "C5": "pass"}
    assert run.decision.outcome == "Need evidence"
    assert "all customers" in run.decision.next_action and "ALL" not in run.decision.next_action


# ---------------------------------------------------------------- test packs A, B and C with a line-by-line close
PACKS = Path(__file__).resolve().parent / "fixtures" / "packs"


@pytest.mark.parametrize("case_id,with_report_credits,want", [
    ("A", True, "Publish"), ("B", True, "Hold"),
    ("A", False, "Hold"),      # the schedule lists invoices only, so the close's 3 credit notes show as omitted
])
def test_test_packs_with_close_export(case_id, with_report_credits, want):
    from sim.review import run_all_checks
    files = [(p.name, p.read_bytes()) for p in sorted((PACKS / f"Case_{case_id}").iterdir())
             if with_report_credits or not p.name.startswith("07_")]
    sources, problems, leftovers = find_sources(files)
    assert problems == [] and leftovers == []
    tables = {s.file: s.table for s in sources}
    assert tables["06_month_end_close_export.csv"] == "closing_export"
    run = run_all_checks(to_duckdb(parse(files)), UPLOAD_CASE)
    assert run.decision.outcome == want
    if case_id == "B":
        ids = {d.doc_id for s in run.steps for d in s.result.defects}
        assert ids == {"INV-2041", "INV-2088"}


def _pack(case_id, leave_out=()):
    return [(p.name, p.read_bytes()) for p in sorted((PACKS / f"Case_{case_id}").iterdir()) if p.name not in leave_out]


def test_case_c_needs_more_evidence_and_asks_for_the_june_refund_register():
    from sim.review import run_all_checks
    files = _pack("C")
    sources, problems, leftovers = find_sources(files)
    assert problems == [] and leftovers == []
    assert {s.file: s.table for s in sources}["04_independent_month_end_close.docx"] == "closing_totals"
    up = parse(files)
    assert [r["period"] for r in up.tables["closing_totals"]] == ["2026-05"]      # June left out, not zeroed
    assert {r["period"]: r["scope"] for r in up.tables["closing_meta"]} == {"2026-05": "full", "2026-06": "invoices"}
    run = run_all_checks(to_duckdb(up), UPLOAD_CASE)
    status = {s.check_id: s.result.status for s in run.steps}
    assert status == {"C1": "unavailable", "C2": "unavailable", "C3": "unavailable", "C4": "pass", "C5": "pass"}
    assert run.decision.outcome == "Need evidence"
    assert "June refund register" in run.decision.next_action


@pytest.mark.parametrize("leave_out", [("09_delivery_log.csv",), ("08_close_coverage.csv", "09_delivery_log.csv")])
def test_case_c_without_the_optional_tables_still_never_treats_june_refunds_as_zero(leave_out):
    from sim.review import run_all_checks
    up = parse(_pack("C", leave_out))
    assert any("treated as missing, not as zero" in n for n in up.notes)
    run = run_all_checks(to_duckdb(up), UPLOAD_CASE)
    assert run.decision.outcome == "Need evidence"
    assert "June refund register" in run.decision.next_action
