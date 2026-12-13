"""
Saved-job schema shared by the dashboard and the MCP server, and the outcome report.
Stdlib only.
"""

# Columns added after the first release, with their declarations; existing databases get them on start.
JOB_COLUMNS = {
    "notes": "TEXT DEFAULT ''",
    "score": "INTEGER",            # match % when saved
    "score_version": "INTEGER",    # matching.SCORE_VERSION that produced it
    "eligibility": "TEXT",         # eligible | uncertain | excluded
    "eligibility_evidence": "TEXT",
    "resume_variant": "TEXT",      # which resume was sent, free text
}

ELIGIBILITY = ("eligible", "uncertain", "excluded")


def ensure_schema(conn):
    """Create the jobs and status_history tables, add missing columns and the history triggers.

    Safe to run on every start and on databases made by older versions. Every status a job
    takes, whoever writes it (dashboard or MCP server), lands in status_history. A database
    without history gets a baseline row per job, with from_status = to_status = its status.
    """
    conn.execute("""
        CREATE TABLE IF NOT EXISTS jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            company TEXT NOT NULL,
            location TEXT,
            url TEXT,
            salary TEXT,
            source TEXT,
            description TEXT,
            notes TEXT,
            status TEXT DEFAULT 'interested',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    cols = {row[1] for row in conn.execute("PRAGMA table_info(jobs)").fetchall()}
    added = [name for name in JOB_COLUMNS if name not in cols]
    for name in added:
        conn.execute(f"ALTER TABLE jobs ADD COLUMN {name} {JOB_COLUMNS[name]}")
    had_history = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'status_history'").fetchone()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS status_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id INTEGER NOT NULL,
            from_status TEXT,
            to_status TEXT NOT NULL,
            changed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS status_history_job ON status_history (job_id);
        CREATE TRIGGER IF NOT EXISTS jobs_status_insert AFTER INSERT ON jobs BEGIN
            INSERT INTO status_history (job_id, from_status, to_status) VALUES (NEW.id, NULL, NEW.status);
        END;
        CREATE TRIGGER IF NOT EXISTS jobs_status_update AFTER UPDATE OF status ON jobs
        WHEN OLD.status IS NOT NEW.status BEGIN
            INSERT INTO status_history (job_id, from_status, to_status) VALUES (NEW.id, OLD.status, NEW.status);
        END;
        CREATE TRIGGER IF NOT EXISTS jobs_status_delete AFTER DELETE ON jobs BEGIN
            DELETE FROM status_history WHERE job_id = OLD.id;
        END;
    """)
    if not had_history:  # history starts with where each job already is (from = to marks the baseline)
        conn.execute("INSERT INTO status_history (job_id, from_status, to_status) "
                     "SELECT id, status, status FROM jobs WHERE status IS NOT NULL")
    conn.commit()
    return added


_APPLIED = {"submitted", "applied", "interviewing", "offered"}  # submitted: sent by auto-apply
_INTERVIEW = {"interviewing", "offered"}


def score_band(score, version) -> str:
    """"v2 60-79"; bands of different scoring versions are kept apart."""
    if score is None:
        return "unscored"
    band = "0-39" if score < 40 else "40-59" if score < 60 else "60-79" if score < 80 else "80+"
    return f"v{version} {band}" if version else band


def outcome_report(conn) -> dict:
    """Applications and interviews by source, score band, resume variant, apply mode and ATS.

    A job counts as applied once it reached applied, interviewing or offered (current status, or
    any from or to status in its history, so applied -> archived still counts), and as an
    interview once it reached interviewing or offered. A job rejected at any point that was saved
    before history existed (its history does not start at the save) counts as applied, also after
    it moves on (rejected -> archived). A job auto-apply submitted counts as applied; its apply
    mode is review or full-auto (manual for anything sent by hand) and its ATS is the form it used.
    """
    reached, tracked = {}, set()
    for job_id, before, status in conn.execute("SELECT job_id, from_status, to_status FROM status_history"):
        reached.setdefault(job_id, set()).update({before, status} - {None})
        if before is None:
            tracked.add(job_id)
    groups = {"source": {}, "score_band": {}, "resume_variant": {}, "apply_mode": {}, "ats": {}}
    sent = {}  # job_id -> (apply mode, ats) of the auto-apply submission that was confirmed
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'application_attempts'").fetchone():
        for job_id, mode, ats in conn.execute(
                "SELECT job_id, mode, ats FROM application_attempts WHERE result = 'submitted' ORDER BY id"):
            sent[job_id] = ("full-auto" if mode == "auto" else "review", ats or "unknown")
    totals = {"applied": 0, "interviews": 0}
    rows = conn.execute("SELECT id, status, source, score, score_version, resume_variant FROM jobs")
    for job_id, status, source, score, version, variant in rows:
        statuses = reached.get(job_id, set()) | {status}
        applied = bool(statuses & _APPLIED) or ("rejected" in statuses and job_id not in tracked)
        if not applied:
            continue
        interview = bool(statuses & _INTERVIEW)
        totals["applied"] += 1
        totals["interviews"] += interview
        keys = {"source": source or "unknown", "score_band": score_band(score, version),
                "resume_variant": variant or "none",
                "apply_mode": sent.get(job_id, ("manual",))[0], "ats": sent.get(job_id, (None, "none"))[1]}
        for group, key in keys.items():
            row = groups[group].setdefault(key, {"key": key, "applied": 0, "interviews": 0})
            row["applied"] += 1
            row["interviews"] += interview
    out = {}
    for group, rows in groups.items():
        out[f"by_{group}"] = sorted(
            ({**r, "rate": round(r["interviews"] / r["applied"], 2)} for r in rows.values()),
            key=lambda r: (-r["applied"], r["key"]))
    out["totals"] = {**totals, "rate": round(totals["interviews"] / totals["applied"], 2) if totals["applied"] else 0}
    return out
