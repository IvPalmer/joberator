"""Targeted, capped, truthful auto-apply: queue, ATS form filling (Greenhouse, Lever, Ashby), submit.

Flow: queue() moves an eligible, well-scored, prepped job to `queued`; fill_job() opens its
application form in a Playwright browser, answers every question from the verified answer
bank (answers.py) or the checked prep cover note, uploads the resume and screenshots the page.
A required question it cannot answer, a captcha, a login wall or an email code makes the job
`needs_input`; otherwise it becomes `ready_to_submit` (review mode) and submit_job() later
re-fills the same answers, clicks submit and verifies the confirmation page (`submitted`).
Auto mode submits at once, only when nothing needed the human, under a daily cap, and only
counts it once the confirmation page is seen; otherwise it falls back to review.

LinkedIn is never submitted to: a LinkedIn job is routed to its external ATS when the public
job page names one, and an Easy Apply job gets an answer sheet for the human to paste.

Every question, answer and its source, plus the screenshot path, is logged per attempt in
application_attempts / application_answers; job status changes land in status_history.

Playwright is optional (pip install playwright; python -m playwright install chromium) and
imported only when a form is opened.
"""
import glob
import hashlib
import html
import importlib.util
import json
import os
import re
import sqlite3
import urllib.parse
import urllib.request
from datetime import datetime

import answers as bank_mod
from tracking import ensure_schema

JOBERATOR = os.path.expanduser("~/.joberator")
DB_PATH = os.path.join(JOBERATOR, "jobs.db")
CONFIG_PATH = os.path.join(JOBERATOR, "config.json")
APPLICATIONS = os.path.join(JOBERATOR, "applications")
BROWSER_PROFILE = os.path.join(JOBERATOR, "browser", "profile")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DEFAULTS = {"min_score": 60, "daily_cap": 10, "resume_path": "", "headless": True, "browser_executable": ""}
APPLY_STATUSES = ("queued", "needs_input", "ready_to_submit", "submitted")
SUPPORTED_ATS = ("greenhouse", "lever", "ashby")


class PlaywrightMissing(RuntimeError):
    pass


# --- config, database ---------------------------------------------------------------------

def load_settings(path: str = None) -> dict:
    path = path or CONFIG_PATH
    cfg = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f).get("auto_apply", {}) or {}
    out = {**DEFAULTS, **{k: v for k, v in cfg.items() if v not in (None, "")}}
    out["resume_path"] = os.path.expanduser(out["resume_path"]) if out["resume_path"] else ""
    return out


