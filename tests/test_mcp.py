"""MCP search tools with the boards mocked, on a throwaway home. No network.

    mcp/.venv/bin/python tests/test_mcp.py
"""
import json
import os
import sys
import tempfile
from datetime import date

os.environ["HOME"] = tempfile.mkdtemp()  # before import: the server creates its database there
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mcp"))

import pandas as pd

import brazil_scrapers
import job_search_server as server


calls = []


def linkedin(**kw):
    calls.append(kw)
    return pd.DataFrame([{"site": "linkedin", "title": "Data Engineer", "company": "Acme", "job_url": "https://l/1",
                          "date_posted": date.today(), "description": "Python. US citizens only."}])


def gupy(query, results_wanted, is_remote, location, job_type):
    return [{"site": "gupy", "title": "Data Engineer", "company": "ACME", "job_url": "https://g/1",
             "date_posted": date.today().isoformat(), "description": "Python"}]


def test_search_jobs_mixes_boards_and_skips_blocked_ones():
    out = server.search_jobs("data engineer", sites="linkedin,gupy,google")
    assert "2 jobs found across linkedin, gupy" in out and "google skipped" in out, out


def test_match_jobs_merges_copies_and_keeps_restrictions():
    with open(server.PROFILE_PATH, "w") as f:
        json.dump({"first_name": "A", "location": "Brazil", "skills": ["Python"]}, f)
    out = server.match_jobs("data engineer", sites="linkedin,gupy")
    # a restriction in either copy excludes the posting, listed apart with its other board
    assert out.count("\n## ") == 0 and "(also on gupy: https://g/1)" in out.split("# Excluded")[1], out
    assert "No jobs found. Tried: google skipped" in server.match_jobs("x", sites="google")


def test_match_jobs_defaults_fit_the_profile_and_list_exclusions_apart():
    with open(server.PROFILE_PATH, "w") as f:
        json.dump({"first_name": "A", "location": "Curitiba, Paraná, Brasil", "skills": ["Python"]}, f)
    calls.clear()
    real = brazil_scrapers.search_gupy
    brazil_scrapers.search_gupy = lambda *a: [{**job, "company": "Other"} for job in gupy(*a)]
    try:
        out = server.match_jobs("data engineer")
    finally:
        brazil_scrapers.search_gupy = real
    # remote, every board, the profile's country for Indeed and LinkedIn
    assert "*Search: remote, Brazil, linkedin,indeed,gupy*" in out, out
    assert {c["country_indeed"] for c in calls} == {"Brazil"} and all(c["is_remote"] for c in calls), calls
    assert calls[0]["location"] == "Brazil" and "location" not in calls[1]  # Indeed searches its country
    # the restricted copy is listed apart with its reason, the Gupy one ranks as eligible
    ranked, excluded = out.split("# Excluded")
    assert '**Eligibility:** eligible: "listed on gupy"' in ranked and "https://g/1" in ranked, out
    assert '"US citizens only."' in excluded and "https://l/1" in excluded, out
    # the dashboard's saved defaults win, and arguments win over them
    with open(server.CONFIG_PATH, "w") as f:
        json.dump({"search_defaults": {"is_remote": False, "sites": "gupy", "country": "worldwide"}}, f)
    assert "*Search: worldwide, gupy*" in server.match_jobs("data engineer")
    calls.clear()
    server.match_jobs("data engineer", sites="linkedin,indeed", is_remote=True)
    assert [c["site_name"] for c in calls] == [["linkedin"]] and "location" not in calls[0], calls
    os.remove(server.CONFIG_PATH)


def test_match_jobs_reports_dead_boards():
    def down(**kw):
        raise ConnectionError("429 Too Many Requests")

    def gupy_down(*a):
        raise RuntimeError("503 Service Unavailable")
    real = server.scrape_jobs, brazil_scrapers.search_gupy
    server.scrape_jobs, brazil_scrapers.search_gupy = down, gupy_down
    try:
        out = server.match_jobs("data engineer")
    finally:
        server.scrape_jobs, brazil_scrapers.search_gupy = real
    assert out.startswith("No jobs found") and "**Board errors:**" in out, out
    assert 'linkedin "data engineer": 429 Too Many Requests' in out and "gupy" in out and "503" in out, out
    server.scrape_jobs = down
    try:
        out = server.match_jobs("data engineer")  # Gupy still answers: results plus the error
    finally:
        server.scrape_jobs = real[0]
    assert "## 1. Data Engineer" in out and "**Board errors:** linkedin" in out, out


