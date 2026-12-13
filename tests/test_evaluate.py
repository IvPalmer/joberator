"""Offline evaluator checks: synthetic private state in a throwaway HOME."""
import contextlib
import csv
import io
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("evaluate", ROOT / "scripts/evaluate.py")
evaluate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evaluate)
from tracking import ensure_schema


def cli(home, *args, ok=True):
    result = subprocess.run([sys.executable, str(ROOT / "scripts/evaluate.py"), *map(str, args)],
                            env={**os.environ, "HOME": str(home)}, text=True, capture_output=True)
    assert (result.returncode == 0) == ok, result.stderr + result.stdout
    return result


def fixture(home):
    state = home / ".joberator"
    state.mkdir()
    (state / "profile.json").write_text(json.dumps({"skills": ["Python", "SQL"], "location": "Brazil",
        "positions": [{"title": "Data Engineer", "description": "Python SQL pipelines"}]}))
    conn = sqlite3.connect(state / "jobs.db")
    ensure_schema(conn)
    conn.executemany("INSERT INTO jobs (title, company, url, source, description) VALUES (?, ?, ?, ?, ?)", [
        ("Data Engineer", "Example", "https://example.test/1", "indeed", "Requirements:\nPython and SQL\nRemote from Brazil"),
        ("Data Engineer", "Example", "https://example.test/2", "indeed", "US citizens only. Python SQL"),
        ("Cook", "Example", "https://example.test/3", "indeed", "Cooking"),
    ])
    conn.commit()
    conn.close()
    return state