def ensure_apply_schema(conn):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS application_attempts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id INTEGER NOT NULL,
            action TEXT NOT NULL,          -- queue | fill | submit
            mode TEXT,                     -- review | auto
            ats TEXT,
            url TEXT,
            result TEXT NOT NULL,          -- queued | needs_input | ready_to_submit | submitted | skipped | error
            reason TEXT,
            screenshot TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS application_attempts_job ON application_attempts (job_id);
        CREATE TABLE IF NOT EXISTS application_answers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            attempt_id INTEGER NOT NULL,
            job_id INTEGER NOT NULL,
            question TEXT NOT NULL,
            field_type TEXT,
            required INTEGER,
            answer TEXT,
            source TEXT,                   -- bank:<key> | bank:question | prep:cover_note | default:decline | config:resume_path
            outcome TEXT,                  -- filled | skipped | needs_input
            options TEXT,                  -- JSON array of exact offered labels
            cache_key TEXT,
            context TEXT
        );
        CREATE INDEX IF NOT EXISTS application_answers_job ON application_answers (job_id);
    """)
    columns = {r[1] for r in conn.execute("PRAGMA table_info(application_answers)")}
    for name in ("options", "cache_key", "context"):
        if name not in columns:
            conn.execute(f"ALTER TABLE application_answers ADD COLUMN {name} TEXT")
    conn.commit()


def connect(db_path: str = None):
    conn = sqlite3.connect(db_path or DB_PATH)
    conn.row_factory = sqlite3.Row
    ensure_schema(conn)
    ensure_apply_schema(conn)
    return conn


def _now():
    return datetime.now().isoformat(timespec="seconds")


def set_status(conn, job_id: int, status: str):
    conn.execute("UPDATE jobs SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (status, job_id))
    conn.commit()


def log_attempt(conn, job_id, action, result, mode=None, ats=None, url=None, reason="", screenshot="", fields=()):
    cur = conn.execute(
        "INSERT INTO application_attempts (job_id, action, mode, ats, url, result, reason, screenshot, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (job_id, action, mode, ats, url, result, reason, screenshot, _now()))
    for f in fields:
        options = f.get("options") or []
        context = f.get("context")
        cache_key = f.get("cache_key", bank_mod.question_key(f["question"], options, context))
        answer_row = conn.execute("INSERT INTO application_answers (attempt_id, job_id, question, field_type, required, answer, source, outcome, options, cache_key, context)"
                     " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (cur.lastrowid, job_id, f["question"], f["type"], int(bool(f["required"])),
                      None if f.get("answer") is None else str(f["answer"]), f.get("source"), f["outcome"],
                      json.dumps(options, ensure_ascii=False), cache_key,
                      json.dumps(context, sort_keys=True) if context else None))
        f["attempt_id"] = cur.lastrowid
        f["ref"] = _question_ref(cur.lastrowid, cache_key or str(answer_row.lastrowid))
    conn.commit()
    eligibility = {q["ref"]: q["rememberable"] for q in pending_questions(conn, job_id)}
    for f in fields:
        if f["outcome"] == "needs_input":
            f["rememberable"] = eligibility.get(f["ref"], False)
    return cur.lastrowid


def _question_ref(attempt_id: int, cache_key: str) -> str:
    return f"{attempt_id}:{hashlib.sha256(cache_key.encode()).hexdigest()[:16]}"


def submitted_today(conn) -> int:
    today = datetime.now().date().isoformat()
    # an unverified click counts too: it may have gone through
    return conn.execute("SELECT COUNT(*) FROM application_attempts WHERE result IN ('submitted', 'outcome_unknown') "
                        "AND substr(created_at, 1, 10) = ?",
                        (today,)).fetchone()[0]


def last_attempt(conn, job_id, action=None):
    q = "SELECT * FROM application_attempts WHERE job_id = ?" + (" AND action = ?" if action else "") + " ORDER BY id DESC LIMIT 1"
    row = conn.execute(q, (job_id, action) if action else (job_id,)).fetchone()
    if not row:
        return None
    out = dict(row)
    out["answers"] = [dict(r) for r in conn.execute(
        "SELECT id, question, field_type, required, answer, source, outcome, options, cache_key, context FROM application_answers WHERE attempt_id = ? ORDER BY id",
        (row["id"],))]
    for answer in out["answers"]:
        answer["options"] = json.loads(answer["options"]) if answer["options"] is not None else None
        answer["context"] = json.loads(answer["context"]) if answer["context"] is not None else None
        answer["attempt_id"] = row["id"]
        answer["ref"] = _question_ref(row["id"], answer["cache_key"] or str(answer["id"]))
    return out


# --- prep -------------------------------------------------------------------------------------

def _prep_module():
    spec = importlib.util.spec_from_file_location("prep_application", os.path.join(ROOT, "scripts", "prep_application.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def prep_status(job_id: int, apps_dir: str = None) -> dict:
    """{"ok": bool, "folder", "cover_note", "reason"}: a prep folder whose bullets pass
    `prep_application.py check` and that has a cover note. Only then may free text be used."""
    apps_dir = apps_dir or APPLICATIONS
    for folder in sorted(glob.glob(os.path.join(apps_dir, f"{job_id}-*"))):
        facts, prep = os.path.join(folder, "facts.json"), os.path.join(folder, "prep.md")
        if not (os.path.exists(facts) and os.path.exists(prep)):
            continue
        with open(facts, encoding="utf-8") as f:
            fact_list = json.load(f)["facts"]
        with open(prep, encoding="utf-8") as f:
            text = f.read()
        problems = _prep_module().check_bullets(text, fact_list)
        if problems:
            return {"ok": False, "folder": folder, "cover_note": "", "reason": f"prep check fails: {problems[0]}"}
        m = re.search(r"^#+\s*cover note\s*$(.*?)(?=^#+\s|\Z)", text, re.I | re.M | re.S)
        note = m.group(1).strip() if m else ""
        if not note:
            return {"ok": False, "folder": folder, "cover_note": "", "reason": "prep.md has no cover note"}
        return {"ok": True, "folder": folder, "cover_note": note, "reason": ""}
    return {"ok": False, "folder": "", "cover_note": "", "reason": "no prep (run prep-application first)"}


def job_folder(job: dict, apps_dir: str = None) -> str:
    prep = prep_status(job["id"], apps_dir)
    if prep["folder"]:
        return prep["folder"]
    slug = re.sub(r"[^a-z0-9]+", "-", f"{job.get('company') or ''} {job.get('title') or ''}".lower()).strip("-")[:60]
    folder = os.path.join(apps_dir or APPLICATIONS, f"{job['id']}-{slug or 'job'}")
    os.makedirs(folder, exist_ok=True)
    return folder


# --- queue ------------------------------------------------------------------------------------

def queue(conn, settings: dict = None, apps_dir: str = None) -> dict:
    """Move `interested` jobs that are eligible, score >= min_score and have a checked prep to `queued`.

    Returns {"queued": [...], "skipped": [{"id", "reason"}]}.
    """
    settings = settings or load_settings()
    out = {"queued": [], "skipped": []}
    for job in conn.execute("SELECT * FROM jobs WHERE status = 'interested' ORDER BY score DESC, id"):
        job = dict(job)
        reason = ""
        if job.get("eligibility") != "eligible":
            reason = f"eligibility is {job.get('eligibility') or 'unknown'}"
        elif job.get("score") is None or job["score"] < settings["min_score"]:
            reason = f"score {job.get('score')} below {settings['min_score']}"
        else:
            reason = prep_status(job["id"], apps_dir)["reason"]
        if reason:
            out["skipped"].append({"id": job["id"], "title": job["title"], "company": job["company"], "reason": reason})
            continue
        set_status(conn, job["id"], "queued")
        log_attempt(conn, job["id"], "queue", "queued")
        out["queued"].append({"id": job["id"], "title": job["title"], "company": job["company"], "score": job["score"]})
    return out


# --- ATS detection and LinkedIn routing -------------------------------------------------------

def detect_ats(url: str):
    """(ats, form_url) from the URL alone: greenhouse | lever | ashby | greenhouse_embed | linkedin | None."""
    p = urllib.parse.urlparse(url or "")
    host, path = p.netloc.lower(), p.path.rstrip("/")
    if host.endswith("greenhouse.io"):
        return "greenhouse", url
    if host == "jobs.lever.co":
        return "lever", urllib.parse.urlunparse(p._replace(path=path if path.endswith("/apply") else path + "/apply"))
    if host == "jobs.ashbyhq.com":
        parts = path.split("/")
        if len(parts) >= 3 and not path.endswith("/application"):
            path = "/".join(parts[:3]) + "/application"
        return "ashby", urllib.parse.urlunparse(p._replace(path=path))
    if "gh_jid" in urllib.parse.parse_qs(p.query):
        return "greenhouse_embed", url
    if host.endswith("linkedin.com"):
        return "linkedin", url
    return None, url


def linkedin_apply_url(page_html: str):
    """The external apply URL from a public LinkedIn job page, or None (Easy Apply only)."""
    m = re.search(r'<code id="applyUrl"[^>]*>\s*<!--\s*"(.*?)"\s*-->', page_html or "", re.S)
    if not m:
        return None
    url = html.unescape(m.group(1)).replace("\\u0026", "&")
    q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    return q["url"][0] if "url" in q else url


def fetch_public(url: str, timeout: int = 20) -> str:
    """Read-only, cookie-less GET (the public job page)."""
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Macintosh) joberator", "Accept-Language": "en"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def resolve_apply_url(job: dict, fetch=fetch_public):
    """(ats, url, note). For LinkedIn, the external ATS named on the public job page (no login, no write)."""
    ats, url = detect_ats(job.get("url") or "")
    if ats != "linkedin":
        return ats, url, ""
    m = re.search(r"/jobs/view/(?:[^/]*-)?(\d+)", url) or re.search(r"currentJobId=(\d+)", url)
    if not m:
        return "linkedin_easy_apply", url, "could not read the LinkedIn job id"
    try:
        external = linkedin_apply_url(fetch(f"https://www.linkedin.com/jobs/view/{m.group(1)}/"))
    except Exception as e:  # noqa: BLE001 - a failed read leaves it to the human
        return "linkedin_easy_apply", url, f"could not read the LinkedIn page: {e}"
    if not external:
        return "linkedin_easy_apply", url, "LinkedIn Easy Apply only"
    ats2, url2 = detect_ats(external)
    return (ats2 or "unsupported"), url2, f"external apply URL from LinkedIn: {external}"


# --- answer sheet (Easy Apply, unsupported ATS) ---------------------------------------------------

SHEET_QUESTIONS = [
    "First name", "Last name", "Email", "Phone", "Location", "LinkedIn profile", "GitHub", "Website",
    "Are you legally authorized to work in the United States?", "Will you require visa sponsorship?",
    "Will you now or in the future require sponsorship for employment visa status in the United States?",
    "Are you open to working as a contractor?", "Are you willing to relocate?", "Salary expectation",
    "Notice period", "What is your level of English?", "How many years of experience do you have?",
]


def answer_sheet(job: dict, bank: dict, cover_note: str, folder: str, note: str) -> str:
    lines = [f"# Answer sheet: {job.get('title')} at {job.get('company')}", "", job.get("url") or "", "",
             f"Apply by hand ({note}). Every answer below is from your answer bank; nothing was submitted.", "",
             "| Question | Answer | Source |", "|---|---|---|"]
    for q in SHEET_QUESTIONS:
        a, src = bank_mod.resolve(q, bank)
        lines.append(f"| {q} | {a if a is not None else '(ask yourself: ' + src + ')'} | {src if a is not None else ''} |")
    for tech, years in (bank.get("answers", {}).get("years_by_technology") or {}).items():
        lines.append(f"| Years with {tech} | {years} | bank:years_by_technology |")
    lines += ["", "EEO / self-identification: decline to self-identify unless you choose otherwise.", "",
              "## Cover note (checked prep)", "", cover_note or "(no checked prep cover note)", ""]
    path = os.path.join(folder, "answer-sheet.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return path


# --- browser ------------------------------------------------------------------------------------

def open_browser(settings: dict, headless: bool = None):
    """(playwright, context) with the persistent profile in ~/.joberator/browser/profile."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as e:
        raise PlaywrightMissing(
            "Playwright is not installed. Auto-apply needs it: pip install playwright && "
            "python -m playwright install chromium (see README, Auto-apply)") from e
    pw = sync_playwright().start()
    kwargs = {"headless": settings["headless"] if headless is None else headless,
              "viewport": {"width": 1280, "height": 1000}, "accept_downloads": False}
    exe = settings.get("browser_executable") or os.environ.get("JOBERATOR_CHROMIUM", "")
    if exe:
        kwargs["executable_path"] = exe
    profile = settings.get("browser_profile") or BROWSER_PROFILE
    os.makedirs(profile, exist_ok=True)
    try:
        ctx = pw.chromium.launch_persistent_context(profile, **kwargs)
    except Exception:
        pw.stop()
        raise
    return pw, ctx


