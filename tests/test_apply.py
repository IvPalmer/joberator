"""Auto-apply checks: answer bank, classifier, strict option matching, queue, caps, logging, the
outcome report, LinkedIn routing, and (when Playwright and a Chromium are available) filling local
fixture forms that mimic Greenhouse, Lever and Ashby. Fake person, throwaway home, no network.

    mcp/.venv/bin/python tests/test_apply.py
    /usr/local/bin/python3 tests/test_apply.py   # a Python with playwright runs the browser part too
"""
import functools
import glob
import http.server
import json
import os
import shutil
import sys
import tempfile
import threading

REAL_HOME = os.path.expanduser("~")  # the Playwright browser cache lives here
os.environ["HOME"] = tempfile.mkdtemp()  # before import: the modules resolve ~/.joberator from it
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "mcp"))

import answers as A  # noqa: E402
import auto_apply as AA  # noqa: E402
import tracking  # noqa: E402

FIXTURES = os.path.join(ROOT, "tests", "fixtures", "apply")
with open(os.path.join(ROOT, "mcp", "answers.example.json")) as f:
    BANK = json.load(f)
APPS = os.path.join(os.environ["HOME"], ".joberator", "applications")
RESUME = os.path.join(os.environ["HOME"], "resume.pdf")
with open(RESUME, "wb") as f:
    f.write(b"%PDF-1.4 fake resume\n")

PROFILE_FACTS = [{"id": "F1", "text": "Data Engineer at Example Ltda (2019 - Present)", "where": "position"},
                 {"id": "F2", "text": "Built dbt models feeding the warehouse", "where": "position: Data Engineer"}]
PREP_OK = """# Data Engineer at Fakeco
## Eligibility
Eligible.
## Resume bullets
- Built dbt models feeding the warehouse [F2]
## Cover note
I build dbt models feeding the warehouse at Example Ltda and would like to do the same at Fakeco.
## Interview topics
- dbt
"""


def bank():
    return json.loads(json.dumps(BANK))


def make_prep(job_id, text=PREP_OK):
    folder = os.path.join(APPS, f"{job_id}-fakeco-data-engineer")
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "facts.json"), "w") as f:
        json.dump({"facts": PROFILE_FACTS}, f)
    with open(os.path.join(folder, "prep.md"), "w") as f:
        f.write(text)
    return folder


def new_db():
    return AA.connect(os.path.join(tempfile.mkdtemp(), "jobs.db"))


def add_job(conn, title="Data Engineer", url="https://boards.greenhouse.io/fakeco/jobs/1", score=80,
            eligibility="eligible", status="interested", source="greenhouse"):
    cur = conn.execute("INSERT INTO jobs (title, company, url, source, score, score_version, eligibility, status)"
                       " VALUES (?, 'Fakeco', ?, ?, ?, 3, ?, ?)", (title, url, source, score, eligibility, status))
    conn.commit()
    return cur.lastrowid


# --- classifier and bank ---------------------------------------------------------------------

def test_classify_english_and_portuguese():
    cases = {
        "First Name *": "first_name", "Sobrenome": "last_name", "Nome completo": "full_name",
        "Are you legally authorized to work in the United States?": "work_authorization",
        "Will you now or in the future require sponsorship for employment visa status?": "work_authorization",
        "Pretensão salarial (mensal)": "salary", "Disponibilidade para início": "notice_period",
        "Qual seu nível de inglês?": "english_level", "Are you willing to relocate?": "relocate",
        "Veteran Status": "veteran", "Gênero": "gender", "Você é PcD?": "disability", "Pronouns": "pronouns",
        "How did you hear about us?": "how_did_you_hear", "Como você soube da vaga?": "how_did_you_hear",
        "Were you referred by a current employee?": "referral", "Do you consent to a background check?": "background_check",
        "LinkedIn Profile": "linkedin", "Current company": "current_company", "GitHub URL": "github", "Why do you want to join Fakeco?": "why_us",
    }
    for q, key in cases.items():
        assert A.classify(q)[0] == key, (q, A.classify(q))
    assert A.classify("How many years of experience do you have with Apache Airflow?") == ("years_tech", "apache airflow")
    assert A.classify("Quantos anos de experiência com dbt?") == ("years_tech", "dbt")
    assert A.classify("What is your favourite colour?") == (None, None)
    # long questions that merely mention the current employer are not the employer's name
    assert A.classify("Are you subject to any employment agreements with your current employer?")[0] is None