def test_export_report_and_compare():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        state = fixture(home)
        db = state / "jobs.db"
        before = hashlib.sha256(db.read_bytes()).hexdigest()
        defaults = {"sites": "gupy", "country": "Brazil", "is_remote": True,
                    "location": "", "results_wanted": 15, "hours_old": 4320,
                    "job_type": "", "min_salary": 0, "distance": 50}
        searched = [{"url": "https://example.test/1", "title": "Duplicate"},
                    {"id": 1, "url": "https://example.test/4", "title": "Developer",
                     "description": "Python", "source": "lever"}]
        run_search = Mock(return_value={"jobs": searched, "queries": []})
        dashboard = SimpleNamespace(load_config=lambda: {"search_defaults": defaults}, run_search=run_search)
        with patch.dict(os.environ, {"HOME": str(home)}), patch.dict(sys.modules, {"kanban": dashboard}), contextlib.redirect_stdout(io.StringIO()):
            assert evaluate.main(["export", "--search", " data engineer ; developer ",
                                  "--sites", "linkedin,indeed", "--per-query", "80"]) == 0
        assert run_search.call_count == 2
        for call, query in zip(run_search.call_args_list, ("data engineer", "developer")):
            assert call.args == ({**defaults, "search_term": query, "sites": "linkedin,indeed", "results_wanted": 80},)
            assert call.kwargs == {"record": False}
        assert defaults["results_wanted"] == 15
        path = state / "eval/jobs.csv"
        with path.open(newline="") as f:
            reader = csv.DictReader(f)
            fields, rows = reader.fieldnames, list(reader)
        assert len(rows) == 4 and len({r["url"] for r in rows}) == 4
        searched_id = hashlib.sha256(b"https://example.test/4").hexdigest()
        assert next(r["id"] for r in rows if r["url"].endswith("/4")) == searched_id
        assert next(r["title"] for r in rows if r["id"] == "1") == "Data Engineer"
        assert {r["eligibility"] for r in rows} == {"eligible", "uncertain", "excluded"}
        assert all(r["split"] == evaluate.split_for(r["id"]) and not r["label"] for r in rows)
        assert rows[0]["score_version"] == str(evaluate.SCORE_VERSION)
        assert rows[0]["description"].startswith("Requirements:\n")
        cli(home, "export", ok=False)  # cannot overwrite labels
        for row in rows:
            row["label"] = "good" if row["id"] in ("1", "2") else "bad"
            row["score"] = "999"  # reports must rescore, not trust exported scores
        with path.open("w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
        # Reports need only the CSV snapshot, with no search calls.
        result = json.loads(cli(home, "report", "--labels", path, "--split", "all", "--json").stdout)
        assert result["metrics"]["labelled"] == 4 and result["metrics"]["excluded"] == 1
        assert result["metrics"]["precision@10"] == 1 / 3
        assert result["eligibility_confusion"]["good"]["excluded"] == 1
        assert len(result["thresholds"]) == 9 and result["thresholds"][0]["selected"] < 3
        text = cli(home, "report", "--labels", path).stdout
        assert "precision@20" in text and "holdout_at_best_dev" in text
        baseline = state / "baseline.json"
        baseline.write_text(json.dumps(result))
        comparison = json.loads(cli(home, "compare", "--labels", path, "--baseline", baseline,
                                    "--split", "all", "--json").stdout)
        assert comparison["delta_current_minus_baseline"]["precision@10"] == 0
        assert all(m["selected"] == 0 for m in comparison["threshold_deltas"])
        cli(home, "compare", "--labels", path, "--baseline", baseline, ok=False)  # split mismatch
        baseline.write_text(json.dumps({"ranked_ids": [r["id"] for r in reversed(rows)]}))
        comparison = json.loads(cli(home, "compare", "--labels", path, "--baseline", baseline,
                                    "--split", "all", "--json").stdout)
        assert comparison["baseline_metrics"]["excluded"] == 1
        baseline.write_text('{"ranked_ids": ["unknown"]}')
        cli(home, "compare", "--labels", path, "--baseline", baseline, ok=False)
        # A changed current profile must change the scores/metrics.
        (state / "profile.json").write_text('{}')
        changed = json.loads(cli(home, "report", "--labels", path, "--split", "all", "--json").stdout)
        assert changed["thresholds"] != result["thresholds"]
        assert hashlib.sha256(db.read_bytes()).hexdigest() == before


def test_search_defaults_errors_and_no_overwrite():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        state = fixture(home)
        run_search = Mock(return_value={"jobs": [], "queries": [{"query": "gupy", "error": "unavailable"}]})
        dashboard = SimpleNamespace(load_config=lambda: {"search_defaults": {"sites": "gupy"}}, run_search=run_search)
        with patch.dict(os.environ, {"HOME": str(home)}), patch.dict(sys.modules, {"kanban": dashboard}):
            with contextlib.redirect_stderr(io.StringIO()) as warnings, contextlib.redirect_stdout(io.StringIO()):
                assert evaluate.main(["export", "--search", "test"]) == 0
            assert "unavailable" in warnings.getvalue()
            assert run_search.call_args.args[0] == {"sites": "gupy", "search_term": "test", "results_wanted": 75}
            run_search.reset_mock()
            try:
                evaluate.export_jobs(state, state / "eval/jobs.csv", ["test"])
                assert False, "must refuse overwrite before search"
            except FileExistsError:
                pass
            run_search.assert_not_called()
            run_search.return_value = {"error": "No profile found"}
            try:
                evaluate.export_jobs(state, state / "eval/error.csv", ["test"])
                assert False, "must propagate search errors"
            except ValueError as exc:
                assert "No profile" in str(exc)
            assert not (state / "eval/error.csv").exists()
        for args in (("--search", "; ;"), ("--per-query", "0"), ("--sites", "gupy")):
            cli(home, "export", *args, ok=False)


def test_metrics_and_holdout_isolation():
    rows = [{"id": str(i), "label": "good" if i < 10 else "bad", "split": "dev",
             "score": 80 - i, "eligibility": "uncertain"} for i in range(25)]
    rows += [{"id": "excluded", "label": "good", "split": "dev", "score": 100, "eligibility": "excluded"},
             {"id": "holdout", "label": "bad", "split": "holdout", "score": 100, "eligibility": "eligible"}]
    report = evaluate.make_report(rows)
    assert report["metrics"]["precision@10"] == 1
    assert report["metrics"]["precision@20"] == .5
    best = report["best_dev"]
    assert best["threshold"] == 70 and best["selected"] == 11
    assert best["precision"] == best["recall"] == 10 / 11
    assert report["holdout_at_best_dev"]["f1"] == 0
    rows[-1]["label"] = "good"
    assert evaluate.make_report(rows, "holdout")["best_dev"] == best
    assert evaluate.make_report([])["metrics"]["precision@10"] is None
    assert evaluate.make_report([rows[-1]])["best_dev"] is None
    # Equal scores use job ids, independent of input order.
    tied = [{**r, "score": 50} for r in rows]
    assert evaluate.make_report(tied) == evaluate.make_report(list(reversed(tied)))
    splits = [evaluate.split_for(i) for i in range(150)]
    assert 35 <= splits.count("holdout") <= 65


def test_private_path_guard():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        repo = home / "repo"
        repo.mkdir()
        (repo / ".git").write_text("gitdir: elsewhere")  # linked-worktree marker
        ignored = repo / "job-applications"
        ignored.mkdir()
        link = home / "link"
        link.symlink_to(repo, target_is_directory=True)
        for path in (repo / "labels.csv", link / "new/labels.csv", ignored / "labels.csv"):
            result = cli(home, "export", "--out", path, ok=False)
            assert "Refusing to write" in result.stderr
            assert "use ~/.joberator/eval" in result.stderr
            assert "applications" not in result.stderr.split("; use ")[-1]
            assert not path.exists()


def test_invalid_labels_and_old_schema():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        state = home / ".joberator"
        state.mkdir()
        (state / "profile.json").write_text('{}')
        db = sqlite3.connect(state / "jobs.db")
        db.execute("CREATE TABLE jobs (id INTEGER, title TEXT, company TEXT, description TEXT)")
        db.execute("INSERT INTO jobs VALUES (1, 'Role', 'Example', '')")
        db.commit()
        db.close()
        cli(home, "export")  # read-only legacy schema, no migrations
        path = state / "eval/jobs.csv"
        with path.open(newline="") as f:
            reader = csv.DictReader(f)
            fields, rows = reader.fieldnames, list(reader)
        for changes, duplicate in [({"label": "great"}, False), ({"split": "test"}, False), ({"label": "good"}, True)]:
            with path.open("w", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=fields)
                writer.writeheader()
                writer.writerows([{**rows[0], **changes}] * (2 if duplicate else 1))
            cli(home, "report", "--labels", path, ok=False)
        with path.open("w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            writer.writerow({**rows[0], "label": "skip"})
        report = json.loads(cli(home, "report", "--labels", path, "--json").stdout)
        assert report["metrics"]["labelled"] == 0


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print(name, "OK")