# Marks every fillable field with data-jb and describes it. Runs in the page.
EXTRACT_JS = r"""
() => {
  const root = document.querySelector('#application_form, #application-form, form#application, .application-form, '
      + '.ashby-application-form-container, form[action*="apply"], form[action*="application"]')
      || document.querySelector('main form') || document.querySelector('form') || document.body;
  const text = el => (el ? (el.innerText || el.textContent || '') : '').replace(/\s+/g, ' ').trim();
  const shown = el => { if (!el) return false; const s = getComputedStyle(el); const r = el.getBoundingClientRect();
    return s.display !== 'none' && s.visibility !== 'hidden' && (r.width > 0 || r.height > 0); };
  const box = el => el.closest('.field, .application-question, .ashby-application-form-field-entry, '
      + '[class*="field-entry"], .form-group, .form-field, fieldset, [role="group"], [role="radiogroup"]');
  const titleIn = c => { if (!c) return '';
    const t = c.querySelector('legend, .application-label, .ashby-application-form-question-title, .question-label, .label');
    if (t && text(t)) return text(t);
    for (const l of c.querySelectorAll('label')) if (!l.querySelector('input, select, textarea') && text(l)) return text(l);
    return ''; };
  const labelOf = el => {
    const by = el.getAttribute('aria-labelledby');
    if (by) { const t = by.split(/\s+/).map(i => text(document.getElementById(i))).join(' ').trim(); if (t) return t; }
    if (el.id) { const l = document.querySelector('label[for="' + CSS.escape(el.id) + '"]'); if (l && text(l)) return text(l); }
    const w = el.closest('label');
    if (w) { const c = w.cloneNode(true); c.querySelectorAll('select, textarea, option').forEach(x => x.remove());
      if (text(c)) return text(c); }
    if (el.getAttribute('aria-label')) return el.getAttribute('aria-label');
    return titleIn(box(el)) || el.getAttribute('placeholder') || el.name || ''; };
  const req = (el, label) => !!(el.required || el.getAttribute('aria-required') === 'true' || /[*✱]/.test(label)
      || (box(el) && /\brequired\b/.test(box(el).className || '')));
  let n = window.__jbn || 0; const id = el => { if (!el.dataset.jb) el.dataset.jb = 'f' + (n++); return el.dataset.jb; };
  const identity = el => {
    if (el.id) return 'id:' + el.id;
    if (el.name && root.querySelectorAll('[name="' + CSS.escape(el.name) + '"]').length === 1) return 'name:' + el.name;
    const parts = [];
    for (let c = el; c && c !== root; c = c.parentElement) {
      const siblings = [...(c.parentElement?.children || [])].filter(s => s.tagName === c.tagName);
      parts.unshift(c.tagName + ':' + (siblings.indexOf(c) + 1));
    }
    return parts.join('/');
  };
  const fields = [], groups = {};
  for (const el of root.querySelectorAll('input, select, textarea')) {
    const type = (el.getAttribute('type') || el.tagName).toLowerCase();
    if (['hidden', 'submit', 'button', 'image', 'reset', 'search'].includes(type)) continue;
    if (el.closest('.iti__dropdown-content')) continue; // the phone widget's search is not a question
    if (el.closest('header, nav, footer')) continue;
    if (type === 'radio' || type === 'checkbox') {
      const c = box(el); if (!shown(c || el.parentElement)) continue;
      const key = (el.name || '') + '|' + (c ? (c.dataset.jbg || (c.dataset.jbg = 'g' + (n++))) : el.id);
      const optLabel = (el.id && text(document.querySelector('label[for="' + CSS.escape(el.id) + '"]')))
          || text(el.closest('label')) || el.value;
      if (!groups[key]) { groups[key] = {type, label: titleIn(c), required: false, options: [], name: el.name,
          field_id: (el.name || '') + '|' + identity(c || el)};
        fields.push(groups[key]); }
      const g = groups[key];
      g.options.push({label: optLabel, id: id(el), value: el.value});
      g.required = g.required || req(el, g.label + ' ' + optLabel);
      continue;
    }
    if (type === 'password') { fields.push({type: 'password', label: labelOf(el), required: true, id: id(el)}); continue; }
    if (type !== 'file' && !shown(el)) continue;
    // react-select keeps a hidden required input next to each combobox: not a question
    if (type !== 'file' && (el.getAttribute('aria-hidden') === 'true' || (el.tabIndex === -1 && !el.id && !el.name))) continue;
    const role = el.getAttribute('role');
    const f = {type: role === 'combobox' ? 'combobox' : (el.tagName === 'SELECT' ? 'select' : type),
               label: labelOf(el), id: id(el), name: el.name || el.id || '', field_id: identity(el), required: false};
    f.required = req(el, f.label);
    if (type === 'file') {
      f.input_id = el.id;
      const section = box(el);
      f.section = section ? [section.id, ...[...section.querySelectorAll('legend, h1, h2, h3, h4, .application-label, .question-label, .label')].map(text)].join(' ') : '';
    }
    const phoneBlock = el.closest('.phone-input');
    const countryControls = phoneBlock ? [...phoneBlock.querySelectorAll('.phone-input__country input[role="combobox"]')].filter(shown) : [];
    if (countryControls.includes(el) && phoneBlock.querySelector('input[type="tel"]')) {
      f.type = 'phone_country_combo'; f.phone_block = id(phoneBlock);
    }
    const iti = type === 'tel' && el.closest('.iti');
    const button = iti && iti.querySelector('button.iti__selected-country');
    if (type === 'tel' && countryControls.length) {
      f.type = 'iti_phone';
      if (countryControls.length === 1) f.country_control = id(countryControls[0]);
    } else if (iti && shown(button)) {
      f.type = 'iti_phone'; f.widget = id(iti);
      fields.push({type: 'iti_country', label: f.label + ' country', required: f.required,
        id: id(button), field_id: identity(button), widget: f.widget,
        options: [...iti.querySelectorAll('li[data-country-code][data-dial-code]')].map(o => ({
          id: id(o), label: text(o.querySelector('.iti__country-name')), iso: o.dataset.countryCode,
          dial_code: o.dataset.dialCode}))});
    }
    if (el.tagName === 'SELECT') {
      f.options = [...el.options].filter(o => o.value !== '' && text(o)).map(o => text(o));
      f.option_items = [...el.options].map(o => ({id: id(o), label: text(o), value: o.value}));
    }
    fields.push(f);
  }
  for (const c of root.querySelectorAll('.ashby-application-form-field-entry, [class*="field-entry"], fieldset, .application-question')) {
    if (c.querySelector('input:not([type=hidden]), select, textarea')) continue;
    const btns = [...c.querySelectorAll('button')].filter(b => shown(b) && text(b));
    if (btns.length < 2) continue;
    const label = titleIn(c);
    fields.push({type: 'buttons', label, field_id: identity(c), required: /[*✱]/.test(label) || /required/.test(c.className || ''),
                 options: btns.map(b => ({label: text(b), id: id(b)}))});
  }
  window.__jbn = n;
  for (const g of Object.values(groups)) {
    if (g.type === 'checkbox' && g.options.length === 1) { g.type = 'checkbox_single';
      if (!g.label) g.label = g.options[0].label; }
  }
  for (const f of fields) f.form_id = root.id || root.tagName;
  return fields;
}
"""

ATS_FINGERPRINT_JS = r"""
() => {
  const h = document.documentElement.outerHTML;
  if (document.querySelector('#application_form, #grnhse_app') || /greenhouse/i.test(location.host)
      || document.querySelector('form[action*="greenhouse"]')) return 'greenhouse';
  if (document.querySelector('.application-question, form[action*="lever"]') || /lever\.co/.test(location.host)) return 'lever';
  if (document.querySelector('.ashby-application-form-container, [class*="ashby-application-form"]')) return 'ashby';
  const frame = [...document.querySelectorAll('iframe')].map(f => f.src).find(s => /greenhouse\.io|lever\.co|ashbyhq\.com/.test(s));
  return frame ? 'frame:' + frame : '';
}
"""

BLOCKER_JS = r"""
() => {
  const shown = el => { const s = getComputedStyle(el); const r = el.getBoundingClientRect();
    return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 2 && r.height > 2; };
  for (const f of document.querySelectorAll('iframe')) {
    const s = f.src || '';
    if (!shown(f)) continue;
    if (/recaptcha\/(api2|enterprise)\/bframe|hcaptcha\.com|challenges\.cloudflare\.com|arkoselabs|funcaptcha/.test(s)) return 'captcha';
    if (/recaptcha\/(api2|enterprise)\/anchor/.test(s) && !/size=invisible/.test(s)) return 'captcha';
  }
  for (const el of document.querySelectorAll('.g-recaptcha:not([data-size="invisible"]), .h-captcha, .cf-turnstile'))
    if (shown(el)) return 'captcha';
  const body = (document.body.innerText || '').toLowerCase();
  if ([...document.querySelectorAll('input[type=password]')].some(shown)
      || /(sign|log) in to apply|create an account to apply|faca login para|faça login para/.test(body)) return 'login wall';
  if (/verification code|security code|enter the code|código de verifica/.test(body)
      && [...document.querySelectorAll('input')].some(i => shown(i) && /code|codigo|código/i.test((i.name || '') + (i.id || '') + (i.getAttribute('aria-label') || '') + (i.placeholder || ''))))
    return 'email verification code';
  return '';
}
"""

def _open_form(page, url: str, ats: str):
    """Load the form page; follow an embedded ATS iframe. Returns the ATS name or ''."""
    page.set_default_timeout(10000)
    page.goto(url, wait_until="domcontentloaded", timeout=45000)
    try:
        page.wait_for_load_state("networkidle", timeout=10000)
    except Exception:  # noqa: BLE001 - some boards keep a connection open
        pass
    if ats in SUPPORTED_ATS:
        if ats == "ashby":
            page.wait_for_selector("input, textarea", timeout=20000)
        return ats
    found = page.evaluate(ATS_FINGERPRINT_JS)
    if found.startswith("frame:"):
        return _open_form(page, found[6:], detect_ats(found[6:])[0] or "")
    return found