def test_resolve_uses_only_the_bank():
    b = bank()
    assert A.resolve("Email *", b) == ("ana.example@example.com", "bank:email")
    # authorization and sponsorship only for exact templates naming one banked country
    assert A.resolve("Are you legally authorized to work in the United States?*", b)[0] == "No"
    assert A.resolve("Will you now or in the future require sponsorship to work in the U.S.?", b)[0] == "Yes"
    assert A.resolve("Do you require visa sponsorship to work in Brazil?", b) == ("No", "bank:work_authorization.brazil.sponsorship")
    for q in ("Do you require visa sponsorship for this role?",            # no country
              "Do you require visa sponsorship to work in Canada?",        # a country the bank does not hold
              "Are you authorized to work in the US without sponsorship?",  # two questions in one
              "Can you work in the United States without requiring a visa?",
              "Are you not authorized to work in Brazil?",                  # negation
              "Are you authorized to work in South America?",               # a region
              "Are you authorized to work for us?",
              "Will you require sponsorship to remain in your current location?"):
        assert A.resolve(q, b)[0] is None, (q, A.resolve(q, b))
    # the human's answer is kept for that exact question (and option set) and comes first
    A.set_answer(b, "No", question="Can you work in the United States without requiring a visa?", options=["Yes", "No"])
    assert A.resolve("Can you work in the United States without requiring a visa?*", b, "select", options=["No", "Yes"]) == ("No", "bank:question")
    assert A.resolve("Can you work in the United States without requiring a visa?", b, "select", options=["Y", "N"])[0] is None
    assert A.resolve("How many years of experience with Python?", b) == ("6", "bank:years_by_technology.python")
    assert A.resolve("How many years of experience with Rust?", b)[0] is None  # unknown tech: ask
    # salary: the banked currency only; a number field must name currency and period
    assert A.resolve("Desired salary", b)[0] == "USD 90,000 per year"
    assert A.resolve("Desired salary", b, "number")[0] is None
    assert A.resolve("Expected monthly salary in BRL", b, "number")[0] is None
    assert A.resolve("Pretensão salarial mensal (R$)", b)[0] is None
    assert A.resolve("Expected annual salary (USD)", b, "number") == ("90000", "bank:salary")
    # same currency, other period: exact conversion, marked converted (review-only)
    assert A.resolve("Expected monthly salary (USD)", b, "number") == ("7500", "bank:salary converted year->month")
    assert A.resolve("Hourly rate in USD", b, "number")[0] is None
    nb = bank()
    nb["answers"]["salary"].pop("period")  # never assume annual
    assert A.resolve("What are your salary expectations?", nb)[0] is None
    assert A.resolve("Gender", b) == (A.DECLINE_MARK, "default:decline")
    # how did you hear / referral / background check / consent: the human, unless banked
    for q in ("How did you hear about us?", "Were you referred?", "Background check consent", "I agree to the privacy policy"):
        assert A.resolve(q, b)[0] is None and "ask the human" in A.resolve(q, b)[1], q
    A.set_answer(b, "LinkedIn", key="how_did_you_hear")
    assert A.resolve("How did you hear about us?", b) == ("LinkedIn", "bank:how_did_you_hear")
    # free text only from a checked cover note
    assert A.resolve("Why do you want to join us?", b)[0] is None
    assert A.resolve("Cover letter", b, cover_note="note") == ("note", "prep:cover_note")
    # an exact question the human answered once wins
    A.set_answer(b, "Metabase", question="What is your favourite tool?")
    assert A.resolve("What is your  favourite tool? ", b) == ("Metabase", "bank:question")


def test_bank_roundtrip_is_private():
    path = os.path.join(tempfile.mkdtemp(), "answers.json")
    b = A.load_bank(path)
    assert b == {"answers": {}, "questions": {}}
    A.save_bank(A.set_answer(b, "2 weeks", key="notice_period"), path)
    assert A.load_bank(path)["answers"]["notice_period"] == "2 weeks"
    assert oct(os.stat(path).st_mode)[-3:] == "600"


