"""Dashboard API, config and search-assembly checks on a throwaway home. No network.

    mcp/.venv/bin/python tests/test_dashboard.py
"""
import importlib.util
import json
import os
import sys
import tempfile
import threading
import types
import urllib.error
import urllib.request
from http.server import HTTPServer

os.environ["HOME"] = tempfile.mkdtemp()  # before import: the paths are read at load
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("kanban", os.path.join(ROOT, "scripts", "kanban.py"))
kanban = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kanban)
kanban._ensure_schema()

server = HTTPServer(("127.0.0.1", 0), kanban.Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()


def call(method, path, body=None, ctype="application/json"):
    data = body.encode() if isinstance(body, str) else json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"http://127.0.0.1:{server.server_port}{path}", data=data, method=method,
                                 headers={"Content-Type": ctype} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=5) as res:
            return res.status, json.loads(res.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_jobs_api():
    status, made = call("POST", "/api/jobs", {"title": "T", "company": None, "url": "https://e.com/1"})
    assert status == 200
    assert call("POST", "/api/jobs", {"title": "T", "url": "https://e.com/1"})[0] == 409
    assert call("POST", "/api/jobs", {})[0] == 400
    assert call("POST", "/api/jobs", "{oops")[0] == 400
    job = f"/api/jobs/{made['id']}"
    assert call("PATCH", job, {"status": "applied"})[0] == 200
    assert call("PATCH", job, {"status": "zzz"})[0] == 400
    assert call("PATCH", "/api/jobs/999", {"status": "applied"})[0] == 404
    assert call("GET", "/api/jobs")[1][0]["status"] == "applied"
    assert call("DELETE", job)[0] == 200
    assert call("DELETE", job)[0] == 404
    assert call("GET", "/api/nope")[0] == 404


def test_other_sites_cannot_write():
    # what a cross-origin form can send without a preflight
    assert call("POST", "/api/jobs", '{"title": "x"}', "text/plain")[0] == 415
    assert call("GET", "/api/jobs")[1] == []
    # and the preflight for the rest is never granted
    req = urllib.request.Request(f"http://127.0.0.1:{server.server_port}/api/jobs", method="OPTIONS")
    with urllib.request.urlopen(req, timeout=5) as res:
        assert not [h for h in res.headers if h.lower().startswith("access-control")]


def test_config_rejects_bad_shape_and_keeps_run_times():
    assert call("PUT", "/api/config", [])[0] == 400
    cron = {"name": "a", "search_params": {"search_term": "x"}, "enabled": True, "last_run": None}
    _, saved = call("PUT", "/api/config", {**kanban.load_config(), "cron_jobs": [cron, dict(cron)]})
    page = saved["config"]
    first = page["cron_jobs"][0]["id"]
    # the scheduler finishes a run; the page, loaded before it, renames and pauses the search
    kanban.mark_cron_run(first, "2026-12-01T10:00:00")
    page["cron_jobs"][0].update(enabled=False, name="renamed")
    call("PUT", "/api/config", page)
    stored = kanban.load_config()["cron_jobs"]
    assert stored[0]["last_run"] == "2026-12-01T10:00:00" and stored[0]["enabled"] is False
    assert stored[1]["last_run"] is None  # an identical schedule is still its own
    # and the other way round: recording a run keeps the pause
    kanban.mark_cron_run(first, "2026-12-02T10:00:00")
    assert kanban.load_config()["cron_jobs"][0]["enabled"] is False


def test_search():
    import pandas as pd
    calls = []

    def scrape_jobs(**kw):
        calls.append(kw)
        if "linkedin" not in kw["site_name"]:  # the Acme posting again, on another board
            return pd.DataFrame([{"site": "indeed", "title": "Data  Engineer", "company": "ACME",
                                  "job_url": "https://i.com/br", "description": ""}])
        nan = float("nan")
        return pd.DataFrame([
            {"site": "linkedin", "title": "Data Engineer", "company": nan, "job_url": "https://e.com/us",
             "description": "Python SQL. Must be authorized to work in the United States.", "min_amount": nan},
            {"site": "linkedin", "title": "Data Engineer", "company": "Acme", "job_url": "https://e.com/br",
             "description": "Python", "min_amount": 5000, "max_amount": nan, "currency": "BRL", "interval": "monthly"},
            {"site": "linkedin", "title": "Low", "company": "Acme", "job_url": "https://e.com/low",
             "description": "", "max_amount": 20000, "currency": "USD", "interval": "yearly"},
        ])

    def down(*a, **kw):
        raise RuntimeError("404 Not Found")

    real = {m: sys.modules.get(m) for m in ("jobspy", "brazil_scrapers")}
    sys.modules["jobspy"] = types.SimpleNamespace(scrape_jobs=scrape_jobs)
    sys.modules["brazil_scrapers"] = types.SimpleNamespace(search_gupy=down, search_vagas=lambda *a, **k: [],
                                                         portuguese_queries=lambda q: [q])
    try:
        assert "error" in kanban.run_search({})
        with open(kanban.PROFILE_PATH, "w") as f:
            json.dump({"first_name": "A", "location": "Brazil", "skills": ["Python", "SQL"]}, f)
        # a schedule saved without country, sites or period
        out = kanban.run_search({"search_term": "data engineer", "min_salary": 50000})
        urls = [j["url"] for j in out["jobs"]]
        assert urls == ["https://e.com/br", "https://e.com/us"], urls  # blocked last, known-low dropped
        assert out["jobs"][0]["salary"] == "BRL 5,000+ / monthly"
        assert out["jobs"][0]["also_on"] == [{"source": "indeed", "url": "https://i.com/br"}]
        assert out["jobs"][1]["company"] == "" and out["jobs"][1]["breakdown"]["blocked"]
        assert calls[0]["location"] == "Brazil" and calls[1]["country_indeed"] == "Brazil"
        chips = {q["query"]: q for q in out["queries"]}
        assert chips["data engineer (gupy)"]["error"] == "404 Not Found"
        assert chips["data engineer remote (indeed)"]["count"] == 1
        out = kanban.run_search({"search_term": "x", "sites": "linkedin,google"})
        assert out["queries"][0]["query"] == "google (no longer searched)"
        calls.clear()
        kanban.run_search({"search_term": "x", "country": "worldwide"})
        assert [c["site_name"] for c in calls] == [["linkedin"]] and "location" not in calls[0]
    finally:
        for name, module in real.items():
            sys.modules.pop(name) if module is None else sys.modules.update({name: module})


def test_employer_boards_and_fresh_queue():
    sys.path.insert(0, os.path.join(ROOT, "tests"))
    import employer_sources as es
    home = os.environ["HOME"]
    from test_sources import BODIES  # recorded payloads; importing it points HOME elsewhere
    os.environ["HOME"] = home

    def fetch(site, board):
        if board == "dead":
            raise OSError("HTTP Error 404: Not Found")
        return BODIES[site]

    with open(kanban.PROFILE_PATH, "w") as f:
        json.dump({"first_name": "A", "location": "Brazil", "skills": ["Python", "SQL", "dbt"]}, f)
    with open(es.config_path(), "w") as f:
        json.dump({"greenhouse": ["gitlab", "dead"], "remotive": ["data"]}, f)
    real, es.fetch = es.fetch, fetch
    try:
        params = {"search_term": "data engineer", "sites": "greenhouse,remotive", "hours_old": 0,
                  "is_remote": False}
        out = kanban.run_search(params)
        assert [j["source"] for j in out["jobs"]] == ["remotive"], out["jobs"]
        assert out["jobs"][0]["new"] and out["run"]["new"] == 1
        chips = {q["query"]: q for q in out["queries"]}
        assert chips["dead (greenhouse)"]["error"] and chips["data (remotive)"]["count"] == 1
        assert "greenhouse (no longer searched)" not in chips
        # the next run has nothing new, and its failure is what the page shows
        out = kanban.run_search({**params, "search_term": "data scientist"}, kind="schedule: nightly")
        assert {j["source"] for j in out["jobs"]} == {"greenhouse"} and all(j["new"] for j in out["jobs"])
        out = kanban.run_search({**params, "search_term": "data"}, kind="schedule: nightly")
        assert out["total"] == 3 and out["run"]["new"] == 0 and not any(j["new"] for j in out["jobs"])
        status, last = call("GET", "/api/runs/last")
        assert status == 200 and last["kind"] == "schedule: nightly" and last["new"] == 0
        assert last["failures"] == [{"board": "dead (greenhouse)", "error": "OSError: HTTP Error 404: Not Found"}]
    finally:
        es.fetch = real
        os.remove(es.config_path())


def test_record_run_counts_a_copy_on_another_board_as_seen():
    first = kanban.record_run([{"url": "https://x/1", "also_on": []}], [])
    job = {"url": "https://y/1", "also_on": [{"source": "lever", "url": "https://x/1"}]}
    run = kanban.record_run([job], [{"query": "a (lever)", "count": 0, "error": "timeout"}])
    assert not job["new"] and job["first_seen"] == first["finished_at"] and run["new"] == 0
    assert run["failures"] == [{"board": "a (lever)", "error": "timeout"}]


def test_jobs_past_the_shown_ones_stay_new():
    jobs = [{"url": f"https://z/{i}", "also_on": [], "score": 9 - i} for i in range(3)]
    assert kanban.record_run(jobs[:2], [])["new"] == 2  # z/0 and z/1 seen
    # z/2 ranks third but is the only new one: it is among the two shown, in score order
    jobs = [{"url": f"https://z/{i}", "also_on": [], "score": 9 - i} for i in range(3)]
    run = kanban.record_run(jobs, [], limit=2)
    assert [j["url"] for j in jobs] == ["https://z/0", "https://z/2"] and jobs[1]["new"], jobs
    assert run["new"] == 1 and run["total"] == 3, run
    # a new job cut off by the limit is not counted, and stays new next time
    jobs = [{"url": f"https://w/{i}", "also_on": []} for i in range(3)]
    assert kanban.record_run(jobs, [], limit=2)["new"] == 2 and len(jobs) == 2
    jobs = [{"url": "https://w/2", "also_on": []}]
    assert kanban.record_run(jobs, [])["new"] == 1


def test_scheduler_saves_matches_and_records_the_run():
    import time
    for job in kanban.get_jobs():
        kanban.delete_job(job["id"])
    # saved before schedules had ids
    kanban.save_config({**kanban.load_config(), "cron_jobs": [
        {"name": "on", "enabled": True, "min_score": 50, "schedule": "daily", "last_run": None, "search_params": {}},
        {"name": "off", "enabled": False, "search_params": {}}]})

    def found(params, kind="search"):
        job = {"title": "T", "company": "C", "location": "", "salary": "", "source": "x", "description": ""}
        return {"jobs": [{**job, "url": "a", "score": 80, "breakdown": {}},
                         {**job, "url": "b", "score": 80, "breakdown": {"blocked": "US only"}},
                         {**job, "url": "c", "score": 10, "breakdown": {}}]}

    class Stop(BaseException):
        pass

    ticks = iter([None, None])

    def sleep(_):
        if next(ticks, Stop) is Stop:
            raise Stop

    real = time.sleep, kanban.run_search
    time.sleep, kanban.run_search = sleep, found
    try:
        kanban.run_cron_scheduler()
    except Stop:
        pass
    finally:
        time.sleep, kanban.run_search = real
    assert [j["url"] for j in kanban.get_jobs()] == ["a"]
    on, off = kanban.load_config()["cron_jobs"]
    assert on["last_run"] and not off.get("last_run") and on["id"] != off["id"]


def test_old_database_is_migrated_and_keeps_its_rows():
    import sqlite3
    import tracking
    path = os.path.join(tempfile.mkdtemp(), "old.db")
    conn = sqlite3.connect(path)
    conn.execute("""CREATE TABLE jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
                    company TEXT NOT NULL, location TEXT, url TEXT, salary TEXT, source TEXT, description TEXT,
                    status TEXT DEFAULT 'interested', created_at TIMESTAMP, updated_at TIMESTAMP)""")
    conn.execute("INSERT INTO jobs (title, company, source, status) VALUES ('Old', 'Acme', 'linkedin', 'rejected')")
    conn.commit()
    added = tracking.ensure_schema(conn)
    assert added == list(tracking.JOB_COLUMNS), added
    assert tracking.ensure_schema(conn) == []  # a second start changes nothing
    row = conn.execute("SELECT title, status, score, resume_variant FROM jobs").fetchone()
    assert row == ("Old", "rejected", None, None), row
    # saved before history existed and rejected: it was applied to
    assert tracking.outcome_report(conn)["totals"] == {"applied": 1, "interviews": 0, "rate": 0.0}
    conn.close()


def test_outcomes_count_stages_a_job_has_left():
    import sqlite3
    import tracking
    conn = sqlite3.connect(os.path.join(tempfile.mkdtemp(), "old.db"))
    conn.execute("""CREATE TABLE jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
                    company TEXT NOT NULL, source TEXT, status TEXT DEFAULT 'interested')""")
    conn.executemany("INSERT INTO jobs (title, company, source, status) VALUES (?, 'Acme', 'linkedin', ?)",
                     [("Applied", "applied"), ("Interviewing", "interviewing"), ("Saved", "interested")])
    tracking.ensure_schema(conn)
    # history begins with where each job already was
    assert conn.execute("SELECT job_id, from_status, to_status FROM status_history ORDER BY job_id").fetchall() == [
        (1, "applied", "applied"), (2, "interviewing", "interviewing"), (3, "interested", "interested")]
    assert tracking.ensure_schema(conn) == [] and conn.execute("SELECT COUNT(*) FROM status_history").fetchone() == (3,)
    conn.execute("UPDATE jobs SET status = 'archived' WHERE id = 1")
    conn.execute("UPDATE jobs SET status = 'rejected' WHERE id = 2")
    assert tracking.outcome_report(conn)["totals"] == {"applied": 2, "interviews": 1, "rate": 0.5}
    # even without the baseline row, the stage a job moved from counts
    conn.execute("DELETE FROM status_history WHERE from_status = to_status")
    assert tracking.outcome_report(conn)["totals"] == {"applied": 2, "interviews": 1, "rate": 0.5}
    # a legacy rejected job (applied before history existed) still counts once archived
    conn.execute("INSERT INTO jobs (title, company, source, status) VALUES ('Old', 'Acme', 'linkedin', 'interested')")
    conn.execute("UPDATE jobs SET status = 'rejected' WHERE id = 4")  # saved after history: never applied
    conn.execute("DELETE FROM status_history")
    conn.execute("INSERT INTO status_history (job_id, from_status, to_status) VALUES (2, 'rejected', 'rejected')")
    conn.execute("UPDATE jobs SET status = 'archived' WHERE id = 2")
    conn.execute("INSERT INTO status_history (job_id, from_status, to_status) VALUES (4, NULL, 'interested')")
    conn.execute("INSERT INTO status_history (job_id, from_status, to_status) VALUES (4, 'interested', 'rejected')")
    conn.execute("UPDATE jobs SET status = 'archived' WHERE id IN (1, 4)")
    report = tracking.outcome_report(conn)["totals"]
    assert report["applied"] == 1, report  # job 2 only: job 1's history is gone, job 4 never applied
    conn.close()


def test_status_history_and_outcome_report():
    for job in kanban.get_jobs():
        kanban.delete_job(job["id"])
    result = {"title": "T", "company": "C", "score": 72,
              "breakdown": {"score_version": 2, "eligibility": {"status": "eligible", "evidence": "LATAM"}}}

    def save(url, source, **extra):
        body = {**kanban.tracking_fields(result), "title": "T", "url": url, "source": source, **extra}
        status, made = call("POST", "/api/jobs", body)
        assert status == 200, made
        return f"/api/jobs/{made['id']}"
    a = save("https://e.com/a", "linkedin")
    b = save("https://e.com/b", "linkedin", score=35)
    c = save("https://e.com/c", "gupy", eligibility="bogus", score="99")  # invalid values are dropped
    for path, steps in [(a, ["applied", "interviewing"]), (b, ["applied", "rejected"]), (c, ["rejected"])]:
        for step in steps:
            assert call("PATCH", path, {"status": step})[0] == 200
    assert call("PATCH", a, {"resume_variant": "data-eng-v2"})[0] == 200
    jobs = {j["url"]: j for j in kanban.get_jobs()}
    assert jobs["https://e.com/a"]["eligibility"] == "eligible" and jobs["https://e.com/a"]["score_version"] == 2
    assert jobs["https://e.com/c"]["eligibility"] is None and jobs["https://e.com/c"]["score"] is None
    import sqlite3
    conn = sqlite3.connect(kanban.DB_PATH)
    history = conn.execute("SELECT from_status, to_status FROM status_history WHERE job_id = ? ORDER BY id",
                           (int(a.split("/")[-1]),)).fetchall()
    conn.close()
    assert history == [(None, "interested"), ("interested", "applied"), ("applied", "interviewing")], history
    status, report = call("GET", "/api/report/outcomes")
    assert status == 200
    # c went from interested straight to rejected: never applied
    assert report["totals"] == {"applied": 2, "interviews": 1, "rate": 0.5}, report
    assert report["by_source"] == [{"key": "linkedin", "applied": 2, "interviews": 1, "rate": 0.5}], report
    assert {r["key"]: r["interviews"] for r in report["by_score_band"]} == {"v2 60-79": 1, "v2 0-39": 0}
    assert {r["key"] for r in report["by_resume_variant"]} == {"data-eng-v2", "none"}
    for job in kanban.get_jobs():
        kanban.delete_job(job["id"])


def run_scheduler_once(run_search, ticks=1):
    import time

    class Stop(BaseException):
        pass
    left = iter([None] * ticks)

    def sleep(_):
        if next(left, Stop) is Stop:
            raise Stop
    real = time.sleep, kanban.run_search
    time.sleep, kanban.run_search = sleep, run_search
    try:
        kanban.run_cron_scheduler()
    except Stop:
        pass
    finally:
        time.sleep, kanban.run_search = real


def test_scheduler_records_a_failed_run_as_failed():
    kanban.save_config({**kanban.load_config(), "cron_jobs": [
        {"id": "f", "name": "f", "enabled": True, "schedule": "daily", "last_run": None, "search_params": {}}]})
    runs = []

    def dead(params, kind=""):
        runs.append(1)
        return {"jobs": [], "total": 0, "queries": [{"query": "x (linkedin)", "count": 0, "error": "429"},
                                                    {"query": "x (gupy)", "count": 0, "error": "503"}]}
    run_scheduler_once(dead, ticks=2)
    cron = kanban.load_config()["cron_jobs"][0]
    assert cron["last_run"] is None and "every board failed" in cron["last_error"] and cron["last_attempt"], cron
    assert len(runs) == 1  # the next minute does not retry it
    # the page saving the config keeps what the scheduler recorded
    page = kanban.load_config()
    page["cron_jobs"][0].update(last_attempt=None, last_error=None, name="renamed")
    kanban.save_config_from_page(page)
    assert kanban.load_config()["cron_jobs"][0]["last_error"] == cron["last_error"]

    # an hour later it is retried; one board down still counts as a run, with the error shown
    stored = kanban.load_config()
    stored["cron_jobs"][0]["last_attempt"] = "2000-01-01T00:00:00"
    kanban.save_config(stored)

    def partial(params, kind=""):
        return {"jobs": [], "total": 0, "queries": [{"query": "x (linkedin)", "count": 3},
                                                    {"query": "x (gupy)", "count": 0, "error": "503"}]}
    run_scheduler_once(partial)
    cron = kanban.load_config()["cron_jobs"][0]
    assert cron["last_run"] == cron["last_attempt"] and cron["last_error"] == "x (gupy): 503", cron

    # every board answered with nothing (jobspy logs a LinkedIn 429 and returns no rows): a run, flagged
    stored = kanban.load_config()
    stored["cron_jobs"][0].update(last_run="2000-01-01T00:00:00", last_attempt="2000-01-01T00:00:00")
    kanban.save_config(stored)

    def empty(params, kind=""):
        return {"jobs": [], "total": 0, "queries": [{"query": "x (linkedin)", "count": 0},
                                                    {"query": "y (linkedin)", "count": 0}]}
    run_scheduler_once(empty)
    cron = kanban.load_config()["cron_jobs"][0]
    assert cron["last_run"] == cron["last_attempt"] and "possible blocking" in cron["last_error"], cron
    # one query with no results is no failure
    stored["cron_jobs"][0].update(last_run="2000-01-01T00:00:00", last_attempt="2000-01-01T00:00:00")
    kanban.save_config(stored)

    def one_empty(params, kind=""):
        return {"jobs": [], "total": 0, "queries": [{"query": "x (linkedin)", "count": 0},
                                                    {"query": "y (linkedin)", "count": 2}]}
    run_scheduler_once(one_empty)
    assert kanban.load_config()["cron_jobs"][0]["last_error"] is None
    kanban.save_config({**kanban.load_config(), "cron_jobs": []})


def test_auto_apply_statuses_and_endpoints():
    status, made = call("POST", "/api/jobs", {"title": "Apply me", "company": "Fakeco", "url": "https://e.com/apply-1"})
    job_id = made["id"]
    for st in ("queued", "needs_input", "ready_to_submit", "submitted"):
        assert call("PATCH", f"/api/jobs/{job_id}", {"status": st})[0] == 200, st
    assert call("GET", f"/api/apply/{job_id}")[1] == {"task": None, "last": None}
    assert call("GET", f"/api/apply/{job_id}/screenshot")[0] == 404
    assert call("POST", f"/api/apply/{job_id}/fill", '{"mode": "review"}', "text/plain")[0] == 415
    assert call("POST", f"/api/apply/{job_id}/delete", {})[0] == 404
    # a screenshot is served only from ~/.joberator/applications
    outside = os.path.join(tempfile.mkdtemp(), "x.png")
    inside = os.path.join(kanban.auto_apply.APPLICATIONS, f"{job_id}-fakeco", "apply-fill.png")
    os.makedirs(os.path.dirname(inside))
    for path in (outside, inside):
        with open(path, "wb") as f:
            f.write(b"\x89PNG fake")
    conn = kanban.auto_apply.connect(kanban.DB_PATH)
    kanban.auto_apply.log_attempt(conn, job_id, "fill", "ready_to_submit", "review", "greenhouse", screenshot=outside)
    assert call("GET", f"/api/apply/{job_id}/screenshot")[0] == 404
    kanban.auto_apply.log_attempt(conn, job_id, "fill", "ready_to_submit", "review", "greenhouse", "x", "filled", inside)
    conn.close()
    with urllib.request.urlopen(f"http://127.0.0.1:{server.server_port}/api/apply/{job_id}/screenshot", timeout=5) as res:
        assert res.headers["Content-Type"] == "image/png" and res.read() == b"\x89PNG fake"
    job = next(j for j in call("GET", "/api/jobs")[1] if j["id"] == job_id)
    assert job["apply"] == {"action": "fill", "mode": "review", "result": "ready_to_submit", "reason": "filled",
                            "has_screenshot": True}, job
    assert call("GET", f"/api/apply/{job_id}")[1]["last"]["result"] == "ready_to_submit"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print(name, "OK")
