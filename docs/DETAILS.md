# Before You Send

Check a monthly sales report before it goes to Finance. You're the analyst: can it go?

Three reports for the same customer show the same headline — net sales up 20%, from $100,000.00 in May
to $120,000.00 in June — but need three different decisions: **Publish**, **Hold (needs correction)**, or **Needs more evidence**.
Every number on screen comes from a SQL query, and the visitor can open every record behind it.

*Riverfront Supply Co. (Windsor, Ontario) and its customer Huron Line Hardware (C-1047) are fictional.
All data is synthetic. Amounts are CAD before tax.
Fonts: Poppins and IBM Plex Mono (SIL Open Font License, in `static/fonts`).*

## Run it

```bash
pip install -r requirements.txt
python scripts/build_data.py      # builds data/demo.duckdb and data/answer_key.duckdb
streamlit run app.py
pytest -q                         # 209 tests, no API key needed (all API calls are mocked)
```

The AI-guided reviewer replays recorded runs from `data/replays/`. To record them (a few cents):

```bash
ant auth login                    # or set ANTHROPIC_API_KEY
python scripts/record_replays.py
```

In local mode with a key (see below), a **Run live** button calls the model instead. Public mode never shows it.
`REVIEW_MODEL` (default `claude-sonnet-5-5`) and `REVIEW_EFFORT` (default `medium`) are environment settings.

## Three ways to use it

| Path | What it does | Needs |
|---|---|---|
| **Try the demo** (first page) | Three sample reports: Publish, Hold (needs correction), Needs more evidence, with every row behind each | Nothing. No login, key or AI call |
| **Upload your files** | Any mix of Excel, CSV, PDF, Word and images in one box. Tables are read on the server with no AI, matched to the template by loose sheet, file and column names, and shown for you to confirm or change; errors name the file, column and row | Nothing. No AI call |
| **Read documents with Claude** | Your real PDFs, Word, Excel and photos read into rows by Claude, which you check and correct before the checks run | A local run with `BEFORE_YOU_SEND_MODE=local` and your own `ANTHROPIC_API_KEY` |

### Public mode (the default)

`streamlit run app.py` with no settings is public mode. The demo and the upload page work. Reading documents shows
as unavailable, and every code path that would call Anthropic is refused on the server (`sim/settings.py`),
even if `ANTHROPIC_API_KEY` is set on the host. The AI-guided reviewer only replays recorded runs.
There is no key field in the app.

### Local mode (your own computer)

```powershell
setx ANTHROPIC_API_KEY "your-key"          # once; or set it however you manage secrets
setx BEFORE_YOU_SEND_MODE local            # once
# open a new terminal so both are loaded, then:
python -m streamlit run app.py
```

The key is read only from that computer's environment. It is never shown, stored, logged or written to the repo.

How documents are handled:

1. Text is taken out **on your computer** first: the PDF text layer, Word text, spreadsheet cells.
2. Scanned pages and photos go through local OCR if Tesseract is installed (`pip install pytesseract` plus the
   Tesseract program). Pages still without text are listed as page images.
3. The page shows **exactly** the text and images that would be sent. Nothing is sent until you tick the
   confirmation. Page images need a second, separate confirmation. Only extracted text is sent, never the whole file.
4. Usage is billed to your Anthropic API account. Anthropic's data handling terms for that account apply.
5. Claude returns rows (`EXTRACT_MODEL`, default `claude-opus-5-5`). You edit them, then they go through the same
   validation, five checks and release rules as everything else. Claude extracts; the rules decide.
   A month where the report lists credit notes but no credit note documents were found is marked missing, not zero.

### Upload your files

One upload box takes `.xlsx`, `.csv`, `.pdf`, `.docx` and images. Without any AI call it:

- reads every Excel sheet and CSV, and the ruled tables inside text PDFs (pdfplumber) and Word files (python-docx),
  joining a table that runs over several pages;
- matches each table to a template table by its sheet or file name, loosely ("Report invoice schedule" is
  `report_schedule`, `03_source_invoice_register.csv` is `src_invoices`), or by its columns when the name says nothing;
  column names are matched loosely too (`Invoice #`, `Net amount`);
- shows every match with a preview and a drop-down to change it or skip it. Nothing runs until you press
  "Use these matches and check the files".

PDFs without ruled tables are read too: first by aligned columns, then line by line, picking out document
numbers (INV-, CRN-), dates, months and amounts, and "Net sales June 2026: 120,000.00" headline lines. Each match
has column drop-downs ("Invoice ID" is doc_id, "Amount before tax (CAD)" is amount_pre_tax) so any guess can be fixed.
INV or CRN is worked out from the ID when there is no type column. Two files for one table (invoices in Excel,
credit notes in a PDF) are combined, without adding a document twice.