def test_cache_preserves_comparisons_and_option_meaning():
    for left, right in (("> 5 years", "< 5 years"), ("≤ 5 years", "≥ 5 years"),
                        ("5+ years", "5 years"), ("50%", "50"), ("$50", "50"),
                        ("3-5 years", "3/5 years"), ("at least 5", "less than 5"),
                        ("more than 5", "no more than 5")):
        b = {"answers": {}, "questions": {}}
        A.set_answer(b, "Yes", question=left)
        assert A.resolve(right, b)[0] is None, (left, right)
        A.set_answer(b, left, question="Choose a threshold", options=[left, "Other"])
        assert A.resolve("Choose a threshold", b, options=[right, "Other"])[0] is None
    # Delimiters in labels cannot impersonate another option set.
    assert A.question_key("Q", ["a | b", "c"]) != A.question_key("Q", ["a", "b | c"])
    # Old punctuation-losing cache entries cannot authorize a new answer.
    assert A.resolve("< 5 years", {"questions": {"5 years": "Yes"}})[0] is None


def test_qualified_options_need_explicit_per_key_synonyms_or_human_pick():
    q = "Are you legally authorized to work in Brazil?"
    qualified = "Yes, I am a US citizen or permanent resident"
    options = [qualified, "No"]
    assert A.match_option("Yes", options) is None
    assert A.match_option("Yes", ["Yes!", "No"]) is None
    assert A.match_option("  YES ", [" yes  ", "No"]) == " yes  "
    assert A.match_option("5", ["> 5", "< 5"]) is None
    b = bank()

    class Page:
        value = ""

        def select_option(self, selector, label=None, **kwargs):
            self.value = label or ""

        def eval_on_selector(self, selector, script):
            return self.value

    f = {"type": "select", "label": q, "required": False, "id": "auth", "options": options}
    e = AA._process_field(Page(), f, b, "", "")
    assert e["outcome"] == "needs_input" and qualified in e["source"], e
    single = {"type": "checkbox_single", "options": [{"id": "claim", "label": qualified}]}

    class CheckboxPage:
        checked = False

        def set_checked(self, selector, value, **kwargs):
            self.checked = value

    checkbox = CheckboxPage()
    assert AA._fill_field(checkbox, single, "Yes")[0] == "needs_input"
    assert not checkbox.checked
    assert AA._fill_field(checkbox, single, qualified) == ("filled", "checked")
    A.set_answer(b, qualified, question=q, options=options)
    assert A.resolve(q, b, "select", options=list(reversed(options))) == (qualified, "bank:question")
    e = AA._process_field(Page(), f, b, "", "")
    assert e["outcome"] == "filled" and e["answer"] == qualified, e
    assert A.resolve(q, b, "select", options=[qualified + " (verified)", "No"]) == ("Yes", "bank:work_authorization.brazil.authorized")
    # A question-only answer does not authorize a newly qualified option set.
    A.set_answer(b, qualified, question=q)
    assert A.resolve(q, b, "select", options=[qualified + " (verified)", "No"])[0] == "Yes"


def test_option_synonyms_are_explicit_and_scoped_to_the_banked_key():
    b = bank()
    b["option_synonyms"] = {"contractor_ok": {"Yes": ["Sim"]}}
    f = {"type": "radio", "label": "Are you open to working as an independent contractor?",
         "required": True, "options": [{"id": "a", "label": "Sim"}, {"id": "b", "label": "Não"}]}

    class Page:
        checked = ""

        def click(self, selector, **kwargs):
            self.checked = selector

        def is_checked(self, selector):
            return selector == self.checked

    e = AA._process_field(Page(), f, b, "", "")
    assert e["outcome"] == "filled" and e["answer"] == "Sim", e
    f["label"] = "Are you open to working remotely?"
    e = AA._process_field(Page(), f, b, "", "")
    assert e["outcome"] == "needs_input" and "Sim" in e["source"], e