def test_employer_boards_report_failures():
    import employer_sources

    def fetch(site, board):
        if site == "lever":
            raise OSError("HTTP Error 404: Not Found")
        return json.dumps({"jobs": [{"title": "Senior Data Engineer", "company_name": "Acme",
                                     "absolute_url": "https://boards.greenhouse.io/acme/jobs/1",
                                     "location": {"name": "Remote"}, "content": "&lt;p&gt;Python&lt;/p&gt;"}]})

    real, employer_sources.fetch = employer_sources.fetch, fetch
    try:
        out = server.match_jobs("data engineer", sites="greenhouse,lever")
        assert "gitlab (greenhouse) 1" in out, out  # the shipped example list
        assert "toptal (lever) failed: OSError" in out and "skipped" not in out, out
        assert "**Source:** greenhouse" in out
        out = server.search_jobs("data engineer", sites="greenhouse")
        assert "boards.greenhouse.io/acme/jobs/1" in out, out
    finally:
        employer_sources.fetch = real


def test_auto_apply_tools():
    import answers
    out = server.save_job("Data Engineer", "Applyco", url="https://boards.greenhouse.io/applyco/jobs/1")
    job_id = int(out.split("#")[1].split(":")[0])
    assert "not ready #%d" % job_id in server.apply_queue() and "eligibility is unknown" in server.apply_queue()
    assert "fill needs a queued" in server.apply_fill(job_id)  # nothing opens for a job not in the queue
    assert "submit needs a job in ready_to_submit" in server.apply_submit(job_id)
    assert server.apply_set_answer("2 weeks", key="notice_period") == "Saved under answers.notice_period."
    assert server.apply_set_answer("LinkedIn", question="How did you hear about Applyco?").startswith("Cannot save answer")
    assert server.apply_set_answer("x").startswith("Pass a key")
    bank = answers.load_bank()
    assert bank["answers"]["notice_period"] == "2 weeks" and answers.resolve("How did you hear about Applyco?", bank)[0] is None
    assert "Invalid" not in server.update_job_status(job_id, "needs_input")


def test_apply_set_answer_resolves_recorded_pending_question():
    import answers
    import auto_apply
    out = server.save_job("Engineer", "Pendingco", url="https://example.com/pending")
    job_id = int(out.split("#")[1].split(":")[0])
    question = "Are you currently located in the UK? *"
    context = {"application": auto_apply._application_identity("https://boards.greenhouse.io/pendingco/jobs/42"),
               "field": "id:question", "company": "Pendingco", "form_id": "application_form"}
    fields = [{"question": question, "type": "combobox", "required": True, "outcome": "needs_input",
               "options": ["Yes", "No"], "context": context, "cache_key": answers.question_key(question, ["Yes", "No"], context)}]
    conn = auto_apply.connect(server.DB_PATH)
    auto_apply.log_attempt(conn, job_id, "fill", "needs_input", fields=fields)
    conn.close()
    report = server._apply_report({"job_id": job_id, "status": "needs_input", "fields": fields})
    assert "Question 1" in report and "1. Yes" in report and "2. No" in report, report
    assert fields[0]["ref"] in report and f"Attempt #{fields[0]['attempt_id']}" in report, report
    assert "Saved" in server.apply_set_answer("2", job_id=job_id, question_ref=fields[0]["ref"])
    assert answers.resolve(question, answers.load_bank(), options=["Yes", "No"], context=context) == ("No", "bank:question")
    elsewhere = dict(context, application=auto_apply._application_identity("https://boards.greenhouse.io/elsewhere/jobs/99"), company="Elsewhere")
    assert answers.resolve(question, answers.load_bank(), options=["Yes", "No"], context=elsewhere)[0] is None
    old_ref = fields[0]["ref"]
    conn = auto_apply.connect(server.DB_PATH)
    fields[0]["options"] = ["No", "Yes"]
    auto_apply.log_attempt(conn, job_id, "fill", "needs_input", fields=fields)
    conn.close()
    assert "stale" in server.apply_set_answer("2", job_id=job_id, question_ref=old_ref).lower()
    assert answers.resolve(question, answers.load_bank(), options=["Yes", "No"], context=context)[0] == "No"
    assert "Saved" in server.apply_set_answer("2", job_id=job_id, question_ref=fields[0]["ref"], remember=True)
    assert answers.resolve(question, answers.load_bank(), options=["Yes", "No"], context=elsewhere)[0] == "Yes"
    fields[0]["question"] = "Have you previously worked for us?"
    fields[0]["cache_key"] = answers.question_key(fields[0]["question"], fields[0]["options"], context)
    conn = auto_apply.connect(server.DB_PATH)
    auto_apply.log_attempt(conn, job_id, "fill", "needs_input", fields=fields)
    conn.close()
    before = answers.load_bank()
    assert "Cannot save" in server.apply_set_answer("2", job_id=job_id, question_ref=fields[0]["ref"], remember=True)
    assert answers.load_bank() == before


if __name__ == "__main__":
    server.scrape_jobs, brazil_scrapers.search_gupy = linkedin, gupy
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print(name, "OK")