def _combobox_menu(page, box, field=None):
    controls = box.get_attribute("aria-controls")
    if controls:
        return page.locator(f'[id={json.dumps(controls)}] [role="option"]:visible')
    if field and field["type"] == "phone_country_combo":
        return page.locator(f'[data-jb="{field["phone_block"]}"] [role="option"]:visible')
    return page.locator('[role="option"]:visible')


def _field_options(page, f: dict) -> list:
    if f["type"] in ("combobox", "phone_country_combo"):
        box = page.locator(f'[data-jb="{f["id"]}"]')
        try:
            box.focus()
            page.keyboard.press("ArrowDown")
            page.wait_for_timeout(300)
            return [text.strip() for text in _combobox_menu(page, box, f).all_inner_texts() if text.strip()]
        finally:
            page.keyboard.press("Escape")
    return [o["label"] if isinstance(o, dict) else o for o in f.get("options") or []]


def _fill_combobox(page, selector: str, answer, synonyms=None, field=None):
    """A react-select style combobox: open it from the keyboard and click the visible option whose
    text is exactly the matched one (never a substring match)."""
    box = page.locator(selector)
    if field and field["type"] == "phone_country_combo":
        box.fill("")  # capture the unfiltered option set before any country-name search
    box.focus()
    page.keyboard.press("ArrowDown")
    page.wait_for_timeout(300)
    visible = _combobox_menu(page, box, field)

    def texts():
        return [t.strip() for t in visible.all_inner_texts()]
    options = texts()
    unfiltered = list(options)
    if field and field.get("_answer_cache_key") and field["_answer_cache_key"] != bank_mod.question_key(
            field.get("label") or field.get("name") or "(unlabelled)", options, field.get("_cache_context")):
        field["offered_options"] = options
        page.keyboard.press("Escape")
        raise ValueError("offered options differ from the exact cached question")
    opt = bank_mod.match_option(answer, [t for t in options if t], synonyms)
    if opt is None and len(options) > 15 and answer != bank_mod.DECLINE_MARK:  # a long list: search it
        search = field.get("_phone_country_name", answer) if field else answer
        page.keyboard.type(str(search)[:40])
        page.wait_for_timeout(800)
        options = texts()
        opt = bank_mod.match_option(answer, [t for t in options if t], synonyms)
    if opt is None or options.count(opt) != 1:
        if field is not None:
            field["offered_options"] = options
        box.fill("")
        page.keyboard.press("Escape")
        return "needs_input", None
    visible.nth(options.index(opt)).click()
    if field and field["type"] == "phone_country_combo":
        field["_phone_country_choice"] = {"control": field["id"], "label": opt, "options": unfiltered}
    return "filled", opt


def _phone_plan(bank: dict):
    """Only an explicit country and a consistent banked international number can be filled."""
    answers = bank.get("answers", {})
    country = answers.get("phone_country")
    if not isinstance(country, dict):
        raise ValueError("phone_country needs a banked iso and dial_code")
    iso, dial = str(country.get("iso", "")).strip().lower(), str(country.get("dial_code", "")).strip()
    if not re.fullmatch(r"[a-z]{2}", iso) or not re.fullmatch(r"[1-9][0-9]*", dial):
        raise ValueError("phone_country needs a valid iso and dial_code")
    phone = str(answers.get("phone", "")).strip()
    digits = re.sub(r"[^0-9]", "", phone)
    if not re.fullmatch(r"\+[0-9\s().-]+", phone) or not digits.startswith(dial) or len(digits) <= len(dial):
        raise ValueError("banked international phone must start with the phone_country dial_code")
    return iso, dial, digits[len(dial):]


ITI_COUNTRY_JS = r"""
el => {
  const options = [...el.querySelectorAll('li[data-country-code][data-dial-code]')].map(o => ({
    iso: o.dataset.countryCode, dial_code: o.dataset.dialCode,
    label: (o.querySelector('.iti__country-name')?.textContent || '').trim(),
    selected: o.getAttribute('aria-selected') === 'true'}));
  const button = el.querySelector('button.iti__selected-country');
  return {options, selected: options.filter(o => o.selected),
    button_labels: [button?.title || '', button?.getAttribute('aria-label') || '']};
}
"""


PHONE_COUNTRY_STATE_JS = r"""
el => {
  const country = el.closest('.phone-input__country');
  const block = el.closest('.phone-input');
  const menuId = el.getAttribute('aria-controls');
  const menu = menuId && document.getElementById(menuId);
  return {
    values: [...(country?.querySelectorAll('input[type=hidden][name]') || [])]
      .filter(o => /(?:^|[\[_.-])(?:phone[_-]?)?country(?:[_-]?code)?\]?$/i.test(o.name))
      .map(o => o.value.trim()).filter(Boolean),
    selected: [...(menu?.querySelectorAll('[role=option][aria-selected=true]') || [])]
      .map(o => o.textContent.trim()),
    countries: [...(block?.querySelectorAll('li[data-country-code][data-dial-code]') || [])]
      .map(o => ({name: (o.querySelector('.iti__country-name')?.textContent || '').trim(),
        dial_code: o.dataset.dialCode}))
  };
}
"""


def _read_verified_phone_country(page, f: dict) -> str:
    """Dial-only display is evidence only after an exact click, with an unambiguous country."""
    control = f.get("country_control", f["id"])
    proof = f.get("_phone_country_choice")
    expected = f["_phone_country_label"]
    if not proof or proof["control"] != control or not _same(proof["label"], expected, "combobox"):
        raise ValueError("phone country needs an exact verified selection before filling the phone")
    value = _read_phone_country(page, control=control)
    state = page.eval_on_selector(f'[data-jb="{control}"]', PHONE_COUNTRY_STATE_JS)
    normalise = lambda text: " ".join(text.split()).casefold()  # noqa: E731
    iso, dial = f["_phone_country"]
    allowed = {normalise(iso), normalise(f["_phone_country_name"])}
    if any(normalise(v) not in allowed for v in state["values"]) or any(
            not _same(label, expected, "combobox") for label in state["selected"]):
        raise ValueError("phone country confirmation disagrees with the bank")
    if _same(value, expected, "combobox"):
        return value
    labels = proof["options"] + [f"{o['name']} +{o['dial_code']}" for o in state["countries"]]
    same_dial = {normalise(label) for label in labels if re.search(r"\+" + re.escape(dial) + r"(?![0-9])", label)}
    confirmed = bool(state["values"] or state["selected"])
    if value == f"+{dial}" and (same_dial == {normalise(expected)} or confirmed):
        # Retain the selected country in the review record: US and Canada both display +1.
        return proof["label"]
    raise ValueError("phone country display is ambiguous or does not match the bank")


def _read_phone_country(page, widget: str = "", control: str = "") -> str:
    if control:
        return page.eval_on_selector(f'[data-jb="{control}"]', COMBOBOX_VALUE_JS)
    state = page.eval_on_selector(f'[data-jb="{widget}"]', ITI_COUNTRY_JS)
    named = [o for o in state["options"] if o["label"] and any(
        re.search(r"(?<!\w)" + re.escape(o["label"]) + r"(?!\w)", label, re.I)
        for label in state["button_labels"])]
    selected = state["selected"]
    if len(selected) > 1 or len(named) > 1 or (selected and named and
            (selected[0]["iso"], selected[0]["dial_code"]) != (named[0]["iso"], named[0]["dial_code"])):
        raise ValueError("phone country selection and button label disagree")
    choice = selected or named
    return f"{choice[0]['iso']} +{choice[0]['dial_code']}" if choice else ""


