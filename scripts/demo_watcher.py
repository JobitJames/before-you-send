"""Case C, end to end, on a fake clock so it runs in seconds:

1. The month-end files land in a folder before the cutoff, without the June refund register.
2. At the cutoff the watcher raises one alert: "June refund register missing. June net sales still unverified."
3. The June refund register is saved into the folder (in two writes, like a slow copy). The watcher waits
   until it has stopped changing for 30 seconds, then reruns the checks and updates the same review.

    python scripts/demo_watcher.py [folder]     (default: a new temporary folder)
"""
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sim.watcher import Watcher, read_state  # noqa: E402

FIX = ROOT / "tests" / "fixtures" / "watch_case_c"
T0 = datetime(2026, 7, 3, 16, 0).timestamp()          # one hour before a 17:00 cutoff


def run(folder: Path, show=print) -> dict:
    folder.mkdir(parents=True, exist_ok=True)
    for p in sorted((FIX / "at_cutoff").iterdir()):
        shutil.copy(p, folder / p.name)
    w = Watcher(folder, cutoff=T0 + 3600, settle_seconds=30)

    def at(minutes, label):
        for line in w.tick(T0 + minutes * 60):
            show(f"{label:>6}  {line}")

    at(0, "16:00")             # files seen, still settling
    at(1, "16:01")             # settled: first review
    at(30, "16:30")            # nothing new: nothing happens
    at(60, "17:00")            # cutoff: one alert
    at(75, "17:15")            # still missing: no second alert
    late = (FIX / "arrives_later" / "10_june_credit_note_register.pdf").read_bytes()
    target = folder / "10_june_credit_note_register.pdf"
    target.write_bytes(late[: len(late) // 2])          # half-copied
    at(120, "18:00")
    with target.open("ab") as f:                        # copy finishes
        f.write(late[len(late) // 2:])
    at(120.2, "18:00")         # changed again: wait
    at(120.4, "18:00")
    at(121, "18:01")           # unchanged for 30 seconds: rerun
    return read_state(folder)


if __name__ == "__main__":
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp(prefix="bys-watch-"))
    state = run(folder)
    r = state["review"]
    print(f"\nFolder: {folder}\nReview: {r['outcome']}. {r['headline']}\nNext: {r['next_action']}")
    print("Alerts:", [(a["text"], "cleared" if a["resolved_at"] else "open") for a in state["alerts"]])
    print("Finance:", state["finance_decision"])
