"""AI-guided reviewer. The model picks the next check and writes the final explanation; nothing else.

It never sees raw tables, never does arithmetic, and never decides the release:
decide() in sim.rules does that, exactly as for the fixed checklist.
"""
from __future__ import annotations

import json
import os
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

from sim.checks.registry import CHECKS, menu_text
from sim.explain import fact_guard, template_explanation
from sim.fmt import money, month
from sim.models import Evidence, ReviewRun
from sim.rules import RULES_TEXT, decide

DEFAULT_MODEL = os.environ.get("REVIEW_MODEL", "claude-sonnet-5-5")
EFFORT = os.environ.get("REVIEW_EFFORT", "medium")
CHOICES = [*CHECKS.keys(), "STOP"]

SYSTEM = f"""You are the investigator in a sales-report release review. A monthly report claims a customer's net sales figures. Before Finance receives it, the review must reach one of: Publish, Hold, or Need evidence.

You do not do arithmetic and you do not decide the release. Code runs the checks and a fixed rules engine makes the decision from their results. Your only job at each step is to pick the single most useful next check, or STOP, using the choose_check tool. Always answer by calling choose_check exactly once.

You have a budget of at most three checks. A good investigator reaches a correct decision in as few checks as possible, never approves a report on partial evidence, and never stops before the rules engine has reached a decision unless no remaining check could help. Stopping early ends the review as "Review incomplete", which counts as a failure.

Net sales definition: invoiced sales before tax minus refunds and credit notes before tax, by document date.

Check menu:
{menu_text()}

Release rules (applied by code after every check):
{RULES_TEXT}"""

TOOL = {
    "name": "choose_check",
    "description": "Choose the next check to run (C1-C5), or STOP to end the review. Give a one-sentence reason a reader can follow.",
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {
            "check": {"type": "string", "enum": CHOICES},
            "reason": {"type": "string", "description": "One sentence explaining why this check is the most useful next step."},
        },
        "required": ["check", "reason"],
        "additionalProperties": False,
    },
}


def _jsonable(x: Any) -> Any:
    if isinstance(x, Decimal):
        return str(x)
    if isinstance(x, dict):
        return {k: _jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_jsonable(v) for v in x]
    return x


def state_prompt(ev: Evidence, budget_left: int) -> str:
    ctx = ev.context
    periods = sorted(ctx.reported)
    lines = [f"Customer: {ctx.customer_name} ({ctx.customer_id})"]
    lines += [f"Reported net sales, {month(p)} {p[:4]}: {money(ctx.reported[p])}" for p in periods]
    lines.append("Pipeline notes: " + ("; ".join(ctx.signals) if ctx.signals else "none"))
    lines.append("")
    if ev.results:
        lines.append("Results so far:")
        for r in ev.results:
            lines.append(f"- {r.check_id} {r.name}: {r.status.upper()}. {r.finding}")
            if r.numbers:
                lines.append(f"  numbers: {json.dumps(_jsonable(r.numbers))}")
            for n in r.notes:
                lines.append(f"  note: {n}")
    else:
        lines.append("Results so far: none. No check has run yet.")
    d = decide(ev)
    lines.append("")
    lines.append(f"Rules engine says: {d.outcome if d else 'not decided yet'}")
    lines.append(f"Checks already run: {', '.join(ev.ran) or 'none'}. Budget left: {budget_left} of 3.")
    lines.append("Call choose_check with the next check (one you have not run) or STOP.")
    return "\n".join(lines)


