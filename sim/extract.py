"""Read real documents (PDF, Word, Excel, CSV, images) with Claude and turn them into the review tables.

Claude only reads the documents. Every extracted row is shown to the analyst for checking and editing,
then goes through the same validation as a template upload (sim.upload.parse) before any check runs.
Amounts travel as text and become Decimal in sim.upload, never floats.
"""
from __future__ import annotations

import base64
import calendar
import io
import os
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Literal

import pandas as pd
from pydantic import BaseModel, Field

EXTRACT_MODEL = os.environ.get("EXTRACT_MODEL", "claude-opus-5-5")
EXTRACT_EFFORT = os.environ.get("EXTRACT_EFFORT", "medium")
MAX_BYTES = 30 * 1024 * 1024

Kind = Literal["sales_report", "invoices", "credit_notes", "month_end_close", "other"]
ROLE_LABEL = {
    "auto": "Let Claude decide",
    "sales_report": "Sales report (the one under review)",
    "invoices": "Invoices from the billing system",
    "credit_notes": "Credit notes or refunds",
    "month_end_close": "Month-end close or ledger export",
}
KIND_LABEL = {**ROLE_LABEL, "other": "Not a sales document"}


# ------------------------------------------------------------------ what Claude returns
class Line(BaseModel):
    doc_id: str = Field(description="Invoice or credit note number exactly as printed")
    doc_type: Literal["INV", "CRN"] = Field(description="INV for an invoice, CRN for a credit note, refund or return")
    doc_date: str = Field(description="Document date as YYYY-MM-DD")
    period: str | None = Field(default=None, description="Month the document counts in as YYYY-MM, if the document says")
    amount_pre_tax: str = Field(description="Amount before tax as a plain positive number with two decimals, e.g. 5000.00")
    tax: str | None = Field(default=None, description="Tax amount as a plain number, if shown")
    original_invoice_id: str | None = Field(default=None, description="For a credit note, the invoice it reverses")


class MonthTotal(BaseModel):
    period: str = Field(description="Month as YYYY-MM")
    reported_net_sales: str = Field(description="Net sales the report states for the month, before tax, plain number")


class Extracted(BaseModel):
    kind: Kind
    customer_id: str | None = None
    customer_name: str | None = None
    month_totals: list[MonthTotal] = Field(default_factory=list)
    lines: list[Line] = Field(default_factory=list)
    close_covers_credit_notes: bool | None = Field(
        default=None, description="Month-end close only: true if it lists credit notes as well as invoices")
    notes: str = Field(default="", description="Anything unreadable, ambiguous or assumed, in one or two sentences")


SYSTEM = """You extract data from a company's sales documents for a reconciliation tool. Read the document and return:
- kind: sales_report (a monthly sales report with headline net sales and usually a list of documents it counts),
  invoices (invoices or an invoice register), credit_notes (credit notes, refunds, returns), month_end_close
  (a ledger or closing export from the accounting system), or other.
- customer_id and customer_name if shown.
- month_totals: only for a sales_report, the net sales figure the report states for each month (not one you compute).
- lines: every invoice or credit note listed, one per document, in the order shown. Use positive amounts before tax
  for credit notes too. Write amounts as plain numbers with two decimals and dates as YYYY-MM-DD.
Copy what is printed. Do not invent, round, total or correct anything. If a value is unreadable, leave the line out
and say so in notes. If the document is not about sales, return kind other with no lines."""


@dataclass
class DocResult:
    name: str
    role: str                 # what the analyst chose, or the kind Claude found when they chose auto
    data: Extracted | None
    error: str | None = None


# ------------------------------------------------------------------ preparing a document (local, no API call)
MIN_PAGE_TEXT = 30           # characters; a PDF page with less is treated as a scan
MAX_IMAGE_SIDE = 1600        # images are downscaled before sending: send only what's needed


@dataclass
class Part:
    kind: Literal["text", "image"]
    label: str               # e.g. "page 3"
    how: str                 # where the content came from, shown in the preview
    text: str = ""
    png: bytes = b""


@dataclass
class Prepared:
    name: str
    parts: list[Part] = field(default_factory=list)
    error: str | None = None

    @property
    def images(self) -> list[Part]:
        return [p for p in self.parts if p.kind == "image"]


def local_ocr():
    """A text-from-image function using Tesseract, if it is installed on this computer; otherwise None."""
    try:
        import pytesseract
        pytesseract.get_tesseract_version()
    except Exception:
        return None
    return lambda img: pytesseract.image_to_string(img)


