---
name: prep-application
description: Prepare one job application from the user's own profile, with no invented experience - eligibility check, required vs nice-to-have gaps, 3-6 tailored resume bullets that cite their source facts, a short cover note in the job's language, and interview topics. Use when the user picks a job (a board id, a URL or a pasted description) and asks to prepare, tailor or write an application for it.
---

# Joberator: Application Prep

Prepare one application for one job. The goal is a better application, not more of them: never batch this over a job list, and never submit anything.

## No fabrication (hard rule)

Every claim must come from the user's profile (`~/.joberator/profile.json`) or a resume they gave you. Rephrase and reorder facts; do not add to them.

- No invented employers, titles, dates, years of experience, team sizes, metrics, percentages, tools or certifications.
- A requirement the user does not meet is a gap. Report it; do not paper over it in a bullet or the cover note.
- If a fact is ambiguous (e.g. a skill listed without context), say so and ask; do not inflate it into experience.
- Never copy the job's wording into a bullet as if it were the user's experience.

## Process

1. **Pick the job.**
   - Board id: `python scripts/prep_application.py facts --job-id <id>`.
   - URL: fetch the posting (WebFetch), save the description text to a temporary file, then `facts --job-file <file> --url <url> --company <c> --title <t>`.
   - Pasted text: save it to a file and use `--job-file` the same way.
   - Add `--resume <file.md|.txt>` if the user has a text resume; its lines become `R` facts.

   The script writes `facts.json` to `~/.joberator/applications/<id>-<company>-<title>/` and prints the numbered facts (`[F1]`, `[R1]`), the job's language and any US-only sentence. Use `--out-dir job-applications` only if the user keeps records in the repo's gitignored `job-applications/` folder. Never write prep output anywhere else in the repo: it is public.

2. **Eligibility.** The user applies from Brazil for remote roles. If `match_jobs` gave this job an `eligibility` field (eligible / uncertain / excluded, with the supporting text), use it. Otherwise read the description yourself, starting from the script's `US-only signal`: work authorisation, citizenship, clearance, time zone overlap, countries or regions named, contractor vs employee. Quote the sentence you relied on. If excluded, say so first and ask before preparing the rest.

3. **Gaps.** If `match_jobs` gave `missing_required` / `missing_nice`, start from them. Otherwise split the posting's requirements yourself into **required** ("must", "required", "obrigatório", "requisitos") and **nice to have** ("plus", "preferred", "desejável", "diferencial"). For each, mark met (cite the fact) or missing. Missing required items come first.

4. **Resume bullets (3-6).** Pick the facts most relevant to the job's required items and rephrase them in the job's vocabulary where it is truthful (e.g. the job says "ELT", the fact says "dbt models feeding the warehouse"). End each bullet with its source ids, e.g. `[F7]` or `[F7, R3]`. Every number in a bullet must appear in a cited fact.

5. **Cover note.** 120-200 words, in the job's language (`pt` or `en` from the script; Portuguese for a Brazilian posting written in Portuguese). Name the role and company, two or three matched requirements backed by facts, and one honest line on a main gap if it matters (how the user is closing it, only if the profile says so). No claims beyond the facts.

6. **Interview topics.** 5-8 topics: the required items (strongest first), each missing required item as a question to prepare an honest answer for, and anything the posting stresses (domain, scale, stakeholders).

7. **Save and check.** Write `prep.md` in the folder from step 1 with these sections:

   ```markdown
   # <Title> at <Company>
   <url> · language: <pt|en>
   ## Eligibility
   ## Gaps
   ### Required
   ### Nice to have
   ## Resume bullets
   - ... [F3]
   ## Cover note
   ## Interview topics
   ```

   Then run `python scripts/prep_application.py check <folder>`. It fails a bullet that cites no fact, cites a fact that does not exist, or holds a number none of its cited facts holds. Fix every failure by removing the claim, not by finding a looser citation. The check covers the bullets only; hold the cover note to the same rule by reading it against the facts yourself.

8. **Report.** Show the user eligibility, gaps, bullets and cover note, and the path to `prep.md`. They review and send the application themselves.
