"""Load an analyst's own report and source files into the same tables the checks read.

Accepted input: one Excel workbook with one sheet per table, or one CSV per table
(the file name says which table it is, e.g. report_schedule.csv). Everything is read
as text and converted here, so a bad amount or date is reported with its sheet, row
and column instead of becoming a float or a silent NaN.
"""
from __future__ import annotations

import calendar
import io
import re
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

import duckdb
import pandas as pd

# import name -> pip package name, for the "missing package" message
PIP_NAMES = {"pdfplumber": "pdfplumber", "docx": "python-docx", "pypdf": "pypdf", "pypdfium2": "pypdfium2",
             "openpyxl": "openpyxl", "PIL": "pillow", "pytesseract": "pytesseract"}


def open_error(name: str, err: Exception, what: str = "") -> str:
    """A plain message for a file that failed to open. A missing package names itself and the install command."""
    if isinstance(err, ModuleNotFoundError):
        mod = (err.name or "").split(".")[0]
        pkg = PIP_NAMES.get(mod, mod or "a required package")
        return (f"{name} could not be read because the Python package \"{pkg}\" is not installed on this computer. "
                f"In the app folder run: pip install -r requirements.txt (or: pip install {pkg}), "
                "then restart the app.")
    return f"{name} could not be opened{what} ({type(err).__name__})."

SCHEMA = Path(__file__).resolve().parent / "schema.sql"
UPLOAD_CASE = "UPLOAD"
MAX_ERRORS = 25

# table -> list of (column, kind, required-or-optional, what it means)
TABLES: dict[str, dict] = {
    "report_summary": {
        "label": "Report headline", "required": False,
        "about": ("The headline net sales the report shows for each month. One or two months, one customer. "
                  "If left out, the schedule total for each month is used, and the page says so."),
        "columns": [
            ("customer_id", "text", False, "Customer code, the same on every row"),
            ("customer_name", "text", False, "Customer name"),
            ("period", "period", True, "Reporting month, YYYY-MM"),
            ("reported_net_sales", "amount", True, "Net sales the report shows for that month, before tax"),
        ]},
    "report_schedule": {
        "label": "Report schedule", "required": True,
        "about": "Every document the report counts, one line each, exactly as listed in the report.",
        "columns": [
            ("line_no", "integer", False, "Line number in the report (filled in if left blank)"),
            ("doc_id", "text", True, "Invoice or credit note number"),
            ("doc_type", "doctype", False, "INV or CRN. If left out, worked out from the ID (INV-, CRN-)"),
            ("doc_date", "date", True, "Document date, YYYY-MM-DD"),
            ("period", "period", False, "Month the report counts it in, YYYY-MM (from the date if left out)"),
            ("amount_pre_tax", "amount", True, "Amount before tax, positive for both types"),
        ]},
    "src_invoices": {
        "label": "Source invoices", "required": False,
        "about": ("The invoice file from the billing system. Headers only if there were none. If left out, "
                  "it is treated as missing, so the review can only say Needs more evidence."),
        "columns": [
            ("invoice_id", "text", True, "Invoice number"),
            ("customer_id", "text", False, "Customer code"),
            ("invoice_date", "date", True, "Invoice date, YYYY-MM-DD"),
            ("amount_pre_tax", "amount", True, "Amount before tax"),
            ("tax", "amount", False, "Tax amount"),
            ("batch_id", "text", False, "Delivery batch the row came in"),
        ]},
    "src_refunds": {
        "label": "Source refunds", "required": False,
        "about": ("The refund and credit note file. Headers only if there were none. If left out, it is "
                  "treated as missing (not as zero), so the review can only say Needs more evidence."),
        "columns": [
            ("credit_id", "text", True, "Credit note number"),
            ("original_invoice_id", "text", False, "Invoice it reverses"),
            ("customer_id", "text", False, "Customer code"),
            ("credit_date", "date", True, "Credit date, YYYY-MM-DD"),
            ("amount_pre_tax", "amount", True, "Amount before tax, positive"),
            ("tax", "amount", False, "Tax amount"),
            ("batch_id", "text", False, "Delivery batch the row came in"),
        ]},
    "closing_export": {
        "label": "Closing export", "required": False,
        "about": ("Document-level export from the month-end close (the ledger), used as the independent record. "
                  "If you only have monthly totals, use Close totals instead."),
        "columns": [
            ("doc_id", "text", True, "Invoice or credit note number"),
            ("doc_type", "doctype", False, "INV or CRN. If left out, worked out from the ID"),
            ("doc_date", "date", True, "Document date, YYYY-MM-DD"),
            ("period", "period", False, "Month the close posted it in, YYYY-MM (from the date if left out)"),
            ("amount_pre_tax", "amount", True, "Amount before tax, positive"),
        ]},
    "closing_totals": {
        "label": "Close totals", "required": False,
        "about": ("Monthly totals from the month-end close, when there is no document-level export. "
                  "The totals check can compare against it; documents cannot be matched, so the review "
                  "can at best say Needs more evidence."),
        "columns": [
            ("period", "period", True, "Month, YYYY-MM"),
            ("invoiced", "amount", False, "Gross invoices before tax"),
            ("credits", "amount", False, "Credit notes before tax, positive"),
            ("net_sales", "amount", True, "Net sales the close shows for the month"),
        ]},
    "closing_meta": {
        "label": "Close coverage", "required": False,
        "about": ("What the close covers for each report month. If left out, it is worked out from the close "
                  "that was uploaded (credit notes counted only if the close lists any), and the page says so."),
        "columns": [
            ("period", "period", True, "Month, YYYY-MM"),
            ("scope", "scope", True, "full (invoices and credits) or invoices (invoices only)"),
            ("cutoff_date", "date", True, "Last date the close covers, YYYY-MM-DD"),
        ]},
    "batch_log": {
        "label": "Delivery log", "required": False,
        "about": ("Which source files arrived. Optional: if left out, every month that has a source file "
                  "is treated as received in full, and the page says so."),
        "columns": [
            ("batch_id", "text", True, "Batch name"),
            ("source", "source", True, "invoices or refunds"),
            ("period", "period", True, "Month, YYYY-MM"),
            ("status", "status", True, "received, missing or partial"),
            ("record_count", "integer", False, "Rows in the batch"),
            ("covers_from", "date", False, "First date covered (blank if missing)"),
            ("covers_to", "date", False, "Last date covered (blank if missing)"),
        ]},
    "case_signals": {
        "label": "Pipeline notes", "required": False,
        "about": "Optional warnings from the data pipeline, one per row.",
        "columns": [("signal", "text", True, "The note")]},
}

