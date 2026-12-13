"""Employer boards and remote feeds, parsed from recorded payload shapes. No network.

    mcp/.venv/bin/python tests/test_sources.py
"""
import json
import os
import sys
import tempfile
import time

os.environ["HOME"] = tempfile.mkdtemp()  # before import: config and cache live under ~/.joberator
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mcp"))

import employer_sources as es

LONG = "We use dbt, SQL and Python. " * 200  # longer than the 3,000 characters other boards keep

# Trimmed from live responses (2026-12-13), same field names and nesting
GREENHOUSE = json.dumps({"jobs": [
    {"absolute_url": "https://job-boards.greenhouse.io/gitlab/jobs/8963786002",
     "location": {"name": "Remote, United Kingdom"}, "id": 8963786002,
     "updated_at": "2026-12-01T12:18:57-05:00", "title": "Data Scientist, Enterprise Analytics",
     "company_name": "GitLab", "first_published": "2026-11-27T18:05:12-05:00",
     "content": "&lt;div class=&quot;content-intro&quot;&gt;&lt;p&gt;GitLab is the intelligent orchestration "
                "platform &amp;amp; more.&lt;/p&gt;&lt;ul&gt;&lt;li&gt;" + LONG + "&lt;/li&gt;&lt;/ul&gt;&lt;/div&gt;"},
    {"absolute_url": "https://job-boards.greenhouse.io/gitlab/jobs/1", "location": {"name": "San Francisco, CA"},
     "updated_at": "2026-12-01T12:18:57-05:00", "title": "Senior Data Scientist", "company_name": "GitLab",
     "content": "&lt;p&gt;Onsite&lt;/p&gt;"},
    {"absolute_url": "https://job-boards.greenhouse.io/gitlab/jobs/2", "location": {"name": "Remote"},
     "updated_at": "2026-12-01T12:18:57-05:00", "title": "Account Executive", "company_name": "GitLab",
     "content": ""},
], "meta": {"total": 3}})

LEVER = json.dumps([
    {"text": "Analytics Engineer", "id": "08cc2f67",
     "categories": {"commitment": "Full-time", "department": "Engineering", "location": "Brazil",
                    "team": "Data", "allLocations": ["Brazil", "Argentina"]},
     "createdAt": 1789416167876, "workplaceType": "remote",
     "descriptionPlain": "About the role\nBuild the warehouse.",
     "lists": [{"text": "Requirements", "content": "<li>dbt</li><li>SQL</li>"}],
     "additionalPlain": "Fully remote.",
     "salaryRange": {"min": 80000, "max": 120000, "currency": "USD", "interval": "per-year-salary"},
     "hostedUrl": "https://jobs.lever.co/toptal/08cc2f67",
     "applyUrl": "https://jobs.lever.co/toptal/08cc2f67/apply"},
])

ASHBY = json.dumps({"apiVersion": "1", "jobs": [
    {"id": "a518f2cd", "title": "Analytics Engineer", "department": "Data", "employmentType": "FullTime",
     "location": "New York", "secondaryLocations": [{"location": "Stockholm"}],
     "publishedAt": "2026-09-23T18:49:25.298+00:00", "isListed": True, "isRemote": False,
     "workplaceType": "OnSite", "jobUrl": "https://jobs.ashbyhq.com/modal/a518f2cd",
     "applyUrl": "https://jobs.ashbyhq.com/modal/a518f2cd/application",
     "descriptionHtml": "<p>Own the <b>data</b> models.</p>", "descriptionPlain": "",
     "compensation": {"compensationTierSummary": "$150K – $250K"}},
    {"id": "hidden", "title": "Analytics Engineer", "isListed": False,
     "jobUrl": "https://jobs.ashbyhq.com/modal/hidden"},
]})

