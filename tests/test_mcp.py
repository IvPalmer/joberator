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


def linkedin(**kw):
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
    assert out.count("\n## ") == 1 and "**Also on" in out and "**US only:**" in out, out
    assert "No jobs found. Tried: google skipped" in server.match_jobs("x", sites="google")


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


if __name__ == "__main__":
    server.scrape_jobs, brazil_scrapers.search_gupy = linkedin, gupy
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print(name, "OK")
