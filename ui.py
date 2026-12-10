"""Shared screen pieces: house style, header, report card, review panel, recommendation."""
from __future__ import annotations

import html
import os
from decimal import Decimal
from pathlib import Path
from typing import Callable

import duckdb
import pandas as pd
import streamlit as st

from sim.checks.registry import CHECKS
from sim.fmt import money, month, pct, signed_money
from sim.models import CaseContext, Evidence, ReviewRun
from sim.review import load_context, run_all_checks, run_review
from sim.reviewers.ai import DEFAULT_MODEL, AIChooser, ReplayChooser
from sim.reviewers.fixed import FixedChecklist
from sim import settings
from sim.rules import RULES_TEXT

ROOT = Path(__file__).resolve().parent
TONE = {"pass": "ok", "fail": "bad", "unavailable": "warn",
        "Publish": "ok", "Hold": "bad", "Need evidence": "warn", "Review incomplete": "muted"}
DISPLAY = {"Publish": "Publish", "Hold": "Hold (needs correction)", "Need evidence": "Needs more evidence",
           "Review incomplete": "Review incomplete"}
STATUS_WORD = {"pass": "Passed", "fail": "Failed", "unavailable": "Unavailable"}
OUTCOME_NOTE = {"Publish": "Cleared for Finance", "Hold": "Do not send", "Need evidence": "Request records first",
                "Review incomplete": "No decision reached"}

