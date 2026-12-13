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
- **Board tab** — Kanban board to track applications (interested → applied → interviewing → offered)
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

### Scheduled Searches
- Set up automated searches from the Settings tab (6h, 12h, daily, 2d, weekly)
- Auto-saves jobs above a configurable match score threshold
- Runs in background while dashboard is open

### LinkedIn Integration
- Reads `li_at` cookie from Chrome/Brave (macOS Keychain decryption)
- Profile sync via Voyager API for skill extraction and matching
- Easy Apply detection on LinkedIn jobs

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
    employer_sources.py     # Greenhouse, Lever, Ashby, We Work Remotely, Remotive
    employers.example.json  # Example company list (copy to ~/.joberator/employers.json)
    requirements.txt
  scripts/
    kanban.py               # Dashboard (search + board + settings)
    install.sh              # One-command installer
```

## Data Storage

All data is stored locally in `~/.joberator/`:
- `jobs.db` — SQLite database with saved jobs and statuses
- `profile.json` — Your synced LinkedIn profile
- `config.json` — Search defaults and scheduled search configs
- `employers.json` — Companies and feeds for the Greenhouse, Lever, Ashby, We Work Remotely and Remotive sources
- `cache/` — Feed responses reused for a few hours (Remotive, We Work Remotely)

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