ALLOWED = {"doctype": {"INV", "CRN"}, "scope": {"full", "invoices"},
           "source": {"invoices", "refunds"}, "status": {"received", "missing", "partial"}}
ALIASES = {"doctype": {"INVOICE": "INV", "CREDIT": "CRN", "CREDIT NOTE": "CRN", "REFUND": "CRN", "CN": "CRN"}}


class UploadError(Exception):
    """Raised with every problem found, so the analyst can fix the file in one pass."""

    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__("; ".join(problems))


@dataclass
class Upload:
    tables: dict[str, list[dict]]
    notes: list[str] = field(default_factory=list)


# ------------------------------------------------------------------ reading files
DOCUMENT_TYPES = (".pdf", ".docx", ".doc", ".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff")
GO_TO_DOCUMENTS = ("{name} is a document, not a structured file. This page only reads spreadsheets and CSVs, "
                   "with no AI. Use \"Read documents with Claude\" for PDFs, Word files and photos.")

# Words in a sheet or file name that point to a table, checked in this order (most specific first).
NAME_RULES: list[tuple[str, list[set[str]]]] = [
    ("closing_meta", [{"coverage"}, {"close", "meta"}, {"close", "scope"}, {"closing", "meta"}, {"cutoff"}]),
    ("batch_log", [{"batch"}, {"delivery"}, {"log"}]),
    ("case_signals", [{"signal"}, {"signals"}, {"pipeline"}]),
    ("report_summary", [{"summary"}, {"headline"}, {"report", "total"}, {"report", "totals"}]),
    ("report_schedule", [{"schedule"}, {"report", "lines"}, {"report", "detail"}, {"report", "listing"}]),
    ("closing_export", [{"close"}, {"closing"}, {"ledger"}, {"gl"}, {"month", "end"}, {"monthend"}]),
    ("src_refunds", [{"refund"}, {"refunds"}, {"credit"}, {"credits"}, {"crn"}, {"return"}, {"returns"}]),
    ("src_invoices", [{"invoice"}, {"invoices"}, {"billing"}, {"inv"}, {"sales", "register"}]),
    ("report_schedule", [{"report"}]),
]

# Common column headings mapped to the template's names (normalised: lower case, underscores).
COLUMN_ALIASES: dict[str, list[str]] = {
    "doc_id": ["document_id", "document_no", "document_number", "doc_no", "doc_number", "number", "reference", "ref",
               "invoice_id", "invoice_no", "invoice_number", "invoice", "credit_id", "credit_note_no",
               "credit_note_id", "credit_note_number", "credit_note", "document"],
    "invoice_id": ["invoice", "invoice_no", "invoice_number", "inv_no", "inv_number", "doc_id", "document_no",
                   "document_id", "document_number"],
    "credit_id": ["credit_note", "credit_note_no", "credit_note_number", "credit_note_id", "credit_no", "crn",
                  "crn_no", "crn_id", "refund_id", "refund_no", "doc_id", "document_no", "document_id"],
    "original_invoice_id": ["original_invoice", "original_invoice_no", "invoice_id", "invoice_no", "invoice",
                            "against_invoice", "applies_to", "related_invoice"],
    "doc_type": ["type", "document_type", "doctype"],
    "doc_date": ["date", "document_date", "posting_date", "invoice_date", "credit_date", "credit_note_date"],
    "invoice_date": ["date", "doc_date", "document_date", "posting_date"],
    "credit_date": ["date", "doc_date", "document_date", "refund_date", "credit_note_date", "posting_date"],
    "amount_pre_tax": ["amount", "net_amount", "amount_before_tax", "pre_tax_amount", "amount_pre_tax", "subtotal",
                       "net", "amount_ex_tax", "amount_excl_tax", "pre_tax", "before_tax", "value"],
    "tax": ["tax_amount", "hst", "gst", "vat", "sales_tax"],
    "period": ["month", "reporting_month", "report_month", "posting_period"],
    "reported_net_sales": ["net_sales", "reported_net", "net_sales_reported", "headline_net_sales", "net",
                           "net_sales_before_tax"],
    "net_sales": ["net", "net_sales_before_tax", "reported_net_sales", "close_net"],
    "invoiced": ["gross_invoices", "invoices", "gross_sales", "invoice_total", "total_invoices", "gross"],
    "credits": ["credit_notes", "credits", "refunds", "credit_note_total", "total_credits", "returns"],
    "customer_id": ["customer", "customer_no", "customer_number", "customer_code", "cust_id", "account"],
    "customer_name": ["customer", "name", "account_name"],
    "line_no": ["line", "line_number", "no", "row"],
    "cutoff_date": ["cutoff", "cut_off", "cut_off_date", "close_date", "covers_to"],
    "scope": ["close_scope", "coverage"],
    "batch_id": ["batch"],
    "status": ["batch_status"],
}


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.strip().lower()).strip("_")


CURRENCY = {"cad", "usd", "eur", "gbp", "aud", "nzd", "chf", "jpy"}


def _norm_col(name) -> str:
    """A heading in comparable form: "Amount before tax (CAD)" -> amount_before_tax, "Invoice #" -> invoice_no."""
    s = str(name).strip().lower().replace("#", " no ").replace("№", " no ")
    s = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", s)                  # units in brackets
    words = [w for w in re.split(r"[^a-z0-9]+", s) if w and w not in CURRENCY and w != "the"]
    words = ["no" if w in ("num", "nbr", "number") else w for w in words]
    return "_".join(words)


def _words(name: str) -> set[str]:
    return {w for w in _norm(name).split("_") if w and not w.isdigit()}