def _png(img) -> bytes:
    img = img.convert("RGB")
    img.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _image_part(img, label: str, ocr) -> Part:
    if ocr:
        try:
            text = ocr(img) or ""
        except Exception:
            text = ""
        if len(text.strip()) >= MIN_PAGE_TEXT:
            return Part("text", label, "read on this computer with OCR", text=text.strip())
    return Part("image", label, "no text found; would be sent as an image", png=_png(img))


def _docx_text(data: bytes) -> str:
    import docx
    d = docx.Document(io.BytesIO(data))
    parts = [p.text for p in d.paragraphs if p.text.strip()]
    for t in d.tables:
        for row in t.rows:
            parts.append(" | ".join(c.text.strip() for c in row.cells))
    return "\n".join(parts)


def _sheet_text(name: str, data: bytes) -> str:
    ext = Path(name).suffix.lower()
    if ext in (".xlsx", ".xlsm"):
        sheets = pd.read_excel(io.BytesIO(data), sheet_name=None, dtype=str, header=None, engine="openpyxl")
        return "\n\n".join(f"Sheet: {s}\n" + f.fillna("").to_csv(index=False, header=False) for s, f in sheets.items())
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def prepare(name: str, data: bytes, ocr=None) -> Prepared:
    """Turn a file into the exact parts that would be sent. Text is preferred; images only where no text exists."""
    out = Prepared(name)
    if len(data) > MAX_BYTES:
        out.error = f"{name} is over 30 MB. Split it or export a smaller file."
        return out
    ext = Path(name).suffix.lower()
    try:
        if ext == ".pdf":
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(data))
            pdfium = None
            for i, page in enumerate(reader.pages, 1):
                text = (page.extract_text() or "").strip()
                if len(text) >= MIN_PAGE_TEXT:
                    out.parts.append(Part("text", f"page {i}", "text layer of the PDF", text=text))
                    continue
                if pdfium is None:
                    import pypdfium2
                    pdfium = pypdfium2.PdfDocument(data)
                img = pdfium[i - 1].render(scale=2).to_pil()
                out.parts.append(_image_part(img, f"page {i}", ocr))
        elif ext in (".png", ".jpg", ".jpeg", ".webp"):
            from PIL import Image
            out.parts.append(_image_part(Image.open(io.BytesIO(data)), "image", ocr))
        elif ext == ".docx":
            out.parts.append(Part("text", "document", "text of the Word file", text=_docx_text(data)))
        elif ext in (".xlsx", ".xlsm", ".csv", ".txt"):
            out.parts.append(Part("text", "sheet" if ext != ".txt" else "text", "cells of the spreadsheet",
                                  text=_sheet_text(name, data)))
        else:
            out.error = f"{name}: this file type can't be read. Use PDF, Word (.docx), Excel (.xlsx), CSV or an image."
            return out
    except Exception as err:
        out.parts = []
        from sim.upload import open_error
        out.error = open_error(name, err)
        return out
    out.parts = [p for p in out.parts if p.kind == "image" or p.text.strip()]
    if not out.parts:
        out.error = f"{name} has no readable content."
    return out