class AIChooser:
    def __init__(self, client, model: str = DEFAULT_MODEL, log_path: Path | None = None):
        self.client = client
        self.model = model
        self.name = "AI-guided"
        self.log_path = log_path
        self.misses = 0

    def _log(self, record: dict) -> None:
        if self.log_path:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a") as f:
                f.write(json.dumps(_jsonable(record)) + "\n")

    def _call(self, messages: list[dict]):
        return self.client.beta.messages.create(
            model=self.model,
            max_tokens=2000,
            system=SYSTEM,
            tools=[TOOL],
            messages=messages,
            output_config={"effort": EFFORT},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )

    def choose(self, ev: Evidence, budget_left: int) -> tuple[str, str]:
        prompt = state_prompt(ev, budget_left)
        messages: list[dict] = [{"role": "user", "content": prompt}]
        for attempt in range(2):
            t0 = time.time()
            resp = self._call(messages)
            latency = time.time() - t0
            tool_use = next((b for b in resp.content if b.type == "tool_use"), None)
            choice = tool_use.input.get("check") if tool_use else None
            reason = (tool_use.input.get("reason") if tool_use else "") or ""
            error = None
            if resp.stop_reason == "refusal":
                error = "refusal"
            elif choice not in CHOICES:
                error = "The reply did not call choose_check with a valid check."
            elif choice in ev.ran:
                error = f"{choice} has already run. Choose a check you have not run, or STOP."
            self._log({"type": "choose", "case_id": ev.context.case_id, "step": len(ev.ran) + 1,
                       "attempt": attempt + 1, "model": resp.model, "requested_model": self.model,
                       "prompt": prompt, "messages": messages if attempt else None,
                       "response": [b.model_dump() for b in resp.content], "stop_reason": resp.stop_reason,
                       "choice": choice, "reason": reason, "error": error,
                       "usage": resp.usage.model_dump(), "latency_s": round(latency, 3)})
            if error is None:
                return choice, reason
            if error == "refusal" or attempt == 1:
                break
            messages = messages + [{"role": "assistant", "content": [b.model_dump(exclude_none=True) for b in resp.content]}]
            if tool_use:
                messages.append({"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": tool_use.id, "is_error": True, "content": error}]})
            else:
                messages.append({"role": "user", "content": error + " Call choose_check."})
        return "STOP", "The model did not return a valid new check after one correction, so the review stops."

    def explain(self, run: ReviewRun, ev: Evidence) -> ReviewRun:
        """One more call writes 2-3 sentences for Finance; the fact guard decides whether to show them."""
        facts = "\n".join(f"- {s.check_id} {s.result.name}: {s.result.status.upper()}. {s.result.finding}"
                          for s in run.steps)
        prompt = (f"Decision (made by the rules engine, not by you): {run.decision.outcome}\n"
                  f"Problem or result: {run.decision.headline}\nNext action: {run.decision.next_action}\n\n"
                  f"Check results:\n{facts}\n\n"
                  "Write two or three plain sentences for the Finance team that explain this decision. "
                  "Use only figures, document IDs and batch IDs that appear above, copied exactly. "
                  "Do not calculate any new numbers. Reply with the sentences only.")
        t0 = time.time()
        resp = self.client.beta.messages.create(
            model=self.model, max_tokens=2000, messages=[{"role": "user", "content": prompt}],
            output_config={"effort": EFFORT}, betas=["server-side-fallback-2026-07-01"], fallbacks="default")
        text = "".join(b.text for b in resp.content if b.type == "text").strip()
        problems = ["refusal"] if resp.stop_reason == "refusal" else fact_guard(text, run, ev.context.reported)
        self._log({"type": "explain", "case_id": ev.context.case_id, "model": resp.model, "prompt": prompt,
                   "text": text, "fact_guard_problems": problems, "usage": resp.usage.model_dump(),
                   "latency_s": round(time.time() - t0, 3)})
        if problems:
            self.misses += 1
            return run.model_copy(update={"explanation": None, "explanation_rejected": problems})
        return run.model_copy(update={"explanation": text})


class ReplayChooser:
    """Replays a recorded AI run from its JSONL log, so the demo costs nothing per visitor."""

    def __init__(self, log_path: Path):
        records = [json.loads(l) for l in log_path.read_text().splitlines() if l.strip()]
        self.choices = [r for r in records if r["type"] == "choose" and r["error"] is None]
        self.final_stop = next((r for r in records if r["type"] == "choose" and r["choice"] == "STOP"), None)
        self.explanation = next((r for r in records if r["type"] == "explain"), None)
        self.model = records[0]["model"] if records else None
        self.name = "AI-guided (recorded run)"
        self._i = 0

    def choose(self, ev: Evidence, budget_left: int) -> tuple[str, str]:
        if self._i >= len(self.choices):
            return "STOP", "The recorded run ended here."
        r = self.choices[self._i]
        self._i += 1
        return r["choice"], r["reason"]

    def explain(self, run: ReviewRun, ev: Evidence) -> ReviewRun:
        if not self.explanation:
            return run
        problems = fact_guard(self.explanation["text"], run, ev.context.reported)  # re-checked on every replay
        if problems:
            return run.model_copy(update={"explanation": None, "explanation_rejected": problems})
        return run.model_copy(update={"explanation": self.explanation["text"]})
