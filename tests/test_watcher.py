"""Month-end file watcher: waits for settled files, one alert per missing file at cutoff, reruns on arrival."""
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "scripts"))

from sim.watcher import Watcher, read_state  # noqa: E402

FIX = ROOT / "tests" / "fixtures" / "watch_case_c"
T0 = 1_783_000_000.0
CUTOFF = T0 + 3600
JUNE = "10_june_credit_note_register.pdf"
ALERT = "June refund register missing. June net sales still unverified."


@pytest.fixture()
def folder(tmp_path, monkeypatch):
    import anthropic
    monkeypatch.setattr(anthropic, "Anthropic", lambda *a, **k: (_ for _ in ()).throw(AssertionError("AI called")))
    d = tmp_path / "june"
    d.mkdir()
    for p in (FIX / "at_cutoff").iterdir():
        shutil.copy(p, d / p.name)
    return d


def test_nothing_is_read_until_files_settle(folder):
    w = Watcher(folder, CUTOFF, settle_seconds=30)
    assert w.tick(T0) == [] and read_state(folder) is None
    assert w.tick(T0 + 29) == []
    out = w.tick(T0 + 30)
    assert out and out[0].startswith("Found 8 files. Ran the checks: Needs more evidence")


def test_a_file_still_being_written_holds_the_review(folder):
    w = Watcher(folder, CUTOFF, settle_seconds=30)
    w.tick(T0); w.tick(T0 + 60)
    data = (FIX / "arrives_later" / JUNE).read_bytes()
    (folder / JUNE).write_bytes(data[:500])
    assert w.tick(T0 + 120) == []
    with (folder / JUNE).open("ab") as f:
        f.write(data[500:])
    assert w.tick(T0 + 140) == []                      # changed 0 seconds ago
    assert w.tick(T0 + 165) == []                      # 25 seconds unchanged
    assert "arrived" in w.tick(T0 + 171)[0]            # 31 seconds unchanged


def test_temp_and_hidden_files_are_ignored(folder):
    (folder / "~$02_report_invoice_schedule.xlsx").write_bytes(b"lock")
    (folder / "10_june.pdf.crdownload").write_bytes(b"partial")
    (folder / ".DS_Store").write_bytes(b"x")
    w = Watcher(folder, CUTOFF, settle_seconds=30)
    w.tick(T0)
    assert w.tick(T0 + 30)[0].startswith("Found 8 files")


def test_case_c_one_alert_at_cutoff_then_one_rerun_on_arrival(folder):
    w = Watcher(folder, CUTOFF, settle_seconds=30)
    w.tick(T0); w.tick(T0 + 60)
    assert read_state(folder)["alerts"] == []          # no alert before the cutoff
    out = w.tick(CUTOFF)
    assert out == ["Cutoff reached.", f"ALERT: {ALERT}"]
    assert w.tick(CUTOFF + 900) == [] and w.tick(CUTOFF + 1800) == []      # never repeated
    rid = read_state(folder)["review_id"]

    shutil.copy(FIX / "arrives_later" / JUNE, folder / JUNE)
    w.tick(CUTOFF + 3600)
    out = w.tick(CUTOFF + 3631)
    assert out[0] == (f"{JUNE} arrived. Reran the checks: Needs more evidence. Now C1 passed, C2 passed.")
    assert out[1] == "Alert cleared: June refund register arrived."
    s = read_state(folder)
    assert s["review_id"] == rid                       # the same review, updated
    assert [a["text"] for a in s["alerts"]] == [ALERT] and s["alerts"][0]["resolved_at"]
    checks = {c["check_id"]: c["status"] for c in s["review"]["checks"]}
    assert checks == {"C1": "pass", "C2": "pass", "C3": "unavailable", "C4": "pass", "C5": "pass"}
    assert "June month-end close" in s["review"]["next_action"]          # now waiting on the close, not the file
    assert "Finance" in s["finance_decision"] and "never sends" in s["finance_decision"]
    events = [h["event"] for h in s["history"]]
    assert events[0].startswith("Found 8 files") and events[1] == "Cutoff reached." and events[2] == f"Alert: {ALERT}"


def test_restart_keeps_the_review_and_does_not_alert_twice(folder):
    w = Watcher(folder, CUTOFF, settle_seconds=30)
    w.tick(T0); w.tick(T0 + 60); w.tick(CUTOFF)
    w2 = Watcher(folder, CUTOFF, settle_seconds=30)    # e.g. the PC restarted
    w2.tick(CUTOFF + 10)
    out = w2.tick(CUTOFF + 60)
    assert not any(line.startswith("ALERT") for line in out)
    assert len(read_state(folder)["alerts"]) == 1


def test_file_in_before_cutoff_means_no_alert(folder):
    shutil.copy(FIX / "arrives_later" / JUNE, folder / JUNE)
    w = Watcher(folder, CUTOFF, settle_seconds=30)
    w.tick(T0); w.tick(T0 + 60)
    assert w.tick(CUTOFF) == ["Cutoff reached."]
    assert read_state(folder)["alerts"] == []


def test_demo_script_runs(tmp_path):
    import demo_watcher
    lines = []
    s = demo_watcher.run(tmp_path / "demo", show=lines.append)
    assert sum("ALERT" in line for line in lines) == 1
    assert any("Reran the checks" in line for line in lines)
    assert s["alerts"][0]["resolved_at"]


def test_watcher_page_demo_needs_no_key_or_folder():
    from streamlit.testing.v1 import AppTest

    def page():
        import app
        app.watcher_page()
    at = AppTest.from_function(page, default_timeout=60).run()
    at.button[0].click().run()
    html = " ".join(str(h.proto.body) for h in at.get("html"))
    assert ALERT in html and "Alert cleared" in html and "Waiting for Finance" in html
