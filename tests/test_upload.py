"""Upload parsing: templates round-trip to the same decisions, and bad files give clear errors."""
import io
from decimal import Decimal

import pandas as pd
import pytest

from sim.review import run_review
from sim.reviewers.fixed import FixedChecklist
from sim.upload import (UPLOAD_CASE, UploadError, parse, read_files, template_frames, template_xlsx,
                        template_zip, to_duckdb)


def csvs(frames):
    return [(f"{t}.csv", f.to_csv(index=False).encode()) for t, f in frames.items()]


@pytest.fixture()
def frames_a(con):
    return template_frames(con, "A")


def errors(files):
    with pytest.raises(UploadError) as e:
        parse(files)
    return e.value.problems


@pytest.mark.parametrize("case_id", ["A", "B", "C", "CENT", "MONTH", "SUBST", "PARTIAL"])
@pytest.mark.parametrize("fmt", ["xlsx", "csv"])
def test_template_round_trip_gives_same_decision(con, case_id, fmt):
    frames = template_frames(con, case_id)
    files = [("report.xlsx", template_xlsx(frames))] if fmt == "xlsx" else csvs(frames)
    up = to_duckdb(parse(files))
    got = run_review(up, UPLOAD_CASE, FixedChecklist())
    want = run_review(con, case_id, FixedChecklist())
    assert got.decision.outcome == want.decision.outcome
    assert [s.result.status for s in got.steps] == [s.result.status for s in want.steps]


def test_template_zip_has_every_table(frames_a):
    import zipfile
    names = zipfile.ZipFile(io.BytesIO(template_zip(frames_a))).namelist()
    assert "report_schedule.csv" in names and "README.txt" in names


def test_missing_required_table_is_named(frames_a):
    files = [f for f in csvs(frames_a) if not f[0].startswith("report_schedule")]
    assert any("Report schedule (report_schedule)" in p for p in errors(files))


@pytest.mark.parametrize("drop,want", [
    (("closing_export", "closing_meta"), "Need evidence"),          # no close: documents cannot be matched
    (("src_refunds",), "Publish"),                                  # a full close stands in for the refund file
    (("src_refunds", "closing_export", "closing_meta"), "Need evidence"),
    (("src_invoices", "closing_export", "closing_meta"), "Need evidence"),
])
def test_missing_evidence_tables_are_worked_out_not_errors(frames_a, drop, want):
    frames_a.pop("batch_log")
    files = [f for f in csvs(frames_a) if not f[0].startswith(drop)]
    up = parse(files)
    con = to_duckdb(up)
    assert run_review(con, UPLOAD_CASE, FixedChecklist()).decision.outcome == want


def test_missing_column_lists_what_was_found(frames_a):
    frames_a["report_schedule"] = frames_a["report_schedule"].drop(columns=["amount_pre_tax"])
    probs = errors(csvs(frames_a))
    assert any("missing column amount_pre_tax" in p and "Columns found" in p for p in probs)


def test_bad_cells_report_row_and_expected_format(frames_a):
    s = frames_a["report_schedule"]
    s.loc[0, "amount_pre_tax"] = "12.345"
    s.loc[1, "doc_date"] = "12/06/2026"
    s.loc[2, "doc_type"] = "XYZ"
    probs = errors(csvs(frames_a))
    assert any("row 2: amount_pre_tax is '12.345'" in p for p in probs)
    assert any("row 3: doc_date" in p and "ambiguous" in p for p in probs)
    assert any("row 4: doc_type" in p and "CRN, INV" in p for p in probs)


def test_amount_formats_accepted(frames_a):
    s = frames_a["report_schedule"]
    s.loc[0, "amount_pre_tax"] = "$" + f"{Decimal(s.loc[0, 'amount_pre_tax']):,.2f}"
    s.loc[1, "doc_type"] = "invoice"
    up = parse(csvs(frames_a))
    assert up.tables["report_schedule"][0]["amount_pre_tax"] == Decimal(frames_a["report_schedule"].loc[0, "amount_pre_tax"].replace("$", "").replace(",", ""))
    assert up.tables["report_schedule"][1]["doc_type"] == "INV"


def test_negative_credit_rejected(frames_a):
    s = frames_a["closing_export"]
    s.loc[s.doc_type == "CRN", "amount_pre_tax"] = "-100.00"
    assert any("negative amount_pre_tax" in p for p in errors(csvs(frames_a)))


def test_three_months_rejected(frames_a):
    s = frames_a["report_summary"]
    frames_a["report_summary"] = pd.concat([s, s.iloc[[0]].assign(period="2026-07")])
    assert any("covers 3 months" in p for p in errors(csvs(frames_a)))


def test_close_coverage_needed_for_each_month(frames_a):
    frames_a["closing_meta"] = frames_a["closing_meta"].iloc[[0]]
    assert any("closing_meta) needs a row for 2026-06" in p for p in errors(csvs(frames_a)))


def test_batch_log_optional_with_note(frames_a):
    frames_a.pop("batch_log")
    up = parse(csvs(frames_a))
    assert up.notes and "treated as received" in up.notes[0]
    con = to_duckdb(up)
    assert run_review(con, UPLOAD_CASE, FixedChecklist()).decision.outcome == "Publish"


def test_unknown_files_and_formats():
    probs = errors([("notes.csv", b"a,b\n1,2\n"), ("old.xls", b""), ("pic.png", b"")])
    assert any("Missing:" in p for p in probs)                 # notes.csv matched nothing, so tables are missing
    assert any(".xls" in p for p in probs)
    assert any("pic.png could not be read without AI" in p for p in probs)


def test_corrupt_workbook():
    assert any("could not be opened" in p for p in errors([("r.xlsx", b"not a zip")]))


def test_friendly_and_prefixed_file_names(frames_a):
    files = [(f"june_{t}.csv" if t != "report_schedule" else "Report schedule.csv", b)
             for (t, b) in [(n[:-4], b) for n, b in csvs(frames_a)]]
    assert set(read_files(files)) == set(frames_a)


def test_semicolon_csv(frames_a):
    files = [(n, frames_a[n[:-4]].to_csv(index=False, sep=";").encode()) for n, _ in csvs(frames_a)]
    parse(files)


def test_blank_trailing_rows_ignored(frames_a):
    s = frames_a["src_invoices"]
    frames_a["src_invoices"] = pd.concat([s, pd.DataFrame([[""] * len(s.columns)], columns=s.columns)])
    parse(csvs(frames_a))