def _fill_field(page, f: dict, answer, synonyms=None):
    """Fill one field; returns (outcome, answer as it should read back)."""
    sel = lambda i: f'[data-jb="{i}"]'  # noqa: E731
    t = f["type"]
    if t == "phone_country_combo":
        outcome, value = _fill_combobox(page, sel(f["id"]), answer, field=f)
        return ("filled", _read_verified_phone_country(page, f)) if outcome == "filled" else (outcome, value)
    if t == "iti_country":
        iso, dial = f["_phone_country"]
        options = [o for o in f["options"] if o["iso"] == iso and o["dial_code"] == dial]
        if len(options) != 1:
            return "needs_input", None
        page.click(sel(f["id"]))
        target = page.locator(sel(options[0]["id"]))
        if not target.is_visible():
            search = page.locator(sel(f["widget"]) + ' .iti__search-input')
            if search.count() != 1 or not options[0]["label"]:
                return "needs_input", None
            search.fill(options[0]["label"])
        target.click()
        return "filled", str(answer)
    if t == "iti_phone":
        if f.get("country_control"):
            _read_verified_phone_country(page, f)
        elif not _same(_read_phone_country(page, f.get("widget", "")), f["_phone_country_label"], "combobox"):
            raise ValueError("phone country needs verification before filling the phone")
        page.fill(sel(f["id"]), str(answer))
        return "filled", str(answer)
    if t == "file":
        page.set_input_files(sel(f["id"]), answer)
        return "filled", os.path.basename(answer)
    if t == "select":
        opt = bank_mod.match_option(answer, f["options"], synonyms)
        if opt is None or f["options"].count(opt) != 1:
            return "needs_input", None
        page.select_option(sel(f["id"]), label=opt)
        return "filled", opt
    if t in ("radio", "buttons", "checkbox"):
        labels = [o["label"] for o in f["options"]]
        wanted = [a.strip() for a in str(answer).split(",")] if t == "checkbox" else [answer]
        picks = [bank_mod.match_option(w, labels, synonyms) for w in wanted]
        if not picks or any(p is None or labels.count(p) != 1 for p in picks):
            return "needs_input", None
        if t == "checkbox":  # set every box explicitly: the picked ones on, every other one off
            for o in f["options"]:
                page.set_checked(sel(o["id"]), o["label"] in picks, force=True)
        else:
            page.click(sel(next(o["id"] for o in f["options"] if o["label"] == picks[0])), force=True)
        return "filled", ", ".join(o["label"] for o in f["options"] if o["label"] in picks)
    if t == "checkbox_single":
        yes = bank_mod.match_option(answer, [f["options"][0]["label"]], synonyms) is not None
        no = " ".join(str(answer).split()).casefold() in ("no", "não", "nao", "false")
        if not (yes or no):
            return "needs_input", None
        page.set_checked(sel(f["options"][0]["id"]), yes, force=True)
        return "filled", "checked" if yes else ""
    if t == "combobox":
        return _fill_combobox(page, sel(f["id"]), answer, synonyms, f)
    if answer == bank_mod.DECLINE_MARK:  # a free-text self-identification field: leave it empty
        return "needs_input", None
    page.fill(sel(f["id"]), str(answer))
    return "filled", str(answer)


COMBOBOX_VALUE_JS = r"""
el => { if (el.value) return el.value.trim(); let c = el;
  for (let i = 0; i < 5 && c; i++) { c = c.parentElement;
    const v = c && c.querySelector('[class*="single-value"], [class*="singleValue"]'); if (v) return v.textContent.trim(); }
  return ''; }
"""
BUTTON_ON_JS = r"""el => el.getAttribute('aria-pressed') === 'true' || el.getAttribute('aria-checked') === 'true'
                        || /(^|[\s_-])(active|selected|checked)\b/i.test(el.className || '')"""


def _read_value(page, f: dict, expect=None) -> str:
    """What the field holds now, as the user would see it ("" for empty or unchecked)."""
    sel = lambda i: f'[data-jb="{i}"]'  # noqa: E731
    t = f["type"]
    if t == "iti_country":
        return _read_phone_country(page, f["widget"])
    if t == "phone_country_combo":
        return _read_verified_phone_country(page, f)
    if t == "iti_phone":
        if f.get("country_control"):
            _read_verified_phone_country(page, f)
        elif not _same(_read_phone_country(page, f.get("widget", "")), f["_phone_country_label"], "combobox"):
            raise ValueError("phone country does not match phone_country in the bank")
        return page.input_value(sel(f["id"])).strip()
    if t == "file":
        # some ATSs (Greenhouse) swap the input for a file chip after an upload
        name = (f.get("name") or "").replace('"', "")
        for s_ in (sel(f["id"]), f'input[type=file][id="{name}"]', f'input[type=file][name="{name}"]'):
            if name or s_ == sel(f["id"]):
                if page.query_selector(s_):
                    names = page.eval_on_selector(s_, "el => [...el.files].map(x => x.name).join(', ')")
                    if names:
                        return names
        for _ in range(10):  # the chip shows the file name once the upload is processed
            if expect and expect in page.inner_text("body"):
                return expect
            if not expect:
                break
            page.wait_for_timeout(500)
        return ""
    if t == "select":
        return page.eval_on_selector(sel(f["id"]), "el => [...el.selectedOptions].filter(o => o.value !== '')"
                                                   ".map(o => o.text.trim()).join(', ')")
    if t in ("radio", "checkbox", "checkbox_single"):
        on = [o["label"] for o in f["options"] if page.is_checked(sel(o["id"]))]
        return ("checked" if on else "") if t == "checkbox_single" else ", ".join(on)
    if t == "buttons":
        return ", ".join(o["label"] for o in f["options"] if page.eval_on_selector(sel(o["id"]), BUTTON_ON_JS))
    if t == "combobox":
        return page.eval_on_selector(sel(f["id"]), COMBOBOX_VALUE_JS)
    if t == "password":
        return ""
    return page.input_value(sel(f["id"])).strip()


def _clear_field(page, f: dict):
    """Empty a field the bank has no answer for (an ATS prefill). Radios and buttons cannot be cleared."""
    sel = lambda i: f'[data-jb="{i}"]'  # noqa: E731
    t = f["type"]
    if t in ("checkbox", "checkbox_single"):
        for o in f["options"]:
            page.set_checked(sel(o["id"]), False, force=True)
    elif t == "select":
        if page.eval_on_selector(sel(f["id"]), "el => [...el.options].some(o => o.value === '')"):
            page.select_option(sel(f["id"]), value="")
    elif t == "file":
        page.set_input_files(sel(f["id"]), [])
    elif t in ("combobox", "phone_country_combo"):
        page.focus(sel(f["id"]))
        page.fill(sel(f["id"]), "")
        page.keyboard.press("Backspace")
        page.keyboard.press("Escape")
    elif t not in ("radio", "buttons", "password", "iti_country"):
        page.fill(sel(f["id"]), "")


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _application_identity(url: str):
    parsed = urllib.parse.urlsplit(url)
    if not parsed.netloc:
        return None
    host = parsed.netloc.lower()
    hostname = (parsed.hostname or "").lower()
    query = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    path = [urllib.parse.unquote(part) for part in parsed.path.split("/") if part]
    board, job, ats = None, None, None
    if hostname.endswith(".greenhouse.io"):
        ats = "greenhouse"
        if len(path) >= 3 and path[1] == "jobs":
            board, job = path[0], path[2]
        elif path[:2] == ["embed", "job_app"]:
            boards = {v for k, v in query if k == "for" and v}
            jobs = {v for k, v in query if k in ("token", "gh_jid") and v}
            if len(boards) == len(jobs) == 1:
                board, job = next(iter(boards)), next(iter(jobs))
    elif hostname.endswith(".lever.co") or hostname.endswith(".ashbyhq.com"):
        ats = "lever" if hostname.endswith(".lever.co") else "ashby"
        if len(path) >= 2 and path[1] not in ("apply", "application", "jobs"):
            board, job = path[:2]
    if board and job:
        conflicting = ats == "greenhouse" and any(
            (k == "for" and v != board) or (k in ("token", "gh_jid") and v != job) for k, v in query)
        if not conflicting:
            return {"host": host, "ats": ats, "board": board, "job": job}
    full_url = urllib.parse.urlunsplit((parsed.scheme.lower(), host, parsed.path or "/",
                                       urllib.parse.urlencode(sorted(query, key=lambda item: item[0])), parsed.fragment))
    return {"host": host, "url": full_url}


def _field_context(page, f: dict):
    application = _application_identity(str(getattr(page, "url", "")))
    identity = f.get("field_id") or f.get("name")
    if not application or not identity:
        return None
    return {"application": application, "form_id": f.get("form_id", ""), "field": identity,
            "company": f.get("_company") or application.get("board", "")}


def _prepare_questions(page, fields, company=""):
    groups = {}
    for f in fields:
        f["_company"] = company
        try:
            f["_question_options"] = _field_options(page, f)
        except Exception as error:  # noqa: BLE001
            f["_options_error"] = str(error).splitlines()[0][:80]
            continue
        if f["type"] == "file":  # upload identity comes from the input/section, never "Attach"
            continue
        question = f.get("label") or f.get("name") or "(unlabelled)"
        groups.setdefault(bank_mod.question_key(question, f["_question_options"]), []).append(f)
    for group in groups.values():
        if len(group) > 1:
            for f in group:
                f["_ambiguous_question"] = True
    return fields


