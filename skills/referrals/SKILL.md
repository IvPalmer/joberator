---
name: referrals
description: List the user's LinkedIn connections who work at companies on their joberator board or a target list, so they can ask for a referral. Read-only; never messages anyone. Use when the user asks who they know at a company, for referrals, or for warm intros to target companies.
---

# Joberator: Referral Shortlist

Match the user's contacts to the companies they are applying to. The output is a list for the user to act on; you never send a message, connection request or InMail.

## Contacts file (private)

The script reads LinkedIn's official data export, not the LinkedIn site:

1. The user downloads it: LinkedIn Settings > Data privacy > Get a copy of your data > Connections. The file is `Connections.csv` (columns First Name, Last Name, URL, Email Address, Company, Position, Connected On).
2. Save it as `~/.joberator/Connections.csv` (the default path), or pass `--contacts <path>`.

It holds other people's details: keep it under `~/.joberator/`, never copy it into the repo, an issue or a PR. Do not scrape LinkedIn to build or refresh it.

## Run

```bash
python scripts/referrals.py                                   # companies of open board jobs (interested, applied, interviewing)
python scripts/referrals.py --all-statuses                    # include offered, rejected, archived
python scripts/referrals.py --company "Acme Ltda" --company "Globex"
python scripts/referrals.py --companies-file targets.txt      # one company per line
python scripts/referrals.py --json                            # for further processing
```

Company names are compared after removing case, accents, a leading "The" and legal suffixes (Inc, LLC, Ltda, S.A., GmbH...). A different trading name (e.g. "Itau Unibanco Holding" vs "Itaú Unibanco") does not match; if the user expects a contact who is missing, check the spelling of `Company` in the CSV and pass that name with `--company`.

## Present

For each company, show the open jobs and the contacts with their position, strongest leads first (same team or a recruiter). Suggest who to ask and what to ask for, and offer to draft a short note for the user to send themselves. Do not send it.
