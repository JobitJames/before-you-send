"""The answer key is written by hand rules; running every check is only a cross-check."""
import ast
from pathlib import Path

import pytest

from conftest import EXPECTED
from sim.checks.registry import run_check
from sim.models import Evidence
from sim.review import load_context
from sim.rules import decide


def test_answer_key_module_cannot_see_the_checks_or_rules():
    src = Path(__file__).resolve().parents[1] / "sim" / "answer_key.py"
    imports = [n for n in ast.walk(ast.parse(src.read_text())) if isinstance(n, (ast.Import, ast.ImportFrom))]
    names = {getattr(n, "module", None) or a.name for n in imports for a in n.names}
    assert not any(m and (m.startswith("sim.checks") or m.startswith("sim.rules") or m.startswith("sim.review"))
                   for m in names), names


@pytest.mark.parametrize("case_id", list(EXPECTED))
def test_key_matches_expected(key, case_id):
    assert key.execute("SELECT true_decision FROM answer_key WHERE case_id = ?", [case_id]).fetchone()[0] == EXPECTED[case_id]


@pytest.mark.parametrize("case_id", list(EXPECTED))
def test_all_five_checks_cross_check_the_key(con, key, case_id):
    ev = Evidence(context=load_context(con, case_id),
                  results=[run_check(con, c, case_id) for c in ["C1", "C2", "C3", "C4", "C5"]])
    truth = key.execute("SELECT true_decision FROM answer_key WHERE case_id = ?", [case_id]).fetchone()[0]
    assert decide(ev).outcome == truth


def test_reviewers_cannot_read_the_key(con):
    tables = {r[0] for r in con.execute("SELECT table_name FROM information_schema.tables").fetchall()}
    assert "answer_key" not in tables