WWR = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:media="http://search.yahoo.com/mrss">
  <channel>
    <title>We Work Remotely: Back-End Programming Jobs</title>
    <ttl>60</ttl>
    <item>
      <media:content url="https://example.com/logo.gif" type="image/png"/>
      <title>Elvoro: Senior Data Engineer</title>
      <region>Anywhere in the World</region>
      <country></country>
      <skills>Python, SQL</skills>
      <category>Back-End Programming</category>
      <type>Contract</type>
      <description>&lt;p&gt;&lt;strong&gt;Location:&lt;/strong&gt; Remote, Worldwide&lt;br&gt;Pipelines in Python&amp;amp;SQL&lt;/p&gt;</description>
      <pubDate>Fri, 11 Dec 2026 15:02:10 +0000</pubDate>
      <guid>https://weworkremotely.com/remote-jobs/elvoro-senior-data-engineer</guid>
      <link>https://weworkremotely.com/remote-jobs/elvoro-senior-data-engineer</link>
    </item>
  </channel>
</rss>"""

REMOTIVE = json.dumps({"0-legal-notice": "...", "job-count": 1, "jobs": [
    {"id": 1680495, "url": "https://remotive.com/remote-jobs/data/data-engineer-1680495",
     "title": "Data Engineer", "company_name": "Coalition Technologies ", "category": "Data",
     "tags": ["python"], "job_type": "full_time", "publication_date": "2026-12-11T20:18:13",
     "candidate_required_location": "Worldwide", "salary": "$35,3k- $52k",
     "description": "<p>Build ELT.</p>"},
]})

BODIES = {"greenhouse": GREENHOUSE, "lever": LEVER, "ashby": ASHBY, "weworkremotely": WWR, "remotive": REMOTIVE}


def test_greenhouse():
    first = es.parse_greenhouse(GREENHOUSE, "gitlab")[0]
    assert first["company"] == "GitLab" and first["site"] == "greenhouse"
    assert first["date_posted"] == "2026-11-27" and first["is_remote"]
    assert first["location"] == "Remote, United Kingdom"
    # unescaped twice, tags gone, nothing cut
    assert first["description"].startswith("GitLab is the intelligent orchestration platform & more.")
    assert "<" not in first["description"] and len(first["description"]) > 3000


def test_lever():
    job = es.parse_lever(LEVER, "toptal")[0]
    assert job["title"] == "Analytics Engineer" and job["company"] == "toptal"
    assert job["location"] == "Brazil / Argentina" and job["is_remote"] and job["job_type"] == "fulltime"
    assert job["job_url_direct"].endswith("/apply") and job["date_posted"] == "2026-09-14"
    assert "Requirements\n- dbt" in job["description"] and job["description"].endswith("Fully remote.")
    assert (job["min_amount"], job["max_amount"], job["currency"], job["interval"]) == (80000, 120000, "USD", "yearly")
    from matching import format_salary
    assert format_salary(job) == "USD 80,000 - 120,000 / yearly"


def test_ashby():
    jobs = es.parse_ashby(ASHBY, "modal")
    assert len(jobs) == 1  # unlisted posting dropped
    job = jobs[0]
    assert job["location"] == "New York / Stockholm" and not job["is_remote"]
    assert job["description"] == "Own the data models." and job["salary"] == "$150K – $250K"
    assert job["job_type"] == "fulltime" and job["date_posted"] == "2026-09-23"


def test_weworkremotely():
    job = es.parse_weworkremotely(WWR, "remote-back-end-programming-jobs")[0]
    assert (job["company"], job["title"]) == ("Elvoro", "Senior Data Engineer")
    assert job["location"] == "Anywhere in the World" and job["is_remote"] and job["job_type"] == "contract"
    assert job["date_posted"] == "2026-12-11" and "Pipelines in Python&SQL" in job["description"]
    assert job["job_url"] == "https://weworkremotely.com/remote-jobs/elvoro-senior-data-engineer"


def test_remotive_keeps_its_link_and_name():
    job = es.parse_remotive(REMOTIVE, "data")[0]
    assert job["site"] == "remotive" and job["job_url"].startswith("https://remotive.com/")
    assert job["company"] == "Coalition Technologies" and job["salary"] == "$35,3k- $52k"
    assert job["job_type"] == "fulltime" and job["location"] == "Worldwide"


def test_collect_filters_and_reports_each_board():
    calls = []

    def fetch(site, board):
        calls.append((site, board))
        if board == "dead":
            raise OSError("HTTP Error 404: Not Found")
        return BODIES[site]

    real, es.fetch = es.fetch, fetch
    try:
        targets = {"greenhouse": ["gitlab", "dead"], "lever": ["toptal"], "ashby": ["modal"],
                   "weworkremotely": ["remote-back-end-programming-jobs"], "remotive": ["data"]}
        jobs, notes = es.collect(["greenhouse", "lever", "ashby", "weworkremotely", "remotive", "linkedin"],
                                 ["Data Scientist", "analytics engineer", "data engineer", "Analytics Engineer"],
                                 targets=targets)
        # one fetch per board, however many queries
        assert len(calls) == 6, calls
        chips = {n["query"]: n for n in notes}
        assert chips["dead (greenhouse)"]["error"] == "OSError: HTTP Error 404: Not Found"
        assert chips["gitlab (greenhouse)"]["count"] == 2  # "Account Executive" matches no query
        assert {j["site"] for j in jobs} == set(es.SITES)
        # remote only drops the onsite Greenhouse and Ashby roles
        jobs, notes = es.collect(["greenhouse", "ashby"], ["data scientist", "analytics engineer"],
                                 is_remote=True, targets=targets)
        assert [j["job_url"] for j in jobs] == ["https://job-boards.greenhouse.io/gitlab/jobs/8963786002"]
        # a date window, and job type
        jobs, _ = es.collect(["ashby", "lever"], ["analytics engineer"], hours_old=24, targets=targets)
        assert jobs == []
        jobs, _ = es.collect(["weworkremotely", "remotive"], [], job_type="contract", targets=targets)
        assert [j["site"] for j in jobs] == ["weworkremotely"]
        assert es.collect(["linkedin"], ["x"]) == ([], [])
    finally:
        es.fetch = real


def test_targets_come_from_home_else_the_example():
    assert es.load_targets()["greenhouse"]  # the shipped example
    os.makedirs(os.path.dirname(es.config_path()), exist_ok=True)
    with open(es.config_path(), "w") as f:
        json.dump({"lever": ["acme"]}, f)
    try:
        targets = es.load_targets()
        assert targets["lever"] == ["acme"] and targets["greenhouse"] == []
        _, notes = es.collect(["greenhouse"], ["x"])
        assert notes[0]["error"].startswith("add greenhouse entries")
        with open(es.config_path(), "w") as f:
            f.write("{oops")
        _, notes = es.collect(["lever"], ["x"])
        assert "cannot read employers.json" in notes[0]["error"]
    finally:
        os.remove(es.config_path())


def test_remotive_is_fetched_at_most_every_six_hours():
    calls = []
    real, es._get = es._get, lambda url, timeout=20: calls.append(url) or REMOTIVE.encode()
    try:
        es.fetch("remotive", "data")
        es.fetch("remotive", "data")
        assert calls == ["https://remotive.com/api/remote-jobs?category=data"]
        # an old cache entry is refreshed
        cache = os.path.expanduser("~/.joberator/cache")
        for name in os.listdir(cache):
            old = time.time() - 7 * 3600
            os.utime(os.path.join(cache, name), (old, old))
        es.fetch("remotive", "data")
        assert len(calls) == 2
        es.fetch("greenhouse", "gitlab")
        es.fetch("greenhouse", "gitlab")
        assert len(calls) == 4  # employer boards are not cached
    finally:
        es._get = real


def test_query_matching():
    assert es._matches_query("Senior Data Engineering Manager", "data engineer")
    assert es._matches_query("Data Engineer", "Senior Data Engineer")
    assert not es._matches_query("Database Support Engineer", "analytics engineer")
    assert not es._matches_query("Database Support Engineer", "data engineer")
    assert not es._matches_query("Anything", "senior remote")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print(name, "OK")
