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
            outcome TEXT                   -- filled | skipped | needs_input
        );
        CREATE INDEX IF NOT EXISTS application_answers_job ON application_answers (job_id);
    """)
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
        conn.execute("INSERT INTO application_answers (attempt_id, job_id, question, field_type, required, answer, source, outcome)"
                     " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                     (cur.lastrowid, job_id, f["question"], f["type"], int(bool(f["required"])),
                      None if f.get("answer") is None else str(f["answer"]), f.get("source"), f["outcome"]))
    conn.commit()
    return cur.lastrowid


def submitted_today(conn) -> int:
    today = datetime.now().date().isoformat()
    return conn.execute("SELECT COUNT(*) FROM application_attempts WHERE result = 'submitted' AND substr(created_at, 1, 10) = ?",
                        (today,)).fetchone()[0]


def last_attempt(conn, job_id, action=None):
    q = "SELECT * FROM application_attempts WHERE job_id = ?" + (" AND action = ?" if action else "") + " ORDER BY id DESC LIMIT 1"
    row = conn.execute(q, (job_id, action) if action else (job_id,)).fetchone()
    if not row:
        return None
    out = dict(row)
    out["answers"] = [dict(r) for r in conn.execute(
        "SELECT question, field_type, required, answer, source, outcome FROM application_answers WHERE attempt_id = ? ORDER BY id",
        (row["id"],))]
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
  let n = 0; const id = el => { if (!el.dataset.jb) el.dataset.jb = 'f' + (n++); return el.dataset.jb; };
  const fields = [], groups = {};
  for (const el of root.querySelectorAll('input, select, textarea')) {
    const type = (el.getAttribute('type') || el.tagName).toLowerCase();
    if (['hidden', 'submit', 'button', 'image', 'reset', 'search'].includes(type)) continue;
    if (el.closest('header, nav, footer')) continue;
    if (type === 'radio' || type === 'checkbox') {
      const c = box(el); if (!shown(c || el.parentElement)) continue;
      const key = (el.name || '') + '|' + (c ? (c.dataset.jbg || (c.dataset.jbg = 'g' + (n++))) : el.id);
      const optLabel = (el.id && text(document.querySelector('label[for="' + CSS.escape(el.id) + '"]')))
          || text(el.closest('label')) || el.value;
      if (!groups[key]) { groups[key] = {type, label: titleIn(c), required: false, options: [], name: el.name};
        fields.push(groups[key]); }
      const g = groups[key];
      g.options.push({label: optLabel, id: id(el)});
      g.required = g.required || req(el, g.label + ' ' + optLabel);
      continue;
    }
    if (type === 'password') { fields.push({type: 'password', label: labelOf(el), required: true, id: id(el)}); continue; }
    if (type !== 'file' && !shown(el)) continue;
    // react-select keeps a hidden required input next to each combobox: not a question
    if (type !== 'file' && (el.getAttribute('aria-hidden') === 'true' || (el.tabIndex === -1 && !el.id && !el.name))) continue;
    const role = el.getAttribute('role');
    const f = {type: role === 'combobox' ? 'combobox' : (el.tagName === 'SELECT' ? 'select' : type),
               label: labelOf(el), id: id(el), name: el.name || el.id || '', required: false};
    f.required = req(el, f.label);
    if (el.tagName === 'SELECT') f.options = [...el.options].filter(o => o.value !== '' && text(o)).map(o => text(o));
    fields.push(f);
  }
  for (const c of root.querySelectorAll('.ashby-application-form-field-entry, [class*="field-entry"], fieldset, .application-question')) {
    if (c.querySelector('input:not([type=hidden]), select, textarea')) continue;
    const btns = [...c.querySelectorAll('button')].filter(b => shown(b) && text(b));
    if (btns.length < 2) continue;
    const label = titleIn(c);
    fields.push({type: 'buttons', label, required: /[*✱]/.test(label) || /required/.test(c.className || ''),
                 options: btns.map(b => ({label: text(b), id: id(b)}))});
  }
  for (const g of Object.values(groups)) {
    if (g.type === 'checkbox' && g.options.length === 1) { g.type = 'checkbox_single';
      if (!g.label) g.label = g.options[0].label; }
  }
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

CONFIRM = re.compile(r"thank you for (applying|your (application|interest))|thanks for applying|application (has been |was )?"
                     r"(submitted|received)|we('ve| have) received your application|candidatura (enviada|recebida)|"
                     r"obrigad[oa] por se candidatar", re.I)
CONFIRM_URL = re.compile(r"/(confirmation|thanks|thank[-_]you|submitted|success)\b", re.I)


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


def _fill_combobox(page, selector: str, answer):
    """A react-select style combobox: open it from the keyboard, pick the one matching visible option."""
    box = page.locator(selector)
    box.focus()
    page.keyboard.press("ArrowDown")
    page.wait_for_timeout(300)
    visible = page.locator('[role="option"]:visible')
    options = [o.strip() for o in visible.all_inner_texts() if o.strip()]
    opt = bank_mod.match_option(answer, options)
    if opt is None and len(options) > 15 and answer != bank_mod.DECLINE_MARK:  # a long list: search it
        page.keyboard.type(str(answer)[:40])
        page.wait_for_timeout(800)
        options = [o.strip() for o in visible.all_inner_texts() if o.strip()]
        opt = bank_mod.match_option(answer, options)
    if opt is None:
        box.fill("")
        page.keyboard.press("Escape")
        return "needs_input", None
    visible.filter(has_text=opt).first.click()
    return "filled", opt


def _fill_field(page, f: dict, answer, resume_path: str):
    """Fill one field; returns (outcome, shown_answer)."""
    sel = lambda i: f'[data-jb="{i}"]'  # noqa: E731
    t = f["type"]
    if t == "file":
        page.set_input_files(sel(f["id"]), answer)
        return "filled", os.path.basename(answer)
    if t in ("select",):
        opt = bank_mod.match_option(answer, f["options"])
        if opt is None:
            return "needs_input", None
        page.select_option(sel(f["id"]), label=opt)
        return "filled", opt
    if t in ("radio", "buttons", "checkbox"):
        labels = [o["label"] for o in f["options"]]
        wanted = answer if t != "checkbox" else [a.strip() for a in str(answer).split(",")]
        picks = [bank_mod.match_option(w, labels) for w in (wanted if isinstance(wanted, list) else [wanted])]
        if not picks or any(p is None for p in picks):
            return "needs_input", None
        for p in picks:
            page.click(sel(next(o["id"] for o in f["options"] if o["label"] == p)), force=True)
        return "filled", ", ".join(picks)
    if t == "checkbox_single":
        yes = bank_mod.fold(answer) in ("yes", "sim", "true", "i agree", "agree")
        no = bank_mod.fold(answer) in ("no", "nao", "false")
        if not (yes or no):
            return "needs_input", None
        page.set_checked(sel(f["options"][0]["id"]), yes, force=True)
        return "filled", "checked" if yes else "unchecked"
    if t == "combobox":
        return _fill_combobox(page, sel(f["id"]), answer)
    if answer == bank_mod.DECLINE_MARK:  # a free-text self-identification field: leave it empty
        return ("needs_input", None) if f["required"] else ("skipped", None)
    page.fill(sel(f["id"]), str(answer))
    return "filled", str(answer)


def fill_page(page, bank: dict, cover_note: str, resume_path: str):
    """Answer every field on the open form. Returns the field log (list of dicts)."""
    log = []
    for f in page.evaluate(EXTRACT_JS):
        question = f.get("label") or f.get("name") or "(unlabelled)"
        if f["type"] == "file" and bank_mod.fold(question) in ("attach", "upload", "choose file", "browse", "select file"):
            question = f"{f.get('name') or 'file'} (file upload)"
        entry = {"question": question, "type": f["type"], "required": bool(f.get("required")), "answer": None, "source": None}
        if f["type"] == "password":
            entry.update(outcome="needs_input", source="login wall")
            log.append(entry)
            continue
        if f["type"] == "file":
            key, _ = bank_mod.classify(question)
            if key == "resume" or re.search(r"resume|\bcv\b|curr", (f.get("name") or "") + " " + question, re.I):
                answer, source = (resume_path, "config:resume_path") if resume_path and os.path.exists(resume_path) \
                    else (None, "no resume_path configured")
            else:
                answer, source = None, "file upload not in the bank"
        else:
            answer, source = bank_mod.resolve(question, bank, f["type"], cover_note)
        entry["source"] = source
        if answer is None:
            entry["outcome"] = "needs_input" if entry["required"] else "skipped"
        else:
            try:
                entry["outcome"], entry["answer"] = _fill_field(page, f, answer, resume_path)
            except Exception as e:  # noqa: BLE001 - a field we could not operate goes to the human
                entry["outcome"], entry["source"] = "needs_input", f"{source}; could not fill: {str(e).splitlines()[0][:120]}"
            if entry["outcome"] == "needs_input" and entry["source"] == source:
                entry["source"] = f"{source}; no offered option matches '{answer}'"
            if entry["outcome"] != "filled" and not entry["required"]:
                entry["outcome"] = "skipped"
        log.append(entry)
    return log


def _submit_and_verify(page, timeout_ms: int = 20000):
    """Click the form's submit button; True once a confirmation page shows. (ok, reason)."""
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
        return False, "no submit button found"
    btn.click()
    waited = 0
    while waited < timeout_ms:
        page.wait_for_timeout(500)
        waited += 500
        try:
            body = page.inner_text("body")
        except Exception:  # noqa: BLE001 - navigating
            continue
        if CONFIRM.search(body) or CONFIRM_URL.search(page.url):
            return True, "confirmation page seen"
        blocker = page.evaluate(BLOCKER_JS)
        if blocker:
            return False, f"{blocker} after submit: finish by hand"
    errors = page.locator('[class*="error"]:visible, [role="alert"]:visible').all_inner_texts()
    return False, "no confirmation page" + (f"; form errors: {'; '.join(e.strip() for e in errors if e.strip())[:300]}" if errors else "")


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


