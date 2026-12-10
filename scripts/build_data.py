"""Build data/demo.duckdb and data/answer_key.duckdb from the demo specs."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sim.cases.demo import DEMO_CASES  # noqa: E402
from sim.generator import build  # noqa: E402

if __name__ == "__main__":
    build(DEMO_CASES, ROOT / "data" / "demo.duckdb", ROOT / "data" / "answer_key.duckdb")
    print("Built data/demo.duckdb and data/answer_key.duckdb")