def test_final_readback_checks_current_group_options_and_selections():
    # A later field's change handler mutates an already-filled languages group.
    for group_type, change in ((group_type, change) for group_type in ("checkbox", "radio", "buttons")
                               for change in ("add_checked", "add_unchecked", "relabel", "replace_id", "selection", "remove")):
        class Page:
            def __init__(self):
                self.group = {"type": group_type, "label": "What languages do you speak?",
                              "required": False, "options": [{"id": "en", "label": "English"},
                                                            {"id": "es", "label": "Spanish"}]}
                self.checked = {"en": False, "es": False}
                self.email = ""

            def evaluate(self, script):
                if script == AA.EXTRACT_JS:
                    return json.loads(json.dumps([self.group, {"type": "text", "label": "Email",
                                                              "id": "email", "required": True}]))

            def set_checked(self, selector, value, **kwargs):
                self.checked[selector.split('"')[1]] = value

            def is_checked(self, selector):
                return self.checked[selector.split('"')[1]]

            def click(self, selector, **kwargs):
                self.set_checked(selector, True)

            def eval_on_selector(self, selector, script):
                assert script == AA.BUTTON_ON_JS
                return self.is_checked(selector)

            def fill(self, selector, value):
                self.email = value
                if change.startswith("add_"):
                    self.group["options"].append({"id": "pt", "label": "Portuguese"})
                    self.checked["pt"] = change == "add_checked"
                elif change == "relabel":
                    self.group["options"][0]["label"] = "English and Portuguese"
                elif change == "replace_id":
                    self.group["options"][1]["id"] = "es-new"
                    self.checked["es-new"] = False
                elif change == "selection":
                    self.checked["es"] = True
                else:
                    self.group["options"].pop()

            def input_value(self, selector):
                return self.email

            def wait_for_timeout(self, ms):
                pass

        b = bank()
        b["answers"]["languages"] = ["English"]
        fields = AA.fill_page(Page(), b, "", "")
        group = fields[0]
        assert group["outcome"] == "needs_input", (change, fields)
        if change == "add_checked":
            assert "Portuguese" in group["answer"] and "Portuguese" in group["source"], group


def test_strict_option_matching():
    assert A.match_option("Yes", ["Yes", "No"]) == "Yes"
    assert A.match_option("Yes", ["Yes, I am authorized", "No, I am not"]) is None
    assert A.match_option("Yes", ["Sim", "Não"]) is None
    assert A.match_option("Yes", ["Sim", "Não"], {"Yes": ["Sim"]}) == "Sim"
    assert A.match_option("No", ["Yes", "No", "Not sure"]) == "No"
    assert A.match_option("6", ["0-2 years", "3-5 years", "6+ years"]) is None
    assert A.match_option("3", ["Menos de 2 anos", "2 a 4 anos", "5 ou mais"]) is None
    assert A.match_option("6", ["0-2 years", "3-5 years", "6+ years"], {"6": ["6+ years"]}) == "6+ years"
    assert A.match_option("Yes", ["Yes", "Sim"], {"Yes": ["Sim"]}) is None
    assert A.match_option("Brazil", ["Brazil", "Brazil (other)"]) == "Brazil"
    # never a guess: no option, or two candidates
    assert A.match_option("Fluent", ["Basic", "Intermediate", "Advanced"]) is None
    assert A.match_option("Yes", ["Yes, full time", "Yes, part time", "No"]) is None
    assert A.match_option("4", ["1-4", "4-8"]) is None
    assert A.match_option(A.DECLINE_MARK, ["Male", "Female", "Decline To Self Identify"]) == "Decline To Self Identify"
    assert A.match_option(A.DECLINE_MARK, ["Yes", "No", "I don't wish to answer"]) == "I don't wish to answer"
    assert A.match_option(A.DECLINE_MARK, ["Sim", "Não", "Prefiro não informar"]) == "Prefiro não informar"
    assert A.match_option(A.DECLINE_MARK, ["Male", "Female"]) is None


# --- queue, routing, report ----------------------------------------------------------------------

def test_queue_needs_eligible_score_and_checked_prep():
    conn = new_db()
    ok = add_job(conn)
    low = add_job(conn, score=40)
    unsure = add_job(conn, eligibility="uncertain")
    noprep = add_job(conn)
    badprep = add_job(conn)
    for j in (ok, low, unsure):
        make_prep(j)
    make_prep(badprep, PREP_OK.replace("[F2]", "[F9]"))
    out = AA.queue(conn, {**AA.DEFAULTS, "min_score": 60})
    assert [j["id"] for j in out["queued"]] == [ok], out
    reasons = {j["id"]: j["reason"] for j in out["skipped"]}
    assert "below 60" in reasons[low] and "uncertain" in reasons[unsure]
    assert "no prep" in reasons[noprep] and "prep check fails" in reasons[badprep], reasons
    hist = conn.execute("SELECT from_status, to_status FROM status_history WHERE job_id = ? ORDER BY id", (ok,)).fetchall()
    assert [tuple(h) for h in hist][-1] == ("interested", "queued")
    assert AA.last_attempt(conn, ok)["result"] == "queued"


def test_prep_needs_a_cover_note():
    folder = make_prep(9001, PREP_OK.split("## Cover note")[0])
    assert AA.prep_status(9001)["reason"] == "prep.md has no cover note", folder
    make_prep(9002)
    st = AA.prep_status(9002)
    assert st["ok"] and st["cover_note"].startswith("I build dbt models")