CSS = """
<style>
:root {
  --ink: #0B1B33; --ink-2: #5A6478; --ink-3: #8A93A6; --line: #E3E6EC; --soft: #F4F5F8;
  --pink: #E5306B; --pink-soft: #FDECF2;
  --ok: #12805C; --bad: #D92D50; --warn: #B86E00; --muted: #8A93A6;
  --shadow: 0 1px 2px rgba(11,27,51,.04), 0 12px 32px -12px rgba(11,27,51,.14);
}
[data-testid="stMainBlockContainer"] { max-width: 1040px; padding-top: 4.4rem; }
[data-testid="stHeader"] { background: rgba(255,255,255,.92); border-bottom: 1px solid var(--line); }
.stApp { background:
  linear-gradient(#F7F8FA 1px, transparent 1px) 0 0 / 100% 64px,
  linear-gradient(90deg, #F7F8FA 1px, transparent 1px) 0 0 / 64px 100%, #fff; }
h1, h2, h3 { letter-spacing: -0.02em; }

/* hero */
.hero { text-align: center; margin: 1.2rem auto 1.6rem; max-width: 780px; }
.hero .kick { color: var(--pink); font-weight: 700; font-size: 2.6rem; line-height: 1.1; letter-spacing: -0.03em; }
.hero h1 { color: var(--ink); font-weight: 700; font-size: 2.6rem !important; line-height: 1.1; margin: 0; padding: .1rem 0 0; letter-spacing: -0.03em; }
.hero p { color: var(--ink-2); font-size: 1.05rem; margin: .9rem auto 0; max-width: 620px; }

/* pill tabs (segmented controls) */
[role="radiogroup"]:has(button[data-variant="segmented_control"]) { gap: .5rem; border: 0 !important; background: transparent; }
button[data-variant="segmented_control"] {
  border-radius: 10px !important; border: 1px solid transparent !important; background: var(--soft) !important;
  color: var(--ink-2) !important; padding: .35rem 1rem !important; font-weight: 500; box-shadow: none !important; }
button[data-variant="segmented_control"][aria-checked="true"] {
  background: #fff !important; color: var(--ink) !important; border-color: var(--line) !important;
  box-shadow: inset 0 2px 0 var(--pink), 0 1px 3px rgba(11,27,51,.08) !important; }
.st-key-tabs { align-items: center !important; justify-content: center; }
.st-key-tabs .stElementContainer { align-self: center !important; width: auto !important; }

/* framed window card */
.win { background: #fff; border: 1px solid var(--line); border-radius: 16px; box-shadow: var(--shadow); overflow: hidden; }
.win .bar { display: flex; align-items: center; gap: .75rem; padding: .7rem 1.1rem; border-bottom: 1px solid var(--line); }
.win .dots i { display: inline-block; width: 9px; height: 9px; border-radius: 50%; background: #DADDE4; margin-right: 5px; }
.win .bar .ttl { color: var(--ink-2); font-size: .9rem; }
.pill { margin-left: auto; display: inline-flex; align-items: center; gap: .4rem; font-size: .78rem; color: var(--ink);
        border: 1px solid var(--line); border-radius: 999px; padding: .18rem .65rem; background: #fff; white-space: nowrap; }
.dot { display: inline-block; width: 7px; height: 7px; border-radius: 50%; background: var(--muted); flex: none; }
.dot.ok { background: var(--ok); } .dot.bad { background: var(--bad); } .dot.warn { background: var(--warn); }
.dot.pink { background: var(--pink); }
.win .body { display: grid; grid-template-columns: 5fr 7fr; gap: 2.5rem; padding: 2.2rem 2rem 2rem; align-items: center; }
.big .k { color: var(--ink-2); font-size: .9rem; }
.big .v { font-weight: 700; font-size: 2.9rem; letter-spacing: -0.03em; line-height: 1.1; margin: .2rem 0 .35rem; font-variant-numeric: tabular-nums; }
.big .d { color: var(--ink); font-size: .95rem; }
.big .meta { margin-top: 1rem; font-size: .85rem; color: var(--ink); display: flex; align-items: center; gap: .45rem; }
.big .fine { margin-top: .9rem; font-size: .8rem; color: var(--ink-3); }
.rows { width: 100%; border-collapse: collapse; font-size: .9rem; }
.rows td { padding: .55rem 0; border-bottom: 1px solid var(--line); vertical-align: middle; }
.rows td.lab { width: 34%; } .rows td.num { text-align: right; width: 22%; font-variant-numeric: tabular-nums; font-weight: 500; padding-right: 1rem; }
.rows td.st { width: 20%; font-size: .8rem; color: var(--ink); white-space: nowrap; }
.rows td.st .dot { margin-right: .4rem; }
.track { height: 3px; background: var(--line); border-radius: 2px; margin-right: 1.2rem; }
.track b { display: block; height: 3px; background: var(--ink); border-radius: 2px; }
.rows tr.tot td { border-bottom: 0; border-top: 1.5px solid var(--ink); font-weight: 600; }
.win .foot { border-top: 1px solid var(--line); padding: .8rem 1.1rem; display: flex; justify-content: space-between;
             align-items: center; font-size: .82rem; color: var(--ink-3); }

/* section heading */
.sec { display: flex; align-items: baseline; gap: .7rem; margin: 2.4rem 0 .4rem; }
.sec .t { font-weight: 700; font-size: 1.45rem; letter-spacing: -0.02em; color: var(--ink); }
.sec .aside { margin-left: auto; font-size: .85rem; color: var(--ink-3); }

/* check list */
.meter { font-size: .82rem; color: var(--ink-2); margin: .1rem 0 .8rem; display: flex; align-items: center; gap: .6rem; }
.meter .track { width: 120px; margin: 0; } .meter .track b { background: var(--pink); }
.chk { display: grid; grid-template-columns: 2.2rem 1fr auto; gap: .15rem .7rem; align-items: baseline; }
.chk .n { color: var(--ink-3); font-weight: 600; font-size: .9rem; }
.chk .name { font-weight: 600; } .chk .name span { color: var(--ink-3); font-weight: 500; margin-right: .5rem; }
.chk .why, .chk .body, .chk .note { grid-column: 2 / 4; }
.chk .why { font-size: .84rem; color: var(--ink-3); }
.chk .body { margin-top: .35rem; color: var(--ink); }
.chk .note { font-size: .82rem; color: var(--ink-2); background: var(--soft); border-radius: 8px; padding: .4rem .7rem; margin-top: .45rem; }
div[class*="st-key-chk-"] { box-shadow: var(--shadow); background: #fff; border-radius: 14px; }

/* verdict */
.verdict .body { grid-template-columns: 1fr; gap: 0; padding: 1.8rem 2rem; }
.verdict .o { font-weight: 700; font-size: 2.6rem; letter-spacing: -0.03em; line-height: 1.1; margin: .15rem 0 .5rem; }
.verdict.ok .o { color: var(--ok); } .verdict.bad .o { color: var(--bad); } .verdict.warn .o { color: var(--warn); }
.verdict .h { font-weight: 600; font-size: 1.02rem; }
.verdict .act { margin-top: .7rem; display: inline-block; background: var(--pink-soft); color: var(--ink); border-radius: 10px; padding: .5rem .9rem; }
.verdict .act b { color: var(--pink); margin-right: .4rem; }
.verdict .rule { margin-top: .8rem; font-size: .82rem; color: var(--ink-3); }
.quote { border-left: 3px solid var(--pink); padding: .2rem 0 .2rem .9rem; margin-top: 1rem; }

/* upload */
.steps { display: grid; grid-template-columns: repeat(3, 1fr); gap: 1rem; margin: .4rem 0 1.2rem; }
.steps > div { padding: 1.1rem 1.2rem; background: #fff; border: 1px solid var(--line); border-radius: 14px; box-shadow: var(--shadow); }
.steps .k { display: inline-block; font-size: .72rem; font-weight: 600; color: var(--pink); background: var(--pink-soft); border-radius: 999px; padding: .1rem .55rem; }
.steps .v { font-weight: 600; margin: .55rem 0 .2rem; }
.steps .d { font-size: .85rem; color: var(--ink-2); }
.probs { border: 1px solid #F5C2CF; background: #FFF6F8; border-radius: 14px; padding: 1rem 1.3rem; }
.probs .t { font-weight: 600; color: var(--bad); }
.probs ul { margin: .5rem 0 0 1rem; } .probs li { margin: .2rem 0; font-size: .92rem; }
.okbox { display: flex; gap: .6rem; align-items: center; border: 1px solid var(--line); background: #fff; border-radius: 12px; padding: .7rem 1rem; font-size: .92rem; }
.notebox { margin-top: .5rem; background: #FFF8EC; border-radius: 10px; padding: .55rem .9rem; font-size: .88rem; color: var(--ink-2); }

/* widgets */
.stButton button[kind="primary"], .stDownloadButton button { font-weight: 600; }
.stButton button[kind="primary"] { box-shadow: 0 6px 16px -6px rgba(229,48,107,.6); }
[data-testid="stExpander"] details { background: #fff; border-radius: 12px; }
[data-testid="stFileUploaderDropzone"] { background: #fff; border: 1.5px dashed #C9CED8; border-radius: 14px; }
[data-testid="stSidebar"] { border-right: 1px solid var(--line); }
.side-k { font-size: .75rem; font-weight: 600; color: var(--pink); text-transform: uppercase; letter-spacing: .08em; }
footer { visibility: hidden; }
@media (max-width: 760px) { .win .body { grid-template-columns: 1fr; } .steps { grid-template-columns: 1fr; }
  .hero .kick, .hero h1 { font-size: 1.9rem !important; } }
</style>
"""


