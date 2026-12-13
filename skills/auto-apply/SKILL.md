---
name: auto-apply
description: Fill and submit job applications on Greenhouse, Lever and Ashby forms from the user's verified answer bank - targeted (eligible, well-scored, prepped jobs only), capped per day and truthful (no invented answers). Use when the user asks to apply, auto-apply, fill an application form, submit a reviewed application, or work through the apply queue.
---

# Joberator: Auto-apply

Apply to a few good jobs well, not to many. Every answer on a form comes from the user: the answer bank (`~/.joberator/answers.json`), the resume PDF they configured, or a cover note from `prep-application` (its check covers the bullets only, so the user reviews the note: a form holding it is never auto-submitted). You never answer a factual question yourself.

## Hard rules

- **No invented answers.** Do not guess work authorisation, salary, years, notice period, referral, "how did you hear", consent or anything else. If the bank has no answer, the job goes to `needs_input`: ask the user, store their answer, fill again.
- **Selects and radios take an offered option only.** The filler matches strictly and leaves the field for the user when no option, or more than one, fits.
- **Self-identification** (gender, race, veteran, disability, pronouns): "decline to self-identify" by default. Change only if the user tells you to.
- **Never bypass a captcha, login wall or email verification code.** Those jobs stay `needs_input` for the user to finish by hand.
- **LinkedIn is read-only.** A LinkedIn job is routed to its external ATS when the public job page names one; an Easy Apply job gets an answer sheet the user pastes in themselves.
- **Review by default.** Submit only a `ready_to_submit` job the user reviewed, or in auto mode when the user asked for it. Never raise the daily cap on your own.

## Setup (once)

1. Copy `mcp/answers.example.json` to `~/.joberator/answers.json`; fill it in with the user (their words, not yours). `work_authorization` holds `authorized` and `sponsorship` per country; only two exact templates are answered from it ("Are you (legally) authorized to work in <country>?", "Will/Do you (now or in the future) require (visa) sponsorship to work in <country>?"); every other wording goes to the user, whose answer is kept for that exact question and option set (`answers set --question ... --options 'Yes|No'`). The salary needs an explicit period. Salary is answered only in the banked currency; a number field must name the currency and period.
2. In `~/.joberator/config.json`, set `"auto_apply": {"resume_path": "~/path/to/resume.pdf", "min_score": 60, "daily_cap": 10}`.
3. Playwright: `pip install playwright && python -m playwright install chromium` in the Python that runs joberator (the MCP venv for the tools and dashboard).

## Process

1. **Queue.** `apply_queue` (or `python scripts/apply.py queue`). A job enters `queued` only if its eligibility is `eligible`, its score is at least `min_score`, and its `prep-application` folder passes `prep_application.py check` with a cover note. Run `prep-application` first for the jobs worth it; report the ones not ready and why.
2. **Fill (review).** `apply_fill(job_id)` (or `scripts/apply.py fill <id>`). It opens the form in a persistent browser profile (`~/.joberator/browser/`), fills it, uploads the resume, screenshots it and stops before submit. Show the user the field list (answer and source per field) and the screenshot path.
3. **needs_input.** For each pending question, ask the user once. Store their answer with `apply_set_answer` (`key` for a canonical topic such as `how_did_you_hear`, `privacy_consent`, `referral`; `question` for an exact one-off question), or `scripts/apply.py answers set`. Then fill again.
4. **Submit.** After the user approves the screenshot: `apply_submit(job_id)`. It re-opens the reviewed URL, re-fills, refuses if any field (prefills included, the resume by sha256) differs from the reviewed fill, clicks submit and marks `submitted` only on the ATS's own success state (Greenhouse /confirmation, Lever /thanks, Ashby's success panel) with no form errors. If the form shows errors the job goes back to `needs_input`. If the outcome is unclear, the job is quarantined: tell the user to check their email or the ATS, then set the status by hand (`applied`, or `interested` and queue again). Never retry a quarantined job.
5. **Auto mode** (only when the user asks): `scripts/apply.py run --mode auto --limit N`. A job is submitted only when nothing needed the user, no answer is generated text (the cover note) or a converted salary, the daily cap is not reached (unverified clicks count) and confirmation is seen; otherwise it falls back to `ready_to_submit`.
6. **Report.** List submitted, ready, and needs_input jobs with their reasons. `python scripts/kanban.py --report` shows applied -> interview rates by apply mode (review / full-auto / manual) and ATS.

Every question, answer, source and screenshot is logged in `application_answers` / `application_attempts` in `jobs.db`; `scripts/apply.py status <id>` shows the last attempt.
