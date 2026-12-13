# Joberator

Job search automation platform with smart matching and a visual dashboard.

Search LinkedIn, Indeed, Gupy, and Vagas.com.br — with profile-based scoring and application tracking.

## Setup

### Prerequisites
- Python 3.10+
- Google Chrome or Brave with an active LinkedIn session (for profile sync)
- macOS (LinkedIn cookie extraction uses Keychain — Linux support not yet implemented)

### Install

```bash
git clone https://github.com/IvPalmer/joberator.git
cd joberator
bash scripts/install.sh
```

This will:
1. Create a Python venv and install dependencies
2. Initialize the jobs database at `~/.joberator/jobs.db`
3. Print next steps for profile sync and dashboard

### Sync Your LinkedIn Profile

The matching engine needs your LinkedIn profile to score results. You must be logged into LinkedIn in Chrome or Brave.

```bash
# This reads your li_at cookie from Chrome and syncs your profile via LinkedIn's API.
# First run will trigger a macOS Keychain access prompt — click "Allow".
cd joberator
mcp/.venv/bin/python3 -c "
from linkedin_auth import refresh_cookies
from job_search_server import sync_profile
refresh_cookies()
print(sync_profile())
"
```

Your profile is saved to `~/.joberator/profile.json`. Re-run this if you update your LinkedIn profile.

### Start the Dashboard

```bash
python3 scripts/kanban.py
```

Opens at `http://localhost:5151`.

## Dashboard

- **Search tab** — Search 4 platforms simultaneously, results scored against your profile
- **Board tab** — Kanban board to track applications (interested → queued → needs input → ready to submit → submitted → applied → interviewing → offered); auto-apply cards have Fill, Review screenshot and Submit buttons
- **Settings tab** — Search defaults, scheduled searches, profile info

## Features

### Multi-Platform Search
- **LinkedIn** — Global remote + regional results
- **Indeed** — Regional (e.g., br.indeed.com for Brazil)
- **Gupy** — Brazilian tech job platform (the search its public portal uses); also in the MCP tools
- **Vagas.com.br** — Brazilian job board (web scraping). Off by default: it rarely lists remote tech roles
- Google Jobs, Glassdoor and ZipRecruiter block the scraper (checked 2026-12-11), so they are no longer searched
- **Greenhouse, Lever, Ashby** — the public job boards of the companies you list in `~/.joberator/employers.json` (copy `mcp/employers.example.json`; without it the example list is used). Off by default
- **We Work Remotely** (category RSS feeds) and **Remotive** (public API, refreshed at most every 6 hours as Remotive asks; jobs link back to Remotive). Off by default
- The same posting on two boards shows once, with a link to the other board
- Every run remembers the jobs it saw: results not seen in an earlier run get a **new** badge and a "New only" filter, and the last run (scheduled ones included) shows which boards failed

### Smart Matching
- Auto-generates search queries from your LinkedIn profile
- Scores every result by skill match, tech overlap, seniority, and domain relevance; Portuguese titles ("Engenheiro de Dados") count like their English form
- Scheduled searches auto-save jobs from 40% up by default (in one real search, the top fifth)
- Color-coded match percentages (high/mid/low)

### Application Tracking
- Save jobs from search results to your board
- Drag-and-drop kanban: interested → applied → interviewing → offered → rejected → archived
- Notes on each job card
- URL deduplication (no double-saves)
- Apply button and status changes directly from job detail modal

### Auto-apply (targeted, capped, truthful)
Fills application forms on **Greenhouse**, **Lever** and **Ashby** for a few well-matched jobs, from your own verified answers. See `skills/auto-apply/SKILL.md`.