def e(s) -> str:
    return html.escape(str(s))


FONT_DIR = Path(__file__).resolve().parent / "static" / "fonts"
FONTS = [("Poppins", 400, "poppins-latin-400-normal"), ("Poppins", 500, "poppins-latin-500-normal"),
         ("Poppins", 600, "poppins-latin-600-normal"), ("Poppins", 700, "poppins-latin-700-normal"),
         ("IBM Plex Mono", 400, "ibm-plex-mono-latin-400-normal"), ("IBM Plex Mono", 500, "ibm-plex-mono-latin-500-normal")]


@st.cache_resource
def font_css() -> str:
    """The fonts inlined, so the look does not depend on .streamlit/config.toml or static file serving.
    A missing font file falls back to the system font."""
    import base64
    out = []
    for family, weight, name in FONTS:
        f = FONT_DIR / f"{name}.woff2"
        if f.exists():
            out.append(f"@font-face {{ font-family: '{family}'; font-weight: {weight}; font-style: normal; "
                       f"font-display: swap; src: url(data:font/woff2;base64,{base64.b64encode(f.read_bytes()).decode()}) "
                       "format('woff2'); }")
    return "\n".join(out)


# The app is designed light. These rules hold even if the theme in .streamlit/config.toml is missing and the
# visitor's browser prefers dark mode (Streamlit would then draw light text on this white page).
LIGHT = """
.stApp, [data-testid="stHeader"], [data-testid="stSidebar"], [data-testid="stBottomBlockContainer"] {
  color: var(--ink) !important; color-scheme: light; }
.stApp *:not([data-testid="stIconMaterial"]):not([class*="material-symbols"]):not(code):not(pre):not(pre *) {
  font-family: 'Poppins', system-ui, -apple-system, 'Segoe UI', sans-serif; }
code, pre, pre *, .stCode * { font-family: 'IBM Plex Mono', ui-monospace, 'Cascadia Mono', Consolas, monospace !important; }
.stApp { background-color: #fff; }
[data-testid="stSidebar"] { background: #F7F8FA !important; }
[data-testid="stMarkdownContainer"], [data-testid="stMarkdownContainer"] p, [data-testid="stMarkdownContainer"] li,
[data-testid="stMarkdownContainer"] strong, [data-testid="stWidgetLabel"], [data-testid="stWidgetLabel"] *,
[data-testid="stCheckbox"] label, [data-testid="stCheckbox"] span, .stApp h1, .stApp h2, .stApp h3, .stApp h4,
[data-testid="stExpander"] summary, [data-testid="stExpander"] summary * { color: var(--ink) !important; }
[data-testid="stCaptionContainer"], [data-testid="stCaptionContainer"] * { color: var(--ink-2) !important; }
[data-testid="stExpander"] details { background: #fff !important; border-color: var(--line) !important; }
[data-testid="stExpander"] summary:hover * { color: var(--pink) !important; }
[data-testid="stVerticalBlockBorderWrapper"] { border-color: var(--line) !important; }
/* top navigation */
[data-testid="stHeader"] a, [data-testid="stHeader"] a span, [data-testid="stHeader"] button { color: var(--ink-2) !important; }
[data-testid="stHeader"] a[aria-current="page"], [data-testid="stHeader"] a[aria-current="page"] span { color: var(--ink) !important; }
[data-testid="stHeader"] a[aria-current="page"] { background: var(--soft) !important; }
/* inputs */
[data-baseweb="select"] > div, [data-baseweb="input"], [data-baseweb="input"] input, textarea {
  background: #fff !important; color: var(--ink) !important; border-color: var(--line) !important; }
[data-baseweb="select"] *, [data-baseweb="input"] * { color: var(--ink) !important; }
[data-baseweb="popover"] ul, [data-baseweb="popover"] li, [data-baseweb="menu"] { background: #fff !important; color: var(--ink) !important; }
[data-baseweb="popover"] li:hover, [data-baseweb="popover"] li[aria-selected="true"] { background: var(--soft) !important; }
[data-baseweb="checkbox"] > div:first-child, [data-testid="stCheckbox"] [data-baseweb="checkbox"] span { border-color: var(--ink-3); }
/* file uploader */
[data-testid="stFileUploaderDropzone"] { background: #fff !important; color: var(--ink) !important; border-color: var(--line) !important; }
[data-testid="stFileUploaderDropzone"] *, [data-testid="stFileUploaderFile"] *, [data-testid="stFileUploaderDropzoneInstructions"] * {
  color: var(--ink-2) !important; }
[data-testid="stFileUploaderDropzone"] button { background: var(--ink) !important; color: #fff !important; border: 0 !important; }
[data-testid="stFileUploaderDropzone"] button * { color: #fff !important; }
/* buttons */
.stApp button[kind="secondary"], .stApp button[data-testid="stBaseButton-secondary"],
.stApp [data-testid="stDownloadButton"] button { background: #fff !important; color: var(--ink) !important; border: 1px solid var(--line) !important; }
.stApp button[kind="secondary"] *, .stApp button[data-testid="stBaseButton-secondary"] *,
.stApp [data-testid="stDownloadButton"] button * { color: var(--ink) !important; }
.stApp button[kind="primary"], .stApp button[data-testid="stBaseButton-primary"] {
  background: var(--pink) !important; color: #fff !important; border: 0 !important; }
.stApp button[kind="primary"] *, .stApp button[data-testid="stBaseButton-primary"] * { color: #fff !important; }
.stApp button:disabled { opacity: .45; }
[data-testid="stAlert"] { color: var(--ink) !important; }
/* dark-browser fallbacks (when the theme file is missing) */
.stApp [data-testid="stExpander"] summary, .stApp [data-testid="stExpander"] details[open] > summary,
.stApp [data-testid="stExpanderDetails"] { background: #fff !important; color: var(--ink) !important; }
.stApp [data-testid="stExpander"] summary:hover { background: var(--soft) !important; }
.stApp [data-testid="stFileUploaderFile"], .stApp [data-testid="stFileUploaderFile"] > div,
.stApp section[data-testid="stFileUploader"] ul, .stApp section[data-testid="stFileUploader"] li {
  background: #fff !important; color: var(--ink) !important; }
.stApp [data-testid="stFileUploaderFile"] * { color: var(--ink) !important; }
.stApp [data-testid="stFileUploaderFile"] button, .stApp [data-testid="stFileUploaderDeleteBtn"] button {
  background: transparent !important; }
.stApp [data-testid="stSelectbox"] [data-baseweb="select"], .stApp [data-testid="stSelectbox"] [data-baseweb="select"] div,
.stApp [data-testid="stMultiSelect"] [data-baseweb="select"] div {
  background-color: #fff !important; color: var(--ink) !important; }
.stApp [data-testid="stSelectbox"] [data-baseweb="select"] > div { border: 1px solid var(--line) !important; }
.stApp [data-testid="stSelectbox"] svg, [data-baseweb="select"] svg { fill: var(--ink-2) !important; color: var(--ink-2) !important; }
[data-baseweb="popover"], [data-baseweb="popover"] > div, [data-baseweb="popover"] [role="listbox"] {
  background: #fff !important; color: var(--ink) !important; }
[data-baseweb="popover"] li * { color: var(--ink) !important; }
.stApp [data-testid="stSelectbox"] div[class*="st-emotion-cache"] { background-color: #fff !important; color: var(--ink) !important; }
.stApp [data-testid="stSelectbox"] * { color: var(--ink) !important; }
.stApp [data-testid="stFileChip"] { background: #fff !important; color: var(--ink) !important; border: 1px solid var(--line) !important; }
.stApp [data-testid="stFileChip"] * { color: var(--ink) !important; }
.stApp [data-testid="stFileChip"] > div:first-child { background: var(--soft) !important; }
.stApp [data-testid="stFileUploader"] [data-testid="stBaseButton-minimal"],
.stApp [data-testid="stFileUploader"] [data-testid="stBaseButton-borderlessIcon"] { background: transparent !important; color: var(--ink-2) !important; }
.stApp [data-testid="stFileUploader"] [data-testid="stBaseButton-minimal"] *,
.stApp [data-testid="stFileUploader"] [data-testid="stBaseButton-borderlessIcon"] * { color: var(--ink-2) !important; }
"""