def test_detect_ats_and_form_urls():
    assert AA.detect_ats("https://boards.greenhouse.io/fakeco/jobs/123")[0] == "greenhouse"
    assert AA.detect_ats("https://job-boards.greenhouse.io/fakeco/jobs/123")[0] == "greenhouse"
    assert AA.detect_ats("https://jobs.lever.co/fakeco/abc-123") == ("lever", "https://jobs.lever.co/fakeco/abc-123/apply")
    assert AA.detect_ats("https://jobs.lever.co/fakeco/abc-123/apply")[1].count("/apply") == 1
    assert AA.detect_ats("https://jobs.ashbyhq.com/fakeco/uuid-1") == ("ashby", "https://jobs.ashbyhq.com/fakeco/uuid-1/application")
    assert AA.detect_ats("https://fakeco.com/careers?gh_jid=4455")[0] == "greenhouse_embed"
    assert AA.detect_ats("https://www.linkedin.com/jobs/view/123")[0] == "linkedin"
    assert AA.detect_ats("https://fakeco.wd1.myworkdayjobs.com/x")[0] is None


LINKEDIN_EXTERNAL = """<html><body><code id="applyUrl" style="display: none"><!--"https://www.linkedin.com/jobs/view/externalApply/123?url=https%3A%2F%2Fjobs%2Elever%2Eco%2Ffakeco%2Fabc-123%3Flever-source%3DLinkedIn&amp;urlHash=x"--></code></body></html>"""
LINKEDIN_EASY = """<html><body><button class="jobs-apply-button">Easy Apply</button></body></html>"""


def test_linkedin_routes_to_the_external_ats_or_an_answer_sheet():
    pages = []

    def fetch(url):
        pages.append(url)
        return LINKEDIN_EXTERNAL
    ats, url, note = AA.resolve_apply_url({"url": "https://www.linkedin.com/jobs/view/senior-data-engineer-at-fakeco-123?trk=x"}, fetch)
    assert pages == ["https://www.linkedin.com/jobs/view/123/"]
    assert ats == "lever" and url == "https://jobs.lever.co/fakeco/abc-123/apply?lever-source=LinkedIn", (ats, url)

    conn = new_db()
    job = add_job(conn, url="https://www.linkedin.com/jobs/view/456", status="queued", source="linkedin")
    make_prep(job)
    r = AA.fill_job(conn, job, settings=AA.DEFAULTS, bank=bank(), fetch=lambda u: LINKEDIN_EASY)
    assert r["status"] == "needs_input" and "Easy Apply" in r["reason"], r
    sheet = open(r["reason"].split("answer sheet at ")[1]).read()
    assert "ana.example@example.com" in sheet and "I build dbt models" in sheet and "nothing was submitted" in sheet
    assert conn.execute("SELECT status FROM jobs WHERE id = ?", (job,)).fetchone()[0] == "needs_input"


def test_outcome_report_counts_submitted_by_mode_and_ats():
    conn = new_db()
    auto = add_job(conn, status="interested")
    review = add_job(conn, status="interested")
    manual = add_job(conn, status="interested")
    for j in (auto, review):
        AA.set_status(conn, j, "submitted")
    AA.log_attempt(conn, auto, "fill", "submitted", "auto", "lever")
    AA.log_attempt(conn, review, "submit", "submitted", "review", "greenhouse")
    AA.set_status(conn, review, "interviewing")
    AA.set_status(conn, manual, "applied")
    rep = tracking.outcome_report(conn)
    assert rep["totals"]["applied"] == 3 and rep["totals"]["interviews"] == 1, rep
    modes = {r["key"]: (r["applied"], r["interviews"]) for r in rep["by_apply_mode"]}
    assert modes == {"full-auto": (1, 0), "review": (1, 1), "manual": (1, 0)}, modes
    ats = {r["key"]: r["applied"] for r in rep["by_ats"]}
    assert ats == {"lever": 1, "greenhouse": 1, "none": 1}, ats


def test_submitted_today_counts_the_cap():
    conn = new_db()
    j = add_job(conn)
    for _ in range(3):
        AA.log_attempt(conn, j, "submit", "submitted", "review", "greenhouse")
    AA.log_attempt(conn, j, "fill", "ready_to_submit", "review", "greenhouse")
    AA.log_attempt(conn, j, "submit", "submit_failed", "review", "greenhouse")
    assert AA.submitted_today(conn) == 3
    AA.log_attempt(conn, j, "submit", "outcome_unknown", "auto", "greenhouse")  # may have gone through
    assert AA.submitted_today(conn) == 4 and AA.quarantined(conn, j)