def column_map(table: str, columns) -> dict[str, str]:
    """Template column -> the uploaded column it was matched to. Exact names first, then common headings;
    an uploaded column is never used twice."""
    found: dict[str, object] = {}
    for c in columns:
        found.setdefault(_norm(str(c)), c)
        found.setdefault(_norm_col(c), c)
    out: dict[str, str] = {}
    used: set = set()
    for col, *_ in TABLES[table]["columns"]:
        if col in found and found[col] not in used:
            out[col] = found[col]
            used.add(found[col])
    for col, *_ in TABLES[table]["columns"]:
        if col in out:
            continue
        for alias in COLUMN_ALIASES.get(col, []):
            if alias in found and found[alias] not in used:
                out[col] = found[alias]
                used.add(found[alias])
                break
    return out


def _covers_required(table: str, columns) -> bool:
    got = column_map(table, columns)
    return all(c in got for c, _, req, _ in TABLES[table]["columns"] if req)


CLOSE_WORDS = [{"close"}, {"closing"}, {"ledger"}, {"gl"}, {"month", "end"}, {"monthend"}]


def _by_name(name: str) -> tuple[str | None, str]:
    n = _norm(Path(name).stem) if Path(name).suffix else _norm(name)
    if n in TABLES:
        return n, "name"
    for t, spec in TABLES.items():
        if n == _norm(spec["label"]):
            return t, "name"
    hits = [t for t in TABLES if t in n]                 # e.g. 03_src_invoices_june
    if hits:
        return max(hits, key=len), "name"
    words = _words(n)
    for t, rules in NAME_RULES:
        if any(r <= words for r in rules):
            return t, "words in the name"
    return None, ""


def guess_table(name: str, columns=()) -> tuple[str | None, str]:
    """(table, how it was matched) for a sheet or file name, using its columns when the name says nothing
    or when the columns clearly belong to a sibling table (a close with monthly totals, not documents)."""
    t, how = _by_name(name)
    cols = list(columns)
    if not cols:
        return t, how
    if t == "closing_export" and not _covers_required(t, cols) and _covers_required("closing_totals", cols):
        return "closing_totals", f"{how}, with monthly totals for columns"
    if t is not None and (how == "name" or _covers_required(t, cols)):
        return t, how
    fits = [x for x in TABLES if _covers_required(x, cols)]
    if set(fits) == {"report_summary", "closing_totals"}:     # (period, net sales): which one the name says
        words = _words(name)
        fits = ["closing_totals" if any(r <= words for r in CLOSE_WORDS) else "report_summary"]
    if len(fits) > 1 and "closing_totals" in fits and "report_summary" in fits:
        fits = [f for f in fits if f not in ("closing_totals", "report_summary")] or fits
    if len(fits) == 1:
        return fits[0], "its columns"
    if t is not None and fits and t in ("report_schedule", "report_summary"):
        pick = "report_summary" if "report_summary" in fits else ("report_schedule" if "report_schedule" in fits else None)
        if pick:
            return pick, "words in the name and its columns"
    return t, how


@dataclass
class Source:
    """One sheet or CSV file found in the upload."""
    key: str              # "file.xlsx › Sheet" or "file.csv"
    file: str
    sheet: str | None
    frame: pd.DataFrame
    table: str | None     # matched table, or None
    how: str = ""


def _frame_from_rows(rows: list[list]) -> pd.DataFrame | None:
    rows = [[("" if c is None else str(c).strip()) for c in r] for r in rows if r and any(c not in (None, "") for c in r)]
    if len(rows) < 2:
        return None
    header = rows[0]
    if sum(1 for h in header if h) < 2:
        return None
    width = len(header)
    body = [(r + [""] * width)[:width] for r in rows[1:]]
    return pd.DataFrame(body, columns=[h or f"column_{i + 1}" for i, h in enumerate(header)], dtype=str)


# ---- PDFs without ruled tables: aligned columns, then lines that look like records (no AI)
_AMOUNT = r"\(?-?\$?\s?\d{1,3}(?:,\d{3})*(?:\.\d{2})\)?|\(?-?\$?\s?\d+\.\d{2}\)?"
AMOUNT_RE = re.compile(rf"(?<![\w.-])(?:{_AMOUNT})(?![\w.])")
DOCID_RE = re.compile(r"\b(?!C-\d)[A-Z]{2,5}-?\d{3,}\b")
CUSTID_RE = re.compile(r"\bC-\d{3,}\b")
DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}/\d{1,2}/\d{4}\b|\b[A-Z][a-z]{2,8}\.? \d{1,2}, \d{4}\b")
MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m} | \
         {m.lower(): i for i, m in enumerate(calendar.month_abbr) if m} | {"sept": 9}
PERIOD_RE = re.compile(r"\b(\d{4})-(\d{2})\b(?!-\d)|\b([A-Z][a-z]{2,8})\.? (\d{4})\b")


def _period_in(text: str) -> str | None:
    for m in PERIOD_RE.finditer(text):
        if m.group(1):
            return f"{m.group(1)}-{m.group(2)}"
        mon = MONTHS.get(m.group(3).lower())
        if mon:
            return f"{m.group(4)}-{mon:02d}"
    return None


def _iso_date(tok: str) -> str:
    try:
        if "/" in tok:                                   # ambiguous day/month: keep as written, the check names it
            return tok
        if "-" in tok:
            return tok
        return datetime.strptime(tok.replace(".", ""), "%B %d, %Y").date().isoformat()
    except ValueError:
        try:
            return datetime.strptime(tok.replace(".", ""), "%b %d, %Y").date().isoformat()
        except ValueError:
            return tok


def _is_record(cells: list[str]) -> bool:
    text = " ".join(c for c in cells if c)
    return bool(AMOUNT_RE.search(text)) and bool(DOCID_RE.search(text) or DATE_RE.search(text) or _period_in(text))


def _records_frame(rows: list[list]) -> pd.DataFrame | None:
    """Rows from pdfplumber's text strategy: header = the row just above the first record."""
    rows = [[("" if c is None else str(c).strip()) for c in r] for r in rows]
    first = next((j for j, r in enumerate(rows) if _is_record(r)), None)
    if first is None or first == 0:
        return None
    header = rows[first - 1]
    if sum(1 for h in header if h) < 2 or AMOUNT_RE.search(" ".join(header)):
        return None
    body = [r for r in rows[first:] if _is_record(r) and not re.match(r"(?i)\s*(sub)?total", r[0] or "")]
    keep = [k for k, h in enumerate(header) if h or any(r[k] for r in body)]
    if not body:
        return None
    return pd.DataFrame([[r[k] for k in keep] for r in body],
                        columns=[header[k] or f"column_{k + 1}" for k in keep], dtype=str)