def style() -> None:
    st.html("<style>" + font_css() + LIGHT + "</style>" + CSS)


def hero(kicker: str, title: str, lede: str) -> None:
    st.html(f"<div class='hero'><div class='kick'>{e(kicker)}</div><h1>{e(title)}</h1><p>{e(lede)}</p></div>")


def section(title: str, aside: str = "") -> None:
    st.html(f"<div class='sec'><span class='t'>{e(title)}</span><span class='aside'>{e(aside)}</span></div>")


def frame(rows: list[dict]) -> pd.DataFrame:
    return pd.DataFrame(rows).astype(str).replace({"None": "", "NaT": "", "<NA>": ""})


def display_rules(text: str) -> str:
    return text.replace("Hold if", "Hold (needs correction) if").replace("Need evidence", "Needs more evidence")


def window(title: str, pill: str, pill_tone: str, body: str, foot: str = "", cls: str = "") -> str:
    return (f"<div class='win {cls}'><div class='bar'><span class='dots'><i></i><i></i><i></i></span>"
            f"<span class='ttl'>{e(title)}</span><span class='pill'><span class='dot {pill_tone}'></span>{e(pill)}</span></div>"
            f"<div class='body'>{body}</div>" + (f"<div class='foot'>{foot}</div>" if foot else "") + "</div>")