- **Only good jobs:** a saved job is queued when its eligibility from Brazil is `eligible`, its score is at least `min_score` (default 60) and its application prep (`skills/prep-application`) passes `prep_application.py check`
- **Only your answers:** every field comes from `~/.joberator/answers.json` (copy `mcp/answers.example.json`), your resume PDF, or the prep cover note (which you review: auto mode never submits it). Questions are recognised in English and Portuguese; selects and radios take only an offered option that matches strictly, and every field is read back after filling; ATS prefills on questions the bank cannot answer are cleared or sent to you; work authorization is answered only for one named country you banked, and salary only in your banked currency; EEO questions decline to self-identify. An unknown required question, "how did you hear", referral and consent questions are asked once and saved in the bank
- **Review by default:** fill, screenshot, stop before submit (`ready_to_submit`); `submit` re-opens the reviewed URL, refuses if any field or the resume (sha256) changed, clicks submit and marks `submitted` only on the ATS's own success state (Greenhouse /confirmation, Lever /thanks, Ashby success panel) with no form errors; an unclear outcome quarantines the job (check your email, never retried). Auto mode submits only forms that needed nothing from you and hold no generated text or converted salary, under a daily cap (default 10)
- **Never bypassed:** captchas, login walls and email verification codes go to `needs_input`. LinkedIn is never submitted to: a LinkedIn job is routed to the external ATS its public page names, and an Easy Apply job gets an answer sheet to paste
- Every question, answer, source and screenshot is logged per attempt (`application_attempts`, `application_answers` in `jobs.db`); the outcome report (`kanban.py --report`) splits applications and interviews by apply mode and ATS

Playwright is an **optional** dependency, needed only for auto-apply:

```bash
mcp/.venv/bin/pip install playwright
mcp/.venv/bin/python -m playwright install chromium
```

```bash
python scripts/apply.py queue
python scripts/apply.py fill 12             # review: fill + screenshot, no submit
python scripts/apply.py submit 12           # after you checked the screenshot
python scripts/apply.py run --mode auto --limit 5
python scripts/apply.py answers set notice_period "2 weeks"
python scripts/apply.py answers pending 12  # numbered questions and exact offered options
python scripts/apply.py answers resolve 12 57:abc123... 2  # copy the full reference from pending; option 2
python scripts/apply.py answers resolve 12 57:abc123... 2 --remember  # only when pending says eligible
```

Settings live under `"auto_apply"` in `~/.joberator/config.json`: `resume_path`, `min_score`, `daily_cap`, `headless` (default true; `--headed` shows the browser), `browser_executable` (optional Chromium path). The browser keeps its profile in `~/.joberator/browser/`. The MCP server offers the same as `apply_queue`, `apply_fill`, `apply_submit` and `apply_set_answer`.

Option labels must equal the banked value (case and whitespace ignored). To explicitly approve an alternative for a particular key, add, for example, `"option_synonyms": {"contractor_ok": {"Yes": ["Sim"]}}` to your answer bank. Nested answers use their full source key, such as `years_by_technology.python`. Qualified labels and numeric ranges require explicit approval too. Human choices use the recorded application, field, question and option-set key; canonical bank keys stay global.

For questions logged as `needs_input`, use `answers pending [job_id]` and `answers resolve <job_id> <ref> <option number or free text>`. Copy the complete attempt-qualified reference: a refill makes old references stale, even when only option order changed. Human answers default to the current application and field. Pending shows whether `--remember` is allowed; it explicitly saves an employer-independent answer in `remembered` for reuse globally. Generic, repeated or employer-relative questions cannot be remembered, including references to the company name, us/our/we/here, this company/role/position, previous work, relatives or referrals. Old global question-cache entries are ignored and must be reconfirmed. Refill to verify. MCP callers pass `job_id`, `question_ref`, and optionally `remember: true` to `apply_set_answer`.

### Scheduled Searches
- Set up automated searches from the Settings tab (6h, 12h, daily, 2d, weekly)
- Auto-saves jobs above a configurable match score threshold
- Runs in background while dashboard is open

### LinkedIn Integration
- Reads `li_at` cookie from Chrome/Brave (macOS Keychain decryption)
- Profile sync via Voyager API for skill extraction and matching
- Easy Apply detection on LinkedIn jobs

## LinkedIn Profile Review

A field-tested review rubric for your LinkedIn profile, in two forms:

- **Shareable page** (no install needed): [the review guide](https://joberator.grooveops.dev/guia) walks anyone through exporting their profile as PDF and running the review on their own claude.ai or ChatGPT account. PT-BR and English. (Source: `docs/index.html`, served at `/guia`.)
- **Claude skill**: `skills/profile-review/SKILL.md` — ask Claude to review your LinkedIn profile and it applies the same rubric (headline formula, About hook, recruiter title-filter alignment, defensible skills, Open to Work setup, cross-surface consistency).

Your profile data only ever goes to your own AI account; the page is static.

## Relay UI Runner Lab

The repository includes a local, user-owned synthetic UI benchmark for evaluating Computer Use writing, focus recovery, precision editing, and verification:

- **Benchmark:** `ui-lab/` — a static four-stage form with typing telemetry, stress-mode re-renders, a diagnostic Detection Lab, and local run history.
- **Agent skill:** `skills/relay-ui-runner/` — the validated execution workflow and calibration reference.
- **Runbook and results:** `ui-lab/README.md` — architecture, metrics, observed runs, limitations, and the next regression plan.

Run the static lab locally without starting the Joberator application stack:

```bash
python3 -m http.server 4173 --directory ui-lab
```

Then open `http://127.0.0.1:4173`. The lab stores its baseline and aggregate history only in browser-local storage. It is diagnostic and is not intended for external employment, education, identity, or qualification assessments.

## Claude Code Integration (Optional)

If you use [Claude Code](https://claude.ai/claude-code), you can add the MCP server for natural language job searching:

```bash
claude mcp add joberator-jobs -s user -- /path/to/joberator/mcp/.venv/bin/python3 /path/to/joberator/mcp/job_search_server.py
```

Then in Claude Code:
```
> Find me remote data engineer jobs paying over $100k
> Search for senior Python developer roles posted this week
```

## Project Structure

```
joberator/
  mcp/
    job_search_server.py    # MCP server with all tools
    linkedin_auth.py        # Chrome cookie extraction + decryption
    matching.py             # Profile fingerprinting + job scoring
    brazil_scrapers.py      # Gupy + Vagas.com.br scrapers
    tracking.py             # Saved-job schema, status history, outcome report
    answers.py              # Answer bank, question classifier, strict option matching
    answers.example.json    # Example answer bank (copy to ~/.joberator/answers.json)
    auto_apply.py           # Apply queue, Greenhouse/Lever/Ashby form filler, submit
    employer_sources.py     # Greenhouse, Lever, Ashby, We Work Remotely, Remotive
    employers.example.json  # Example company list (copy to ~/.joberator/employers.json)
    requirements.txt
  scripts/
    kanban.py               # Dashboard (search + board + settings)
    apply.py                # Auto-apply CLI (queue, fill, submit, run, answers)
    install.sh              # One-command installer
  skills/
    relay-ui-runner/        # Computer Use benchmark workflow
  ui-lab/                   # Local synthetic UI benchmark
```

## Data Storage

All data is stored locally in `~/.joberator/`:
- `jobs.db` — SQLite database with saved jobs and statuses
- `profile.json` — Your synced LinkedIn profile
- `config.json` — Search defaults and scheduled search configs
- `answers.json` — Your verified answers for application forms (auto-apply)
- `applications/` — Application prep, auto-apply screenshots and answer sheets
- `browser/` — The auto-apply browser profile
- `employers.json` — Companies and feeds for the Greenhouse, Lever, Ashby, We Work Remotely and Remotive sources
- `cache/` — Feed responses reused for a few hours (Remotive, We Work Remotely)

## Dashboard authentication

The dashboard is single-user and private. Behaviour depends on how it's bound:

- **Localhost (default):** no auth — `python scripts/kanban.py` binds `127.0.0.1`, so a local run is open for convenience.
- **Exposed (`JOBERATOR_HOST=0.0.0.0`, e.g. in Docker/behind a proxy):** set `JOBERATOR_USER` and `JOBERATOR_PASS` to require HTTP Basic Auth. With no password set on a public bind, every private route returns `503` (fail closed) and only the public `/guia` review page is served. Set `JOBERATOR_ALLOW_UNAUTHENTICATED=1` to intentionally run it open (not recommended).

The `/guia` review page is always public; everything else requires the password when exposed.

## Troubleshooting

**No search results / only LinkedIn results**
Each search lists how many jobs every platform returned; a platform that failed says so (hover for the error). Make sure all platforms are selected (colored chips in the sidebar). Brazilian platforms (Gupy, Vagas) need Market set to "Brazil".

**LinkedIn cookie errors**
Re-open LinkedIn in Chrome, make sure you're logged in, then re-run the profile sync command. The `li_at` cookie expires periodically.

**macOS Keychain prompt keeps appearing**
Click "Always Allow" when prompted to grant access to Chrome Safe Storage.

## LinkedIn Is Read-Only

Joberator only reads from LinkedIn: your profile (for matching) and job listings. It does not write to your profile or send messages through the Voyager API: programmatic writes break LinkedIn's terms of service and risk an account ban. Edit your profile yourself on linkedin.com, then re-run the profile sync.

## Measuring the ranking

Export a private labelling sheet, label roughly 150 jobs `good`, `bad`, or `skip`,
then measure the current profile and scorer offline:

```bash
python scripts/evaluate.py export --search "data engineer;analytics engineer" --sites linkedin,indeed,gupy --per-query 75
python scripts/evaluate.py report --labels ~/.joberator/eval/jobs.csv
python scripts/evaluate.py report --labels ~/.joberator/eval/jobs.csv --split holdout --json > ~/.joberator/eval/holdout.json
python scripts/evaluate.py compare --labels ~/.joberator/eval/jobs.csv --baseline ~/.joberator/eval/other.json --split all --json
```

`export --out <csv>` defaults to `~/.joberator/eval/jobs.csv`, refuses every git
work tree (including symlinks and ignored directories), and refuses overwrites.
It reads the saved-job DB without migrations or writes. `--search` runs each
semicolon-separated query through the dashboard's `run_search(params)` with the
configured search defaults; `--sites` overrides its comma-separated boards and
`--per-query` requests results per board/query (default 75). Live search needs the
dashboard's installed dependencies and network; export without `--search`, reports,
and comparisons use only stdlib. Search errors are reported, including board warnings.
Evaluation searches skip run/seen-state writes and the dashboard's 50-result cap.
Results are combined with saved jobs and deduplicated by URL, with saved jobs taking
precedence. IDs are saved job IDs or SHA-256 URL hashes. Posting text and location
stay in the private CSV for subsequent offline re-scoring. More queries may be
needed to reach 150 unique jobs; requested counts are not guaranteed.

The ID hash assigns about one third to `holdout` (roughly 50 of 150), the rest to
`dev`. Keep these assignments and holdout labels fixed. Blank/skip labels are
ignored; reports re-score good/bad rows from the CSV text with the current
`~/.joberator/profile.json`, ignoring old exported scores. Default split is dev.
Thresholds use the scorer's rounded percentage of its maximum score. The best
threshold maximizes dev F1 (ties choose the lower threshold); its holdout result
is always reported, never used for selection. With no dev labels it is undefined.

Precision@10/@20 rank eligible and uncertain jobs by score, breaking ties by ID;
the denominator is the number available up to K, shown as `n@K`. Excluded jobs
are counted separately and never selected, but good excluded jobs count as missed
positives in threshold recall/F1. Undefined ratios are `null`/`n/a`. The confusion
table cross-tabulates fit labels against eligibility; fit labels alone do not
establish eligibility ground truth. This measures the labelled sample, so include
low-score and excluded jobs rather than labelling only saved favourites.

A baseline can be a prior `report --json` with the same labels and split, or an
external ranking such as `{"ranked_ids": ["12", "5", "<sha256-url-hash>"]}` (a bare list
also works). IDs must be unique and labelled good/bad. Rankings are filtered to
the requested split and current eligibility; missing IDs are not ranked, and
`ranked` versus `rankable` exposes coverage. Compare precision deltas alongside
coverage and sample counts. Keep exports, labels, and report JSON outside this
public repository.