def test_settings_defaults_and_overrides():
    path = os.path.join(tempfile.mkdtemp(), "config.json")
    assert AA.load_settings(path)["daily_cap"] == 10
    with open(path, "w") as f:
        json.dump({"auto_apply": {"daily_cap": 3, "resume_path": "~/cv.pdf"}}, f)
    s = AA.load_settings(path)
    assert s["daily_cap"] == 3 and s["resume_path"] == os.path.expanduser("~/cv.pdf") and s["min_score"] == 60


# --- browser: fixture forms ----------------------------------------------------------------------

def browser_settings():
    try:
        import playwright.sync_api  # noqa: F401
    except ImportError:
        return None
    exe = os.environ.get("JOBERATOR_CHROMIUM") or next(iter(sorted(glob.glob(os.path.join(
        REAL_HOME, "Library/Caches/ms-playwright/chromium_headless_shell-*/*/chrome-headless-shell")), reverse=True)), "")
    if not exe:
        return None
    return {**AA.DEFAULTS, "browser_executable": exe, "resume_path": RESUME, "daily_cap": 10,
            "browser_profile": os.path.join(os.environ["HOME"], ".joberator", "browser", "profile")}


def serve_fixtures():
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass
    handler = functools.partial(Quiet, directory=FIXTURES)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def browser_tests(settings, base):
    def job(conn, name, url=None):
        j = add_job(conn, url=url or f"{base}/{name}.html", status="queued", source=name)
        make_prep(j)
        return j

    def by_q(result):
        return {f["question"].replace("*", "").replace("✱", "").strip(): f for f in result["fields"]}

    def status(conn, j):
        return conn.execute("SELECT status FROM jobs WHERE id = ?", (j,)).fetchone()[0]

    # Changing any part of an existing option set must block auto-submit, even if unselected.
    dynamic_bank = bank()
    dynamic_bank["answers"]["languages"] = ["English"]
    for change in ("add_checked", "add_unchecked", "relabel", "replace_id", "selection", "remove"):
        conn = new_db()
        j = job(conn, "gh-options-handler", f"{base}/gh-options-handler.html?mode={change}")
        r = AA.fill_job(conn, j, "auto", settings, dynamic_bank)
        assert r["status"] == "needs_input", (change, r)
        group = by_q(r)["What languages do you speak?"]
        assert group["outcome"] == "needs_input", (change, group)
        if change == "add_checked":
            assert "Portuguese" in group["answer"] and "Portuguese" in group["source"], group
        assert not conn.execute("SELECT 1 FROM application_attempts WHERE job_id = ? AND result = 'outcome_unknown'", (j,)).fetchone()

    conn = new_db()
    qualified_bank = bank()
    j = job(conn, "gh-qualified-option")
    r = AA.fill_job(conn, j, "auto", settings, qualified_bank)
    qualified = "Yes, I am a US citizen or permanent resident"
    assert r["status"] == "needs_input" and qualified in r["reason"], r
    A.set_answer(qualified_bank, qualified, question="Are you legally authorized to work in Brazil?",
                 options=[qualified, "No"])
    r = AA.fill_job(conn, j, "review", settings, qualified_bank)
    assert r["status"] == "ready_to_submit" and r["fields"][0]["answer"] == qualified, r

    # Greenhouse, review mode: consent checkbox is required and not banked -> needs_input
    conn = new_db()
    b = bank()
    # These fixture labels are explicitly verified, rather than inferred numeric ranges.
    b["option_synonyms"] = {"years_by_technology.python": {"6": ["6+ years"]},
                            "years_by_technology.dbt": {"3": ["2 a 4 anos"]},
                            "privacy_consent": {"Yes": ["I consent to the processing of my personal data for this application *"]}}
    gh = job(conn, "greenhouse")
    r = AA.fill_job(conn, gh, "review", settings, b)
    assert r["status"] == "needs_input" and "consent" in r["reason"], r
    assert os.path.exists(r["screenshot"])
    # the human answers once; the bank keeps it; the next fill is clean
    A.set_answer(b, "Yes", key="privacy_consent")
    r = AA.fill_job(conn, gh, "review", settings, b)
    assert r["status"] == "ready_to_submit", r
    f = by_q(r)
    assert f["First Name"]["answer"] == "Ana" and f["First Name"]["source"] == "bank:first_name"
    assert f["Resume/CV"]["answer"] == f"resume.pdf sha256:{AA._sha256(RESUME)}", f["Resume/CV"]
    assert f["Are you legally authorized to work in the United States?"]["answer"] == "No"
    assert f["Will you now or in the future require sponsorship to work in the United States?"]["answer"] == "Yes"
    assert f["How many years of experience do you have with Python?"]["answer"] == "6+ years"
    assert f["Are you open to working as an independent contractor?"]["answer"] == "Yes"
    assert f["Cover Letter"]["source"] == "prep:cover_note"
    # #4: the exact option, not the first one containing the text, and it reads back
    assert f["What is your current country of residence?"]["answer"] == "Brazil"
    assert "(unlabelled)" not in f and "requiredInput" not in str(r["fields"])
    # #3: ATS prefills on questions the bank cannot answer are cleared and recorded empty
    assert f["How did you hear about this job?"]["outcome"] == "skipped" and f["How did you hear about this job?"]["answer"] == ""
    assert f["Which office would you like to be attached to?"]["answer"] == ""
    # #5: checkboxes set explicitly: English stays on, Portuguese on, preselected Spanish off
    assert f["What languages do you speak?"]["answer"] == "English (fluent), Portuguese (native)", f["What languages do you speak?"]
    assert f["Gender"]["answer"] == "Decline To Self Identify" and f["Veteran Status"]["answer"] == "I don't wish to answer"
    assert f["Disability Status"]["answer"] == "I do not want to answer"
    rows = conn.execute("SELECT question, answer, source, outcome FROM application_answers WHERE job_id = ?", (gh,)).fetchall()
    assert any(r_["source"] == "default:decline" for r_ in rows) and len(rows) > 15
    assert status(conn, gh) == "ready_to_submit"
    # #7: the resume changed after review -> refused
    with open(RESUME, "ab") as fh:
        fh.write(b"edited\n")
    r = AA.submit_job(conn, gh, settings=settings, bank=b)
    assert r["status"] == "needs_input" and "differs from the reviewed fill" in r["reason"], r
    r = AA.fill_job(conn, gh, "review", settings, b)
    assert r["status"] == "ready_to_submit", r
    r = AA.submit_job(conn, gh, settings=settings, bank=b)
    assert r["status"] == "submitted" and r["reason"] == "greenhouse confirmation seen", r
    assert AA.submit_job(conn, gh, settings=settings, bank=b)["reason"].startswith("submit needs")

    # #7: submit goes to the reviewed URL, not the job's own one
    other = job(conn, "x", url=f"{base}/lever.html")
    assert AA.fill_job(conn, other, "review", settings, b, url=f"{base}/greenhouse.html")["status"] == "ready_to_submit"
    r = AA.submit_job(conn, other, settings=settings, bank=b)
    assert r["status"] == "submitted" and r["url"] == f"{base}/greenhouse.html", r

    # Lever: unknown required question -> needs_input, answered once -> ready; PT radio ranges
    lv = job(conn, "lever")
    r = AA.fill_job(conn, lv, "auto", settings, b)
    assert r["status"] == "needs_input" and "favourite internal tool" in r["reason"], r
    assert [p["question"] for p in AA.pending_questions(conn, lv)] == [
        "What is your favourite internal tool at your current job?✱"]
    A.set_answer(b, "Metabase", question="What is your favourite internal tool at your current job?✱")
    # #6: auto mode never submits generated free text (the cover note answers "why Fakeco")
    r = AA.fill_job(conn, lv, "auto", settings, b)
    assert r["status"] == "ready_to_submit" and "never submits generated" in r["reason"], r
    f = by_q(r)
    assert f["Quantos anos de experiência com dbt?"]["answer"] == "2 a 4 anos"
    assert f["Full name"]["answer"] == "Ana Example" and f["Why do you want to join Fakeco?"]["source"] == "prep:cover_note"
    assert f["Gender"]["answer"] == "Decline to self-identify"
    r = AA.submit_job(conn, lv, settings=settings, bank=b)  # the human reviewed it
    assert r["status"] == "submitted" and r["reason"] == "lever confirmation seen", r

    # Ashby: yes/no buttons, optional pronouns left empty; auto submits (nothing generated)
    ab = job(conn, "ashby")
    r = AA.fill_job(conn, ab, "auto", {**settings, "daily_cap": 4}, b)
    assert r["status"] == "submitted", r
    f = by_q(r)
    assert f["Do you require visa sponsorship to work in Brazil?"]["answer"] == "No"
    assert f["Pronouns"]["outcome"] == "skipped" and f["Location"]["answer"].startswith("Sao Paulo")
    # the cap (4 submitted today) sends the next one to review
    ab2 = job(conn, "ashby")
    r = AA.fill_job(conn, ab2, "auto", {**settings, "daily_cap": 4}, b)
    assert r["status"] == "ready_to_submit" and "daily cap" in r["reason"], r

    # #1: a failing screenshot after confirmation does not lose the submission
    ab3 = job(conn, "ashby")
    real = AA._screenshot
    AA._screenshot = lambda page, folder, action: (_ for _ in ()).throw(OSError("disk full")) \
        if action == "confirmation" else real(page, folder, action)
    try:
        r = AA.fill_job(conn, ab3, "auto", settings, b)
    finally:
        AA._screenshot = real
    assert r["status"] == "submitted" and status(conn, ab3) == "submitted", r
    assert AA.last_attempt(conn, ab3)["result"] == "submitted"

    # #3: a prefilled radio the bank cannot answer cannot be cleared -> needs_input
    pr = job(conn, "prefilled-radio")
    r = AA.fill_job(conn, pr, "auto", settings, b)
    assert r["status"] == "needs_input" and "could not be cleared" in r["reason"], r

    # #9: an error page whose text mentions "application has been received" is not a submission
    er = job(conn, "gh-errors")
    r = AA.fill_job(conn, er, "auto", settings, b)
    assert r["status"] == "needs_input" and r["reason"].startswith("the form shows errors"), r
    assert AA.last_attempt(conn, er)["result"] == "submit_failed" and not AA.quarantined(conn, er)

    # #1/#9: no ATS success state (only "thank you" text) -> outcome unknown, quarantined, never retried
    un = job(conn, "gh-unknown")
    before = AA.submitted_today(conn)
    r = AA.fill_job(conn, un, "auto", {**settings, "daily_cap": 99}, b)
    assert r["status"] == "needs_input" and r["reason"].startswith("submission outcome unknown"), r
    assert AA.quarantined(conn, un) and AA.submitted_today(conn) == before + 1
    again = AA.fill_job(conn, un, "auto", {**settings, "daily_cap": 99}, b)
    assert again["reason"].startswith("submission outcome unknown") and "fields" not in again, again
    AA.set_status(conn, un, "interested")  # the human checked; queueing it again lifts the quarantine
    AA.queue(conn, {**AA.DEFAULTS, "min_score": 60})
    assert not AA.quarantined(conn, un)

    # round 2 #2/#3: values are compared exactly, and again once every change handler has run
    hb = bank()
    hb["answers"]["last_name"] = "Exa-mple"
    hd = job(conn, "gh-handler")
    r = AA.fill_job(conn, hd, "auto", settings, hb)
    f = by_q(r)
    assert r["status"] == "needs_input", r
    assert f["Last Name"]["outcome"] == "needs_input" and "reads back 'Exa_mple'" in f["Last Name"]["source"], f["Last Name"]
    assert f["First Name"]["outcome"] == "needs_input" and "Someone Else" in f["First Name"]["source"], f["First Name"]
    assert f["Referral code"]["outcome"] == "skipped" and f["Referral code"]["answer"] == "", f  # revealed later, cleared

    # round 2 #4: a hidden confirmation element on the form page is not success
    hc = job(conn, "gh-hidden-confirm")
    r = AA.fill_job(conn, hc, "auto", {**settings, "daily_cap": 99}, b)
    assert r["status"] == "needs_input" and r["reason"].startswith("submission outcome unknown"), r

    # captcha -> needs_input, never bypassed
    cp = job(conn, "captcha")
    r = AA.fill_job(conn, cp, "auto", settings, b)
    assert r["status"] == "needs_input" and r["reason"].startswith("captcha"), r

    rep = tracking.outcome_report(conn)
    assert {x["key"]: x["applied"] for x in rep["by_apply_mode"]} == {"review": 3, "full-auto": 2}, rep["by_apply_mode"]
    print("ok browser fixtures (greenhouse, lever, ashby, prefills, errors, unknown outcome, captcha)")


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    for name, fn in tests:
        fn()
        print(f"ok {name}")
    settings = browser_settings()
    if settings is None:
        print("SKIP browser fixtures: Playwright or a Chromium build is not installed")
    else:
        srv, base = serve_fixtures()
        try:
            browser_tests(settings, base)
        finally:
            srv.shutdown()
    shutil.rmtree(os.environ["HOME"], ignore_errors=True)
