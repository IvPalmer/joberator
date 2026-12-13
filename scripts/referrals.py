"""Referral shortlist: which of your LinkedIn connections work at companies you are targeting.

Reads LinkedIn's own data export (Settings > Data privacy > Get a copy of your data >
Connections), a private file kept outside this public repo, and the companies on the
joberator board (or a list you pass). Prints a shortlist. It never contacts anyone.

    python scripts/referrals.py                                # board jobs, default contacts path
    python scripts/referrals.py --contacts ~/Downloads/Connections.csv --company "Acme Ltda"
    python scripts/referrals.py --companies-file targets.txt --json

Stdlib only.
"""
import argparse
import csv
import io
import json
import os
import re
import sqlite3
import sys
import unicodedata

DEFAULT_CONTACTS = os.path.expanduser("~/.joberator/Connections.csv")
DEFAULT_DB = os.path.expanduser("~/.joberator/jobs.db")
# Board columns that are still worth a referral
OPEN_STATUSES = ("interested", "applied", "interviewing")

# Legal-form words that say nothing about which company it is
_SUFFIXES = {
    "inc", "incorporated", "llc", "llp", "lp", "ltd", "ltda", "limited", "corp", "corporation",
    "co", "company", "plc", "gmbh", "ag", "sa", "sas", "srl", "bv", "nv", "pty", "ab", "oy",
    "eireli", "me", "epp", "spa", "kk",
}


def normalize_company(name: str) -> str:
    """Comparable company name: "Itaú Unibanco S.A." and "itau unibanco" both give "itau unibanco"."""
    text = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    text = text.replace("&", " and ")
    text = re.sub(r"(?<=\b\w)\.(?=\w\b)", "", text)  # "s.a." -> "sa", "b.v." -> "bv"
    words = re.findall(r"[a-z0-9]+", text)
    if words and words[0] == "the":
        words = words[1:]
    while len(words) > 1 and words[-1] in _SUFFIXES:
        words.pop()
    return " ".join(words)


def read_connections(path: str) -> list:
    """Rows of a LinkedIn Connections.csv as dicts. The export starts with a few note lines
    before the header, so the header is found by its "First Name" column."""
    with open(path, encoding="utf-8-sig", newline="") as f:
        lines = f.read().splitlines()
    for i, line in enumerate(lines):
        if line.startswith("First Name"):
            break
    else:
        raise ValueError(f"{path}: no 'First Name' header; is this LinkedIn's Connections.csv?")
    rows = csv.DictReader(io.StringIO("\n".join(lines[i:])))
    return [{k.strip(): (v or "").strip() for k, v in row.items() if k} for row in rows]


def board_companies(db_path: str, statuses=OPEN_STATUSES) -> list:
    """(company, title, job id, status) for board jobs in the given columns."""
    if not os.path.exists(db_path):
        return []
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    marks = ",".join("?" * len(statuses))
    rows = conn.execute(
        f"SELECT company, title, id, status FROM jobs WHERE status IN ({marks}) ORDER BY id",
        tuple(statuses)).fetchall()
    conn.close()
    return rows


def shortlist(contacts: list, targets: list) -> list:
    """One entry per target company that has at least one contact.

    targets: (company, title, job id, status) tuples; title, id and status may be None.
    """
    by_company = {}
    for c in contacts:
        key = normalize_company(c.get("Company", ""))
        if key:
            by_company.setdefault(key, []).append(c)
    found = {}
    for company, title, job_id, status in targets:
        key = normalize_company(company)
        if not key or key not in by_company:
            continue
        entry = found.setdefault(key, {"company": company, "jobs": [], "contacts": [
            {"name": f"{c.get('First Name', '')} {c.get('Last Name', '')}".strip(),
             "position": c.get("Position", ""), "url": c.get("URL", ""),
             "connected_on": c.get("Connected On", "")}
            for c in by_company[key]]})
        if title or job_id:
            entry["jobs"].append({"id": job_id, "title": title, "status": status})
    return sorted(found.values(), key=lambda e: (-len(e["contacts"]), e["company"].lower()))


def render(entries: list, n_targets: int) -> str:
    if not entries:
        return f"No connections at any of the {n_targets} target companies."
    lines = [f"# Referral shortlist ({len(entries)} of {n_targets} companies)", ""]
    for e in entries:
        lines.append(f"## {e['company']}")
        for j in e["jobs"]:
            ref = f"#{j['id']} " if j["id"] is not None else ""
            lines.append(f"- Job {ref}{j['title'] or ''} ({j['status'] or 'listed'})".rstrip())
        for c in e["contacts"]:
            extra = " · ".join(x for x in (c["position"], c["url"]) if x)
            lines.append(f"- Contact: {c['name']}" + (f" — {extra}" if extra else ""))
        lines.append("")
    lines.append("Reach out yourself; this list sends nothing.")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--contacts", default=DEFAULT_CONTACTS, help=f"Connections.csv (default {DEFAULT_CONTACTS})")
    ap.add_argument("--db", default=DEFAULT_DB, help="joberator jobs.db, for board companies")
    ap.add_argument("--company", action="append", default=[], help="a target company (repeatable)")
    ap.add_argument("--companies-file", help="one target company per line")
    ap.add_argument("--all-statuses", action="store_true", help="include rejected and archived board jobs")
    ap.add_argument("--json", action="store_true", help="print JSON instead of markdown")
    args = ap.parse_args(argv)

    if not os.path.exists(args.contacts):
        print(f"No contacts file at {args.contacts}. Export Connections from LinkedIn "
              "(Settings > Data privacy > Get a copy of your data) and save it there, "
              "or pass --contacts.", file=sys.stderr)
        return 2
    targets = [(c, None, None, None) for c in args.company]
    if args.companies_file:
        with open(args.companies_file, encoding="utf-8") as f:
            targets += [(line.strip(), None, None, None) for line in f if line.strip()]
    if not targets:
        statuses = OPEN_STATUSES + ("offered", "rejected", "archived") if args.all_statuses else OPEN_STATUSES
        targets = board_companies(args.db, statuses)
    if not targets:
        print("No target companies: the board has no open jobs; pass --company or --companies-file.",
              file=sys.stderr)
        return 2

    entries = shortlist(read_connections(args.contacts), targets)
    n_targets = len({normalize_company(t[0]) for t in targets if normalize_company(t[0])})
    print(json.dumps(entries, indent=2, ensure_ascii=False) if args.json else render(entries, n_targets))
    return 0


if __name__ == "__main__":
    sys.exit(main())