# ------------------------------------------------------------------ report card
def schedule_lines(con: duckdb.DuckDBPyConnection, case_id: str) -> list[tuple]:
    return con.execute("SELECT period, doc_type, COUNT(*), SUM(amount_pre_tax) FROM report_schedule "
                       "WHERE case_id = ? GROUP BY 1, 2 ORDER BY 1, 2 DESC", [case_id]).fetchall()


def report_card(ctx: CaseContext, lines: list[tuple], company: str, outcome: str | None = None) -> None:
    periods = sorted(ctx.reported)
    p0, p1 = periods[0], periods[-1]
    v0, v1 = ctx.reported[p0], ctx.reported[p1]
    change = (f"{signed_money(v1 - v0)} ({pct(v1 - v0, v0)}) vs {month(p0)}" if len(periods) > 1
              else "Single month report")
    n_docs = sum(r[2] for r in lines)
    big = (f"<div class='big'><div class='k'>{month(p1)} {p1[:4]} net sales, as reported</div>"
           f"<div class='v'>{money(v1)}</div><div class='d'>{e(change)}</div>"
           f"<div class='meta'><span class='dot pink'></span>{e(ctx.customer_name)} · {e(ctx.customer_id)} · "
           f"{n_docs} schedule lines</div>"
           f"<div class='fine'>Net sales are invoiced sales before tax, minus refunds and credit notes before tax, "
           f"by document date. {e(company)}.</div></div>")
    top = max((abs(r[3]) for r in lines), default=Decimal(1)) or Decimal(1)
    rows = ""
    for p, t, n, amt in lines:
        label = f"{month(p)} {'invoices' if t == 'INV' else 'credit notes'}"
        w = float(abs(amt) / top * 100)
        sign = "" if t == "INV" else "-"
        rows += (f"<tr><td class='lab'>{e(label)}</td><td><div class='track'><b style='width:{w:.1f}%'></b></div></td>"
                 f"<td class='num'>{sign}{money(amt)}</td>"
                 f"<td class='st'><span class='dot'></span>{n} doc{'s' if n != 1 else ''}</td></tr>")
    rows += (f"<tr class='tot'><td class='lab'>Net, {month(p1)}</td><td></td>"
             f"<td class='num'>{money(v1)}</td><td class='st'></td></tr>")
    table = f"<table class='rows'>{rows}</table>"
    pill, tone = ("Awaiting review", "pink") if outcome is None else (DISPLAY[outcome], TONE[outcome])
    foot = ("<span>Can this report be sent to Finance?</span>"
            "<span>Every figure comes from the source records in the sidebar.</span>")
    st.html(window(f"{ctx.customer_name}: {month(p1)} {p1[:4]} sales report", pill, tone, big + table, foot))
    if ctx.signals:
        with st.expander(f"Pipeline notes ({len(ctx.signals)})"):
            st.markdown("\n".join(f"- {s}" for s in ctx.signals))


