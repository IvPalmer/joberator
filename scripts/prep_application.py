"""Application prep helper: the facts a tailored application may use, and a check that it used only them.

    # 1. Number the facts (profile + optional resume) and save them with the job
    python scripts/prep_application.py facts --job-id 12
    python scripts/prep_application.py facts --job-file posting.txt --url https://... --resume cv.md
    # 2. The agent writes prep.md in the printed folder, citing facts as [F3], [R7]
    # 3. Check every resume bullet cites real facts and adds no numbers they do not hold
    python scripts/prep_application.py check ~/.joberator/applications/12-acme-data-engineer

Output goes to ~/.joberator/applications/ (or --out-dir), never into the repo. Stdlib only.
"""
import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import unicodedata

JOBERATOR = os.path.expanduser("~/.joberator")
DEFAULT_DB = os.path.join(JOBERATOR, "jobs.db")
DEFAULT_PROFILE = os.path.join(JOBERATOR, "profile.json")
DEFAULT_OUT = os.path.join(JOBERATOR, "applications")

_PT = set("de da do das dos para com uma um que em na no nas nos voce sua seu experiencia "
          "conhecimento vaga requisitos atividades beneficios desejavel trabalho equipe e ou".split())
_EN = set("the and of to with for you your our we are is in on experience knowledge "
          "requirements responsibilities benefits team work will be a an or".split())


def job_language(text: str) -> str:
    """"pt" or "en": which language's common words the posting uses more."""
    words = re.findall(r"[a-z]+", unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode())
    pt = sum(w in _PT for w in words)
    en = sum(w in _EN for w in words)
    return "pt" if pt > en else "en"


def _sentences(text: str) -> list:
    parts = re.split(r"(?<=[.!?])\s+|\n+", text or "")
    return [p.strip(" -•*\t") for p in parts if len(p.strip(" -•*\t")) > 2]


def profile_facts(profile: dict) -> list:
    """Numbered facts F1.. from profile.json: one per position line, description sentence,
    skill, degree, certification and language. Bullets may only rephrase these."""
    facts = []

    def add(text, where):
        facts.append({"id": f"F{len(facts) + 1}", "text": text, "where": where})

    if profile.get("headline"):
        add(profile["headline"], "headline")
    for s in _sentences(profile.get("summary", "")):
        add(s, "summary")
    for pos in profile.get("positions", []):
        start = pos.get("started_on", "") or pos.get("start_date", "")
        end = pos.get("finished_on", "") or pos.get("end_date", "") or ("Present" if start else "")
        role = f"{pos.get('title', '')} at {pos.get('company', '')}".strip()
        dates = f" ({start} - {end})" if start else ""
        add(role + dates, "position")
        for s in _sentences(pos.get("description", "")):
            add(s, f"position: {role}")
    for skill in profile.get("skills", []):
        add(skill, "skill")
    for edu in profile.get("education", []):
        degree = ", ".join(x for x in (edu.get("degree", ""), edu.get("field", "") or edu.get("field_of_study", "")) if x)
        add(f"{degree} — {edu.get('school', '')}".strip(" —"), "education")
    for cert in profile.get("certifications", []):
        add(" — ".join(x for x in (cert.get("name", ""), cert.get("authority", "")) if x), "certification")
    for lang in profile.get("languages", []):
        add(" ".join(x for x in (lang.get("name", ""), f"({lang['proficiency']})" if lang.get("proficiency") else "") if x),
            "language")
    return facts


def resume_facts(text: str) -> list:
    """Numbered facts R1.. from a plain-text or markdown resume, one per non-empty line."""
    lines = [l.strip(" -•*#\t") for l in (text or "").splitlines()]
    return [{"id": f"R{i}", "text": l, "where": "resume"} for i, l in enumerate((l for l in lines if l), 1)]


def load_job(db_path: str, job_id: int) -> dict:
    if not os.path.exists(db_path):
        raise SystemExit(f"No board database at {db_path}; use --job-file for a pasted description")
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    conn.close()
    if row is None:
        raise SystemExit(f"No job #{job_id} in {db_path}")
    return dict(row)


def us_only_signal(text: str) -> str:
    """The sentence matching.py reads as US-only, or "" (also "" if matching is unavailable)."""
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mcp"))
    try:
        import matching
    except ImportError:
        return ""
    check = getattr(matching, "work_auth_blocker", None)
    return check(text) if check else ""


