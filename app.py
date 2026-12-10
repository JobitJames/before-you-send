"""Before You Send: check a monthly sales report before it goes to Finance.

Three paths:
  Try the demo                  three sample reports, no login, key or AI call
  Use the template              your structured files, parsed in the app, no AI call
  Read documents with Claude    local runs only (BEFORE_YOU_SEND_MODE=local + your own ANTHROPIC_API_KEY)
"""
from __future__ import annotations

import hashlib
import sys
import json
from decimal import Decimal
from pathlib import Path

import duckdb
import pandas as pd
import streamlit as st

import ui
from sim import settings
from sim.extract import (EXTRACT_MODEL, KIND_LABEL, ROLE_LABEL, assemble, content_blocks, extract_one,
                         frames_to_files, local_ocr, prepare)
from sim.fmt import money, month
from sim.review import load_context
from sim.upload import (TABLES as UPLOAD_TABLES, UPLOAD_CASE, Upload, UploadError, assign, column_guide, column_map, find_sources,
                        parse, template_frames, template_xlsx, template_zip, to_duckdb, to_template_frame)

ROOT = Path(__file__).resolve().parent
DB = ROOT / "data" / "demo.duckdb"
KEY_DB = ROOT / "data" / "answer_key.duckdb"
REPLAYS = ROOT / "data" / "replays"
CASES = {"Report A": "A", "Report B": "B", "Report C": "C"}
TABLES = ["report_summary", "report_schedule", "src_invoices", "src_refunds", "batch_log",
          "closing_export", "closing_meta"]

st.set_page_config(page_title="Before You Send", page_icon=str(ROOT / "static" / "favicon.png"),
                   layout="centered")


@st.cache_resource
def ensure_data() -> None:
    if not DB.exists() or not KEY_DB.exists():
        from sim.cases.demo import DEMO_CASES
        from sim.generator import build
        build(DEMO_CASES, DB, KEY_DB)


def demo_con() -> duckdb.DuckDBPyConnection:
    return duckdb.connect(str(DB), read_only=True)


# ------------------------------------------------------------------ 1. try the demo
def demo_page() -> None:
    ui.hero("Before You Send", "Can this report go to Finance?",
            "Three sample reports share the same headline and need three different decisions: Publish, "
            "Hold (needs correction) and Needs more evidence. Run the checks and see the evidence behind each.")
    with st.container(key="tabs"):
        label = st.segmented_control("Report", list(CASES), default="Report A", key="case_label",
                                     label_visibility="collapsed") or "Report A"
    case_id = CASES[label]
    ui.browse_tables(demo_con, case_id, label, TABLES)
    st.html("<div style='height:.6rem'></div>")
    run = ui.review_flow(demo_con, case_id, f"demo-{case_id}", "Riverfront Supply Co., Windsor, Ontario (fictional)",
                         REPLAYS / f"{case_id}.jsonl")
    st.html("<div style='height:1.2rem'></div>")
    ui.method_notes()
    with demo_con() as c:
        ctx = load_context(c, case_id)
    answer_key(case_id, ctx, run)


def answer_key(case_id: str, ctx, run) -> None:
    with st.expander("Answer key"):
        with duckdb.connect(str(KEY_DB), read_only=True) as k:
            true_decision, true_net, _, note, withheld = k.execute(
                "SELECT true_decision, true_net_sales, planted_defects, designer_note, withheld_documents "
                "FROM answer_key WHERE case_id = ?", [case_id]).fetchone()
        st.markdown(f"**Correct decision for the analyst:** {ui.DISPLAY[true_decision]}")
        st.markdown(note)
        tn = json.loads(true_net)
        st.dataframe(pd.DataFrame([{"Month": month(p), "Reported": money(ctx.reported[p]),
                                    "True net sales": money(Decimal(v))} for p, v in tn.items()]), hide_index=True)
        w = json.loads(withheld)
        if w["missing_from_delivery"]:
            st.markdown("**Records that never reached the analyst**")
            st.dataframe(pd.DataFrame(w["missing_from_delivery"]), hide_index=True)
        if w["omitted_from_report"]:
            st.markdown("**Documents the report left out**")
            st.dataframe(pd.DataFrame(w["omitted_from_report"]), hide_index=True)
        if run:
            ok = run.decision.outcome == true_decision
            st.markdown(f"**This review:** {ui.DISPLAY[run.decision.outcome]}, which "
                        + ("matches the key." if ok else "does not match the key."))


