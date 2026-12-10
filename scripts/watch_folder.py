"""Watch a month-end folder and keep one Before You Send review up to date. No AI calls; nothing is sent.

    python scripts/watch_folder.py "C:\\Month end\\June" --cutoff "2026-07-03 17:00"

Files count only once they have stopped changing for --settle seconds (default 30), so a file still
copying or saving is never read half-written. At the cutoff, one alert is raised for each missing file.
When a file arrives later, the checks rerun and the same review is updated. Finance decides what to send.
Open the app's "Month-end watcher" page with BEFORE_YOU_SEND_WATCH_DIR set to the same folder to see it.
"""
import argparse
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sim.watcher import SETTLE_SECONDS, Watcher  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder")
    ap.add_argument("--cutoff", required=True, help='Local time, e.g. "2026-07-03 17:00"')
    ap.add_argument("--settle", type=float, default=SETTLE_SECONDS, help="Seconds a file must stay unchanged")
    ap.add_argument("--every", type=float, default=5, help="Seconds between looks at the folder")
    ap.add_argument("--once", action="store_true", help="Look once and exit")
    a = ap.parse_args()
    w = Watcher(a.folder, datetime.fromisoformat(a.cutoff), a.settle)
    print(f"Watching {w.folder} (cutoff {a.cutoff}, files count after {a.settle:g}s unchanged). Ctrl+C to stop.")
    while True:
        for line in w.tick():
            print(f"[{datetime.now():%H:%M:%S}] {line}", flush=True)
        if a.once:
            break
        time.sleep(a.every)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