def _pdf_text_tables(pdf) -> list[tuple[str, pd.DataFrame]]:
    found: list[tuple[str, pd.DataFrame]] = []
    for i, page in enumerate(pdf.pages, 1):
        try:
            tables = page.extract_tables({"vertical_strategy": "text", "horizontal_strategy": "text"}) or []
        except Exception:
            tables = []
        for k, rows in enumerate(tables, 1):
            f = _records_frame(rows)
            if f is not None and len(f.columns) >= 2:
                found.append((f"page {i} columns {k}", f))
    lines = [ln for page in pdf.pages for ln in (page.extract_text() or "").splitlines()]
    headline = _headline_lines(lines)
    if found:
        return found + ([("headline figures", headline)] if headline is not None else [])
    out = []
    if headline is not None:
        out.append(("headline figures", headline))
    docs = _document_lines(lines)
    if docs is not None:
        out.append(("document lines", docs))
    return out


def _headline_lines(lines: list[str]) -> pd.DataFrame | None:
    """Lines like "Net sales June 2026: 120,000.00" or "June 2026 net sales $120,000.00"."""
    rows, cust, cust_name, under = [], None, None, False
    for ln in lines:
        m = CUSTID_RE.search(ln)
        if m and cust is None and "customer" in ln.lower():
            cust = m.group(0)
            name = re.sub(r"(?i)^.*?customer\s*(name)?\s*[:\-]?\s*", "", ln)
            name = re.sub(r"[\(\[]?\s*" + re.escape(cust) + r"\s*[\)\]]?", "", name).strip(" :-,")
            cust_name = name or None
        low = ln.lower()
        if DOCID_RE.search(ln) or "%" in ln:
            under = under and "%" in ln                  # a change line ends nothing; a document line does
            continue
        amt = AMOUNT_RE.findall(ln)
        if "net sales" in low and not amt:               # a heading like "Reporting period  Net sales (CAD)"
            under = True
            continue
        per = _period_in(ln)
        if "net sales" in low and amt and per:
            rows.append({"period": per, "net_sales": (AMOUNT_RE.findall(ln[low.index("net sales"):]) or amt)[0].strip()})
        elif under and per and len(amt) == 1:            # "May 2026   100,000.00" under that heading
            rows.append({"period": per, "net_sales": amt[0].strip()})
        elif under and not (per and amt):
            under = False
    if not rows:
        return None
    f = pd.DataFrame(rows, dtype=str).drop_duplicates("period", keep="first")
    if cust:
        f.insert(0, "customer_id", cust)
        if cust_name:
            f.insert(1, "customer_name", cust_name)
    return f.reset_index(drop=True)


def _document_lines(lines: list[str]) -> pd.DataFrame | None:
    """One row per line that has a document number and an amount, read by what each piece looks like."""
    rows = []
    for ln in lines:
        ids = DOCID_RE.findall(ln)
        amts = [a.strip() for a in AMOUNT_RE.findall(ln)]
        if not ids or not amts or re.match(r"(?i)\s*(sub)?total", ln):
            continue
        r: dict[str, str] = {"doc_id": ids[0]}
        t = doc_type_of(ids[0])
        if t:
            r["doc_type"] = t
        if len(ids) > 1:
            r["original_invoice_id" if t == "CRN" else "reference"] = ids[1]
        c = CUSTID_RE.search(ln)
        if c:
            r["customer_id"] = c.group(0)
        d = DATE_RE.search(ln)
        if d:
            r["date"] = _iso_date(d.group(0))
        rest = DATE_RE.sub(" ", ln)
        per = _period_in(rest)
        if per:
            r["period"] = per
        if len(amts) == 1:
            r["amount_pre_tax"] = amts[0]
        else:
            r["amount_pre_tax"] = amts[0]
            r["tax" if len(amts) >= 3 or _amount(amts[1]) < _amount(amts[0]) else "total"] = amts[1]
            if len(amts) >= 3:
                r["total"] = amts[2]
        rows.append(r)
    if not rows:
        return None
    cols = [c for c in ("doc_id", "doc_type", "original_invoice_id", "reference", "customer_id", "date", "period",
                        "amount_pre_tax", "tax", "total") if any(c in r for r in rows)]
    return pd.DataFrame([{c: r.get(c, "") for c in cols} for r in rows], dtype=str)


def _document_tables(name: str, data: bytes) -> list[tuple[str, pd.DataFrame]]:
    """Tables found in a text PDF or Word file, read on this computer. Tables that continue across pages
    (same header as the one before) are joined."""
    ext = Path(name).suffix.lower()
    found: list[tuple[str, pd.DataFrame]] = []
    if ext == ".pdf":
        import pdfplumber
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            for i, page in enumerate(pdf.pages, 1):
                for k, rows in enumerate(page.extract_tables() or [], 1):
                    f = _frame_from_rows(rows)
                    if f is not None:
                        found.append((f"page {i} table {k}", f))
            if not found:                                # no ruled tables: try aligned columns, then lines
                found = _pdf_text_tables(pdf)
    elif ext == ".docx":
        import docx
        d = docx.Document(io.BytesIO(data))
        for k, t in enumerate(d.tables, 1):
            f = _frame_from_rows([[c.text for c in r.cells] for r in t.rows])
            if f is not None:
                found.append((f"table {k}", f))
    joined: list[tuple[str, pd.DataFrame]] = []
    for label, f in found:
        if joined and list(joined[-1][1].columns) == list(f.columns):
            joined[-1] = (joined[-1][0], pd.concat([joined[-1][1], f], ignore_index=True))
        else:
            joined.append((label, f))
    return joined


@dataclass
class Leftover:
    """A file this page could not turn into tables without AI."""
    name: str
    data: bytes
    reason: str