Only the report schedule is required. A missing headline is taken from the schedule total. A missing invoice or
refund file is marked missing, never zero. A close with monthly totals only (Period, Gross invoices, Credit notes,
Net sales) is accepted: the totals check uses it, but documents cannot be matched, so the best answer is Needs more
evidence. Close coverage is worked out from the close if left out. Every assumption is shown on the page.
Uploaded reports run all five checks before the same rules decide, so a check that cannot run never hides a
failure another check would find.

Files it cannot read without AI (photos, scans, PDFs or Word files with no matching table) are listed by name.
In public mode the page says so plainly. In local mode a button passes only those files to
"Read documents with Claude", keeping the tables already matched, with the same preview and confirmation as below.
Old `.xls` and `.doc` files are asked to be saved as `.xlsx` or `.docx`.

### The template

1. Download the template (one Excel workbook, or a zip of CSVs). It is filled with Report A, so uploading it
   unchanged gives Publish.
2. Replace the rows with yours. One sheet per table: `report_summary`, `report_schedule`, `src_invoices`,
   `src_refunds`, `closing_export`, `closing_meta`, and optionally `batch_log` and `case_signals`.
   Dates are `YYYY-MM-DD`, months `YYYY-MM`, amounts before tax with at most two decimals (`$` and `,` are fine).
   Credit notes are positive amounts with type `CRN`.
3. Upload the workbook, or one CSV per table named after its sheet.

Every problem in the files is listed at once, with the sheet, spreadsheet row and the format expected.
If `batch_log` is left out, every source file is treated as received in full, and the page says so.
Uploads are held in memory for the session only. Parsing lives in `sim/upload.py`.

## Month-end watcher

`sim/watcher.py` watches a month-end folder and keeps one review up to date. No AI call; nothing is sent.

- A file counts only after it has stopped changing for 30 seconds (`--settle`), so a half-copied file is never
  read. Lock files, hidden files and partial downloads are ignored.
- Whenever the settled set of files changes, it reruns all five checks with the same reader and rules, and adds a
  line to the review's history.
- At the cutoff it raises one alert per missing source file, e.g. "June refund register missing. June net sales
  still unverified." It never repeats an alert, even after a restart. When the file arrives, the alert is cleared
  and the same review is updated.
- Finance decides whether to send. The watcher only reports.

```powershell
python scripts/watch_folder.py "C:\Month end\June" --cutoff "2026-07-03 17:00"
python scripts/demo_watcher.py          # Case C on a fake clock: one alert, then one rerun
```

The app's "Month-end watcher" page plays the Case C demo. Locally, with `BEFORE_YOU_SEND_MODE=local` and
`BEFORE_YOU_SEND_WATCH_DIR` set to the folder, it shows that folder's review, alerts and history
(stored in `<folder>/.before_you_send/review.json`).

## The design rule

Code does the accounting and makes the decision. The AI only picks the next check and writes the explanation.

| Part | Where |
|---|---|
| Case specs (A, B, C) | `sim/cases/demo.py` |
| Generator: clean truth → answer key → close → report → sources | `sim/generator.py` |
| Answer key, by hand rule (cannot import checks or rules) | `sim/answer_key.py` |
| Five checks, one SQL file each | `sim/checks/c1_completeness.sql` … `c5_duplicates.sql` |
| Release rules: `decide(evidence)` | `sim/rules.py` |
| Review loop, three-check budget | `sim/review.py` |
| Fixed checklist and rule-based triage | `sim/reviewers/fixed.py` |
| AI chooser, explanation, replay | `sim/reviewers/ai.py` |
| Fact guard for AI wording | `sim/explain.py` |
| Upload parsing (Excel, CSV, PDF and Word tables), loose matching, validation, templates | `sim/upload.py` |
| Reading PDFs, Word, Excel with Claude; what gets sent | `sim/extract.py` |
| Public vs local mode, the only Anthropic client factory | `sim/settings.py` |
| Screen: pages, house style | `app.py`, `ui.py`, `.streamlit/config.toml` |

## The three reports

| Report | What's planted | Decision with checklist C1 → C4 → C2 |
|---|---|---|
| A | Nothing. Invoices +$24,000.00, refunds +$4,000.00. | Publish in 3 checks |
| B | INV-2041 listed twice, INV-2088 missing ($5,000.00 each). Totals still agree. | Hold in 2 checks |
| C | June refund batch never arrived; close covers invoices only; report omits CRN-0917 ($2,500.00). | Need evidence in 2 checks |

Report C's answer key shows true June net sales of $117,500.00. Need evidence is still right, because nothing
the analyst could see proved the report wrong.

## Release rules

1. **Hold** if any check failed. Lists every defect and every missing file.
2. **Need evidence** if any check was unavailable, none failed, and document match (C4) has run on what is available.
3. **Publish** if C1, C2 and C4 all passed.
4. Otherwise not decided. Stopping or running out of checks here is **Review incomplete**, never Need evidence.

## Status

Version 1 (the simulator) is built. Version 2 (held-out benchmark: AI vs best fixed order vs rule-based triage)
is next.
