"""Synthetic documents for tests: a text PDF, a scanned PDF (image only), a photo, a Word file and a workbook."""
import io

import pandas as pd
from PIL import Image, ImageDraw
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

REPORT_LINES = ["Northgate Tools Ltd. Monthly sales report, June 2026", "Customer N-200 Lakeview Builders",
                "Net sales May 2026: 10,000.00", "Net sales June 2026: 12,500.00",
                "INV-5001  2026-06-03  7,500.00", "INV-5002  2026-06-17  6,000.00",
                "CRN-0101  2026-06-20  1,000.00"]


def text_pdf(lines=REPORT_LINES, pages=1) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    for _ in range(pages):
        y = 720
        for ln in lines:
            c.drawString(72, y, ln)
            y -= 18
        c.showPage()
    c.save()
    return buf.getvalue()


def picture(text="INV-5001 7,500.00") -> Image.Image:
    img = Image.new("RGB", (800, 400), "white")
    ImageDraw.Draw(img).text((40, 180), text, fill="black")
    return img


def scanned_pdf() -> bytes:
    """A PDF whose page is only an image, like a scan: no text layer."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    c.drawImage(ImageReader(picture()), 72, 400, width=400, height=200)
    c.showPage()
    c.save()
    return buf.getvalue()


def mixed_pdf() -> bytes:
    """Page 1 has text, page 2 is a scan."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    y = 720
    for ln in REPORT_LINES:
        c.drawString(72, y, ln)
        y -= 18
    c.showPage()
    c.drawImage(ImageReader(picture()), 72, 400, width=400, height=200)
    c.showPage()
    c.save()
    return buf.getvalue()


def photo_png() -> bytes:
    buf = io.BytesIO()
    picture().save(buf, format="PNG")
    return buf.getvalue()


def word_doc() -> bytes:
    import docx
    d = docx.Document()
    d.add_paragraph("Credit notes June 2026")
    t = d.add_table(rows=1, cols=3)
    for cell, v in zip(t.rows[0].cells, ["CRN-0101", "2026-06-20", "1,000.00"]):
        cell.text = v
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def workbook() -> bytes:
    buf = io.BytesIO()
    pd.DataFrame({"Doc": ["INV-5001", "INV-5002"], "Date": ["2026-06-03", "2026-06-17"],
                  "Amount": ["7500.00", "6000.00"]}).to_excel(buf, index=False, sheet_name="Ledger")
    return buf.getvalue()