def find_sources(files: list[tuple[str, bytes]]) -> tuple[list[Source], list[str], list[Leftover]]:
    """Every table in the upload with its best-guess match, problems with unreadable files, and the documents
    that need Claude (scans, photos, PDFs or Word files without usable tables)."""
    sources: list[Source] = []
    problems: list[str] = []
    leftovers: list[Leftover] = []
    for name, data in files:
        ext = Path(name).suffix.lower()
        if ext in (".xlsx", ".xlsm"):
            try:
                sheets = pd.read_excel(io.BytesIO(data), sheet_name=None, dtype=object, engine="openpyxl")
            except Exception as e:  # corrupt or password-protected workbooks
                problems.append(open_error(name, e, " as an Excel workbook"))
                continue
            for sheet, frame in sheets.items():
                if frame.empty and not len(frame.columns):
                    continue
                t, how = guess_table(sheet, frame.columns)
                if t is None and len(sheets) == 1:       # a one-sheet workbook: the file name may say it
                    t, how = guess_table(name, frame.columns)
                    how = how and f"{how} of the file"
                sources.append(Source(f"{name} › {sheet}", name, sheet, frame, t, how))
        elif ext in (".csv", ".txt"):
            try:
                text = data.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = data.decode("cp1252", errors="replace")
            try:
                header = text.splitlines()[0] if text.strip() else ""
                sep = max([",", ";", "\t"], key=header.count) if header else ","
                frame = pd.read_csv(io.StringIO(text), dtype=str, keep_default_na=False, sep=sep)
            except Exception as e:
                problems.append(f"{name} could not be read as CSV ({e}).")
                continue
            t, how = guess_table(name, frame.columns)
            sources.append(Source(name, name, None, frame, t, how))
        elif ext in (".pdf", ".docx"):
            try:
                tables = _document_tables(name, data)
            except Exception as e:
                problems.append(open_error(name, e))
                continue
            matched = 0
            for label, frame in tables:
                t, how = guess_table(name, frame.columns)
                how = how and f"{how} of the file"
                if t is None:
                    t, how = guess_table(label, frame.columns)
                matched += t is not None
                sources.append(Source(f"{name} › {label}", name, label, frame, t, how))
            if not tables:
                kind = "PDF" if ext == ".pdf" else "Word file"
                leftovers.append(Leftover(name, data, f"no tables found in this {kind} (it may be a scan or plain text)"))
            elif not matched:
                leftovers.append(Leftover(name, data, f"{len(tables)} table{'s' if len(tables) != 1 else ''} found, "
                                                      "none matching a template table"))
        elif ext in (".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff"):
            leftovers.append(Leftover(name, data, "a photo or scan; reading it needs OCR or Claude"))
        elif ext == ".xls":
            problems.append(f"{name} is an old .xls file. Save it as .xlsx or CSV and upload again.")
        elif ext == ".doc":
            problems.append(f"{name} is an old Word .doc file. Save it as .docx or PDF and upload again.")
        else:
            problems.append(f"{name}: this file type can't be read. Use Excel, CSV, PDF, Word or an image.")
    return sources, problems, leftovers


def to_template_frame(table: str, frame: pd.DataFrame) -> pd.DataFrame:
    """A matched table renamed to the template's columns, as text, for merging with Claude's rows."""
    cmap = column_map(table, frame.columns)
    cols = [c for c, *_ in TABLES[table]["columns"]]
    out = pd.DataFrame({c: frame[cmap[c]] if c in cmap else "" for c in cols}, dtype=object)
    return out.map(lambda v: "" if v is None or v != v else str(v))


KEY_COL = {"report_summary": "period", "report_schedule": "doc_id", "src_invoices": "invoice_id",
           "src_refunds": "credit_id", "closing_export": "doc_id", "closing_totals": "period",
           "closing_meta": "period", "batch_log": "batch_id", "case_signals": "signal"}


def _to_template(table: str, frame: pd.DataFrame, cmap: dict) -> pd.DataFrame:
    """The frame with the template's column names. INV/CRN is worked out here while the heading is known."""
    out = pd.DataFrame({c: frame[cmap[c]].values for c in cmap if cmap[c] in frame.columns}, dtype=object)
    if "doc_type" in [c for c, *_ in TABLES[table]["columns"]] and "doc_type" not in out and "doc_id" in out:
        out["doc_type"] = [doc_type_of(v, cmap["doc_id"]) if not _blank(v) else None for v in out["doc_id"]]
    out.attrs["found"] = [str(c) for c in frame.columns]
    return out


def assign(sources: list[Source], overrides: dict[str, str | None] | None = None,
           columns: dict[str, dict[str, str | None]] | None = None) -> tuple[dict[str, pd.DataFrame], list[str]]:
    """Apply the analyst's choices (source key -> table or None to skip; source key -> template column ->
    uploaded column or None) and collect one frame per table, in the template's column names. Two sources
    for one table are combined (say, invoices from a spreadsheet and credit notes from a PDF); a document
    already taken from the first is not added twice."""
    overrides, columns = overrides or {}, columns or {}
    frames: dict[str, pd.DataFrame] = {}
    where: dict[str, list[str]] = {}
    notes: list[str] = []
    for s in sources:
        t = overrides.get(s.key, s.table)
        if t is None:
            continue
        cmap = dict(column_map(t, s.frame.columns))
        for col, src in (columns.get(s.key) or {}).items():
            if src is None:
                cmap.pop(col, None)
            else:
                hit = next((c for c in s.frame.columns if str(c) == str(src)), None)
                if hit is not None:
                    for k in [k for k, v in cmap.items() if v == hit and k != col]:
                        cmap.pop(k)                      # a column feeds one template column only
                    cmap[col] = hit
        f = _to_template(t, s.frame, cmap)
        if t not in frames:
            frames[t], where[t] = f, [s.key]
            continue
        key = KEY_COL.get(t)
        before = len(f)
        if key in f and key in frames[t]:
            seen = set(frames[t][key].astype(str))
            f = f[~f[key].astype(str).isin(seen)]
        found = frames[t].attrs.get("found", []) + [c for c in f.attrs.get("found", []) if c not in frames[t].attrs.get("found", [])]
        frames[t] = pd.concat([frames[t], f], ignore_index=True)
        frames[t].attrs["found"] = found
        where[t].append(s.key)
        dropped = before - len(f)
        notes.append(f"{TABLES[t]['label']} ({t}) combines {where[t][0]} and {s.key} ({len(f)} row{'s' if len(f) != 1 else ''} from the "
                     "second" + (f"; {dropped} already in the first were not added twice" if dropped else "") + ").")
    for t, f in frames.items():
        f.attrs["combined_notes"] = [n for n in notes if f"({t})" in n]
    return frames, []