def fill_job(conn, job_id: int, mode: str = "review", settings: dict = None, bank: dict = None,
             context=None, apps_dir: str = None, fetch=fetch_public, url: str = None, submit: bool = False) -> dict:
    """Fill a job's application form. mode review: stop before submit; auto: submit when allowed.

    submit=True is the `submit` command: re-fill, require the same answers as the reviewed fill,
    then submit. Returns {"job_id", "status", "reason", "screenshot", "fields", "ats", "url"}.
    """
    settings = settings or load_settings()
    bank = bank if bank is not None else bank_mod.load_bank()
    job = _get_job(conn, job_id)
    action = "submit" if submit else "fill"
    if submit and job["status"] != "ready_to_submit":
        return {"job_id": job_id, "status": job["status"], "reason": "submit needs a job in ready_to_submit (fill it first)"}
    if not submit and job["status"] not in ("queued", "needs_input", "ready_to_submit"):
        return {"job_id": job_id, "status": job["status"], "reason": "fill needs a queued, needs_input or ready_to_submit job"}
    prep = prep_status(job_id, apps_dir)
    folder = job_folder(job, apps_dir)
    if url:
        ats, note = detect_ats(url)[0], ""
    else:
        ats, url, note = resolve_apply_url(job, fetch)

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
    try:
        found = _open_form(page, url, ats or "")
        ats = ats if ats in SUPPORTED_ATS else (found or None)
        if ats not in SUPPORTED_ATS:
            sheet = answer_sheet(job, bank, prep["cover_note"], folder, f"unsupported application page {urllib.parse.urlparse(url).netloc}")
            return finish("needs_input", f"unsupported ATS at {url}; answer sheet at {sheet}", _screenshot(page, folder, action))
        blocker = page.evaluate(BLOCKER_JS)
        if blocker:
            return finish("needs_input", f"{blocker}: finish by hand", _screenshot(page, folder, action))
        fields = fill_page(page, bank, prep["cover_note"] if prep["ok"] else "", settings["resume_path"])
        shot = _screenshot(page, folder, action)
        pending = [f for f in fields if f["outcome"] == "needs_input"]
        if not fields:
            return finish("needs_input", "no form fields found", shot, fields)
        if pending:
            return finish("needs_input", "answer needed: " + "; ".join(f"{f['question']} ({f['source']})" for f in pending), shot, fields)
        if submit:
            before = last_attempt(conn, job_id, "fill")
            reviewed = {(a["question"], a["answer"]) for a in (before or {}).get("answers", []) if a["outcome"] == "filled"}
            now = {(f["question"], f["answer"]) for f in fields if f["outcome"] == "filled"}
            if reviewed != now:
                return finish("needs_input", "the answers differ from the reviewed fill; fill and review again", shot, fields)
        elif mode == "auto":
            if submitted_today(conn) >= settings["daily_cap"]:
                return finish("ready_to_submit", f"daily cap of {settings['daily_cap']} reached: review and submit by hand", shot, fields)
        else:
            return finish("ready_to_submit", "filled; review the screenshot, then submit", shot, fields)
        ok, why = _submit_and_verify(page)
        after = _screenshot(page, folder, "confirmation" if ok else "submit-failed")
        if ok:
            return finish("submitted", why, after, fields)
        return finish("needs_input", f"submit not confirmed: {why}", after, fields)
    except PlaywrightMissing:
        raise
    except Exception as e:  # noqa: BLE001 - one broken page must not stop a run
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


def pending_questions(conn, job_id: int) -> list:
    last = last_attempt(conn, job_id)
    return [a for a in (last or {}).get("answers", []) if a["outcome"] == "needs_input"]
