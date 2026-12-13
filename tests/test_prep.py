"""Referral shortlist and application-prep helper checks. Fake people, throwaway files, no network.

    mcp/.venv/bin/python tests/test_prep.py
"""
import contextlib
import importlib.util
import io
import json
import os
import sqlite3
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp()


def load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, "scripts", f"{name}.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


referrals = load("referrals")
prep = load("prep_application")

# LinkedIn's export starts with note lines before the header
CONNECTIONS = """Notes:
"When exporting your connection data, you may notice that some of the email addresses are missing."

First Name,Last Name,URL,Email Address,Company,Position,Connected On
Testy,McFakename,https://www.linkedin.com/in/testy-fake,,Acme Analytics Inc.,Data Engineer,01 Mar 2024
Example,Personson,https://www.linkedin.com/in/example-fake,,ITAÚ Unibanco S.A.,Tech Lead,15 Jan 2023
Sample,Fakerson,https://www.linkedin.com/in/sample-fake,,Itau Unibanco,Recruiter,02 Feb 2022
Dummy,Nobody,https://www.linkedin.com/in/dummy-fake,,Globex Ltda,Analyst,10 Oct 2021
Blank,Company,https://www.linkedin.com/in/blank-fake,,,,10 Oct 2021
"""


def run(mod, argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = mod.main(argv)
    return code, out.getvalue()


def make_db(rows):
    path = os.path.join(tempfile.mkdtemp(dir=TMP), "jobs.db")
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, company TEXT NOT NULL,"
                 " location TEXT, url TEXT, salary TEXT, source TEXT, description TEXT, notes TEXT,"
                 " status TEXT DEFAULT 'interested', created_at TIMESTAMP, updated_at TIMESTAMP)")
    conn.executemany("INSERT INTO jobs (title, company, status, description) VALUES (?, ?, ?, ?)", rows)
    conn.commit()
    conn.close()
    return path


def contacts_file():
    path = os.path.join(TMP, "Connections.csv")
    with open(path, "w", encoding="utf-8") as f:
        f.write(CONNECTIONS)
    return path


# --- referrals ---

def test_normalize_company():
    n = referrals.normalize_company
    assert n("Itaú Unibanco S.A.") == n("itau unibanco") == "itau unibanco"
    assert n("Acme Analytics, Inc.") == n("ACME ANALYTICS") == "acme analytics"
    assert n("Globex Ltda.") == n("Globex LLC") == n("The Globex Co") == "globex"
    assert n("Procter & Gamble") == "procter and gamble"
    assert n("Inc") == "inc"  # a name made only of a suffix stays
    assert n("") == ""


def test_read_connections_skips_notes():
    rows = referrals.read_connections(contacts_file())
    assert len(rows) == 5 and rows[0]["First Name"] == "Testy" and rows[0]["Company"] == "Acme Analytics Inc."


def test_shortlist_matches_board_companies():
    db = make_db([("Senior Data Engineer", "Acme Analytics", "interested", ""),
                  ("Engenheiro de Dados", "Itau Unibanco Holding", "applied", ""),  # different name: no match
                  ("Analytics Engineer", "itaú unibanco", "interviewing", ""),
                  ("Data Analyst", "Globex", "rejected", ""),  # closed column: skipped by default
                  ("BI Lead", "Initech", "interested", "")])
    code, out = run(referrals, ["--contacts", contacts_file(), "--db", db, "--json"])
    assert code == 0
    entries = json.loads(out)
    assert [e["company"] for e in entries] == ["itaú unibanco", "Acme Analytics"], entries
    assert {c["name"] for c in entries[0]["contacts"]} == {"Example Personson", "Sample Fakerson"}
    assert entries[0]["jobs"] == [{"id": 3, "title": "Analytics Engineer", "status": "interviewing"}]

    code, out = run(referrals, ["--contacts", contacts_file(), "--db", db, "--all-statuses"])
    assert "## Globex" in out and "Dummy Nobody" in out and "sends nothing" in out


def test_shortlist_from_company_args_and_missing_files():
    code, out = run(referrals, ["--contacts", contacts_file(), "--db", os.path.join(TMP, "none.db"),
                                "--company", "GLOBEX LTDA", "--company", "Nobody Corp"])
    assert code == 0 and "1 of 2 companies" in out and "Dummy Nobody" in out
    code, _ = run(referrals, ["--contacts", os.path.join(TMP, "missing.csv")])
    assert code == 2
    code, _ = run(referrals, ["--contacts", contacts_file(), "--db", os.path.join(TMP, "none.db")])
    assert code == 2  # no targets anywhere


# --- prep_application ---

PROFILE = {
    "first_name": "Testy", "last_name": "McFakename", "headline": "Senior Data Engineer",
    "summary": "Data engineer with 8 years in analytics. I build pipelines.",
    "positions": [{"title": "Data Engineer", "company": "Fake Corp", "start_date": "2019-01",
                   "description": "Built Airflow pipelines processing 2 TB per day.\nCut warehouse cost by 30%."}],
    "skills": ["Python", "SQL", "dbt"],
    "education": [{"school": "Fake University", "degree": "BSc", "field": "Computer Science"}],
    "languages": [{"name": "English", "proficiency": "Full professional"}],
}


def test_profile_facts_and_language():
    facts = prep.profile_facts(PROFILE)
    texts = [f["text"] for f in facts]
    assert facts[0] == {"id": "F1", "text": "Senior Data Engineer", "where": "headline"}
    assert "Data Engineer at Fake Corp (2019-01 - Present)" in texts
    assert "Built Airflow pipelines processing 2 TB per day." in texts and "Cut warehouse cost by 30%." in texts
    assert "dbt" in texts and "BSc, Computer Science — Fake University" in texts
    assert [f["id"] for f in prep.resume_facts("# Name\n\n- Led a team of 4\n")] == ["R1", "R2"]
    assert prep.job_language("Buscamos pessoa engenheira de dados com experiência em Python para a nossa equipe") == "pt"
    assert prep.job_language("We are hiring a data engineer with experience in Python for our team") == "en"