def read_files(files: list[tuple[str, bytes]], overrides: dict[str, str | None] | None = None,
               columns: dict[str, dict[str, str | None]] | None = None) -> dict[str, pd.DataFrame]:
    """Turn uploaded files into frames keyed by table name, or raise UploadError with every problem."""
    sources, problems, leftovers = find_sources(files)
    frames, p2 = assign(sources, overrides, columns)
    problems += p2
    problems += [f"{lf.name} could not be read without AI ({lf.reason}). Remove it, or use \"Read documents "
                 "with Claude\" on a local copy of the app." for lf in leftovers]
    if problems:
        raise UploadError(problems + _missing(frames))
    return frames


def _missing(frames) -> list[str]:
    absent = [t for t, s in TABLES.items() if s["required"] and t not in frames]
    if not absent:
        return []
    return ["Missing: " + ", ".join(f"{TABLES[t]['label']} ({t})" for t in absent)
            + ". Download the template to see every table."]


# ------------------------------------------------------------------ converting values
def _blank(v) -> bool:
    return v is None or (isinstance(v, float) and v != v) or (isinstance(v, str) and not v.strip()) or v is pd.NaT


def _amount(v) -> Decimal:
    if isinstance(v, bool):
        raise ValueError
    if isinstance(v, (int, float)):
        d = Decimal(repr(v))
    else:
        s = str(v).strip().replace(",", "").replace("$", "").replace("CAD", "").strip()
        neg = s.startswith("(") and s.endswith(")")
        d = Decimal(s.strip("()"))
        d = -d if neg else d
    if not d.is_finite():
        raise ValueError
    if d != d.quantize(Decimal("0.01")):
        raise ValueError("more than two decimals")
    return d.quantize(Decimal("0.01"))


def _date(v) -> date:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v).strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}( 00:00:00)?", s):
        return date.fromisoformat(s[:10])
    s = re.sub(r"\s+", " ", s.replace(".", ""))
    for fmt in ("%Y/%m/%d", "%d %B %Y", "%d %b %Y", "%B %d, %Y", "%b %d, %Y", "%B %d %Y", "%b %d %Y",
                "%d-%b-%Y", "%d-%b-%y", "%d-%B-%Y"):              # unambiguous forms only; never 03/06/2026
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    raise ValueError


def _period(v) -> str:
    if isinstance(v, (datetime, date)):
        return f"{v.year:04d}-{v.month:02d}"
    s = re.sub(r"\s+", " ", str(v).strip().replace(".", ""))
    m = re.fullmatch(r"(\d{4})[-/](\d{1,2})(-01)?( 00:00:00)?", s)            # 2026-05, 2026/5
    if m:
        y, mo = int(m.group(1)), int(m.group(2))
    elif m := re.fullmatch(r"(\d{1,2})[-/](\d{4})", s):                     # 05/2026, 5-2026
        y, mo = int(m.group(2)), int(m.group(1))
    elif m := re.fullmatch(r"([A-Za-z]{3,9})[ \-/',]*(\d{4}|\d{2})", s):       # May 2026, Jun-26, June '26
        mo, y = MONTHS.get(m.group(1).lower(), 0), int(m.group(2))
        y = y + 2000 if y < 100 else y
    elif m := re.fullmatch(r"(\d{4})[ \-/]([A-Za-z]{3,9})", s):               # 2026 May, 2026-Jun
        y, mo = int(m.group(1)), MONTHS.get(m.group(2).lower(), 0)
    else:
        raise ValueError
    if not 1 <= mo <= 12 or not 1900 <= y <= 2100:
        raise ValueError
    return f"{y:04d}-{mo:02d}"


def _integer(v) -> int:
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return int(str(v).strip())


HINT = {"amount": "a number with at most two decimals, like 5000.00",
        "date": "a date such as 2026-06-12, 12 Jun 2026 or June 12, 2026 (not 06/12/2026, which is ambiguous)",
        "period": "a month such as 2026-06, June 2026, Jun-26 or 06/2026",
        "integer": "a whole number"}


def _convert(kind: str, v):
    if kind == "text":
        return str(v).strip() if not isinstance(v, float) or not v.is_integer() else str(int(v))
    if kind == "amount":
        return _amount(v)
    if kind == "date":
        return _date(v)
    if kind == "period":
        return _period(v)
    if kind == "integer":
        return _integer(v)
    s = str(v).strip()
    s = ALIASES.get(kind, {}).get(s.upper(), s)
    s = s.upper() if kind == "doctype" else s.lower()
    if s not in ALLOWED[kind]:
        raise ValueError
    return s


def clean_table(table: str, frame: pd.DataFrame) -> tuple[list[dict], list[str]]:
    """Check columns and convert every cell. Returns (rows, problems)."""
    spec = TABLES[table]
    label = f"{spec['label']} ({table})"
    problems: list[str] = []
    cols = column_map(table, frame.columns)
    missing = [c for c, _, req, _ in spec["columns"] if req and c not in cols]
    if missing:
        return [], [f"{label} is missing column{'s' if len(missing) > 1 else ''} {', '.join(missing)}. "
                    f"Columns found: {', '.join(frame.attrs.get('found') or map(str, frame.columns)) or 'none'}. "
                    "Pick the matching column in the match step, or rename it in the file."]
    rows: list[dict] = []
    for i, rec in enumerate(frame.to_dict("records")):
        if all(_blank(v) for v in rec.values()):
            continue                                    # trailing empty spreadsheet rows
        row: dict = {}
        for col, kind, req, _ in spec["columns"]:
            v = rec.get(cols[col]) if col in cols else None
            if _blank(v):
                if req:
                    problems.append(f"{label}, row {i + 2}: {col} is blank.")
                row[col] = None
                continue
            try:
                row[col] = _convert(kind, v)
            except (ValueError, InvalidOperation, TypeError):
                want = HINT.get(kind) or "one of " + ", ".join(sorted(ALLOWED[kind]))
                problems.append(f"{label}, row {i + 2}: {col} is {str(v)!r}; expected {want}.")
        if "doc_type" in row and row["doc_type"] is None and row.get("doc_id"):
            row["doc_type"] = doc_type_of(row["doc_id"], cols.get("doc_id"))
            if row["doc_type"] is None:
                problems.append(f"{label}, row {i + 2}: doc_type is blank and could not be worked out from "
                                f"{row['doc_id']!r}. Add a type column (INV or CRN), or use IDs that start with "
                                "INV- or CRN-.")
        if "period" in row and row["period"] is None and isinstance(row.get("doc_date"), date):
            row["period"] = f"{row['doc_date']:%Y-%m}"
        rows.append(row)
    return rows, problems


