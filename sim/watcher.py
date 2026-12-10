"""Month-end file watcher: watch a local folder, wait until files have finished saving, run the review,
raise one alert per missing file at the cutoff, and rerun the same review when files arrive.

No AI call is made here. Files are read with the same no-AI upload reader (sim/upload.py), and the same
five checks and release rules decide (run_all_checks). The watcher never sends anything: Finance decides.

State lives in <folder>/.before_you_send/review.json, so the app's watcher page and the command line
read the same review.
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sim.fmt import month
from sim.models import ReviewRun
from sim.review import run_all_checks
from sim.upload import UPLOAD_CASE, UploadError, find_sources, parse, to_duckdb

STATE_DIR = ".before_you_send"
STATE_FILE = "review.json"
SETTLE_SECONDS = 30
READABLE = {".xlsx", ".xlsm", ".csv", ".txt", ".pdf", ".docx", ".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff"}
TEMP_MARKS = ("~$", ".~", "~")
TEMP_ENDINGS = (".tmp", ".part", ".crdownload", ".partial", ".download")
FILE_NAME = {"invoices": "invoice register", "refunds": "refund register"}
SHOWN = {"Publish": "Publish", "Hold": "Hold (needs correction)", "Need evidence": "Needs more evidence",
         "Review incomplete": "Review incomplete"}
WORD = {"pass": "passed", "fail": "failed", "unavailable": "unavailable"}


def _ignored(p: Path) -> bool:
    n = p.name
    return (n.startswith(".") or n.startswith(TEMP_MARKS) or n.lower().endswith(TEMP_ENDINGS)
            or p.suffix.lower() not in READABLE or not p.is_file())


def alert_text(source: str, period: str, status: str = "missing") -> str:
    m = month(period)
    what = "incomplete" if status == "partial" else "missing"
    return f"{m} {FILE_NAME[source]} {what}. {m} net sales still unverified."


def _stamp(t: float) -> str:
    return datetime.fromtimestamp(t).isoformat(timespec="seconds")


@dataclass
class Seen:
    signature: tuple[int, int]     # (size, mtime_ns)
    since: float                   # when the watcher first saw this exact signature


class Watcher:
    """Call tick() on a timer. Everything it decides depends only on the folder and the time passed in,
    so tests and the demo can drive it with a fake clock."""

    def __init__(self, folder: str | Path, cutoff: datetime | float, settle_seconds: float = SETTLE_SECONDS):
        self.folder = Path(folder)
        self.cutoff = cutoff.timestamp() if isinstance(cutoff, datetime) else float(cutoff)
        self.settle = settle_seconds
        self.seen: dict[str, Seen] = {}
        self.state_path = self.folder / STATE_DIR / STATE_FILE
        self.state = self._load()

    # ---------------------------------------------------------------- state
    def _load(self) -> dict:
        if self.state_path.exists():
            return json.loads(self.state_path.read_text())
        return {"review_id": hashlib.sha256(str(self.folder.resolve()).encode()).hexdigest()[:10],
                "folder": str(self.folder.resolve()), "cutoff": _stamp(self.cutoff), "files": {},
                "review": None, "alerts": [], "history": [], "cutoff_passed": False,
                "finance_decision": "Waiting for Finance. The watcher never sends the report."}

    def _save(self) -> None:
        self.state_path.parent.mkdir(exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=2, default=str))
        tmp.replace(self.state_path)                       # readers never see a half-written file

    def _log(self, now: float, event: str) -> None:
        self.state["history"].append({"at": _stamp(now), "event": event})

    # ---------------------------------------------------------------- the loop
    def settled_files(self, now: float) -> tuple[dict[str, Path], list[str]]:
        """Files unchanged for settle_seconds, and the names still being written."""
        present = {p.name: p for p in sorted(self.folder.iterdir()) if not _ignored(p)}
        for name in list(self.seen):
            if name not in present:
                del self.seen[name]
        ready, busy = {}, []
        for name, p in present.items():
            st = p.stat()
            sig = (st.st_size, st.st_mtime_ns)
            if name not in self.seen or self.seen[name].signature != sig:
                self.seen[name] = Seen(sig, now)
            if now - self.seen[name].since >= self.settle and st.st_size > 0:
                ready[name] = p
            else:
                busy.append(name)
        return ready, busy

    def tick(self, now: float | None = None) -> list[str]:
        """One look at the folder. Returns what happened, for printing."""
        now = time.time() if now is None else now
        said: list[str] = []
        try:
            ready, busy = self.settled_files(now)
            digests = {n: hashlib.sha256(p.read_bytes()).hexdigest()[:12] for n, p in ready.items()}
        except OSError:                                    # a file locked mid-copy (Windows): look again next time
            return said
        changed = digests != self.state["files"] and not busy
        if changed:
            new = sorted(set(digests) - set(self.state["files"]))
            gone = sorted(set(self.state["files"]) - set(digests))
            edited = sorted(n for n in digests if n in self.state["files"] and digests[n] != self.state["files"][n])
            first = self.state["review"] is None
            self.state["files"] = digests
            what = []
            if first:
                what.append(f"Found {len(digests)} files")
            else:
                what += [f"{n} arrived" for n in new] + [f"{n} was updated" for n in edited] + \
                        [f"{n} was removed" for n in gone]
            said += self._review(now, "; ".join(what) or "Files changed")
        if now >= self.cutoff and not self.state["cutoff_passed"]:
            self.state["cutoff_passed"] = True
            self._log(now, "Cutoff reached.")
            said.append("Cutoff reached.")
            said += self._raise_alerts(now)
        if said:
            self._save()
        return said

    # ---------------------------------------------------------------- review and alerts
    def _review(self, now: float, why: str) -> list[str]:
        files = [(n, (self.folder / n).read_bytes()) for n in sorted(self.state["files"])]
        _, _, leftovers = find_sources(files)
        usable = [f for f in files if f[0] not in {lf.name for lf in leftovers}]
        skipped = [f"{lf.name} ({lf.reason})" for lf in leftovers]
        try:
            run = run_all_checks(to_duckdb(parse(usable)), UPLOAD_CASE)
        except UploadError as err:
            self.state["review"] = {"status": "blocked", "problems": err.problems, "at": _stamp(now)}
            msg = f"{why}. The files could not be checked yet: {err.problems[0]}"
            self._log(now, msg)
            return [msg]
        prev = self.state["review"] or {}
        before = prev.get("outcome")
        old = {c["check_id"]: c["status"] for c in prev.get("checks", [])}
        self.state["review"] = _summary(run, now) | {"skipped": skipped}
        verb = "Ran the checks" if before is None else "Reran the checks"
        change = "" if before in (None, run.decision.outcome) else f" (was {SHOWN[before]})"
        moved = [f"{c['check_id']} {WORD[c['status']]}" for c in self.state["review"]["checks"]
                 if old and old.get(c["check_id"]) != c["status"]]
        msg = (f"{why}. {verb}: {SHOWN[run.decision.outcome]}{change}."
               + (f" Now {', '.join(moved)}." if moved else ""))
        self._log(now, msg)
        out = [msg]
        if self.state["cutoff_passed"]:
            out += self._resolve_alerts(now)
            out += self._raise_alerts(now)
        return out

    def _missing_files(self) -> dict[str, tuple[str, str]]:
        r = self.state["review"] or {}
        return {f"{m['source']}:{m['period']}": (m["source"], m["period"], m.get("status", "missing"))
                for m in r.get("missing_files", [])}

    def _raise_alerts(self, now: float) -> list[str]:
        out = []
        open_keys = {a["key"] for a in self.state["alerts"] if a["resolved_at"] is None}
        for key, (source, period, status) in self._missing_files().items():
            if key in open_keys:
                continue                                   # one alert per missing file, never repeated
            text = alert_text(source, period, status)
            self.state["alerts"].append({"key": key, "text": text, "raised_at": _stamp(now), "resolved_at": None})
            self._log(now, f"Alert: {text}")
            out.append(f"ALERT: {text}")
        return out

    def _resolve_alerts(self, now: float) -> list[str]:
        out, still = [], self._missing_files()
        for a in self.state["alerts"]:
            if a["resolved_at"] is None and a["key"] not in still:
                a["resolved_at"] = _stamp(now)
                msg = f"Alert cleared: {a['text'].split('.')[0].replace(' missing', '').replace(' incomplete', '')} arrived."
                self._log(now, msg)
                out.append(msg)
        return out


def _summary(run: ReviewRun, now: float) -> dict:
    missing: dict[tuple[str, str], dict] = {}
    for step in run.steps:
        for m in step.result.missing:
            if m.batch_id is not None and m.status in ("missing", "partial"):
                missing.setdefault((m.source, m.period), {"source": m.source, "period": m.period,
                                                          "batch_id": m.batch_id, "status": m.status})
    return {"status": "reviewed", "at": _stamp(now), "outcome": run.decision.outcome,
            "headline": run.decision.headline, "next_action": run.decision.next_action,
            "checks": [{"check_id": s.check_id, "name": s.result.name, "status": s.result.status,
                        "finding": s.result.finding} for s in run.steps],
            "missing_files": list(missing.values())}


def read_state(folder: str | Path) -> dict | None:
    p = Path(folder) / STATE_DIR / STATE_FILE
    return json.loads(p.read_text()) if p.exists() else None