# ------------------------------------------------------------------ review
def reviewer_controls(state_key: str, replay_path: Path | None, run_all: bool = False):
    if run_all:
        section("Review", "Uploaded reports run all five checks.")
        c1, c2 = st.columns([3, 2], vertical_alignment="center")
        c1.caption("Every check runs before the rules decide, so a check that cannot run here never hides a "
                   "problem another check would find. The rules are the same as in the demo.")
        go = c2.button("Run all five checks", type="primary", use_container_width=True)
        return "All five checks", go, False, False
    section("Review", "Five checks available. Three may be used.")
    c1, c2 = st.columns([3, 2], vertical_alignment="bottom")
    reviewer = c1.segmented_control(
        "Reviewer", ["Fixed checklist", "AI-guided"], default="Fixed checklist", key=f"{state_key}::reviewer",
        help="Both use the same five checks, the same three-check limit and the same rules engine. "
             "Only the choice of the next check differs.") or "Fixed checklist"
    can_call = settings.key_present()          # local mode with a key; always False on the public deployment
    has_replay = bool(replay_path and replay_path.exists())
    ai_blocked = reviewer == "AI-guided" and not has_replay and not can_call
    go = c2.button("Run review", type="primary", use_container_width=True, disabled=ai_blocked)
    live = False
    if reviewer == "AI-guided" and can_call:
        live = c2.button(f"Run live ({DEFAULT_MODEL})", use_container_width=True,
                         help="Calls the model now instead of replaying the recorded run.")
    if ai_blocked:
        st.caption("No recorded AI run exists for this report. Use the fixed checklist. A local copy of the app "
                   "with your own API key can run the AI reviewer live.")
    return reviewer, go, live, has_replay