INV_PREFIX = ("INV", "IN-", "SI-", "BILL")
CRN_PREFIX = ("CRN", "CN-", "CR-", "CM-", "RF-", "REF", "RMA", "CREDIT")


def doc_type_of(doc_id: str, heading=None) -> str | None:
    """INV or CRN from the ID's prefix, else from the column heading ("Invoice ID", "Credit note no")."""
    d = str(doc_id).strip().upper()
    if d.startswith(CRN_PREFIX):
        return "CRN"
    if d.startswith(INV_PREFIX):
        return "INV"
    h = _norm_col(heading or "")
    if any(w in h for w in ("credit", "refund", "crn")):
        return "CRN"
    if "invoice" in h:
        return "INV"
    return None


# ------------------------------------------------------------------ whole-upload rules
def _month_bounds(period: str) -> tuple[date, date]:
    y, m = map(int, period.split("-"))
    return date(y, m, 1), date(y, m, calendar.monthrange(y, m)[1])


def parse(files: list[tuple[str, bytes]], overrides: dict[str, str | None] | None = None,
          columns: dict[str, dict[str, str | None]] | None = None) -> Upload:
    frames = read_files(files, overrides, columns)
    problems: list[str] = _missing(frames)
    tables: dict[str, list[dict]] = {}
    for t, frame in frames.items():
        rows, p = clean_table(t, frame)
        tables[t] = rows
        problems += p
    if problems:
        raise UploadError(problems)

    notes: list[str] = [n for f in frames.values() for n in f.attrs.get("combined_notes", [])]
    sched = tables["report_schedule"]
    if "report_summary" not in tables:
        by: dict[str, Decimal] = {}
        for r in sched:
            if r["period"] and r["amount_pre_tax"] is not None:
                sign = -1 if r["doc_type"] == "CRN" else 1
                by[r["period"]] = by.get(r["period"], Decimal("0.00")) + sign * r["amount_pre_tax"]
        tables["report_summary"] = [{"customer_id": None, "customer_name": None, "period": p,
                                     "reported_net_sales": v} for p, v in sorted(by.items())]
        if by:
            notes.append("No report headline was found, so the headline is taken as the schedule total: "
                         + ", ".join(f"{p} {v:,.2f}" for p, v in sorted(by.items()))
                         + ". If the report shows a different figure, add it as a report_summary table.")
    cust = next((r.get("customer_id") for r in tables["report_summary"] if r.get("customer_id")), None)
    if cust is None:
        ids = {r["customer_id"] for r in tables.get("src_invoices", []) if r.get("customer_id")}
        cust = ids.pop() if len(ids) == 1 else "ALL"
    for r in tables["report_summary"]:
        r["customer_id"] = r.get("customer_id") or cust
        r["customer_name"] = r.get("customer_name") or ("All customers" if r["customer_id"] == "ALL" else r["customer_id"])
    summary = tables["report_summary"]
    periods = sorted({r["period"] for r in summary})
    absent_src = [t for t in ("src_invoices", "src_refunds") if t not in tables]
    for t in absent_src:
        tables[t] = []
    for t in ("closing_export", "closing_totals"):
        tables.setdefault(t, [])
    if not summary:
        problems.append("Report headline (report_summary) has no rows.")
    if len(periods) != len(summary):
        problems.append("Report headline (report_summary) lists the same month more than once.")
    if len(periods) > 2:
        problems.append(f"Report headline (report_summary) covers {len(periods)} months ({', '.join(periods)}). "
                        "Upload one report at a time: the current month and, optionally, the month before.")
    if len({r["customer_id"] for r in summary}) > 1:
        problems.append("Report headline (report_summary) has more than one customer_id. Upload one customer's report.")
    if not tables["report_schedule"]:
        problems.append("Report schedule (report_schedule) has no rows.")
    for r in tables["report_schedule"]:
        if r["period"] not in periods:
            problems.append(f"Report schedule (report_schedule): {r['doc_id']} is in {r['period']}, "
                            f"which is not a month in the report headline ({', '.join(periods)}).")
            break
    for t in ("report_schedule", "src_invoices", "src_refunds", "closing_export"):
        col = "amount_pre_tax"
        neg = next((r for r in tables[t] if r[col] is not None and r[col] < 0), None)
        if neg:
            problems.append(f"{TABLES[t]['label']} ({t}) has a negative {col}. Enter credit notes as positive "
                            "amounts; they are subtracted by type.")
    close_docs = {r["period"] for r in tables["closing_export"]}
    close_tot = {r["period"] for r in tables["closing_totals"]}
    if "closing_meta" in tables:
        meta_periods = [r["period"] for r in tables["closing_meta"]]
        for p in periods:
            if p not in meta_periods:
                problems.append(f"Close coverage (closing_meta) needs a row for {p}.")
        if len(set(meta_periods)) != len(meta_periods):
            problems.append("Close coverage (closing_meta) lists the same month more than once.")
        for r in tables["closing_meta"]:
            if r["period"] in periods and r["period"] not in close_docs:
                r["scope"] = "totals" if r["period"] in close_tot else "none"
                notes.append(f"Close coverage lists {r['period']}, but no close documents were uploaded for that "
                             "month, so the document match cannot use the close for it.")
    else:
        meta, said = [], []
        for p in periods:
            end = _month_bounds(p)[1]
            has_crn = any(r["doc_type"] == "CRN" and r["period"] == p for r in tables["closing_export"])
            if p in close_docs:
                scope = "full" if has_crn else "invoices"
                said.append(f"{p}: document-level close, " + ("invoices and credit notes" if has_crn else
                            "invoices only (it lists no credit notes)"))
            elif p in close_tot:
                scope = "totals"
                said.append(f"{p}: monthly totals only, so documents cannot be matched")
            else:
                scope = "none"
                said.append(f"{p}: no close uploaded")
            meta.append({"period": p, "scope": scope, "cutoff_date": end if scope != "none" else None})
        tables["closing_meta"] = meta
        notes.append("No close coverage table was found, so it was worked out from the close you uploaded ("
                     + "; ".join(said) + "), with a cutoff at month end.")

    if "batch_log" in tables:
        seen = {(r["source"], r["period"]) for r in tables["batch_log"]}
        for p in periods:
            for s in ("invoices", "refunds"):
                if (s, p) not in seen:
                    problems.append(f"Delivery log (batch_log) needs a row for {s} in {p}.")
        for r in tables["batch_log"]:
            if r["status"] != "missing" and (r["covers_from"] is None or r["covers_to"] is None):
                problems.append(f"Delivery log (batch_log): {r['batch_id']} is {r['status']} but covers_from "
                                "or covers_to is blank.")
    else:
        log, empty = [], []
        for p in periods:
            start, end = _month_bounds(p)
            for s, t, dcol in (("invoices", "src_invoices", "invoice_date"),
                               ("refunds", "src_refunds", "credit_date")):
                bid = f"{'INV' if s == 'invoices' else 'REF'}-{p}"
                if t in absent_src:
                    log.append({"batch_id": bid, "source": s, "period": p, "status": "missing",
                                "record_count": 0, "covers_from": None, "covers_to": None})
                    continue
                n = sum(1 for r in tables[t] if r[dcol] and f"{r[dcol]:%Y-%m}" == p)
                if n == 0:                               # nothing for that month: missing, never a verified zero
                    log.append({"batch_id": bid, "source": s, "period": p, "status": "missing",
                                "record_count": 0, "covers_from": None, "covers_to": None})
                    empty.append((s, p))
                    continue
                log.append({"batch_id": bid, "source": s, "period": p,
                            "status": "received", "record_count": n, "covers_from": start, "covers_to": end})
        tables["batch_log"] = log
        for s_, p in empty:
            notes.append(f"The {'invoice' if s_ == 'invoices' else 'refund'} file has nothing dated {p}, and no delivery "
                         f"log says a {p} file arrived, so {p} {s_} are treated as missing, not as zero. If there "
                         f"truly were none, upload a batch_log row for {s_} in {p} with status received.")
        if len(absent_src) < 2:
            notes.append("No delivery log was uploaded, so every source file that was uploaded is treated as "
                         "received in full for each report month. If a file was late or partial, upload a "
                         "batch_log sheet and the completeness check will catch it.")
    for t in absent_src:
        notes.append(f"No {TABLES[t]['label'].lower()} file was found, so it is treated as missing, not as zero. "
                     "The review can say Needs more evidence at best until it is uploaded.")
    if problems:
        raise UploadError(problems)

    for n, r in enumerate(tables["report_schedule"], 1):
        if r.get("line_no") is None:
            r["line_no"] = n
    tables.setdefault("case_signals", [])
    return Upload(tables=tables, notes=notes)