def slug(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")[:60] or "job"


def refuse_repo_path(path: str, *, allow_ignored=True,
                     output_hint="~/.joberator/applications or a gitignored job-applications/ folder"):
    """Exit unless writing to path keeps the files out of every git work tree.

    Symlinks are resolved first. Inside a work tree, only a gitignored job-applications/ folder is allowed,
    unless allow_ignored=False (which refuses every work-tree path).
    """
    real = os.path.realpath(path)
    top = real
    while not os.path.exists(os.path.join(top, ".git")):
        if os.path.dirname(top) == top:
            return
        top = os.path.dirname(top)
    rel = os.path.relpath(real, top)
    if allow_ignored and "job-applications" in rel.split(os.sep)[:-1] and subprocess.run(
            ["git", "-C", top, "check-ignore", "-q", rel], capture_output=True).returncode == 0:
        return
    raise SystemExit(f"Refusing to write inside the git work tree {top}; use {output_hint}")


def cmd_facts(args):
    if args.job_id is not None:
        job = load_job(args.db, args.job_id)
    elif args.job_file:
        with open(args.job_file, encoding="utf-8") as f:
            job = {"id": None, "title": args.title, "company": args.company, "url": args.url,
                   "description": f.read()}
    else:
        raise SystemExit("Pass --job-id or --job-file")
    if not os.path.exists(args.profile):
        raise SystemExit(f"No profile at {args.profile}; run sync_profile first")
    with open(args.profile, encoding="utf-8") as f:
        facts = profile_facts(json.load(f))
    if args.resume:
        with open(args.resume, encoding="utf-8") as f:
            facts += resume_facts(f.read())

    desc = job.get("description") or ""
    name = "-".join(x for x in (str(job["id"]) if job.get("id") else "", slug(f"{job.get('company') or ''} {job.get('title') or ''}")) if x)
    out = os.path.abspath(os.path.join(args.out_dir, name))
    refuse_repo_path(out)
    os.makedirs(out, exist_ok=True)
    data = {
        "job": {k: job.get(k) for k in ("id", "title", "company", "location", "url", "status", "description")},
        "language": job_language(desc),
        "us_only_signal": us_only_signal(desc),
        "facts": facts,
    }
    with open(os.path.join(out, "facts.json"), "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    print(f"Folder: {out}")
    print(f"Job: {job.get('title') or '?'} at {job.get('company') or '?'} | language: {data['language']}")
    if data["us_only_signal"]:
        print(f"US-only signal: {data['us_only_signal']}")
    if not desc.strip():
        print("WARNING: the job has no description; paste it into a file and use --job-file")
    print(f"\n{len(facts)} facts (cite as [F1], [R1]):")
    for fact in facts:
        print(f"[{fact['id']}] ({fact['where']}) {fact['text']}")
    return 0


_CITE = re.compile(r"\[((?:[FR]\d+)(?:\s*,\s*[FR]\d+)*)\]")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")


def check_bullets(prep_text: str, facts: list) -> list:
    """Problems with the "Resume bullets" section: a bullet without a citation, a citation to a
    fact that does not exist, or a number (metric, year, count) that none of its cited facts holds."""
    by_id = {f["id"]: f["text"] for f in facts}
    section = re.search(r"^#+\s*resume bullets.*?$(.*?)(?=^#+\s|\Z)", prep_text, re.I | re.M | re.S)
    if not section:
        return ["no '## Resume bullets' section"]
    bullets, in_item, blank = [], False, False
    for line in section.group(1).splitlines():
        item = re.match(r"\s*[-*]\s+(.+)", line)
        if item:
            bullets.append(item.group(1).strip())
            in_item = True
        elif line.strip() and in_item and (line[0].isspace() or not blank):  # a continuation line
            bullets[-1] += " " + line.strip()
        elif line.strip():
            in_item = False  # a paragraph between lists
        blank = not line.strip()
    if not bullets:
        return ["the 'Resume bullets' section has no bullets"]
    problems = []
    for b in bullets:
        ids = [i.strip() for m in _CITE.findall(b) for i in m.split(",")]
        if not ids:
            problems.append(f"no source fact cited: {b}")
            continue
        missing = [i for i in ids if i not in by_id]
        if missing:
            problems.append(f"cites unknown fact {', '.join(missing)}: {b}")
            continue
        held = {n.replace(",", ".") for i in ids for n in _NUMBER.findall(by_id[i])}
        for n in _NUMBER.findall(_CITE.sub("", b)):
            if n.replace(",", ".") not in held:
                problems.append(f"number {n} is not in {', '.join(ids)}: {b}")
    return problems


def cmd_check(args):
    with open(os.path.join(args.folder, "facts.json"), encoding="utf-8") as f:
        facts = json.load(f)["facts"]
    with open(os.path.join(args.folder, "prep.md"), encoding="utf-8") as f:
        problems = check_bullets(f.read(), facts)
    for p in problems:
        print(f"FAIL {p}")
    if not problems:
        print("OK every resume bullet cites existing facts and adds no numbers")
    return 1 if problems else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("facts", help="number the profile facts and save them with the job")
    f.add_argument("--job-id", type=int, help="a job on the board (jobs.db)")
    f.add_argument("--job-file", help="a text file with the pasted job description")
    f.add_argument("--title", default="")
    f.add_argument("--company", default="")
    f.add_argument("--url", default="")
    f.add_argument("--resume", help="optional resume as plain text or markdown")
    f.add_argument("--db", default=DEFAULT_DB)
    f.add_argument("--profile", default=DEFAULT_PROFILE)
    f.add_argument("--out-dir", default=DEFAULT_OUT)
    c = sub.add_parser("check", help="check prep.md's resume bullets against facts.json")
    c.add_argument("folder")
    args = ap.parse_args(argv)
    return cmd_facts(args) if args.cmd == "facts" else cmd_check(args)


if __name__ == "__main__":
    sys.exit(main())