def fill_page(page, bank: dict, cover_note: str, resume_path: str, company: str = ""):
    """Answer every field on the open form, then read every field back.

    Each log entry's "answer" is the field's final value as read back (a file adds its sha256), so
    the reviewed set covers every field, prefilled ones included. A filled field that does not read
    back as intended, or a prefill on a field the bank cannot answer that cannot be cleared, or any
    prefill on a required one, becomes needs_input.
    """
    log, seen, country_choices = [], set(), {}
    for _ in range(3):  # filling can reveal more questions (conditional fields): answer those too
        new = [f for f in _prepare_questions(page, page.evaluate(EXTRACT_JS), company) if _fid(f) not in seen]
        for f in new:
            seen.add(_fid(f))
            if f.get("country_control") in country_choices:
                f["_phone_country_choice"] = country_choices[f["country_control"]]
            entry = _process_field(page, f, bank, cover_note, resume_path)
            log.append(entry)
            if f["type"] == "phone_country_combo" and entry["outcome"] == "filled":
                country_choices[f["id"]] = f["_phone_country_choice"]
        if not new:
            break
        # let change/blur handlers run before looking again
        page.evaluate("() => document.activeElement && document.activeElement.blur && document.activeElement.blur()")
        page.wait_for_timeout(300)
    current = {_fid(f): f for f in _prepare_questions(page, page.evaluate(EXTRACT_JS), company)}
    if any(fid not in seen for fid in current):
        log.append({"question": "(form)", "type": "form", "required": True, "answer": None,
                    "source": "the form keeps adding questions", "outcome": "needs_input"})
    # once everything settled, every field must still hold what was verified (change handlers)
    for e in log:
        f = e.pop("_f", None)
        expected = e.pop("_value", None)
        if f is None:
            continue
        # An uploaded file can be replaced by a file chip; _read_value handles that case.
        fresh = current.get(_fid(f), f if f["type"] == "file" else None)
        changed = fresh is None or any(f.get(k) != fresh.get(k) for k in
                                      ("type", "label", "required", "options", "option_items"))
        if fresh and fresh.get("_ambiguous_question") and not f.get("_resolved_scoped") and e["source"].split(";", 1)[0] == "bank:question":
            e["context"] = _field_context(page, fresh)
            e["outcome"] = "needs_input"
            e["source"] += "; repeated global question is ambiguous; resolve each field separately"
            try:
                _clear_field(page, fresh)
            except Exception:  # noqa: BLE001
                pass
        if fresh is not None and "_phone_country" in f:
            for key in ("_phone_country", "_phone_country_label", "_phone_country_name", "_phone_country_choice"):
                if key in f:
                    fresh[key] = f[key]
        try:
            now = _read_value(page, fresh, expected if f["type"] == "file" else None) if fresh else None
        except Exception:  # noqa: BLE001
            now = None
        if f["type"] != "file":
            e["answer"] = now
        if changed:
            e["outcome"] = "needs_input"
            e["source"] += f"; field/options changed after filling; current options: {(fresh or {}).get('options', [])}"
        if now is None or not _same(now, expected or "", f["type"]):
            e["outcome"] = "needs_input"
            e["source"] = f"{e['source']}; changed to '{(now or '')[:60]}' after the form settled"
        if e["outcome"] == "needs_input" and fresh:
            try:
                e["options"] = _field_options(page, fresh)
                e["question"] = fresh.get("label") or e["question"]
                e["context"] = _field_context(page, fresh)
                e["cache_key"] = bank_mod.question_key(e["question"], e["options"], e["context"]) if e["context"] else None
            except Exception as error:  # noqa: BLE001
                e["cache_key"] = None
                e["source"] += f"; could not read offered options: {str(error).splitlines()[0][:80]}"
    return log


def _fid(f: dict) -> str:
    return f.get("id") or (f.get("options") or [{}])[0].get("id", "")


OPTION_TYPES = ("select", "radio", "buttons", "checkbox", "checkbox_single", "combobox", "phone_country_combo")


def _same(value: str, expected: str, field_type: str) -> bool:
    """Exact (trimmed) for typed text; case and spacing ignored only for option labels."""
    if field_type == "iti_phone":
        return bool(re.fullmatch(r"[0-9\s().-]+", value)) and \
            re.sub(r"[^0-9]", "", value) == re.sub(r"[^0-9]", "", str(expected))
    if field_type in OPTION_TYPES:
        return " ".join(value.split()).lower() == " ".join(str(expected).split()).lower()
    return value.strip() == str(expected).strip()


def _file_kind(f: dict):
    for descriptors in ((f.get("input_id", ""), f.get("name", ""), f.get("field_id", "")),
                        (f.get("section", ""),)):
        text = bank_mod.fold(" ".join(descriptors))
        resume = bool(re.search(r"\b(resume|cv|curriculum|curriculo)\b", text))
        cover = bool(re.search(r"\bcover\s*letter\b", text))
        if resume or cover:
            return ("resume" if resume else "cover_letter") if resume != cover else None
    return None


def _process_field(page, f: dict, bank: dict, cover_note: str, resume_path: str) -> dict:
    question = f.get("label") or f.get("name") or "(unlabelled)"
    if f["type"] == "file" and bank_mod.fold(question) in ("attach", "upload", "choose file", "browse", "select file"):
        question = f"{f.get('name') or 'file'} (file upload)"
    entry = {"question": question, "type": f["type"], "required": bool(f.get("required")), "answer": None, "source": None}
    try:
        if "_options_error" in f:
            raise ValueError(f["_options_error"])
        labels = f["_question_options"] if "_question_options" in f else _field_options(page, f)
    except Exception as error:  # noqa: BLE001
        entry.update(outcome="needs_input", options=[], cache_key=None,
                     source=f"could not read offered options: {str(error).splitlines()[0][:80]}")
        return entry
    context = _field_context(page, f)
    entry.update(options=labels, context=context,
                 cache_key=bank_mod.question_key(question, labels, context) if context else None)
    f["_cache_context"] = context
    if f["type"] == "password":
        entry.update(outcome="needs_input", source="login wall")
        return entry
    if f["type"] in ("iti_country", "iti_phone", "phone_country_combo"):
        try:
            iso, dial, national = _phone_plan(bank)
            country_label = f"{iso} +{dial}"
            if f["type"] == "phone_country_combo" or f.get("country_control"):
                name = bank["answers"]["phone_country"].get("name")
                if not isinstance(name, str) or not name.strip():
                    raise ValueError("phone_country needs a banked country name for the phone combobox")
                f["_phone_country_name"] = " ".join(name.split())
                country_label = f"{f['_phone_country_name']} +{dial}"
        except ValueError as e:
            entry.update(outcome="needs_input", source=str(e))
            return entry
        f["_phone_country"] = (iso, dial)
        f["_phone_country_label"] = country_label
        answer = national if f["type"] == "iti_phone" else country_label
        source = "bank:phone+phone_country" if f["type"] == "iti_phone" else "bank:phone_country"
    elif f["type"] == "file":
        if _file_kind(f) == "resume":
            answer, source = (resume_path, "config:resume_path") if resume_path and os.path.exists(resume_path) \
                else (None, "no resume_path configured")
        else:
            answer, source = None, "file upload not in the bank"
    else:
        answer, source = bank_mod.resolve(question, bank, f["type"], cover_note, labels or None,
                                          context=context, ambiguous=bool(f.get("_ambiguous_question")))
    entry["source"] = source
    f["_resolved_scoped"] = source == "bank:question" and context is not None and bank.get("questions", {}).get(entry["cache_key"]) not in (None, "")
    if source == "bank:question":
        f["_answer_cache_key"] = entry["cache_key"]
    intended = None
    if answer is not None:
        try:
            synonyms = bank.get("option_synonyms", {}).get(source.removeprefix("bank:"), {}) \
                if source.startswith("bank:") and source != "bank:question" else {}
            outcome, intended = _fill_field(page, f, answer, synonyms)
        except Exception as e:  # noqa: BLE001 - a field we could not operate goes to the human
            outcome, source = "needs_input", f"{source}; could not fill: {str(e).splitlines()[0][:120]}"
        if outcome == "needs_input" and source == entry["source"] and answer != bank_mod.DECLINE_MARK:
            offered = f.get("offered_options", f.get("options", []))
            source = f"{source}; no offered option matches '{answer}'; offered options: {offered}"
        entry["source"] = source
    try:
        value = _read_value(page, f, intended if f["type"] == "file" else None)
        if intended is None and value:  # a prefill the bank cannot vouch for
            _clear_field(page, f)
            value = _read_value(page, f)
            if value:
                entry["source"] = f"{entry['source']}; prefilled '{value[:60]}' that could not be cleared"
    except Exception as e:  # noqa: BLE001
        value, entry["source"] = None, f"{entry['source']}; could not read the field back: {str(e).splitlines()[0][:80]}"
    if intended is not None and value is not None and _same(value, intended, f["type"]):
        entry["outcome"] = "filled"
    elif intended is not None:
        entry["outcome"] = "needs_input"
        if value is not None:
            entry["source"] = f"{entry['source']}; reads back '{value[:60]}', not '{str(intended)[:60]}'"
            if not entry["required"] and f["type"] not in ("iti_country", "iti_phone", "phone_country_combo"):
                # An optional field we cannot verify is left empty; phone widget mismatches block.
                try:
                    _clear_field(page, f)
                    value = _read_value(page, f)
                except Exception:  # noqa: BLE001
                    pass
                if value == "":
                    entry["outcome"], entry["source"] = "skipped", entry["source"] + "; cleared"
    elif value:  # unclearable prefill, or unreadable
        entry["outcome"] = "needs_input"
    elif value is None:
        entry["outcome"] = "needs_input"
    else:
        entry["outcome"] = "needs_input" if entry["required"] or (answer is not None and answer != bank_mod.DECLINE_MARK) else "skipped"
    entry["answer"] = value
    entry["_f"], entry["_value"] = f, value
    if f["type"] == "file" and value and answer:
        entry["answer"] = f"{value} sha256:{_sha256(answer)}"
    return entry


