"""Private ranking evaluation (live search export, offline reports). See README: Measuring the ranking."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from matching import SCORE_VERSION, build_profile_fingerprint, score_job
from tracking import ELIGIBILITY
from prep_application import refuse_repo_path

FIELDS = ["id", "title", "company", "url", "source", "score", "score_version",
          "eligibility", "missing_required", "label", "split", "description", "location"]


def split_for(job_id):
    return "holdout" if int(hashlib.sha256(str(job_id).encode()).hexdigest(), 16) % 3 == 0 else "dev"


def read_json(path):
    with Path(path).expanduser().open(encoding="utf-8") as stream:
        return json.load(stream)


def load_jobs(home):
    """Read the tracking schema without initializing or migrating the database."""
    jobs = {}
    db = home / "jobs.db"
    if db.exists():
        conn = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            conn.row_factory = sqlite3.Row
            for row in conn.execute("SELECT * FROM jobs ORDER BY id"):
                job = dict(row)
                job["id"] = str(job["id"])
                jobs[job["id"]] = job
        finally:
            conn.close()
    return jobs


def rescore(job, fp):
    _, pct, bd = score_job(job.get("description") or "", job.get("title") or "", fp,
                           job.get("location") or "", job.get("source") or "")
    return {**job, "score": pct, "score_version": bd["score_version"],
            "eligibility": bd["eligibility"]["status"], "missing_required": bd["missing_required"]}


def search_jobs(queries, sites=None, per_query=75):
    # Lazy import keeps saved-only export and reports stdlib-only.
    from kanban import load_config, run_search

    defaults = load_config()["search_defaults"]
    for query in queries:
        params = {**defaults, "search_term": query, "results_wanted": per_query}
        if sites is not None:
            params["sites"] = sites
        result = run_search(params, record=False)
        if result.get("error"):
            raise ValueError(result["error"])
        for board in result.get("queries", []):
            if board.get("error"):
                print(f"Search warning: {board['query']}: {board['error']}", file=sys.stderr)
        for job in result["jobs"]:
            job = dict(job)
            job.pop("id", None)
            yield job


def export_jobs(home, out, queries=(), sites=None, per_query=75):
    out = Path(out).expanduser().resolve()
    refuse_repo_path(str(out), allow_ignored=False, output_hint="~/.joberator/eval")
    if out.exists():
        raise FileExistsError(f"Refusing to overwrite {out}")
    fp = build_profile_fingerprint(read_json(home / "profile.json"))
    saved = load_jobs(home)
    jobs, urls = {}, set()
    for job in list(saved.values()) + (list(search_jobs(queries, sites, per_query)) if queries else []):
        url = job.get("url") or ""
        if url and url in urls:
            continue
        job = dict(job)
        if "id" not in job or str(job["id"]) not in saved:
            if not url:
                raise ValueError("Search jobs need a URL for stable identity")
            job["id"] = hashlib.sha256(url.encode()).hexdigest()
        jobs[job["id"]] = job
        if url:
            urls.add(url)
    out.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation prevents accidentally erasing the operator's labels.
    with out.open("x", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS, extrasaction="ignore")
        writer.writeheader()
        for job_id in sorted(jobs):
            job = rescore(jobs[job_id], fp)
            writer.writerow({**job, "label": "", "split": split_for(job_id),
                             "missing_required": json.dumps(job["missing_required"])})
    return len(jobs)


def load_labels(path, home):
    fp = build_profile_fingerprint(read_json(home / "profile.json"))
    rows, seen = [], set()
    with Path(path).expanduser().open(newline="", encoding="utf-8-sig") as stream:
        reader = csv.DictReader(stream)
        required = {"id", "label", "split", "title", "description", "location", "source"}
        if not required.issubset(reader.fieldnames or []):
            raise ValueError("Labels CSV must be an evaluator export (including posting text)")
        for line, row in enumerate(reader, 2):
            job_id = row["id"]
            if not job_id or job_id in seen:
                raise ValueError(f"CSV line {line}: empty or duplicate id")
            seen.add(job_id)
            if row["label"] not in ("", "good", "bad", "skip"):
                raise ValueError(f"CSV line {line}: label must be good/bad/skip or empty")
            if row["split"] not in ("dev", "holdout"):
                raise ValueError(f"CSV line {line}: split must be dev/holdout")
            if row["label"] in ("good", "bad"):
                rows.append(rescore(row, fp))
    return rows


def ratio(a, b):
    return a / b if b else None


def threshold_metrics(rows, threshold):
    selected = [r for r in rows if r["eligibility"] != "excluded" and r["score"] >= threshold]
    tp = sum(r["label"] == "good" for r in selected)
    positives = sum(r["label"] == "good" for r in rows)
    precision = ratio(tp, len(selected))
    recall = ratio(tp, positives)
    return {"threshold": threshold, "selected": len(selected), "true_positive": tp,
            "precision": precision, "recall": recall,
            "f1": ratio(2 * tp, len(selected) + positives)}


def ranking_metrics(rows, ranked_ids=None):
    by_id = {r["id"]: r for r in rows if r["eligibility"] != "excluded"}
    ranking = (sorted(by_id, key=lambda i: (-by_id[i]["score"], i)) if ranked_ids is None
               else [i for i in ranked_ids if i in by_id])
    out = {"labelled": len(rows), "rankable": len(by_id), "ranked": len(ranking),
           "excluded": len(rows) - len(by_id), "ranked_ids": ranking}
    for k in (10, 20):
        top = ranking[:k]
        out[f"precision@{k}"] = ratio(sum(by_id[i]["label"] == "good" for i in top), len(top))
        out[f"n@{k}"] = len(top)
    return out


def make_report(rows, split="dev"):
    selected = rows if split == "all" else [r for r in rows if r["split"] == split]
    dev = [r for r in rows if r["split"] == "dev"]
    holdout = [r for r in rows if r["split"] == "holdout"]
    dev_table = [threshold_metrics(dev, t) for t in range(30, 71, 5)]
    # Ties choose the lower threshold; never tune on holdout labels.
    best = max(dev_table, key=lambda m: m["f1"] if m["f1"] is not None else -1) if dev else None
    confusion = {label: {status: sum(r["label"] == label and r["eligibility"] == status for r in selected)
                         for status in ELIGIBILITY} for label in ("good", "bad")}
    return {"score_version": SCORE_VERSION, "split": split,
            "cohort": [{"id": r["id"], "label": r["label"], "split": r["split"]}
                       for r in sorted(rows, key=lambda r: r["id"])],
            "metrics": ranking_metrics(selected), "eligibility_confusion": confusion,
            "thresholds": [threshold_metrics(selected, t) for t in range(30, 71, 5)],
            "best_dev": best,
            "holdout_at_best_dev": threshold_metrics(holdout, best["threshold"]) if best else None}


def compare_report(rows, current, baseline):
    """Compare a full evaluator report or {ranked_ids: [...]} on the same labels."""
    if isinstance(baseline, list):
        baseline = {"ranked_ids": baseline}
    if not isinstance(baseline, dict):
        raise ValueError("Baseline must be a report or a ranked_ids object/list")
    if "metrics" in baseline:
        if baseline.get("cohort") != current["cohort"] or baseline.get("split") != current["split"]:
            raise ValueError("Baseline report must use the same labels and split")
        old = baseline["metrics"]
    else:
        ids = baseline.get("ranked_ids")
        if not isinstance(ids, list) or not all(isinstance(i, (str, int)) and not isinstance(i, bool) for i in ids):
            raise ValueError("Baseline ranked_ids must be a list of job ids")
        ids = list(map(str, ids))
        if len(ids) != len(set(ids)) or set(ids) - {r["id"] for r in rows}:
            raise ValueError("Baseline ids must be unique and have good/bad labels in the CSV")
        selected = rows if current["split"] == "all" else [r for r in rows if r["split"] == current["split"]]
        old = ranking_metrics(selected, ids)
    deltas = {}
    for key in ("precision@10", "precision@20"):
        a, b = current["metrics"][key], old[key]
        deltas[key] = a - b if a is not None and b is not None else None
    result = {"current": current, "baseline": baseline, "baseline_metrics": old,
              "delta_current_minus_baseline": deltas}
    if "metrics" in baseline:
        previous = {m["threshold"]: m for m in baseline["thresholds"]}
        result["threshold_deltas"] = []
        for metric in current["thresholds"]:
            old_metric = previous[metric["threshold"]]
            delta = {"threshold": metric["threshold"]}
            for key in ("precision", "recall", "f1", "selected"):
                a, b = metric[key], old_metric[key]
                delta[key] = a - b if a is not None and b is not None else None
            result["threshold_deltas"].append(delta)
    return result


def format_metric(value):
    return "n/a" if value is None else f"{value:.1%}"


def print_report(report):
    print(f"score_version: {report['score_version']} | split: {report['split']}")
    metrics = report["metrics"]
    print(f"Labelled: {metrics['labelled']} | rankable: {metrics['rankable']} | excluded: {metrics['excluded']}")
    for k in (10, 20):
        print(f"precision@{k}: {format_metric(metrics[f'precision@{k}'])} (n={metrics[f'n@{k}']})")
    print("Threshold (% of max)  Precision  Recall  F1  Selected")
    for m in report["thresholds"]:
        print(f"{m['threshold']:>3}%  " + "  ".join(format_metric(m[k]) for k in ("precision", "recall", "f1"))
              + f"  {m['selected']}")
    for key in ("best_dev", "holdout_at_best_dev"):
        m = report[key]
        print(f"{key}: " + (f"threshold={m['threshold']}%, precision={format_metric(m['precision'])}, "
                              f"recall={format_metric(m['recall'])}, F1={format_metric(m['f1'])}" if m else "n/a (no dev labels)"))
    print("Eligibility confusion (fit labels, not separate eligibility ground truth):")
    print(json.dumps(report["eligibility_confusion"], sort_keys=True))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    home = Path.home() / ".joberator"
    export = commands.add_parser("export")
    export.add_argument("--out", default=str(home / "eval" / "jobs.csv"))
    export.add_argument("--search", help="Semicolon-separated search queries (uses the dashboard search path)")
    export.add_argument("--sites", help="Comma-separated boards; defaults to dashboard settings")
    export.add_argument("--per-query", type=int, default=75, help="Results wanted per board/query (default: 75)")
    for command in ("report", "compare"):
        sub = commands.add_parser(command)
        sub.add_argument("--labels", required=True)
        sub.add_argument("--split", choices=("dev", "holdout", "all"), default="dev")
        sub.add_argument("--json", action="store_true")
        if command == "compare":
            sub.add_argument("--baseline", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "export":
            queries = [q.strip() for q in (args.search or "").split(";") if q.strip()]
            if args.per_query < 1:
                raise ValueError("--per-query must be positive")
            if args.search is not None and not queries:
                raise ValueError("--search needs at least one nonempty query")
            if args.sites is not None and (not queries or not args.sites.strip()):
                raise ValueError("--sites needs --search and at least one board")
            count = export_jobs(home, args.out, queries, args.sites, args.per_query)
            print(f"Exported {count} jobs to {args.out}")
            return 0
        rows = load_labels(args.labels, home)
        report = make_report(rows, args.split)
        result = compare_report(rows, report, read_json(args.baseline)) if args.command == "compare" else report
        if args.json:
            print(json.dumps(result, indent=2, allow_nan=False))
        else:
            print_report(report)
            if args.command == "compare":
                print("Baseline ranking:", json.dumps(result["baseline_metrics"]))
                print("Delta (current - baseline):", json.dumps(result["delta_current_minus_baseline"]))
                if "threshold_deltas" in result:
                    print("Threshold deltas:", json.dumps(result["threshold_deltas"]))
        return 0
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    sys.exit(main())
