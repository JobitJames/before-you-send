"""AI reviewer loop, tested with a fake client so no API key is needed."""
import json
from types import SimpleNamespace

from sim.models import Evidence
from sim.review import load_context, run_review
from sim.reviewers.ai import AIChooser, ReplayChooser, state_prompt


class Block(SimpleNamespace):
    def model_dump(self, **kw):
        return {k: v for k, v in vars(self).items()}


class FakeClient:
    """Returns scripted replies: a check ID, 'TEXT:<sentence>', or 'NONE' (no tool call)."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **kw):
        self.calls.append(kw)
        item = self.script.pop(0)
        if item.startswith("TEXT:"):
            content = [Block(type="text", text=item[5:])]
        elif item == "NONE":
            content = [Block(type="text", text="I think C4.")]
        else:
            content = [Block(type="tool_use", id=f"tu_{len(self.calls)}", name="choose_check",
                             input={"check": item, "reason": f"Reason for {item}."})]
        usage = SimpleNamespace(model_dump=lambda: {"input_tokens": 10, "output_tokens": 5})
        return SimpleNamespace(content=content, stop_reason="tool_use", model="fake-model", usage=usage)


def test_ai_picks_c4_first_on_b(con, tmp_path):
    client = FakeClient(["C4"])
    log = tmp_path / "B.jsonl"
    run = run_review(con, "B", AIChooser(client, model="fake-model", log_path=log))
    assert run.decision.outcome == "Hold" and [s.check_id for s in run.steps] == ["C4"]
    rec = json.loads(log.read_text().splitlines()[0])
    assert rec["choice"] == "C4" and rec["usage"]["input_tokens"] == 10
    # The model never sees raw rows.
    assert "rows" not in client.calls[0]["messages"][0]["content"]


def test_repeated_choice_is_corrected_once(con):
    client = FakeClient(["C1", "C1", "C4"])
    run = run_review(con, "B", AIChooser(client, model="fake-model"))
    assert [s.check_id for s in run.steps] == ["C1", "C4"]
    assert client.calls[2]["messages"][-1]["content"][0]["is_error"] is True


def test_second_mistake_means_stop(con):
    client = FakeClient(["NONE", "NONE"])
    run = run_review(con, "A", AIChooser(client, model="fake-model"))
    assert run.stopped_by == "stop" and run.decision.outcome == "Review incomplete"


def test_fact_guard_rejects_invented_numbers(con, tmp_path):
    log = tmp_path / "A.jsonl"
    client = FakeClient(["C1", "C4", "C2", "TEXT:Net sales rose 25% to $121,000.00."])
    chooser = AIChooser(client, model="fake-model", log_path=log)
    run = run_review(con, "A", chooser)
    ev = Evidence(context=load_context(con, "A"), results=[s.result for s in run.steps])
    run = chooser.explain(run, ev)
    assert run.explanation is None and len(run.explanation_rejected) == 2 and chooser.misses == 1


def test_fact_guard_accepts_grounded_text_and_replay_works(con, tmp_path):
    log = tmp_path / "A.jsonl"
    text = ("Huron Line Hardware's net sales rose 20% from $100,000.00 to $120,000.00, driven by $24,000.00 more "
            "invoices and $4,000.00 more refunds. All 57 documents match the close.")
    client = FakeClient(["C1", "C4", "C2", "TEXT:" + text])
    chooser = AIChooser(client, model="fake-model", log_path=log)
    run = run_review(con, "A", chooser)
    ev = Evidence(context=load_context(con, "A"), results=[s.result for s in run.steps])
    assert chooser.explain(run, ev).explanation == text
    replay = ReplayChooser(log)
    rerun = run_review(con, "A", replay)
    assert [s.check_id for s in rerun.steps] == ["C1", "C4", "C2"]
    assert replay.explain(rerun, ev).explanation == text


def test_prompt_shows_notes_and_rules_state(con):
    ev = Evidence(context=load_context(con, "ALARM"))
    p = state_prompt(ev, 3)
    assert "Duplicate key warning" in p and "not decided yet" in p