def get_run(connect: Callable[[], duckdb.DuckDBPyConnection], case_id: str, state_key: str,
            replay_path: Path | None, controls) -> ReviewRun | None:
    reviewer, go, live, has_replay = controls
    run_key = f"run::{state_key}::{reviewer}"
    if go or live:
        with connect() as c:
            if reviewer == "All five checks":
                run = run_all_checks(c, case_id)
            elif reviewer == "Fixed checklist":
                run = run_review(c, case_id, FixedChecklist())
            else:
                ctx = load_context(c, case_id)
                if live or not has_replay:
                    try:
                        client = settings.make_client()   # refuses on the public deployment
                    except settings.ClaudeUnavailable as err:
                        st.html(f"<div class='probs'><div class='t'>{e(err)}</div></div>")
                        return None
                    chooser = AIChooser(client, log_path=ROOT / "data" / "live_logs" / f"{case_id}.jsonl")
                else:
                    chooser = ReplayChooser(replay_path)
                with st.spinner("Reviewing"):
                    run = run_review(c, case_id, chooser)
                    run = chooser.explain(run, Evidence(context=ctx, results=[s.result for s in run.steps]))
        st.session_state[run_key] = run.model_dump_json()
    if run_key not in st.session_state:
        return None
    return ReviewRun.model_validate_json(st.session_state[run_key])


def show_steps(run: ReviewRun, state_key: str) -> None:
    used = len(run.steps)
    total = 5 if run.reviewer == "All five checks" else 3
    st.html(f"<div class='meter'><div class='track'><b style='width:{used / total * 100:.0f}%'></b></div>"
            f"{used} of {total} checks used · {e(run.reviewer)}" + (f" · {e(run.model)}" if run.model else "") + "</div>")
    for s in run.steps:
        r = s.result
        with st.container(border=True, key=f"chk-{state_key}-{s.n}".replace(":", "-")):
            notes = "".join(f"<div class='note'>{e(n)}</div>" for n in r.notes)
            st.html(f"<div class='chk'><div class='n'>{s.n:02d}</div>"
                    f"<div class='name'><span>{e(r.check_id)}</span>{e(r.name)}</div>"
                    f"<span class='pill'><span class='dot {TONE[r.status]}'></span>{STATUS_WORD[r.status]}</span>"
                    f"<div class='why'>Why this check: {e(s.reason)}</div>"
                    f"<div class='body'>{e(r.finding)}</div>{notes}</div>")
            with st.expander("Rows behind this result"):
                if r.rows:
                    st.dataframe(frame(r.rows), hide_index=True)
                else:
                    st.caption("The query returned no rows. That is the finding.")


