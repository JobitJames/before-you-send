import sys
from copy import deepcopy
from pathlib import Path

import duckdb
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sim.cases.demo import BASE, DEMO_CASES  # noqa: E402
from sim.generator import build  # noqa: E402


def variant(case_id, **kw):
    spec = deepcopy(BASE)
    spec["case_id"] = case_id
    spec.update(kw)
    return spec


EXTRA_CASES = [
    # Exact equality: one cent off must fail.
    variant("CENT", defects=[{"where": "report", "kind": "wrong_amount", "doc_id": "INV-2041",
                              "doc_type": "INV", "period": "2026-06", "amount": "5000.01"}]),
    # Right ID and amount, wrong reporting month.
    variant("MONTH", defects=[{"where": "report", "kind": "wrong_period", "doc_id": "INV-2088",
                               "doc_type": "INV", "period": "2026-05"}]),
    # Missing refund file AND a provable duplicate: Hold naming both.
    variant("MIXED", defects=[
        {"where": "report", "kind": "duplicate", "doc_id": "INV-2041", "doc_type": "INV", "period": "2026-06"},
        {"where": "report", "kind": "omit", "doc_id": "INV-2088", "doc_type": "INV", "period": "2026-06"},
        {"where": "close", "kind": "close_scope", "period": "2026-06", "scope": "invoices"},
        {"where": "delivery", "kind": "missing_batch", "source": "refunds", "period": "2026-06"}]),
    # A refund file that arrived with zero rows is a pass, not missing evidence.
    variant("ZERO", truth={**deepcopy(BASE["truth"]), "2026-06": {
        "INV": (26, "120000.00"), "INV_ids": [f"INV-{n}" for n in range(2030, 2100)],
        "CRN": (0, "0.00"), "CRN_ids": []}}),
    # Missing refund file, but the close has full detail and stands in for it.
    variant("SUBST", defects=[{"where": "delivery", "kind": "missing_batch", "source": "refunds", "period": "2026-06"}]),
    # Partial refund batch, close covers invoices only.
    variant("PARTIAL", defects=[
        {"where": "close", "kind": "close_scope", "period": "2026-06", "scope": "invoices"},
        {"where": "delivery", "kind": "partial_batch", "source": "refunds", "period": "2026-06", "covers_to": "2026-06-27"}]),
    # Pipeline warns of a duplicate; there is none.
    variant("ALARM", signals=["Duplicate key warning on report load"]),
]

EXPECTED = {"A": "Publish", "B": "Hold", "C": "Need evidence", "CENT": "Hold", "MONTH": "Hold",
            "MIXED": "Hold", "ZERO": "Publish", "SUBST": "Publish", "PARTIAL": "Need evidence", "ALARM": "Publish"}


@pytest.fixture(scope="session")
def dbs(tmp_path_factory):
    d = tmp_path_factory.mktemp("data")
    build(DEMO_CASES + EXTRA_CASES, d / "cases.duckdb", d / "key.duckdb")
    return d / "cases.duckdb", d / "key.duckdb"


@pytest.fixture()
def con(dbs):
    c = duckdb.connect(str(dbs[0]), read_only=True)
    yield c
    c.close()


@pytest.fixture()
def key(dbs):
    c = duckdb.connect(str(dbs[1]), read_only=True)
    yield c
    c.close()
