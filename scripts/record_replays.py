"""Record the AI-guided runs for Reports A, B and C once, so the demo replays them for free.

    ant auth login        # or: export ANTHROPIC_API_KEY=...
    python scripts/record_replays.py

Writes data/replays/{A,B,C}.jsonl: every prompt, response, token count and latency.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import anthropic  # noqa: E402
import duckdb  # noqa: E402

from sim.models import Evidence  # noqa: E402
from sim.review import load_context, run_review  # noqa: E402
from sim.reviewers.ai import DEFAULT_MODEL, AIChooser  # noqa: E402

if __name__ == "__main__":
    client = anthropic.Anthropic()
    con = duckdb.connect(str(ROOT / "data" / "demo.duckdb"), read_only=True)
    for case_id in ("A", "B", "C"):
        log = ROOT / "data" / "replays" / f"{case_id}.jsonl"
        log.unlink(missing_ok=True)
        chooser = AIChooser(client, model=DEFAULT_MODEL, log_path=log)
        run = run_review(con, case_id, chooser)
        run = chooser.explain(run, Evidence(context=load_context(con, case_id), results=[s.result for s in run.steps]))
        print(f"Report {case_id}: {run.decision.outcome} in {len(run.steps)} checks "
              f"({', '.join(s.check_id for s in run.steps)}); "
              f"explanation {'kept' if run.explanation else 'replaced: ' + '; '.join(run.explanation_rejected)}")