def recommendation(run: ReviewRun) -> None:
    d = run.decision
    section("Recommendation")
    step_of = {s.check_id: s.n for s in run.steps}
    rows = "".join(
        f"<tr><td>{e(claim)}</td><td class='st' style='text-align:right'><span class='dot {TONE[d.outcome]}'></span>"
        + (f"Check {step_of[cid]:02d} · {e(cid)}" if cid in step_of else e(cid)) + "</td></tr>"
        for cid, claim in d.evidence)
    rule = ("<div class='rule'>Finance receives the headline and its supporting schedule. Both must be accurate.</div>"
            if d.outcome == "Hold" else "")
    quote = ""
    if run.explanation:
        quote = (f"<div class='quote'>{e(run.explanation)}</div><div class='rule'>Wording by the AI. Every amount "
                 f"and ID in it was checked against the evidence.</div>")
    elif run.explanation_rejected:
        quote = (f"<div class='rule'>The AI's wording was replaced by the template because the fact guard found: "
                 f"{e('; '.join(run.explanation_rejected))}</div>")
    body = (f"<div><div class='big'><div class='k'>{e(OUTCOME_NOTE[d.outcome])}</div></div>"
            f"<div class='o'>{e(DISPLAY[d.outcome])}</div><div class='h'>{e(d.headline)}</div>"
            f"<div class='act'><b>Next</b>{e(d.next_action)}</div>{rule}{quote}"
            + (f"<table class='rows' style='margin-top:1.2rem'>{rows}</table>" if rows else "") + "</div>")
    st.html(window(("Recommendation after all five checks" if run.reviewer == "All five checks" else f"Recommendation from the {run.reviewer.split(' (')[0].lower()}"), DISPLAY[d.outcome], TONE[d.outcome], body,
                   cls=f"verdict {TONE[d.outcome]}"))


def method_notes() -> None:
    with st.expander("How decisions are made"):
        st.markdown("The AI never makes the call. After every check, the same code applies these rules.")
        st.code(display_rules(RULES_TEXT), language=None, wrap_lines=True)
        st.markdown("**The five checks**")
        st.dataframe(pd.DataFrame([{"Check": k, "Name": v["name"], "Question": v["question"],
                                    "Fails when": v["fails_when"], "Unavailable when": v["unavailable_when"]}
                                   for k, v in CHECKS.items()]), hide_index=True)


def browse_tables(connect: Callable[[], duckdb.DuckDBPyConnection], case_id: str, label: str, tables: list[str]) -> None:
    with st.sidebar:
        st.html("<div class='side-k'>Source records</div>")
        st.markdown(f"### {label}")
        st.caption("Every figure on the page comes from these tables. Check anything by hand.")
        table = st.selectbox("Table", tables, key=f"browse::{case_id}")
        with connect() as c:
            raw = c.execute(f"SELECT * EXCLUDE (case_id) FROM {table} WHERE case_id = ?", [case_id]).df()
        st.caption(f"{len(raw)} rows")
        st.dataframe(raw.astype(str).replace({"None": "", "NaT": "", "<NA>": ""}), hide_index=True,
                     height=min(460, 35 * (len(raw) + 1) + 3))


def review_flow(connect: Callable[[], duckdb.DuckDBPyConnection], case_id: str, state_key: str, company: str,
                replay_path: Path | None = None, run_all: bool = False) -> ReviewRun | None:
    """Report card, reviewer controls, checks and recommendation. The card's status pill shows the outcome."""
    with connect() as c:
        ctx = load_context(c, case_id)
        lines = schedule_lines(c, case_id)
    card = st.container()
    controls = reviewer_controls(state_key, replay_path, run_all)
    run = get_run(connect, case_id, state_key, replay_path, controls)
    with card:
        report_card(ctx, lines, company, run.decision.outcome if run else None)
    if run:
        show_steps(run, state_key)
        recommendation(run)
    return run
