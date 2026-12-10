"""Hand-written specs for the three demo reports. They feed the same generator as the experiment."""
from copy import deepcopy

CUSTOMER = {"customer_id": "C-1047", "customer_name": "Huron Line Hardware"}

# Clean May/June history shared by Reports A and B.
BASE = {
    **CUSTOMER,
    "seed": 1047,
    "truth": {
        "2026-05": {
            "INV": (22, "110000.00"), "INV_ids": [f"INV-{n}" for n in range(1940, 2000)],
            "CRN": (4, "10000.00"), "CRN_ids": [f"CRN-{n:04d}" for n in range(901, 912)],
        },
        "2026-06": {
            "INV": (26, "134000.00"), "INV_ids": [f"INV-{n}" for n in range(2030, 2100)],
            "CRN": (5, "14000.00"), "CRN_ids": [f"CRN-{n:04d}" for n in range(912, 917)],
        },
    },
    # Two June invoices the cases refer to by name.
    "fixed_docs": [
        {"doc_id": "INV-2041", "doc_type": "INV", "doc_date": "2026-06-12", "period": "2026-06", "amount": "5000.00"},
        {"doc_id": "INV-2088", "doc_type": "INV", "doc_date": "2026-06-24", "period": "2026-06", "amount": "5000.00"},
    ],
    "defects": [],
    "signals": [],
}


def _case(case_id: str, **kw) -> dict:
    spec = deepcopy(BASE)
    spec["case_id"] = case_id
    spec.update(kw)
    return spec


REPORT_A = _case(
    "A",
    expected_decision="Publish",
    designer_note="Nothing planted. The +$20,000.00 is real: invoices +$24,000.00, refunds +$4,000.00.",
)

REPORT_B = _case(
    "B",
    expected_decision="Hold",
    defects=[
        {"where": "report", "kind": "duplicate", "doc_id": "INV-2041", "doc_type": "INV", "period": "2026-06"},
        {"where": "report", "kind": "omit", "doc_id": "INV-2088", "doc_type": "INV", "period": "2026-06"},
    ],
    designer_note=("The report's June schedule lists INV-2041 twice and leaves out INV-2088 ($5,000.00 each). "
                   "The errors cancel, so the report and the close both total $120,000.00."),
)

REPORT_C = _case(
    "C",
    expected_decision="Need evidence",
    # C's own June history: a sixth genuine credit note.
    extra_docs=[
        {"doc_id": "CRN-0917", "doc_type": "CRN", "doc_date": "2026-06-30", "period": "2026-06", "amount": "2500.00"},
    ],
    defects=[
        {"where": "report", "kind": "omit", "doc_id": "CRN-0917", "doc_type": "CRN", "period": "2026-06"},
        {"where": "close", "kind": "close_scope", "period": "2026-06", "scope": "invoices"},
        {"where": "delivery", "kind": "missing_batch", "source": "refunds", "period": "2026-06"},
    ],
    designer_note=("June really had six credit notes totalling $16,500.00. The report left out CRN-0917 "
                   "($2,500.00, June 30), so true June net sales were $117,500.00 and the report overstated "
                   "them by $2,500.00. The June refund batch never arrived and the close covers invoices only, "
                   "so nothing the analyst could see proved it. Need evidence is the correct call."),
)

DEMO_CASES = [REPORT_A, REPORT_B, REPORT_C]