def review_only(fields) -> list:
    """Filled answers a person must see before they are sent: generated free text (prep cover
    note) and converted salaries. Auto mode never submits a form holding one."""
    return [f for f in fields if f["outcome"] == "filled" and f.get("source")
            and (f["source"].startswith("prep:") or "converted" in f["source"])]


SUCCESS_JS = {
    "greenhouse": "() => [...document.querySelectorAll('#application_confirmation, [data-testid=\"confirmation\"]')]"
                  ".some(e => e.offsetParent !== null)",
    "lever": "() => false",
    "ashby": "() => [...document.querySelectorAll('.ashby-application-form-success-container')]"
             ".some(e => e.offsetParent !== null)",
}
SUCCESS_URL = {"greenhouse": re.compile(r"/confirmation/?$"), "lever": re.compile(r"/thanks/?$"), "ashby": None}
FORM_ERRORS_JS = r"""
() => { const shown = el => { const s = getComputedStyle(el); const r = el.getBoundingClientRect();
    return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 0 && r.height > 0; };
  const out = [];
  for (const el of document.querySelectorAll('[aria-invalid="true"]')) if (shown(el)) out.push('invalid: ' + (el.name || el.id || el.tagName));
  for (const el of document.querySelectorAll('[role="alert"], .error, .errors, .field-error, .error-message, .helper-text--error, [class*="error-message"], [class*="errorMessage"]')) {
    const t = (el.innerText || '').trim(); if (t && shown(el)) out.push(t.slice(0, 120)); }
  return out; }
"""


FORM_SHOWN_JS = r"""
() => [...document.querySelectorAll('input:not([type=hidden]), textarea, select')].some(el => {
  const s = getComputedStyle(el); const r = el.getBoundingClientRect();
  return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 0 && r.height > 0; })
"""


def _ats_success(page, ats: str, form_url: str = "") -> bool:
    """The ATS's own success state: its confirmation URL (changed from the form's) or a visible
    success element, and in both cases no form field still showing."""
    url_rx = SUCCESS_URL.get(ats)
    by_url = bool(url_rx and url_rx.search(urllib.parse.urlparse(page.url).path) and page.url != form_url)
    if not (by_url or page.evaluate(SUCCESS_JS.get(ats, "() => false"))):
        return False
    return not page.evaluate(FORM_SHOWN_JS)


def _submit_and_verify(page, ats: str, timeout_ms: int = 20000):
    """Click submit and classify the result: ("submitted" | "failed" | "unknown", reason).

    submitted only on the ATS's own success state (Greenhouse /confirmation, Lever /thanks, Ashby's
    success container) with no form error showing; failed when the form shows errors and no
    success; unknown otherwise (text alone never counts as success).
    """
    btn = None
    for cand in page.locator('button[type=submit], input[type=submit], #submit_app, button').all():
        try:
            label = (cand.inner_text() or cand.get_attribute("value") or "").strip()
        except Exception:  # noqa: BLE001
            continue
        if cand.is_visible() and re.search(r"submit|send application|apply|enviar|candidatar", label, re.I):
            btn = cand
            break
    if btn is None:
        return "failed", "no submit button found (nothing was clicked)"
    form_url = page.url
    btn.click()
    waited, errors = 0, []
    while waited < timeout_ms:
        page.wait_for_timeout(500)
        waited += 500
        try:
            errors = page.evaluate(FORM_ERRORS_JS)
            success = _ats_success(page, ats, form_url)
        except Exception:  # noqa: BLE001 - navigating
            continue
        if success and not errors:
            return "submitted", f"{ats} confirmation seen"
        if errors and waited >= 3000 and not success:
            return "failed", "the form shows errors: " + "; ".join(errors)[:300]
        try:
            blocker = page.evaluate(BLOCKER_JS)
        except Exception:  # noqa: BLE001
            blocker = ""
        if blocker:
            return "unknown", f"{blocker} after submit"
    return "unknown", "no confirmation and no form error" + (f" ({'; '.join(errors)[:200]})" if errors else "")


# --- fill / submit / run ------------------------------------------------------------------------

def _get_job(conn, job_id):
    row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if not row:
        raise ValueError(f"No job #{job_id}")
    return dict(row)


def _screenshot(page, folder, action):
    path = os.path.join(folder, f"apply-{action}-{datetime.now().strftime('%Y%m%d-%H%M%S')}.png")
    page.screenshot(path=path, full_page=True)
    return path


UNKNOWN_OUTCOME = ("submission outcome unknown: check your email and the ATS before anything else; then set the "
                   "status by hand (applied if it went through, or interested and queue again)")


def quarantined(conn, job_id: int) -> bool:
    """A submit click whose outcome was never verified, since the job was last queued: never retried."""
    row = conn.execute(
        "SELECT 1 FROM application_attempts WHERE job_id = ? AND result = 'outcome_unknown' AND id > "
        "COALESCE((SELECT MAX(id) FROM application_attempts WHERE job_id = ? AND action = 'queue'), 0)",
        (job_id, job_id)).fetchone()
    return bool(row)


