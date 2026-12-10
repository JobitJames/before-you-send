# Before You Send

**Catching errors a matching total can hide.**
A Streamlit app that helps an analyst decide whether a monthly sales report is ready for Finance:
**Publish**, **Hold (needs correction)**, or **Needs more evidence**.

`Python` · `SQL` · `DuckDB` · `Streamlit` · Claude API (optional)

![Case B: the totals agree, but a duplicate invoice hides a missing one](docs/screenshots/case-b/recommendation.png)

## Why I built it

While preparing a client's monthly sales report, I wanted to make sure the numbers matched the records behind
them before sending it. Later, a data analyst application asked what I'd check first if a monthly total jumped
20%. I turned my answer into this tool.

## Same 20% increase, three different decisions

Each test pack reports net sales rising from $100,000 in May to $120,000 in June.

### A · Publish

The $100,000 to $120,000 increase checked out. All 12 supporting documents matched the month-end close.

### B · Hold (needs correction)

The $120,000 total matched, but a duplicate $5,000 invoice (INV-2041) masked a different missing $5,000 invoice
(INV-2088). The totals checks pass; the document match and duplicate scan catch it, and the app names both and
says what to fix in the schedule.

### C · Needs more evidence

The June refund register hadn't arrived. The app asked for that specific file and left June net sales unverified.
A missing file is never treated as zero.