def test_check_bullets():
    facts = prep.profile_facts(PROFILE)
    ids = {f["text"]: f["id"] for f in facts}
    tb, cost = ids["Built Airflow pipelines processing 2 TB per day."], ids["Cut warehouse cost by 30%."]
    good = (f"# Prep\n\n## Resume bullets\n- Built Airflow pipelines moving 2 TB a day [{tb}]\n"
            f"- Reduced warehouse spend 30% [{cost}, {tb}]\n\n## Cover note\nWorked 10 years.\n")
    assert prep.check_bullets(good, facts) == []  # numbers outside the bullets section are not checked
    bad = ("## Resume bullets\n- Led a team of 12 engineers [F1]\n- Shipped Kafka platform\n"
           "- Did things [F999]\n- Built pipelines processing 20 TB [%s]\n" % tb)
    problems = prep.check_bullets(bad, facts)
    assert len(problems) == 4, problems
    assert "number 12" in problems[0] and "no source fact" in problems[1]
    assert "unknown fact F999" in problems[2] and "number 20" in problems[3]
    assert prep.check_bullets("## Cover note\nhi", facts) == ["no '## Resume bullets' section"]
    # a bullet's continuation lines are part of it
    wrapped = f"## Resume bullets\n- Built Airflow pipelines [{tb}]\n  moving 200 TB a day\n- Cut cost [{cost}]\n"
    problems = prep.check_bullets(wrapped, facts)
    assert len(problems) == 1 and "number 200" in problems[0], problems
    assert prep.check_bullets(f"## Resume bullets\n- Built Airflow pipelines\n  [{tb}]\n", facts) == []
    after_text = f"## Resume bullets\n- Built pipelines [{tb}]\n\nMore:\n\n- Led 9 people [{tb}]\n"
    assert len(prep.check_bullets(after_text, facts)) == 1


def test_facts_and_check_commands():
    home = tempfile.mkdtemp(dir=TMP)
    profile = os.path.join(home, "profile.json")
    with open(profile, "w") as f:
        json.dump(PROFILE, f)
    db = make_db([("Senior Data Engineer", "Acme Analytics", "interested",
                   "We are hiring for our team. Must be a U.S. citizen. Experience with Python required.")])
    out_dir = os.path.join(home, "applications")
    code, out = run(prep, ["facts", "--job-id", "1", "--db", db, "--profile", profile, "--out-dir", out_dir])
    assert code == 0, out
    folder = os.path.join(out_dir, "1-acme-analytics-senior-data-engineer")
    data = json.load(open(os.path.join(folder, "facts.json")))
    assert data["language"] == "en" and data["job"]["company"] == "Acme Analytics"
    assert "U.S. citizen" in data["us_only_signal"], data["us_only_signal"]
    assert "[F1] (headline) Senior Data Engineer" in out

    with open(os.path.join(folder, "prep.md"), "w") as f:
        f.write("## Resume bullets\n- Senior data engineer [F1]\n")
    assert run(prep, ["check", folder])[0] == 0
    with open(os.path.join(folder, "prep.md"), "w") as f:
        f.write("## Resume bullets\n- Senior data engineer for 15 years [F1]\n")
    assert run(prep, ["check", folder])[0] == 1

    # A pasted description, and the repo guard
    posting = os.path.join(home, "posting.txt")
    with open(posting, "w") as f:
        f.write("Vaga para engenheira de dados com experiência em SQL e dbt na nossa equipe.")
    code, out = run(prep, ["facts", "--job-file", posting, "--company", "Globex", "--title", "Engenheira de Dados",
                           "--profile", profile, "--out-dir", out_dir])
    assert code == 0 and json.load(open(os.path.join(out_dir, "globex-engenheira-de-dados", "facts.json")))["language"] == "pt"
    try:
        run(prep, ["facts", "--job-file", posting, "--profile", profile, "--out-dir", os.path.join(ROOT, "docs")])
        raise AssertionError("wrote inside the repo")
    except SystemExit as e:
        assert "Refusing" in str(e)


def test_repo_guard_resolves_links_and_covers_any_work_tree():
    import subprocess
    repo = os.path.realpath(tempfile.mkdtemp(dir=TMP))
    subprocess.run(["git", "init", "-q", repo], check=True)
    with open(os.path.join(repo, ".gitignore"), "w") as f:
        f.write("job-applications/\ntmp/\n")
    link = os.path.join(TMP, "looks-private")
    os.symlink(os.path.join(repo, "docs"), link)
    for out in [os.path.join(repo, "docs", "x"), os.path.join(link, "x"), os.path.join(repo, "tmp", "x")]:
        try:
            prep.refuse_repo_path(out)
            raise AssertionError(f"allowed {out}")
        except SystemExit as e:
            assert "Refusing" in str(e), e
    prep.refuse_repo_path(os.path.join(repo, "job-applications", "1-acme"))  # gitignored: fine
    prep.refuse_repo_path(os.path.join(TMP, "applications", "1-acme"))  # outside any repo: fine
    with open(os.path.join(repo, ".gitignore"), "w") as f:
        f.write("")
    try:
        prep.refuse_repo_path(os.path.join(repo, "job-applications", "1-acme"))
        raise AssertionError("allowed a job-applications/ folder that git would commit")
    except SystemExit:
        pass


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
    print(f"{len(tests)} prep tests passed")