# ------------------------------------------------------------------ database
def to_duckdb(up: Upload, case_id: str = UPLOAD_CASE) -> duckdb.DuckDBPyConnection:
    """A private in-memory database with the same schema the checks query."""
    con = duckdb.connect(":memory:")
    con.execute(SCHEMA.read_text())
    for t, spec in TABLES.items():
        rows = up.tables.get(t, [])
        if not rows:
            continue
        cols = ["case_id"] + [c for c, *_ in spec["columns"]]
        if t == "report_summary":
            cols = ["case_id", "customer_id", "customer_name", "period", "reported_net_sales"]
        values = [[case_id] + [r.get(c) for c in cols[1:]] for r in rows]
        con.executemany(f"INSERT INTO {t} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", values)
    return con


# ------------------------------------------------------------------ templates
def template_frames(con: duckdb.DuckDBPyConnection, case_id: str = "A") -> dict[str, pd.DataFrame]:
    """Each table filled with a demo report, so the template shows real rows, not just headers."""
    out = {}
    for t, spec in TABLES.items():
        cols = [c for c, *_ in spec["columns"]]
        try:
            rows = con.execute(f"SELECT {', '.join(cols)} FROM {t} WHERE case_id = ?", [case_id]).fetchall()
        except duckdb.Error:                            # a table the demo database does not have
            rows = []
        kinds = [k for _, k, *_ in spec["columns"]]
        out[t] = pd.DataFrame([[_cell(k, v) for k, v in zip(kinds, r)] for r in rows], columns=cols, dtype=object)
    return out


def _cell(kind: str, v):
    if v is None:
        return None
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, Decimal):
        return format(v, "f")
    return v


def column_guide() -> pd.DataFrame:
    return pd.DataFrame([{"Sheet": t, "Column": c, "Required": "yes" if req and spec["required"] else
                          ("if sheet given" if req else "no"), "What goes in it": what}
                         for t, spec in TABLES.items() for c, _, req, what in spec["columns"]])


def template_xlsx(frames: dict[str, pd.DataFrame]) -> bytes:
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        guide = column_guide()
        guide.to_excel(xw, sheet_name="READ ME", index=False)
        for t, f in frames.items():
            f.to_excel(xw, sheet_name=t, index=False)   # cells are text, so Excel keeps 2026-06 as typed
        for ws in xw.book.worksheets:
            for col in ws.columns:
                ws.column_dimensions[col[0].column_letter].width = max(12, min(60, max(len(str(c.value or "")) for c in col) + 2))
    return buf.getvalue()


def template_zip(frames: dict[str, pd.DataFrame]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for t, f in frames.items():
            z.writestr(f"{t}.csv", f.to_csv(index=False))
        z.writestr("README.txt", column_guide().to_csv(index=False))
    return buf.getvalue()