def fill_job(conn, job_id: int, mode: str = "review", settings: dict = None, bank: dict = None,
             context=None, apps_dir: str = None, fetch=fetch_public, url: str = None, submit: bool = False) -> dict:
    """Fill a job's application form. mode review: stop before submit; auto: submit when allowed.

    submit=True is the `submit` command: re-open the reviewed URL, re-fill, require every field to
    hold the reviewed value (the resume by sha256), then submit.
    Returns {"job_id", "status", "reason", "screenshot", "fields", "ats", "url"}.
    """
    settings = settings or load_settings()
    bank = bank if bank is not None else bank_mod.load_bank()
    job = _get_job(conn, job_id)
    action = "submit" if submit else "fill"
    if quarantined(conn, job_id):
        return {"job_id": job_id, "status": job["status"], "reason": UNKNOWN_OUTCOME}
    reviewed = None
    if submit:
        reviewed = last_attempt(conn, job_id, "fill")
        if job["status"] != "ready_to_submit" or not reviewed or reviewed["result"] != "ready_to_submit":
            return {"job_id": job_id, "status": job["status"], "reason": "submit needs a job in ready_to_submit (fill it first)"}
        url, ats, note = reviewed["url"], reviewed["ats"], ""
    elif job["status"] not in ("queued", "needs_input", "ready_to_submit"):
        return {"job_id": job_id, "status": job["status"], "reason": "fill needs a queued, needs_input or ready_to_submit job"}
    elif url:
        ats, note = detect_ats(url)[0], ""
    else:
        ats, url, note = resolve_apply_url(job, fetch)
    prep = prep_status(job_id, apps_dir)
    folder = job_folder(job, apps_dir)

    def finish(status, reason, screenshot="", fields=()):
        log_attempt(conn, job_id, action, status, mode, ats, url, reason, screenshot, fields)
        if status in APPLY_STATUSES and status != job["status"]:
            set_status(conn, job_id, status)
        return {"job_id": job_id, "status": status, "reason": reason, "screenshot": screenshot,
                "fields": list(fields), "ats": ats, "url": url}

    if ats in ("linkedin_easy_apply", "unsupported") or (ats is None and not url):
        sheet = answer_sheet(job, bank, prep["cover_note"], folder, note or "no apply URL")
        return finish("needs_input", f"apply by hand: {note or 'no apply URL'}; answer sheet at {sheet}")

    own = context is None
    pw = None
    if own:
        pw, context = open_browser(settings)
    page = context.new_page()
    clicked = None
    try:
        found = _open_form(page, url, ats or "")
        ats = ats if ats in SUPPORTED_ATS else (found or None)
        if ats not in SUPPORTED_ATS:
            sheet = answer_sheet(job, bank, prep["cover_note"], folder, f"unsupported application page {urllib.parse.urlparse(url).netloc}")
            return finish("needs_input", f"unsupported ATS at {url}; answer sheet at {sheet}", _screenshot(page, folder, action))
        blocker = page.evaluate(BLOCKER_JS)
        if blocker:
            return finish("needs_input", f"{blocker}: finish by hand", _screenshot(page, folder, action))
        fields = fill_page(page, bank, prep["cover_note"] if prep["ok"] else "", settings["resume_path"], company=job.get("company") or "")
        shot = _screenshot(page, folder, action)
        pending = [f for f in fields if f["outcome"] == "needs_input"]
        if not fields:
            return finish("needs_input", "no form fields found", shot, fields)
        if pending:
            return finish("needs_input", "answer needed: " + "; ".join(f"{f['question']} ({f['source']})" for f in pending), shot, fields)
        if submit:
            before = {(a["question"], a["answer"] or "") for a in reviewed["answers"]}
            now = {(f["question"], f["answer"] or "") for f in fields}
            if before != now:
                changed = sorted(q for q, _ in before ^ now)[:5]
                return finish("needs_input", "the form differs from the reviewed fill (" + "; ".join(changed)
                              + "); fill and review again", shot, fields)
        elif mode == "auto":
            held = review_only(fields)
            if held:
                return finish("ready_to_submit", "auto mode never submits generated or converted answers; review: "
                              + "; ".join(f"{f['question']} ({f['source']})" for f in held), shot, fields)
            if submitted_today(conn) >= settings["daily_cap"]:
                return finish("ready_to_submit", f"daily cap of {settings['daily_cap']} reached: review and submit by hand", shot, fields)
        else:
            return finish("ready_to_submit", "filled; review the screenshot, then submit", shot, fields)
        # Record the click before making it: a crash or an unclear result leaves the job quarantined
        clicked = log_attempt(conn, job_id, action, "outcome_unknown", mode, ats, url,
                              "submit clicked; outcome not verified yet", shot, fields)
        set_status(conn, job_id, "needs_input")
        state, why = _submit_and_verify(page, ats)
        result, status = {"submitted": ("submitted", "submitted"), "failed": ("submit_failed", "needs_input"),
                          "unknown": ("outcome_unknown", "needs_input")}[state]
        reason = why if state != "unknown" else f"{UNKNOWN_OUTCOME} ({why})"
        conn.execute("UPDATE application_attempts SET result = ?, reason = ? WHERE id = ?", (result, reason, clicked))
        conn.commit()
        set_status(conn, job_id, status)
        after = ""
        try:
            after = _screenshot(page, folder, "confirmation" if state == "submitted" else "after-submit")
            conn.execute("UPDATE application_attempts SET screenshot = ? WHERE id = ?", (after, clicked))
            conn.commit()
        except Exception:  # noqa: BLE001 - the outcome is already recorded
            pass
        return {"job_id": job_id, "status": status, "reason": reason, "screenshot": after or shot,
                "fields": fields, "ats": ats, "url": url}
    except PlaywrightMissing:
        raise
    except Exception as e:  # noqa: BLE001 - one broken page must not stop a run
        if clicked:  # after the click: stays quarantined as outcome_unknown
            return {"job_id": job_id, "status": "needs_input", "reason": f"{UNKNOWN_OUTCOME} (error: {str(e)[:200]})",
                    "ats": ats, "url": url}
        log_attempt(conn, job_id, action, "error", mode, ats, url, str(e)[:500])
        return {"job_id": job_id, "status": job["status"], "reason": f"error: {str(e).splitlines()[0][:300]}", "ats": ats, "url": url}
    finally:
        page.close()
        if own:
            context.close()
            pw.stop()


def submit_job(conn, job_id: int, **kw) -> dict:
    return fill_job(conn, job_id, mode="review", submit=True, **kw)


def run(conn, mode: str = "review", limit: int = 5, settings: dict = None, bank: dict = None,
        apps_dir: str = None, fetch=fetch_public) -> list:
    """Fill up to `limit` queued jobs (best score first) in one browser."""
    settings = settings or load_settings()
    jobs = [r["id"] for r in conn.execute("SELECT id FROM jobs WHERE status = 'queued' ORDER BY score DESC, id LIMIT ?", (limit,))]
    if not jobs:
        return []
    pw, ctx = open_browser(settings)
    try:
        return [fill_job(conn, j, mode, settings, bank, ctx, apps_dir, fetch) for j in jobs]
    finally:
        ctx.close()
        pw.stop()


def pending_questions(conn, job_id: int = None) -> list:
    if job_id is None:
        return [question for row in conn.execute("SELECT DISTINCT job_id FROM application_attempts ORDER BY job_id")
                for question in pending_questions(conn, row[0])]
    last = last_attempt(conn, job_id)
    pending = [a for a in (last or {}).get("answers", []) if a["outcome"] == "needs_input"]
    all_keys = [bank_mod.question_key(a["question"], a["options"]) for a in (last or {}).get("answers", [])]
    out = []
    for n, answer in enumerate(pending, 1):
        context = answer.get("context") or {}
        rememberable = bool(context.get("application") and context.get("field") and any(bank_mod.context_companies(context))
                            and answer.get("cache_key") and all_keys.count(bank_mod.question_key(answer["question"], answer["options"])) == 1
                            and answer["field_type"] not in ("password", "file", "form", "iti_phone", "iti_country", "phone_country_combo")
                            and bank_mod.can_remember(answer["question"], bank_mod.context_companies(context)))
        out.append(dict(answer, number=n, job_id=job_id, rememberable=rememberable))
    return out


def resolve_pending_answer(conn, job_id: int, question_ref: str, answer: str, bank_path: str = None,
                           remember: bool = False) -> dict:
    # Keep the displayed attempt current until the chosen label is saved.
    conn.execute("BEGIN IMMEDIATE")
    try:
        return _resolve_pending_answer(conn, job_id, question_ref, answer, bank_path, remember)
    finally:
        conn.rollback()


def _resolve_pending_answer(conn, job_id: int, question_ref: str, answer: str, bank_path: str = None,
                            remember: bool = False) -> dict:
    last = last_attempt(conn, job_id)
    attempt = str(question_ref).partition(":")[0]
    if not last or not attempt.isdigit() or int(attempt) != last["id"]:
        raise ValueError("Stale or invalid question reference; run answers pending again")
    pending = pending_questions(conn, job_id)
    matches = [q for q in pending if q["ref"] == question_ref]
    if len(matches) != 1:
        raise ValueError("Stale or ambiguous question reference; run answers pending again")
    question = matches[0]
    options, cache_key = question["options"], question["cache_key"]
    context = question.get("context")
    if options is None or not cache_key or not context or not context.get("application") or not context.get("field") or cache_key != bank_mod.question_key(question["question"], options, context):
        raise ValueError("Refill this job to record its current options and cache key first")
    if remember and not question["rememberable"]:
        raise ValueError("Cannot remember this generic, ambiguous or employer-relative question globally")
    if question["field_type"] in ("password", "file", "form", "iti_phone", "iti_country", "phone_country_combo"):
        raise ValueError("This field needs its configured bank entry or manual form action")
    value = str(answer).strip()
    if not value:
        raise ValueError("An answer is required")
    if options:
        if value.isdigit():
            index = int(value) - 1
            if not 0 <= index < len(options):
                raise ValueError("Option number is out of range")
            value = options[index]
        else:
            value = bank_mod.match_option(value, options)
            if value is None:
                raise ValueError("Choose an offered option number or its exact label")
    elif question["field_type"] in ("combobox", "select", "radio", "buttons", "checkbox", "checkbox_single"):
        raise ValueError("Refill this job to read the offered options before answering")
    bank = bank_mod.load_bank(bank_path)
    bank_mod.set_answer(bank, value, question=question["question"], options=options, context=context, remember=remember)
    bank_mod.save_bank(bank, bank_path)
    return {"job_id": job_id, "number": question["number"], "attempt_id": last["id"], "ref": question_ref,
            "question": question["question"], "answer": value, "cache_key": cache_key, "remembered": remember}