# ------------------------------------------------------------------ shared upload helpers
@st.cache_data(show_spinner=False)
def templates() -> tuple[bytes, bytes]:
    with demo_con() as c:
        frames = template_frames(c, "A")
    return template_xlsx(frames), template_zip(frames)


def show_problems(problems: list[str], title: str = "The upload could not be reviewed.") -> None:
    shown = problems[:25]
    more = f"<li>…and {len(problems) - 25} more.</li>" if len(problems) > 25 else ""
    st.html(f"<div class='probs'><div class='t'>{ui.e(title)} "
            f"{len(problems)} problem{'s' if len(problems) != 1 else ''} to fix:</div><ul>"
            + "".join(f"<li>{ui.e(p)}</li>" for p in shown) + more + "</ul></div>")


def review_upload(up: Upload, digest: str, source_note: str) -> None:
    def connect() -> duckdb.DuckDBPyConnection:
        return to_duckdb(up)

    counts = {t: len(up.tables.get(t, [])) for t in ("report_schedule", "src_invoices", "src_refunds",
                                                     "closing_export", "closing_totals")}
    close = (f"{counts['closing_export']} closing documents" if counts["closing_export"] else
             f"close totals for {counts['closing_totals']} months" if counts["closing_totals"] else "no close")
    st.html(f"<div class='okbox'><span class='dot ok'></span>{ui.e(source_note)}: "
            f"{counts['report_schedule']} schedule lines, {counts['src_invoices']} source invoices, "
            f"{counts['src_refunds']} source refunds, {close}.</div>"
            + "".join(f"<div class='notebox'>{ui.e(n)}</div>" for n in up.notes))
    ui.browse_tables(connect, UPLOAD_CASE, "Your upload", TABLES)
    st.html("<div style='height:1rem'></div>")
    ui.review_flow(connect, UPLOAD_CASE, f"upload-{digest}", "Uploaded report", run_all=True)
    st.html("<div style='height:1.2rem'></div>")
    ui.method_notes()


# ------------------------------------------------------------------ 2. upload your files (no AI call)
ANY_TYPES = ["xlsx", "xlsm", "csv", "txt", "pdf", "docx", "png", "jpg", "jpeg", "webp", "tif", "tiff", "xls", "doc"]
SKIP = "Skip (don't use)"


@st.cache_data(show_spinner=False, max_entries=8)
def sources_cached(files: tuple[tuple[str, bytes], ...]):
    return find_sources(list(files))


