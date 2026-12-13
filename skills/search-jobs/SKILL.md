---
name: search-jobs
description: Search job boards (LinkedIn, Indeed, Gupy) through the joberator-jobs MCP server and present the best matches. Use when the user asks to find or search for jobs.
---

# Joberator: Job Search

Search for jobs matching the user's criteria using the `joberator-jobs` MCP server.

## How to use

The user will ask to search for jobs. Use the `match_jobs` MCP tool: it searches, scores every result against the synced profile, marks who can apply and lists failing boards. Use the unscored `search_jobs` only when no profile is synced yet (`match_jobs` then says so) or the user asks for a raw search.

### Examples

**Basic search:**
- "Find me remote Python developer jobs"
- "Search for data engineer positions in San Francisco"
- "Look for fullstack developer jobs paying over $150k"

### Process

1. Parse the user's request to extract: search terms, location, salary, remote preference, job type
2. Call `match_jobs`, passing only what the user asked for: left out, remote, boards and country come from the dashboard's saved search defaults (`~/.joberator/config.json`), else remote on linkedin, indeed and gupy in the profile's country
3. Present results in a clean, scannable format, keeping each job's match %, eligibility (eligible / uncertain, with its quoted evidence) and missing required skills
4. Highlight the best matches and why they fit. Treat "uncertain" as unconfirmed, never as eligible. Mention the excluded jobs (restricted to another country) as a separate short list, not mixed in
5. If the output has **Board errors**, say which board failed: an empty board is not the same as no jobs
6. Ask if the user wants to refine the search or see more details on specific jobs

### Tips

- Default to `is_remote: true` if the user mentions remote work
- Use `hours_old: 24` for "recent" or "new" jobs, `72` for default, `168` for "this week"
- If salary is mentioned, set `min_salary` accordingly
- For broader results, search all sites. For faster results, use just `linkedin,indeed`
- LinkedIn rate-limits after ~10 pages — keep `results_wanted` at 20-30 for best reliability

## Target source registry (`mcp/search_targets.json`, local only)

The operator keeps a curated list of priority sources (companies, LATAM marketplaces, communities, recruiters) in `mcp/search_targets.json`. The file is gitignored because this repo is public: it holds the salary goal and contact names. If it exists, read its `goal` field and, when asked to "search everywhere" / "any positions", sweep the registry, not just the default boards. Each entry has a `search_method` that tells you HOW to pull it — `search_jobs` cannot scrape most of them:

- `jobspy` — the `match_jobs` MCP tool (linkedin/indeed/gupy).
- `ats_public_board` / `public_board` — fetch the `url` directly (WebFetch / the ATS JSON, e.g. Greenhouse/Trakstar). Not jobspy.
- `marketplace_profile` — login-gated talent marketplace. Profile-based matching, nothing to scrape; remind the user to keep the profile live.
- `manual` — login-gated community channels; the user checks manually.
- `referral` / `relationship` — go through the named contact or recruiter; no board.
- `unconfirmed` — needs the user to clarify before use.

Respect each entry's `currency` flag against the file's `goal`; entries the file marks off-target are fallbacks only.