def content_blocks(doc: Prepared) -> list[dict]:
    """The exact Messages API content for a prepared document. The preview shows these same blocks."""
    blocks: list[dict] = []
    for p in doc.parts:
        if p.kind == "text":
            blocks.append({"type": "text", "text": f"<document name={doc.name!r} part={p.label!r}>\n{p.text}\n</document>"})
        else:
            blocks.append({"type": "text", "text": f"<document name={doc.name!r} part={p.label!r}> (image follows)"})
            blocks.append({"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                                       "data": base64.standard_b64encode(p.png).decode()}})
    return blocks


# ------------------------------------------------------------------ calling Claude (local mode only)
def extract_one(client, doc: Prepared, role: str = "auto", images_confirmed: bool = False) -> DocResult:
    from sim.settings import ClaudeUnavailable, explain_api_error, is_local
    name = doc.name
    if not is_local():   # defence in depth: the client factory refuses too
        return DocResult(name, role, None, str(ClaudeUnavailable(
            "Reading documents with Claude is turned off on this public deployment.")))
    if doc.error:
        return DocResult(name, role, None, doc.error)
    if doc.images and not images_confirmed:
        return DocResult(name, role, None, f"{name}: page images were not sent because you did not confirm them.")
    hint = "" if role == "auto" else f" The analyst says this document is: {ROLE_LABEL[role]}."
    try:
        resp = client.beta.messages.parse(
            model=EXTRACT_MODEL,
            max_tokens=32000,
            system=SYSTEM,
            messages=[{"role": "user", "content": content_blocks(doc) + [
                {"type": "text", "text": f"Extract the data from {name}.{hint}"}]}],
            output_format=Extracted,
            output_config={"effort": EXTRACT_EFFORT},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
    except Exception as err:
        return DocResult(name, role, None, f"{name}: {explain_api_error(err)}")
    if resp.stop_reason == "refusal":
        return DocResult(name, role, None, f"{name}: Claude declined to read this document.")
    if resp.stop_reason == "max_tokens":
        return DocResult(name, role, None, f"{name} is too long to read in one go. Split it into smaller files.")
    out: Extracted | None = resp.parsed_output
    if out is None:
        return DocResult(name, role, None, f"{name}: Claude's answer could not be read.")
    if role != "auto":
        out.kind = role  # the analyst's label wins
    return DocResult(name, out.kind, out)


# ------------------------------------------------------------------ assembling the tables
def derive_batch_log(periods, schedule, invoices, refunds) -> tuple[list[dict], list[str]]:
    """A month with no source documents of a type the report lists is marked missing, never zero."""
    log, warn = [], []
    for p in periods:
        for source, t, rows, dcol in (("invoices", "INV", invoices, "invoice_date"),
                                      ("refunds", "CRN", refunds, "credit_date")):
            n = sum(1 for r in rows if str(r.get(dcol) or "")[:7] == p)
            listed = any(r.get("doc_type") == t and r.get("period") == p for r in schedule)
            status = "missing" if n == 0 and listed else "received"
            ok = status == "received"
            log.append({"batch_id": f"{'INV' if t == 'INV' else 'REF'}-{p}", "source": source, "period": p,
                        "status": status, "record_count": n if ok else None,
                        "covers_from": f"{p}-01" if ok else None, "covers_to": _month_end(p) if ok else None})
            if not ok:
                warn.append(f"The report lists {'invoices' if t == 'INV' else 'credit notes'} for {p}, but none were "
                            "found in the source documents, so that file is marked missing. If there really were "
                            "none, change its status to received.")
    return log, warn


def _period_of(d: str) -> str:
    return d[:7]


def _month_end(period: str) -> str:
    y, m = map(int, period.split("-"))
    return date(y, m, calendar.monthrange(y, m)[1]).isoformat()


def assemble(results: list[DocResult], local: dict[str, pd.DataFrame] | None = None
             ) -> tuple[dict[str, pd.DataFrame], list[str]]:
    """Extracted documents -> one editable frame per upload table, plus warnings for the analyst.
    Tables already read without AI (local) are kept as they are; Claude's rows only fill the other tables."""
    frames, warn = _assemble(results)
    if not local:
        return frames, warn
    covers = {"report_schedule": "No sales report", "closing_export": "No month-end close",
              "src_invoices": "No invoices or credit notes", "src_refunds": "No invoices or credit notes"}
    warn = [w for w in warn if not any(t in local and w.startswith(m) for t, m in covers.items())
            and "marked missing" not in w]
    for t, f in local.items():
        if t in frames and len(frames[t]) and len(f):
            warn.append(f"{t}: kept the {len(f)} rows read without AI and ignored the {len(frames[t])} rows "
                        "Claude found for the same table.")
        frames[t] = f
    if "closing_meta" not in local and "closing_export" in local:   # coverage follows the close actually used
        close = frames["closing_export"]
        for i, row in frames["closing_meta"].iterrows():
            has_crn = ((close["doc_type"] == "CRN") & (close["period"].astype(str) == str(row["period"]))).any()
            frames["closing_meta"].loc[i, "scope"] = "full" if has_crn else "invoices"
    if "batch_log" not in local:      # rebuild it from the final tables, so local rows count too
        rec = lambda t: frames[t].to_dict("records")  # noqa: E731
        periods = sorted({str(p) for p in frames["report_summary"]["period"] if str(p)}
                         or {str(p) for p in frames["report_schedule"]["period"] if str(p)})
        log, log_warn = derive_batch_log(periods, rec("report_schedule"), rec("src_invoices"), rec("src_refunds"))
        from sim.upload import TABLES
        frames["batch_log"] = pd.DataFrame(log, columns=[c for c, *_ in TABLES["batch_log"]["columns"]], dtype=object)
        warn += log_warn
    return frames, warn


def _assemble(results: list[DocResult]) -> tuple[dict[str, pd.DataFrame], list[str]]:
    warn: list[str] = []
    by_kind: dict[str, list[Extracted]] = defaultdict(list)
    for r in results:
        if r.data is not None:
            by_kind[r.role].append(r.data)
            if r.data.notes:
                warn.append(f"{r.name}: {r.data.notes}")
    reports = by_kind["sales_report"]
    if not reports:
        warn.append("No sales report was found among the documents. Mark the report under review, or add its rows below.")
    if len(reports) > 1:
        warn.append(f"{len(reports)} documents look like sales reports. Their rows were combined; remove any that "
                    "don't belong to the report under review.")
    cust_id = next((x.customer_id for x in reports if x.customer_id), None) or \
        next((x.customer_id for xs in by_kind.values() for x in xs if x.customer_id), None) or ""
    cust_name = next((x.customer_name for x in reports if x.customer_name), None) or \
        next((x.customer_name for xs in by_kind.values() for x in xs if x.customer_name), None) or ""

    summary = [{"customer_id": cust_id, "customer_name": cust_name, "period": t.period,
                "reported_net_sales": t.reported_net_sales} for x in reports for t in x.month_totals]
    schedule = [{"line_no": n, "doc_id": ln.doc_id, "doc_type": ln.doc_type, "doc_date": ln.doc_date,
                 "period": ln.period or _period_of(ln.doc_date), "amount_pre_tax": ln.amount_pre_tax}
                for n, ln in enumerate((ln for x in reports for ln in x.lines), 1)]
    periods = sorted({r["period"] for r in summary} or {r["period"] for r in schedule})

    # Source documents: an invoice file may also carry credit notes and the other way round; route by type.
    src = [ln for k in ("invoices", "credit_notes") for x in by_kind[k] for ln in x.lines]
    invoices = [{"invoice_id": ln.doc_id, "customer_id": cust_id, "invoice_date": ln.doc_date,
                 "amount_pre_tax": ln.amount_pre_tax, "tax": ln.tax, "batch_id": None}
                for ln in src if ln.doc_type == "INV"]
    refunds = [{"credit_id": ln.doc_id, "original_invoice_id": ln.original_invoice_id, "customer_id": cust_id,
                "credit_date": ln.doc_date, "amount_pre_tax": ln.amount_pre_tax, "tax": ln.tax, "batch_id": None}
               for ln in src if ln.doc_type == "CRN"]
    closes = by_kind["month_end_close"]
    close = [{"doc_id": ln.doc_id, "doc_type": ln.doc_type, "doc_date": ln.doc_date,
              "period": ln.period or _period_of(ln.doc_date), "amount_pre_tax": ln.amount_pre_tax}
             for x in closes for ln in x.lines]
    if not closes:
        warn.append("No month-end close was found. Document match (C4) and totals vs close (C3) need it; "
                    "upload the ledger export, or add its rows below.")
    if not src:
        warn.append("No invoices or credit notes from the billing system were found. Recompute (C2) needs them.")

    said_full = any(x.close_covers_credit_notes for x in closes)
    meta = []
    for p in periods:
        crn_in_close = any(r["doc_type"] == "CRN" and r["period"] == p for r in close)
        scope = "full" if crn_in_close or said_full else "invoices"
        meta.append({"period": p, "scope": scope, "cutoff_date": _month_end(p)})
        if closes and scope == "invoices":
            warn.append(f"The close shows no credit notes for {p}, so its coverage is set to invoices only. "
                        "Change it to full below if the close does cover credit notes that month.")

    log, log_warn = derive_batch_log(periods, schedule, invoices, refunds)
    warn += log_warn

    from sim.upload import TABLES
    frames = {}
    for t, rows in (("report_summary", summary), ("report_schedule", schedule), ("src_invoices", invoices),
                    ("src_refunds", refunds), ("closing_export", close), ("closing_meta", meta), ("batch_log", log)):
        cols = [c for c, *_ in TABLES[t]["columns"]]
        frames[t] = pd.DataFrame(rows, columns=cols, dtype=object)
    return frames, warn


def frames_to_files(frames: dict[str, pd.DataFrame]) -> list[tuple[str, bytes]]:
    """Edited frames -> the CSV files sim.upload.parse already validates."""
    out = []
    for t, f in frames.items():
        clean = f.astype(object).where(f.notna(), "")
        out.append((f"{t}.csv", clean.to_csv(index=False).encode()))
    return out