The packs are in [`tests/fixtures/packs`](tests/fixtures/packs), and each one is a regression test.
Screenshots of all three are at the [end of this page](#screenshots).

## How it works

Five checks run as SQL in DuckDB:

| Check | Question |
|---|---|
| C1 Source completeness | Did every source file arrive, covering the whole month? |
| C2 Recompute net sales | Do invoices minus credit notes from the source files give the reported figure, exactly to the cent? |
| C3 Totals vs close | Does the headline equal the month-end close's net? |
| C4 Document match | Does every document in the report match the close by ID, amount and month? |
| C5 Duplicate scan | Does any document ID appear twice in the report? |

I wrote the release rules that turn those results into a recommendation, evaluated in order:

1. **Hold** if any check fails. The message lists every defect and what to fix.
2. **Needs more evidence** if a check can't run because evidence is missing and nothing failed. The message
   names the exact file to request.
3. **Publish** only if completeness, recomputation and the document match all pass.

## Four ways to use it

| Page | What it does | AI |
|---|---|---|
| **Try the demo** | Three built-in sample reports, with every record behind each figure. | None |
| **Upload your files** | Excel, CSV, and the tables inside text PDFs and Word files. Names and columns are matched loosely, and you confirm or change every match before anything runs. Errors name the file, column and row. | None |
| **Read documents with Claude** | For scans, photos and documents without tables. You preview exactly what will be sent, approve it, and correct the extracted rows before the checks run. | Optional, local only |
| **Month-end watcher** | Watches a month-end folder, flags missing files at the cutoff, and reruns the review when they arrive. | None |

### Month-end watcher

- A file counts only after it has stopped changing for 30 seconds, so a half-copied file is never read.
- At the cutoff it raises one alert per missing file, for example *"June refund register missing. June net sales
  still unverified."*
- When the file arrives, it reruns the checks and updates the same review, with a short history of what happened.
- Finance still decides whether to send the report. The watcher only reports.

```bash
python scripts/watch_folder.py "path/to/June" --cutoff "2026-07-03 17:00"
python scripts/demo_watcher.py      # Case C on a fake clock: one alert, then one rerun
```

## Privacy

- **The demo and upload modes use no AI.**
- **Run it locally and your files never leave your PC, unless you choose Claude mode.**
- **The public deployment can't use Claude.** Claude calls are blocked on the server, even if an API key is present.

Claude mode runs only on your own computer, with your own Anthropic API key read from that computer's environment.
There is no key field in the app, and the key is never shown, logged or stored. Before anything is sent, the app
shows exactly what will be sent and waits for your approval. Page images need a separate approval. Usage is billed
to your Anthropic account, and Anthropic's data terms for that account apply. Claude only extracts rows; the
rules make the recommendation.

## Quick start

Requires Python 3.12 or newer (tested on 3.12 and 3.13).

**Windows (PowerShell)**

```powershell
git clone https://github.com/<your-username>/before-you-send.git
cd before-you-send
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m streamlit run app.py
```

**Mac / Linux**

```bash
git clone https://github.com/<your-username>/before-you-send.git
cd before-you-send
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m streamlit run app.py
```

Open http://localhost:8501. To try your own upload, open **Upload your files** and drop in every file from one
folder in `tests/fixtures/packs` (for example `Case_B`).

**Optional: Claude mode on your own computer**

```powershell
setx ANTHROPIC_API_KEY "your-key"        # Windows; on Mac/Linux: export ANTHROPIC_API_KEY=...
setx BEFORE_YOU_SEND_MODE local          # on Mac/Linux: export BEFORE_YOU_SEND_MODE=local
# open a new terminal, then: python -m streamlit run app.py
```

Without `BEFORE_YOU_SEND_MODE=local`, the app runs in public mode and never calls Claude.

## Tests

```bash
pytest -q
```

209 tests, no API key needed. Every Claude call in the tests is mocked. They cover the five checks, the release
rules, the answer key, file reading for every format, the A/B/C test packs, the watcher, and the rule that the
public mode can never call Claude.

## Project structure

```
app.py                 Streamlit pages: demo, upload, Claude documents, month-end watcher
ui.py                  Shared layout: report card, checks, recommendation
sim/
  checks/              The five checks (SQL) and their plain-English results
  rules.py             Release rules: Publish, Hold, Needs more evidence
  review.py            Runs the checks and calls the rules
  upload.py            No-AI file reading: Excel, CSV, PDF and Word tables, loose matching, validation
  extract.py           Claude mode: preview, confirmation, extraction
  settings.py          Public or local mode; the only place a Claude client is made
  watcher.py           Month-end folder watcher
  generator.py         Builds the synthetic demo data
  reviewers/           Fixed checklist and AI-guided reviewer (choose the next check, never the verdict)
scripts/               Build data, record AI replays, run the watcher, watcher demo
data/                  Demo database, answer key, recorded AI replays
tests/                 pytest suite
  fixtures/packs/      Test packs A, B and C
  fixtures/sample_files/  Sample month-end files used in the upload tests
docs/                  Screenshots and detailed notes (docs/DETAILS.md)
static/                Fonts and icon
```

More detail on each mode, the template and the release rules is in [docs/DETAILS.md](docs/DETAILS.md).

## Synthetic data

Every company, customer, transaction and document in this repository is fictional, generated for testing.
Amounts are CAD before tax. No client data is included.

## Where AI fits

I built the app with Claude and defined the review rules myself. All three test cases use fictional data and
run without AI. The optional Claude mode only turns documents into rows after you approve what is sent;
the rules still make the recommendation.

## Screenshots

### Case A · Publish

Publish: the 20% increase checks out against the close.

![Case A · Publish: recommendation](docs/screenshots/case-a/recommendation.png)

All five checks pass.

![Case A · Publish: five checks](docs/screenshots/case-a/five-checks.png)

The report card: May and June invoices and credit notes behind the $120,000 headline.

![Case A · Publish: report card](docs/screenshots/case-a/report-card.png)

Every file matched to a table without AI, with the columns it used.

![Case A · Publish: matched files](docs/screenshots/case-a/matched-files.png)

### Case B · Hold (needs correction)

Hold: the totals agree, but INV-2041 is listed twice and INV-2088 is missing.

![Case B · Hold (needs correction): recommendation](docs/screenshots/case-b/recommendation.png)

The totals checks pass; the document match (C4) and duplicate scan (C5) fail.

![Case B · Hold (needs correction): five checks](docs/screenshots/case-b/five-checks.png)

The report card: the same $120,000 headline as Case A.

![Case B · Hold (needs correction): report card](docs/screenshots/case-b/report-card.png)

Every file matched to a table without AI, with the columns it used.

![Case B · Hold (needs correction): matched files](docs/screenshots/case-b/matched-files.png)

### Case C · Needs more evidence

Needs more evidence: the app asks for the June refund register.

![Case C · Needs more evidence: recommendation](docs/screenshots/case-c/recommendation.png)

Three checks cannot run without the June refund file; none fails.

![Case C · Needs more evidence: five checks](docs/screenshots/case-c/five-checks.png)

The report card: the June credit notes behind the headline have no source file yet.

![Case C · Needs more evidence: report card](docs/screenshots/case-c/report-card.png)

Every file matched to a table without AI, including the close coverage and delivery log.

![Case C · Needs more evidence: matched files](docs/screenshots/case-c/matched-files.png)

### Month-end watcher

One alert at the cutoff, then one rerun when the June refund register arrives.

![Month-end watcher](docs/month-end-watcher.png)

## License

[MIT](LICENSE). Fonts: Poppins and IBM Plex Mono, SIL Open Font License (`static/fonts`).