def template_page() -> None:
    ui.hero("Upload your files", "Check your own report, no AI needed",
            "Drop in everything you have: Excel, CSV, PDF, Word or photos. Tables are read "
            + ("on this computer" if settings.is_local() else "on the server, for your session only,")
            + " and matched to the template. No AI, and nothing is sent to Claude.")
    st.html(
        "<div class='steps'>"
        "<div><div class='k'>Step 1</div><div class='v'>Upload any files</div>"
        "<div class='d'>Spreadsheets, CSVs, and the tables inside text PDFs and Word files are read here.</div></div>"
        "<div><div class='k'>Step 2</div><div class='v'>Check the matches</div>"
        "<div class='d'>See which file and sheet became which table, and change any match before anything runs.</div></div>"
        "<div><div class='k'>Step 3</div><div class='v'>Run the checks</div>"
        "<div class='d'>Errors name the file, column and row. Scans and photos are listed for Claude.</div></div></div>")
    with st.expander("Templates and what goes in each table"):
        xlsx, zipped = templates()
        d1, d2 = st.columns(2)
        d1.download_button("Excel template (.xlsx)", xlsx, "before-you-send-template.xlsx", use_container_width=True,
                           mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        d2.download_button("CSV templates (.zip)", zipped, "before-you-send-templates-csv.zip", use_container_width=True,
                           mime="application/zip")
        for t, spec in UPLOAD_TABLES.items():
            st.markdown(f"**{t}** · {spec['label']}" + ("" if spec["required"] else " · *optional*"))
            st.caption(spec["about"])
        st.dataframe(column_guide(), hide_index=True)

    ui.section("Upload", "Read on this computer. Nothing is sent." if settings.is_local() else
               "Read on the demo server for this session only. Nothing is sent to AI.")
    uploaded = st.file_uploader("Your files", type=ANY_TYPES, accept_multiple_files=True,
                                label_visibility="collapsed", key=f"tpl_files_{st.session_state.get('upload_round', 0)}")
    if uploaded:
        st.button("Start over with a new set of files", key="refresh_upload", on_click=start_over,
                  help="Clears these files, your matches and the review, so you can upload a different set.")
    if not uploaded:
        st.caption("Try the Excel template unchanged first: it should give the same answer as Report A.")
        return
    files = tuple(sorted((f.name, f.getvalue()) for f in uploaded))
    digest = hashlib.sha256(b"".join(n.encode() + b for n, b in files)).hexdigest()[:12]
    sources, problems, leftovers = sources_cached(files)

    if problems:
        show_problems(problems, "Some files could not be read.")
    if leftovers:
        items = "".join(f"<li><b>{ui.e(lf.name)}</b>: {ui.e(lf.reason)}</li>" for lf in leftovers)
        if settings.is_local():
            st.html(f"<div class='notebox'>These need Claude to read them:<ul>{items}</ul></div>")
            if st.button(f"Read {len(leftovers)} file{'s' if len(leftovers) != 1 else ''} with Claude, "
                         "keeping the tables matched here"):
                matched, _ = assign(sources, current_overrides(sources, digest), current_columns(sources, digest))
                st.session_state["handoff"] = {
                    "files": [(lf.name, lf.data) for lf in leftovers],
                    "frames": {t: to_template_frame(t, f) for t, f in matched.items()}}
                st.switch_page(PAGES["documents"])
        else:
            st.html(f"<div class='notebox'>These files can't be read without Claude, which is not available on the "
                    f"public version. They are left out:<ul>{items}</ul></div>")
    if not sources:
        return

    ui.section("What was matched", "Change any match before running the checks.")
    options = [SKIP] + list(UPLOAD_TABLES)
    for i, src in enumerate(sources):
        with st.container(border=True, key=f"chk-src-{digest}-{i}"):
            c1, c2 = st.columns([3, 2], vertical_alignment="center")
            c1.markdown(f"**{src.key}**")
            c1.caption(f"{len(src.frame)} rows · columns: {', '.join(map(str, src.frame.columns))[:160]}"
                       + (f" · matched by {src.how}" if src.table else " · no match found"))
            t = c2.selectbox("Table", options, index=options.index(src.table) if src.table else 0,
                             format_func=lambda t: t if t == SKIP else f"{t} · {UPLOAD_TABLES[t]['label']}",
                             key=f"map::{digest}::{src.key}", label_visibility="collapsed")
            if t != SKIP:
                column_choices(src, t, digest)
            with st.expander("Preview"):
                st.dataframe(src.frame.head(8).astype(str), hide_index=True)
    overrides = current_overrides(sources, digest)
    columns = current_columns(sources, digest)
    go_key = f"go::{digest}"
    if st.button("Use these matches and check the files", type="primary"):
        st.session_state[go_key] = True
    if not st.session_state.get(go_key):
        return
    usable = tuple((n, b) for n, b in files if n not in {lf.name for lf in leftovers})
    try:
        up = parse(list(usable), overrides, columns)
    except UploadError as err:
        show_problems(err.problems)
        return
    choice = repr(sorted(overrides.items())) + repr(sorted((k, sorted(v.items())) for k, v in columns.items()))
    review_upload(up, digest + hashlib.sha256(choice.encode()).hexdigest()[:6],
                  f"Read {len(usable)} file{'s' if len(usable) != 1 else ''} without AI")
    st.html("<div style='height:.6rem'></div>")
    st.button("Start over with a new set of files", key="refresh_bottom", on_click=start_over, type="primary")


NOT_IN_FILE = "(not in the file)"
UPLOAD_STATE = ("map::", "col::", "go::", "ok::", "okimg::", "inc::", "role::", "extract::", "run::upload-", "upload-")


def start_over() -> None:
    """Forget the uploaded files and every choice made about them. A new uploader key empties the box."""
    st.session_state["upload_round"] = st.session_state.get("upload_round", 0) + 1
    st.session_state.pop("handoff", None)
    for k in [k for k in st.session_state if isinstance(k, str) and k.startswith(UPLOAD_STATE)]:
        del st.session_state[k]


def _col_key(digest: str, src, table: str, col: str) -> str:
    return f"col::{digest}::{src.key}::{table}::{col}"


def column_choices(src, table: str, digest: str) -> None:
    """One drop-down per template column, prefilled with the guess. Required columns that found no match
    open the panel and are named, so the fix is one click."""
    guess = column_map(table, src.frame.columns)
    spec = UPLOAD_TABLES[table]["columns"]
    file_cols = [NOT_IN_FILE] + [str(c) for c in src.frame.columns]
    chosen = {c: st.session_state.get(_col_key(digest, src, table, c), str(guess[c]) if c in guess else NOT_IN_FILE)
              for c, *_ in spec}
    need = [c for c, _, req, _ in spec if req and chosen[c] == NOT_IN_FILE]
    title = ("Columns: " + ", ".join(need) + " not found, pick them here") if need else \
            "Columns: " + ", ".join(f"{c} ← {v}" for c, v in chosen.items() if v != NOT_IN_FILE)[:140]
    with st.expander(title, expanded=bool(need)):
        cols = st.columns(2)
        for i, (c, _, req, what) in enumerate(spec):
            default = chosen[c] if chosen[c] in file_cols else NOT_IN_FILE
            label = c + (" (required)" if req else "")
            help_ = what + (". If not in the file, INV or CRN is worked out from the ID." if c == "doc_type" else "")
            cols[i % 2].selectbox(label, file_cols, index=file_cols.index(default), help=help_,
                                  key=_col_key(digest, src, table, c))


def current_columns(sources, digest: str) -> dict:
    """source key -> template column -> uploaded column (None = not in the file), for the chosen table."""
    out: dict[str, dict] = {}
    for src in sources:
        t = st.session_state.get(f"map::{digest}::{src.key}", src.table or SKIP)
        if t == SKIP or t is None:
            continue
        picks = {}
        for c, *_ in UPLOAD_TABLES[t]["columns"]:
            v = st.session_state.get(_col_key(digest, src, t, c))
            if v is not None:
                picks[c] = None if v == NOT_IN_FILE else v
        if picks:
            out[src.key] = picks
    return out


def current_overrides(sources, digest: str) -> dict:
    out = {}
    for src in sources:
        v = st.session_state.get(f"map::{digest}::{src.key}", src.table or SKIP)
        out[src.key] = None if v == SKIP else v
    return out


# ------------------------------------------------------------------ 3. read documents with Claude (local only)
DOC_TYPES = ["pdf", "docx", "xlsx", "xlsm", "csv", "png", "jpg", "jpeg", "webp"]


@st.cache_data(show_spinner=False, max_entries=32)
def prepared_cached(name: str, data: bytes, use_ocr: bool):
    return prepare(name, data, local_ocr() if use_ocr else None)


def documents_page() -> None:
    ui.hero("Read documents with Claude", "Check your real report and documents",
            "Claude reads your PDFs, Word and Excel files into rows. You check every row, then the same five "
            "checks and release rules decide. Claude never makes the call.")
    if not settings.is_local():
        st.html("<div class='win'><div class='bar'><span class='dots'><i></i><i></i><i></i></span>"
                "<span class='ttl'>Read documents with Claude</span><span class='pill'><span class='dot'></span>"
                "Unavailable here</span></div><div class='body' style='grid-template-columns:1fr'><div>"
                "<div class='big'><div class='v' style='font-size:1.6rem'>Not available on the public version</div></div>"
                "<p>This mode only runs on your own computer, with your own Anthropic API key, so your documents "
                "and your bill stay under your control. The demo and the template work here without it.</p>"
                "<p style='color:var(--ink-2);font-size:.9rem'>To use it, run the app locally with the setting "
                "<code>BEFORE_YOU_SEND_MODE=local</code> and your <code>ANTHROPIC_API_KEY</code> in that computer's "
                "environment. See the README.</p></div></div></div>")
        return
    has_key = settings.key_present()
    ocr_ok = local_ocr() is not None
    st.html("<div class='steps'>"
            "<div><div class='k'>Step 1</div><div class='v'>Upload and preview</div>"
            "<div class='d'>Text is taken out on this computer first. You see exactly what would be sent.</div></div>"
            "<div><div class='k'>Step 2</div><div class='v'>Confirm and send</div>"
            "<div class='d'>Nothing goes to Anthropic until you confirm. Page images need their own confirmation.</div></div>"
            "<div><div class='k'>Step 3</div><div class='v'>Correct the rows, run the checks</div>"
            "<div class='d'>Edit anything Claude got wrong. The checks and rules give the verdict.</div></div></div>")
    st.html(f"<div class='okbox'><span class='dot {'ok' if has_key else 'bad'}'></span>Local mode. "
            f"API key {'found in this computer' + chr(39) + 's environment' if has_key else 'not set (ANTHROPIC_API_KEY)'}. "
            f"Local OCR {'available' if ocr_ok else 'not installed, so scans would be sent as images'}.</div>")

    ui.section("Upload", "Nothing is sent yet.")
    handoff = st.session_state.get("handoff")
    local_frames = {}
    if handoff:
        st.html(f"<div class='okbox'><span class='dot pink'></span>{len(handoff['files'])} file"
                f"{'s' if len(handoff['files']) != 1 else ''} passed on from Upload your files. "
                f"{len(handoff['frames'])} table{'s' if len(handoff['frames']) != 1 else ''} already read there "
                "without AI will be kept; Claude fills in the rest.</div>")
        st.button("Start over with new files", on_click=start_over)
        files = sorted(handoff["files"])
        local_frames = handoff["frames"]
    else:
        uploaded = st.file_uploader("Documents", type=DOC_TYPES, accept_multiple_files=True,
                                    label_visibility="collapsed",
                                    key=f"doc_files_{st.session_state.get('upload_round', 0)}")
        if uploaded:
            st.button("Start over with a new set of files", key="refresh_docs", on_click=start_over)
        if not uploaded:
            st.caption("Upload the report under review and the invoices, credit notes and month-end close behind it. "
                       "Spreadsheets and CSVs read fine without Claude on Upload your files.")
            return
        files = sorted((f.name, f.getvalue()) for f in uploaded)
    digest = hashlib.sha256(b"".join(n.encode() + b for n, b in files)).hexdigest()[:12]
    docs = [prepared_cached(n, b, ocr_ok) for n, b in files]

    ui.section("What would be sent", "Review it before anything leaves this computer.")
    roles, include = {}, {}
    for d in docs:
        with st.container(border=True, key=f"chk-doc-{digest}-{docs.index(d)}"):
            c1, c2, c3 = st.columns([4, 3, 1], vertical_alignment="center")
            c1.markdown(f"**{d.name}**")
            if d.error:
                c1.caption(d.error)
                continue
            n_txt = sum(1 for p in d.parts if p.kind == "text")
            chars = sum(len(b["text"]) for b in content_blocks(d) if b["type"] == "text")
            c1.caption(f"{n_txt} text part{'s' if n_txt != 1 else ''} ({chars:,} characters)"
                       + (f", {len(d.images)} image{'s' if len(d.images) != 1 else ''}" if d.images else ""))
            roles[d.name] = c2.selectbox("Type", list(ROLE_LABEL), format_func=ROLE_LABEL.get,
                                         key=f"role::{digest}::{d.name}", label_visibility="collapsed")
            include[d.name] = c3.checkbox("Send", value=True, key=f"inc::{digest}::{d.name}")
            with st.expander("Show exactly what would be sent"):
                for blk in content_blocks(d):
                    if blk["type"] == "text":
                        st.code(blk["text"], language=None, wrap_lines=True)
                for p in d.images:
                    st.image(p.png, caption=f"{d.name}, {p.label}: {p.how}", width=360)
    chosen = [d for d in docs if not d.error and include.get(d.name)]
    images = [(d.name, p.label) for d in chosen for p in d.images]

    ui.section("Confirm")
    st.html("<div class='notebox'>Sending uses the API key on this computer and calls Anthropic's API with the "
            f"content shown above ({EXTRACT_MODEL}). Usage is billed to that API account, usually a few cents per "
            "document. Anthropic's data handling terms for your account apply. Nothing is sent automatically.</div>")
    ok_text = st.checkbox(f"I have checked the content above and want to send {len(chosen)} document"
                          f"{'s' if len(chosen) != 1 else ''} to Anthropic.", key=f"ok::{digest}")
    ok_img = True
    if images:
        ok_img = st.checkbox(f"Also send {len(images)} page image{'s' if len(images) != 1 else ''}: "
                             + ", ".join(f"{n} {lbl}" for n, lbl in images) + ".", key=f"okimg::{digest}")
    state = f"extract::{digest}::" + "|".join(f"{d.name}={roles.get(d.name)}" for d in chosen)
    go = st.button("Send to Anthropic and read", type="primary",
                   disabled=not (chosen and ok_text and ok_img and has_key))
    if not has_key:
        st.caption("Set ANTHROPIC_API_KEY in this computer's environment and restart the app to send.")
    if go:
        try:
            client = settings.make_client()
        except settings.ClaudeUnavailable as err:
            show_problems([str(err)], "Nothing was sent.")
            return
        results = []
        bar = st.progress(0.0, text="Reading documents")
        for i, d in enumerate(chosen):
            bar.progress(i / len(chosen), text=f"Reading {d.name}")
            results.append(extract_one(client, d, roles[d.name], images_confirmed=ok_img))
        bar.empty()
        frames, warn = assemble(results, local_frames)
        st.session_state[state] = {"results": results, "frames": frames, "warn": warn}
        st.session_state.pop(f"{state}::confirmed", None)
    if state not in st.session_state:
        return
    got = st.session_state[state]

    ui.section("Check what was read", "Edit any cell. Add or delete rows with the table controls.")
    rows = "".join(
        f"<tr><td class='lab'>{ui.e(r.name)}</td><td>{ui.e(KIND_LABEL.get(r.role, r.role))}</td>"
        f"<td class='st'><span class='dot {'bad' if r.error else 'ok'}'></span>"
        + (ui.e(r.error) if r.error else f"{len(r.data.lines)} lines") + "</td></tr>"
        for r in got["results"])
    st.html(f"<table class='rows'>{rows}</table>")
    for w in got["warn"]:
        st.html(f"<div class='notebox'>{ui.e(w)}</div>")
    edited = {}
    for t, frame in got["frames"].items():
        spec = UPLOAD_TABLES[t]
        st.markdown(f"**{spec['label']}** · `{t}` · {len(frame)} rows")
        st.caption(spec["about"])
        edited[t] = st.data_editor(frame.map(lambda v: "" if v is None or v != v else str(v)), num_rows="dynamic",
                                   hide_index=True, use_container_width=True, key=f"{state}::edit::{t}")
    if st.button("Use these rows and run the checks", type="primary"):
        st.session_state[f"{state}::confirmed"] = True
    if not st.session_state.get(f"{state}::confirmed"):
        return
    try:
        up = parse(frames_to_files(edited))
    except UploadError as err:
        show_problems(err.problems, "These rows can't be reviewed yet.")
        return
    edit_digest = hashlib.sha256("".join(f.to_csv() for f in edited.values()).encode()).hexdigest()[:12]
    review_upload(up, f"docs-{edit_digest}", f"Read {len(chosen)} document{'s' if len(chosen) != 1 else ''}")


# ------------------------------------------------------------------ app
PAGES: dict = {}


# ------------------------------------------------------------------ 4. month-end watcher (no AI call)
WATCH_VAR = "BEFORE_YOU_SEND_WATCH_DIR"


def show_watch_state(state: dict) -> None:
    from sim.watcher import SHOWN
    r = state.get("review") or {}
    open_alerts = [a for a in state["alerts"] if not a["resolved_at"]]
    if r.get("status") == "reviewed":
        outcome = r["outcome"]
        checks = "".join(f"<tr><td class='lab'>{ui.e(c['check_id'])} {ui.e(c['name'])}</td>"
                         f"<td class='st'><span class='dot {ui.TONE[c['status']]}'></span>{ui.e(c['status'])}</td>"
                         f"<td>{ui.e(c['finding'])}</td></tr>" for c in r["checks"])
        body = (f"<div><div class='big'><div class='k'>Review {ui.e(state['review_id'])} · updated {ui.e(r['at'])}</div>"
                f"<div class='v' style='font-size:1.7rem'>{ui.e(SHOWN[outcome])}</div></div>"
                f"<p><b>{ui.e(r['headline'])}</b></p><p><b style='color:var(--pink)'>Next</b> {ui.e(r['next_action'])}</p>"
                f"<table class='rows'>{checks}</table></div>")
        foot = f"Finance decision: {ui.e(state['finance_decision'])}"
        st.html(ui.window(f"Month-end folder · cutoff {state['cutoff'].replace('T', ' ')[:16]}", ui.DISPLAY[outcome], ui.TONE[outcome],
                          body, foot).replace("class='body'", "class='body' style='grid-template-columns:1fr'"))
    elif r.get("status") == "blocked":
        show_problems(r["problems"], "The files in the folder could not be checked yet.")
    else:
        st.caption("No review yet: the watcher has not seen a full set of settled files.")
    ui.section("Alerts", f"{len(open_alerts)} open")
    if not state["alerts"]:
        st.caption("No alerts. Alerts are raised only at the cutoff, once per missing file.")
    for a in state["alerts"]:
        tone, word = (("warn", f"Open since {a['raised_at'].replace('T', ' ')}") if not a["resolved_at"]
                      else ("ok", f"Cleared {a['resolved_at'].replace('T', ' ')}"))
        st.html(f"<div class='okbox'><span class='dot {tone}'></span><b>{ui.e(a['text'])}</b> "
                f"<span style='color:var(--ink-2)'>· {ui.e(word)}</span></div>")
    ui.section("History", "What the watcher did, oldest first")
    st.html("<table class='rows'>" + "".join(
        f"<tr><td class='st'>{ui.e(h['at'].replace('T', ' '))}</td><td>{ui.e(h['event'])}</td></tr>"
        for h in state["history"]) + "</table>")


def watcher_page() -> None:
    import os
    import tempfile
    from sim.watcher import read_state
    ui.hero("Month-end watcher", "Waits for the files, then checks",
            "Watches a month-end folder. Files count once they stop changing for 30 seconds. At the cutoff it "
            "raises one alert per missing file, and when that file arrives it reruns the checks and updates the "
            "same review. No AI call. Finance still decides whether to send.")
    folder = os.environ.get(WATCH_VAR, "").strip()
    if folder and settings.is_local():
        state = read_state(folder)
        ui.section("Your folder", folder)
        st.button("Refresh", key="watch_refresh")
        if state is None:
            st.caption("The watcher has not written a review here yet. Start it with: "
                       f"python scripts/watch_folder.py \"{folder}\" --cutoff \"YYYY-MM-DD HH:MM\"")
        else:
            show_watch_state(state)
        return
    ui.section("Demo: Case C", "Synthetic files on a fake clock; nothing is sent")
    st.caption("The month-end files land before a 17:00 cutoff without the June refund register. At 17:00 the "
               "watcher raises one alert. At 18:00 the register is copied in, half at first; the watcher waits "
               "until it has stopped changing, then reruns the checks on the same review.")
    if st.button("Play the Case C demo", type="primary") or "watch_demo" in st.session_state:
        if "watch_demo" not in st.session_state:
            sys.path.insert(0, str(ROOT / "scripts"))
            import demo_watcher
            with tempfile.TemporaryDirectory() as d:
                st.session_state["watch_demo"] = demo_watcher.run(Path(d) / "june", show=lambda *_: None)
        show_watch_state(st.session_state["watch_demo"])
    st.caption("On your own computer: set BEFORE_YOU_SEND_MODE=local and BEFORE_YOU_SEND_WATCH_DIR to the month-end "
               "folder, run scripts/watch_folder.py on it, and this page shows that folder's review.")


def main() -> None:
    ensure_data()
    ui.style()
    PAGES.update(demo=st.Page(demo_page, title="Try the demo", url_path="demo", default=True),
                 files=st.Page(template_page, title="Upload your files", url_path="files"),
                 documents=st.Page(documents_page, title="Read documents with Claude", url_path="documents"),
                 watcher=st.Page(watcher_page, title="Month-end watcher", url_path="watcher"))
    nav = st.navigation(list(PAGES.values()), position="top")
    nav.run()


if __name__ == "__main__":   # Streamlit runs the main script as __main__; tests import the pages directly
    main()
