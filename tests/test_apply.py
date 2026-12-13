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
    A.set_answer(b, "No", question="Can you work in the United States without requiring a visa?", options=["Yes", "No"], context=answer_context())
    assert A.resolve("Can you work in the United States without requiring a visa?*", b, "select", options=["No", "Yes"], context=answer_context()) == ("No", "bank:question")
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
    A.set_answer(b, "Metabase", question="What is your favourite tool?", context=answer_context())
    assert A.resolve("What is your  favourite tool? ", b, context=answer_context()) == ("Metabase", "bank:question")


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
        A.set_answer(b, "Yes", question="Would you accept a threshold of " + left, context=answer_context())
        assert A.resolve("Would you accept a threshold of " + left, b, context=answer_context())[0] == "Yes"
        assert A.resolve("Would you accept a threshold of " + right, b, context=answer_context())[0] is None, (left, right)
        A.set_answer(b, left, question="Which threshold applies to this experience requirement?", options=[left, "Other"], context=answer_context())
        assert A.resolve("Which threshold applies to this experience requirement?", b, options=[right, "Other"], context=answer_context())[0] is None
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
        url = "https://boards.greenhouse.io/fakeco/jobs/1"

        def select_option(self, selector, label=None, **kwargs):
            self.value = label or ""

        def eval_on_selector(self, selector, script):
            return self.value

    f = {"type": "select", "label": q, "required": False, "id": "auth", "field_id": "id:question", "options": options}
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
    A.set_answer(b, qualified, question=q, options=options, context=answer_context())
    assert A.resolve(q, b, "select", options=list(reversed(options)), context=answer_context()) == (qualified, "bank:question")
    e = AA._process_field(Page(), f, b, "", "")
    assert e["outcome"] == "filled" and e["answer"] == qualified, e
    assert A.resolve(q, b, "select", options=[qualified + " (verified)", "No"]) == ("Yes", "bank:work_authorization.brazil.authorized")
    # A question-only answer does not authorize a newly qualified option set.
    A.set_answer(b, qualified, question=q, context=answer_context())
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


class PhoneWidgetPage:
    """The widget's UI contract, without requiring Playwright in the project's venv."""
    def __init__(self, mismatch=False):
        self.options = [{"id": "br", "label": "Brazil", "iso": "br", "dial_code": "55"},
                        {"id": "us", "label": "United States", "iso": "us", "dial_code": "1"}]
        self.fields = [{"type": "iti_country", "label": "Phone country", "id": "country",
                        "widget": "iti", "required": False, "options": self.options},
                       {"type": "iti_phone", "label": "Phone", "id": "phone", "widget": "iti", "required": False}]
        self.values = {"phone": "", "country": ""}
        self.selected = []
        self.mismatch = mismatch
        self.clicked = []

    def evaluate(self, script):
        if script == AA.EXTRACT_JS:
            return json.loads(json.dumps(self.fields))

    def eval_on_selector(self, selector, script):
        return {"options": self.options, "selected": self.selected,
                "button_labels": [f"{o['label']}: +{o['dial_code']}" for o in self.selected]}

    def locator(self, selector):
        page = self

        class Locator:
            def count(self):
                return 1

            def is_visible(self):
                return True

            def click(self):
                page.click(selector)

        return Locator()

    def click(self, selector):
        target = selector.split('"')[1]
        self.clicked.append(target)
        if target != "country":
            self.selected = [next(o for o in self.options if o["id"] == target)]

    def fill(self, selector, value):
        target = selector.split('"')[1]
        self.values[target] = f"({value[:2]}) {value[2:7]}-{value[7:]}" if target == "phone" and value.isdigit() else value
        if self.mismatch and target == "phone":
            self.selected = [self.options[1]]

    def input_value(self, selector):
        return self.values[selector.split('"')[1]]

    def wait_for_timeout(self, ms):
        pass


def test_iti_phone_selects_banked_country_and_verifies_national_digits():
    b = bank()
    b["answers"]["phone_country"] = {"iso": "br", "dial_code": "55"}
    page = PhoneWidgetPage()
    fields = AA.fill_page(page, b, "", "")
    assert all(f["outcome"] == "filled" for f in fields), fields
    assert fields[0]["answer"] == "br +55", fields
    assert fields[1]["answer"] == "(11) 90000-0000", fields
    assert page.clicked == ["country", "br"], page.clicked
    # Formatting tolerance is confined to the detected telephone widget.
    assert not AA._same("+55", "", "combobox")
    assert not AA._same("+55", "11900000000", "iti_phone")


def test_iti_phone_requires_country_bank_entry():
    b = bank()
    b["answers"].pop("phone_country", None)
    page = PhoneWidgetPage()
    fields = AA.fill_page(page, b, "", "")
    assert all(f["outcome"] == "needs_input" for f in fields), fields
    assert all("phone_country" in f["source"] for f in fields), fields
    assert not page.clicked and not page.values["phone"]


def test_iti_phone_requires_consistent_international_dial_code():
    b = bank()
    b["answers"]["phone_country"] = {"iso": "br", "dial_code": "1"}
    page = PhoneWidgetPage()
    fields = AA.fill_page(page, b, "", "")
    assert all(f["outcome"] == "needs_input" for f in fields), fields
    assert not page.clicked and not page.values["phone"]


def test_iti_phone_rechecks_country_after_filling():
    b = bank()
    b["answers"]["phone_country"] = {"iso": "br", "dial_code": "55"}
    fields = AA.fill_page(PhoneWidgetPage(mismatch=True), b, "", "")
    assert fields[0]["outcome"] == "needs_input", fields
    assert fields[1]["outcome"] == "needs_input", fields


def test_iti_country_readback_needs_country_evidence():
    page = PhoneWidgetPage()
    state = {"options": page.options, "selected": [], "button_labels": ["+55", "Select country"]}
    page.eval_on_selector = lambda selector, script: state
    assert AA._read_phone_country(page, "iti") == ""  # a dial code alone proves no country
    state["button_labels"] = ["Brazil: +55"]
    assert AA._read_phone_country(page, "iti") == "br +55"
    state["selected"] = [page.options[1]]
    try:
        AA._read_phone_country(page, "iti")
    except ValueError:
        pass
    else:
        raise AssertionError("a US selection with a Brazil button label must be rejected")


class ReactPhonePage:
    """A visible country combobox paired with a phone and an unusable hidden iti button."""
    def __init__(self, options=None, mismatch=False, dial_only=False, hidden_country=""):
        self.fields = [{"type": "phone_country_combo", "label": "Country", "id": "country",
                        "phone_block": "block", "required": False},
                       {"type": "iti_phone", "label": "Phone", "id": "phone", "required": False,
                        "country_control": "country"}]
        self.options = options if options is not None else ["Brazil +1", "Portugal +351", "Brazil +55"]
        self.country = ""
        self.phone = ""
        self.search = ""
        self.mismatch = mismatch
        self.dial_only = dial_only
        self.hidden_country = hidden_country
        self.typed = []
        self.picked = []
        self.keyboard = self

    def evaluate(self, script):
        if script == AA.EXTRACT_JS:
            return json.loads(json.dumps(self.fields))

    def eval_on_selector(self, selector, script):
        if script == AA.COMBOBOX_VALUE_JS:
            return self.country
        return {"values": [self.hidden_country] if self.hidden_country else [], "selected": [], "countries": []}

    def press(self, key):
        pass

    def type(self, text):
        self.search = text

    def locator(self, selector):
        page = self

        class Locator:
            def focus(self):
                pass

            def get_attribute(self, name):
                return "country-menu" if name == "aria-controls" else None

            def all_inner_texts(self):
                return [o for o in page.options if page.search.lower() in o.lower()]

            def nth(self, index):
                self.index = index
                return self

            def click(self):
                label = self.all_inner_texts()[self.index]
                page.country = "+" + label.rsplit("+", 1)[1] if page.dial_only else label
                page.picked.append(label)
                page.search = ""

            def fill(self, text):
                page.search = text

        return Locator()

    def fill(self, selector, value):
        assert selector == '[data-jb="phone"]', selector
        self.typed.append(value)
        self.phone = f"({value[:2]}) {value[2:7]}-{value[7:]}"
        if self.mismatch:
            self.country = "Portugal +351"

    def input_value(self, selector):
        return self.phone

    def wait_for_timeout(self, ms):
        pass


def react_phone_bank():
    b = bank()
    b["answers"]["country"] = "Portugal"  # residence must never answer the phone-country control
    b["answers"]["phone_country"] = {"iso": "br", "name": "Brazil", "dial_code": "55"}
    return b


def test_react_phone_country_uses_exact_banked_name_and_dial_code():
    page = ReactPhonePage()
    fields = AA.fill_page(page, react_phone_bank(), "", "")
    assert all(f["outcome"] == "filled" for f in fields), fields
    assert fields[0]["answer"] == "Brazil +55" and fields[0]["source"] == "bank:phone_country", fields
    assert fields[1]["answer"] == "(11) 90000-0000", fields
    assert page.picked == ["Brazil +55"], page.picked


def test_react_phone_country_rejects_missing_or_inexact_bank_data():
    for case in ("missing", "missing_name", "inconsistent", "wrong_name", "wrong_dial", "qualified", "duplicate"):
        b = react_phone_bank()
        if case == "missing":
            b["answers"].pop("phone_country")
        elif case == "missing_name":
            b["answers"]["phone_country"].pop("name")
        elif case == "inconsistent":
            b["answers"]["phone_country"]["dial_code"] = "1"
        options = {"wrong_name": ["Brazil (other) +55"], "wrong_dial": ["Brazil +1"],
                   "qualified": ["Brazil +55 (residents only)"], "duplicate": ["Brazil +55", "Brazil +55"]}.get(case)
        page = ReactPhonePage(options)
        fields = AA.fill_page(page, b, "", "")
        assert all(f["outcome"] == "needs_input" for f in fields), (case, fields)
        assert not page.picked and not page.phone, (case, page.picked, page.phone)


def test_react_phone_country_is_rechecked_after_phone_input():
    fields = AA.fill_page(ReactPhonePage(mismatch=True), react_phone_bank(), "", "")
    assert all(f["outcome"] == "needs_input" for f in fields), fields


def test_react_phone_country_accepts_unique_dial_readback_and_types_phone_text():
    page = ReactPhonePage(dial_only=True)
    fields = AA.fill_page(page, react_phone_bank(), "", "")
    assert all(f["outcome"] == "filled" for f in fields), fields
    assert page.country == "+55" and fields[0]["answer"] == "Brazil +55", fields
    assert fields[1]["answer"] == "(11) 90000-0000", fields
    assert page.picked == ["Brazil +55"] and page.typed == ["11900000000"]
    assert not AA._same("+55", "Brazil +55", "combobox")  # no generic exemption


def test_react_phone_country_shared_dial_requires_confirming_country_state():
    b = react_phone_bank()
    b["answers"]["phone"] = "+1 202 555 0100"
    b["answers"]["phone_country"] = {"iso": "us", "name": "United States", "dial_code": "1"}
    for hidden, accepted in (("", False), ("US", True), ("United States", True), ("CA", False)):
        page = ReactPhonePage(["United States +1", "Canada +1"], dial_only=True, hidden_country=hidden)
        fields = AA.fill_page(page, b, "", "")
        assert all(f["outcome"] == ("filled" if accepted else "needs_input") for f in fields), (hidden, fields)
        assert page.typed == (["2025550100"] if accepted else []), (hidden, page.typed)
        if accepted:
            assert fields[0]["answer"] == "United States +1", fields


def test_react_phone_country_rechecks_hidden_confirmation_after_phone_fill():
    page = ReactPhonePage(["United States +1", "Canada +1"], dial_only=True, hidden_country="US")
    b = react_phone_bank()
    b["answers"]["phone"] = "+1 202 555 0100"
    b["answers"]["phone_country"] = {"iso": "us", "name": "United States", "dial_code": "1"}
    original_fill = page.fill

    def fill(selector, value):
        original_fill(selector, value)
        page.hidden_country = "CA"

    page.fill = fill
    fields = AA.fill_page(page, b, "", "")
    assert page.typed == ["2025550100"], fields
    assert all(f["outcome"] == "needs_input" for f in fields), fields


class HumanAnswerPage(ReactPhonePage):
    def __init__(self, question="Are you currently located in the UK? *"):
        super().__init__(["Yes", "No"])
        self.fields = [{"id": "question", "type": "combobox", "label": question, "required": True}]
        self.url = "https://boards.greenhouse.io/fakeco/jobs/1"
        self.fields[0]["field_id"] = "id:question"
        self.presses = []

    def press(self, key):
        self.presses.append(key)


def answer_context():
    page = HumanAnswerPage()
    return AA._field_context(page, page.fields[0])


def test_pending_references_reject_refill_option_reordering():
    conn = new_db()
    job = add_job(conn, status="needs_input")
    question = "Are you currently located in the UK?"

    def record(options):
        AA.log_attempt(conn, job, "fill", "needs_input", fields=[{"question": question, "type": "combobox",
            "required": True, "outcome": "needs_input", "options": options, "context": answer_context(),
            "cache_key": A.question_key(question, options, answer_context())}])
        return AA.pending_questions(conn, job)[0]

    shown = record(["Yes", "No"])
    assert shown["attempt_id"] and shown["ref"].startswith(str(shown["attempt_id"]) + ":"), shown
    current = record(["No", "Yes"])
    assert shown["ref"] != current["ref"] and shown["ref"].split(":")[1] == current["ref"].split(":")[1]
    path = os.path.join(tempfile.mkdtemp(), "answers.json")
    try:
        AA.resolve_pending_answer(conn, job, shown["ref"], "2", bank_path=path)
    except ValueError as error:
        assert "stale" in str(error).lower(), str(error)
    else:
        raise AssertionError("a stale reference must not select the new option 2")
    assert not os.path.exists(path)
    AA.resolve_pending_answer(conn, job, current["ref"], "2", bank_path=path)
    assert A.load_bank(path)["questions"][current["cache_key"]] == "Yes"  # label, not index


class ContextAnswerPage:
    def __init__(self, question="Please specify", form="one", reverse=False):
        self.url = f"https://boards.greenhouse.io/fakeco/jobs/{form}"
        self.fields = [{"type": "text", "id": key, "field_id": "id:" + key, "name": key,
                        "label": question, "required": True} for key in ("uk_details", "visa_details")]
        if reverse:
            self.fields.reverse()
        self.values = {f["id"]: "" for f in self.fields}

    def evaluate(self, script):
        if script == AA.EXTRACT_JS:
            return json.loads(json.dumps(self.fields))

    def fill(self, selector, value):
        self.values[selector.split('"')[1]] = value

    def input_value(self, selector):
        return self.values[selector.split('"')[1]]

    def wait_for_timeout(self, ms):
        pass


def test_two_attach_uploads_keep_resume_and_cover_letter_separate():
    class UploadPage(ContextAnswerPage):
        def __init__(self):
            super().__init__()
            self.fields = [{"type": "file", "id": "f1", "input_id": "resume", "name": "job_application[resume]",
                            "field_id": "id:resume", "label": "Attach", "section": "Resume/CV", "required": True},
                           {"type": "file", "id": "f2", "input_id": "cover_letter", "name": "job_application[cover_letter]",
                            "field_id": "id:cover_letter", "label": "Attach", "section": "Cover Letter", "required": False}]
            self.uploads = {"f1": "", "f2": ""}

        def set_input_files(self, selector, value):
            self.uploads[selector.split('"')[1]] = os.path.basename(value) if value else ""

        def query_selector(self, selector):
            return selector.startswith('[data-jb="')

        def eval_on_selector(self, selector, script):
            return self.uploads[selector.split('"')[1]]

    page = UploadPage()
    fields = AA.fill_page(page, bank(), "", RESUME)
    assert fields[0]["outcome"] == "filled" and fields[0]["source"] == "config:resume_path", fields
    assert fields[0]["answer"] == f"resume.pdf sha256:{AA._sha256(RESUME)}", fields
    assert fields[1]["outcome"] == "skipped" and fields[1]["answer"] == "", fields
    assert page.uploads == {"f1": "resume.pdf", "f2": ""}, page.uploads
    # The visible text cannot turn a cover-letter input into a resume upload.
    page.fields[1]["label"] = "Resume/CV"
    assert AA.fill_page(page, bank(), "", RESUME)[1]["outcome"] == "skipped"


def test_duplicate_questions_do_not_block_canonical_bank_answers():
    page = ContextAnswerPage("Email")
    fields = AA.fill_page(page, bank(), "", "")
    assert all(f["outcome"] == "filled" and f["source"] == "bank:email" for f in fields), fields


def test_file_kind_requires_input_or_section_identity():
    assert AA._file_kind({"name": "attachment", "section": "Resume/CV", "label": "Attach"}) == "resume"
    assert AA._file_kind({"name": "attachment", "section": "Cover Letter", "label": "Resume/CV"}) == "cover_letter"
    assert AA._file_kind({"name": "cover_letter", "section": "Resume/CV", "label": "Resume/CV"}) == "cover_letter"
    assert AA._file_kind({"name": "attachment", "label": "Resume/CV"}) is None
    assert AA._file_kind({"name": "attachment", "section": "Resume and Cover Letter"}) is None


def test_application_scope_keeps_employer_and_job_identity():
    pairs = [
        ("https://boards.greenhouse.io/embed/job_app?for=EmployerA&token=111", "https://boards.greenhouse.io/embed/job_app?for=EmployerB&token=222"),
        ("https://boards.greenhouse.io/embed/job_app?for=EmployerA&token=111", "https://boards.greenhouse.io/embed/job_app?for=EmployerA&token=222"),
        ("https://boards.greenhouse.io/embed/job_app?for=EmployerA&gh_jid=111", "https://boards.greenhouse.io/embed/job_app?for=EmployerB&gh_jid=111"),
        ("https://jobs.lever.co/employer-a/posting-1/apply", "https://jobs.lever.co/employer-b/posting-1/apply"),
        ("https://jobs.ashbyhq.com/employer-a/job-1/application", "https://jobs.ashbyhq.com/employer-a/job-2/application"),
        ("https://unknown.example/apply?company=A&posting=1", "https://unknown.example/apply?company=B&posting=2"),
        ("https://unknown.example/apply?token=111&token=222", "https://unknown.example/apply?token=222&token=111"),
        ("https://boards.greenhouse.io/EmployerA/jobs/111?for=EmployerB&token=222", "https://boards.greenhouse.io/EmployerA/jobs/111?for=EmployerC&token=333"),
    ]
    for left, right in pairs:
        page = ContextAnswerPage()
        page.url = left
        first = AA._field_context(page, page.fields[0])
        page.url = right
        assert first != AA._field_context(page, page.fields[0]), (left, right, first)
    for url, ats, board, job in (
        ("https://boards.greenhouse.io/embed/job_app?token=111&for=EmployerA", "greenhouse", "EmployerA", "111"),
        ("https://jobs.lever.co/employer-a/posting-1/apply", "lever", "employer-a", "posting-1"),
        ("https://jobs.ashbyhq.com/employer-a/job-1/application", "ashby", "employer-a", "job-1"),
    ):
        identity = AA._application_identity(url)
        assert identity["ats"] == ats and identity["board"] == board and identity["job"] == job, identity
    assert AA._application_identity("https://UNKNOWN.example/apply?b=2&a=1") == AA._application_identity("https://unknown.example/apply?a=1&b=2")


def test_human_answers_default_to_one_application_and_ignore_old_globals():
    question = "Have you previously worked for us?"
    page = ContextAnswerPage(question)
    page.fields = page.fields[:1]
    b = bank()
    b["questions"][A.question_key(question)] = "Yes, for another employer"
    first = AA.fill_page(page, b, "", "")
    assert first[0]["outcome"] == "needs_input" and first[0]["context"], first
    conn = new_db()
    job = add_job(conn, status="needs_input")
    AA.log_attempt(conn, job, "fill", "needs_input", fields=first)
    path = os.path.join(tempfile.mkdtemp(), "answers.json")
    AA.resolve_pending_answer(conn, job, AA.pending_questions(conn, job)[0]["ref"], "No", bank_path=path)
    saved = A.load_bank(path)
    assert AA.fill_page(page, saved, "", "")[0]["outcome"] == "filled"
    page.url = "https://boards.greenhouse.io/another-employer/jobs/one"
    assert AA.fill_page(page, saved, "", "")[0]["outcome"] == "needs_input"
    assert A.resolve("Email", saved)[0] is None  # no canonical fact was invented
    A.set_answer(saved, "fake@example.com", key="email")
    assert A.resolve("Email", saved)[0] == "fake@example.com"  # canonical keys stay global


def test_remember_is_explicit_and_rejects_employer_relative_questions():
    conn = new_db()
    job = add_job(conn, status="needs_input")
    path = os.path.join(tempfile.mkdtemp(), "answers.json")
    for question in ("Have you previously worked for us?", "Do our policies apply to you?", "Can we contact you?",
                     "Have you worked here before?", "Are you interested in this company?", "Can you perform this role?",
                     "Have you applied to this position?", "Do you know anyone at Fakeco?", "Do you have relatives employed elsewhere?",
                     "Have you previously worked abroad?", "Were you referred by someone?", "Please specify", "Other", "Explain", "If yes, please explain"):
        page = ContextAnswerPage(question)
        page.fields = page.fields[:1]
        fields = AA.fill_page(page, bank(), "", "")
        AA.log_attempt(conn, job, "fill", "needs_input", fields=fields)
        row = AA.pending_questions(conn, job)[0]
        assert row["rememberable"] is False, (question, row)
        try:
            AA.resolve_pending_answer(conn, job, row["ref"], "No", bank_path=path, remember=True)
        except ValueError as error:
            assert "remember" in str(error).lower()
        else:
            raise AssertionError("employer-relative or generic answer must not be remembered: " + question)
    assert not os.path.exists(path)
    question = "Which programming language do you prefer?"
    page = ContextAnswerPage(question)
    page.fields = page.fields[:1]
    fields = AA.fill_page(page, bank(), "", "")
    AA.log_attempt(conn, job, "fill", "needs_input", fields=fields)
    row = AA.pending_questions(conn, job)[0]
    assert row["rememberable"] is True, row
    AA.resolve_pending_answer(conn, job, row["ref"], "Python", bank_path=path, remember=True)
    page.url = "https://boards.greenhouse.io/another-employer/jobs/two"
    filled = AA.fill_page(page, A.load_bank(path), "", "")
    assert filled[0]["outcome"] == "filled" and filled[0]["answer"] == "Python", filled


def test_cli_remember_requires_explicit_eligible_choice():
    import subprocess
    conn = new_db()
    job = add_job(conn, status="needs_input")
    page = ContextAnswerPage("Which programming language do you prefer?")
    page.fields = page.fields[:1]
    fields = AA.fill_page(page, bank(), "", "")
    AA.log_attempt(conn, job, "fill", "needs_input", fields=fields)
    row = AA.pending_questions(conn, job)[0]
    db = conn.execute("PRAGMA database_list").fetchone()[2]
    cli = [sys.executable, os.path.join(ROOT, "scripts", "apply.py"), "--db", db, "answers"]
    listed = subprocess.run(cli + ["pending", str(job)], text=True, capture_output=True)
    assert listed.returncode == 0 and "Remember: eligible" in listed.stdout, listed
    saved = subprocess.run(cli + ["resolve", str(job), row["ref"], "Python", "--remember"], text=True, capture_output=True)
    assert saved.returncode == 0, saved.stderr
    page.url = "https://jobs.lever.co/another-company/different-posting/apply"
    assert AA.fill_page(page, A.load_bank(), "", "")[0]["answer"] == "Python"
    page.fields[0]["label"] = "Have you previously worked for us?"
    AA.log_attempt(conn, job, "fill", "needs_input", fields=AA.fill_page(page, bank(), "", ""))
    row = AA.pending_questions(conn, job)[0]
    before = A.load_bank()
    refused = subprocess.run(cli + ["resolve", str(job), row["ref"], "No", "--remember"], text=True, capture_output=True)
    assert refused.returncode != 0 and "remember" in refused.stderr.lower(), refused
    assert A.load_bank() == before


def test_generic_answers_are_scoped_to_the_form_and_field():
    b = bank()
    global_key = A.question_key("Please specify")
    b["questions"][global_key] = "An unrelated global answer"
    page = ContextAnswerPage()
    fields = AA.fill_page(page, b, "", "")
    assert all(f["outcome"] == "needs_input" for f in fields), fields
    assert len({f["cache_key"] for f in fields}) == 2 and all(f["cache_key"] != global_key and f["context"] for f in fields), fields
    conn = new_db()
    job = add_job(conn, status="needs_input")
    AA.log_attempt(conn, job, "fill", "needs_input", fields=fields)
    path = os.path.join(tempfile.mkdtemp(), "answers.json")
    ref = AA.pending_questions(conn, job)[0]["ref"]
    AA.resolve_pending_answer(conn, job, ref, "Details for UK only", bank_path=path)
    scoped = A.load_bank(path)
    refilled = AA.fill_page(ContextAnswerPage(reverse=True), scoped, "", "")
    assert refilled[0]["outcome"] == "needs_input" and refilled[1]["outcome"] == "filled", refilled
    assert refilled[1]["answer"] == "Details for UK only", refilled
    elsewhere = AA.fill_page(ContextAnswerPage(form="two"), scoped, "", "")
    assert all(f["outcome"] == "needs_input" for f in elsewhere), elsewhere


def test_repeated_global_questions_are_ambiguous_even_when_not_generic():
    question = "Describe your relevant professional experience?"
    b = bank()
    A.set_answer(b, "A globally cached answer", question=question, context=answer_context(), remember=True)
    fields = AA.fill_page(ContextAnswerPage(question), b, "", "")
    assert all(f["outcome"] == "needs_input" for f in fields), fields
    assert len({f["cache_key"] for f in fields}) == 2 and all(f["context"] for f in fields), fields


def test_generic_combobox_uses_its_scoped_answer():
    page = HumanAnswerPage("Please specify")
    page.url = "https://boards.greenhouse.io/fakeco/jobs/scoped"
    page.fields[0]["field_id"] = "id:details"
    fields = AA.fill_page(page, bank(), "", "")
    assert fields[0]["context"] and fields[0]["cache_key"], fields
    b = bank()
    b["questions"][fields[0]["cache_key"]] = "No"
    refilled = AA.fill_page(page, b, "", "")
    assert refilled[0]["outcome"] == "filled" and refilled[0]["answer"] == "No", refilled


def test_late_duplicate_invalidates_the_earlier_global_answer():
    question = "Describe your relevant professional experience?"

    class ConditionalPage(ContextAnswerPage):
        revealed = False

        def evaluate(self, script):
            if script == AA.EXTRACT_JS:
                return json.loads(json.dumps(self.fields if self.revealed else self.fields[:1]))

        def fill(self, selector, value):
            super().fill(selector, value)
            if value:
                self.revealed = True

    page = ConditionalPage(question)
    b = bank()
    A.set_answer(b, "A globally cached answer", question=question, context=answer_context(), remember=True)
    fields = AA.fill_page(page, b, "", "")
    assert len(fields) == 2 and all(f["outcome"] == "needs_input" for f in fields), fields
    assert not any(page.values.values()), page.values


def test_pending_answer_cli_closes_the_react_select_loop():
    import subprocess
    page = HumanAnswerPage()
    fields = AA.fill_page(page, bank(), "", "")
    assert fields[0]["outcome"] == "needs_input", fields
    assert fields[0]["options"] == ["Yes", "No"] and fields[0]["cache_key"] == A.question_key(page.fields[0]["label"], ["Yes", "No"], fields[0]["context"]), fields
    assert not page.picked and "Escape" in page.presses
    conn = new_db()
    job = add_job(conn, status="needs_input")
    AA.log_attempt(conn, job, "fill", "needs_input", fields=fields)
    row = AA.pending_questions(conn, job)[0]
    assert row["number"] == 1 and row["options"] == ["Yes", "No"] and row["cache_key"] == fields[0]["cache_key"], row
    db = conn.execute("PRAGMA database_list").fetchone()[2]
    cli = [sys.executable, os.path.join(ROOT, "scripts", "apply.py"), "--db", db, "answers"]
    for suffix in (["pending", str(job)], ["pending"]):
        result = subprocess.run(cli + suffix, text=True, capture_output=True)
        assert result.returncode == 0 and "combobox" in result.stdout and "1. Yes" in result.stdout and "2. No" in result.stdout, result
        assert f"Attempt #{row['attempt_id']}" in result.stdout and row["ref"] in result.stdout, result.stdout
    invalid = subprocess.run(cli + ["resolve", str(job), "1", "3"], text=True, capture_output=True)
    assert invalid.returncode != 0
    result = subprocess.run(cli + ["resolve", str(job), row["ref"], "2"], text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    saved = A.load_bank()
    assert saved["questions"][row["cache_key"]] == "No", saved
    # Required-star whitespace and option order do not prevent the next cache lookup.
    refill = HumanAnswerPage("Are you currently located in the UK?*")
    refill.options.reverse()
    filled = AA.fill_page(refill, saved, "", "")
    assert filled[0]["outcome"] == "filled" and filled[0]["source"] == "bank:question" and filled[0]["answer"] == "No", filled
    refill.options = ["Yes, with restrictions", "No"]
    assert AA.fill_page(refill, saved, "", "")[0]["outcome"] == "needs_input"


def test_pending_answers_support_free_text_and_legacy_schema():
    import sqlite3
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE application_answers (id INTEGER PRIMARY KEY, attempt_id INTEGER, job_id INTEGER, question TEXT, field_type TEXT, required INTEGER, answer TEXT, source TEXT, outcome TEXT)")
    AA.ensure_apply_schema(conn)
    columns = {r[1] for r in conn.execute("PRAGMA table_info(application_answers)")}
    assert {"options", "cache_key"} <= columns, columns
    question = "What is your favourite compiler?*"
    key = A.question_key(question, context=answer_context())
    AA.log_attempt(conn, 42, "fill", "needs_input", fields=[{"question": question, "type": "text", "required": True,
                    "outcome": "needs_input", "options": [], "cache_key": key, "context": answer_context()}])
    path = os.path.join(tempfile.mkdtemp(), "answers.json")
    AA.resolve_pending_answer(conn, 42, AA.pending_questions(conn, 42)[0]["ref"], "Example Compiler", bank_path=path)
    assert A.resolve(question.rstrip("*"), A.load_bank(path), context=answer_context()) == ("Example Compiler", "bank:question")
    attempt = AA.log_attempt(conn, 43, "fill", "needs_input")
    conn.execute("INSERT INTO application_answers (attempt_id, job_id, question, field_type, outcome) VALUES (?, 43, 'Legacy question', 'combobox', 'needs_input')", (attempt,))
    conn.commit()
    before = A.load_bank(path)
    try:
        AA.resolve_pending_answer(conn, 43, AA.pending_questions(conn, 43)[0]["ref"], "No", bank_path=path)
    except ValueError as error:
        assert "Refill" in str(error)
    else:
        raise AssertionError("legacy records without an option set must not authorize an answer")
    assert A.load_bank(path) == before


def test_question_cache_removes_only_trailing_required_marks():
    assert A.question_key("A question? *  ", ["Yes", "No"]) == A.question_key("A question?", ["No", "Yes"])
    assert A.question_key("What is 2*3?") != A.question_key("What is 2 3?")


def test_cached_answer_stops_if_options_change_between_probe_and_selection():
    class ChangingOptions(HumanAnswerPage):
        opens = 0

        def press(self, key):
            super().press(key)
            if key == "ArrowDown":
                self.opens += 1
                if self.opens == 2:
                    self.options = ["Yes, with restrictions", "No"]

    page = ChangingOptions()
    b = bank()
    A.set_answer(b, "No", question=page.fields[0]["label"], options=["Yes", "No"], context=answer_context())
    fields = AA.fill_page(page, b, "", "")
    assert fields[0]["outcome"] == "needs_input" and not page.picked, fields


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

    conn = new_db()
    j = job(conn, "gh-two-attach")
    r = AA.fill_job(conn, j, "review", settings, bank())
    assert r["status"] == "ready_to_submit", r
    uploads = [f for f in r["fields"] if f["type"] == "file"]
    assert len(uploads) == 2 and uploads[0]["outcome"] == "filled" and uploads[0]["source"] == "config:resume_path", uploads
    assert uploads[0]["answer"] == f"resume.pdf sha256:{AA._sha256(RESUME)}", uploads
    assert uploads[1]["outcome"] == "skipped" and uploads[1]["answer"] == "", uploads

    conn = new_db()
    j = job(conn, "gh-context-answers")
    context_bank = bank()
    context_bank["questions"][A.question_key("Please specify *")] = "Unrelated global details"
    r = AA.fill_job(conn, j, "review", settings, context_bank)
    assert r["status"] == "needs_input", r
    pending = AA.pending_questions(conn, j)
    assert len(pending) == 2 and len({q["cache_key"] for q in pending}) == 2, pending
    context_path = os.path.join(tempfile.mkdtemp(), "answers.json")
    AA.resolve_pending_answer(conn, j, pending[0]["ref"], "UK details only", bank_path=context_path)
    r = AA.fill_job(conn, j, "review", settings, A.load_bank(context_path))
    assert r["fields"][0]["outcome"] == "filled" and r["fields"][1]["outcome"] == "needs_input", r

    conn = new_db()
    j = job(conn, "gh-human-answers")
    r = AA.fill_job(conn, j, "review", settings, bank())
    assert r["status"] == "needs_input", r
    pending = AA.pending_questions(conn, j)
    assert len(pending) == 1 and pending[0]["options"] == ["Yes", "No"] and pending[0]["cache_key"], pending
    answer_path = os.path.join(tempfile.mkdtemp(), "answers.json")
    AA.resolve_pending_answer(conn, j, pending[0]["ref"], "2", bank_path=answer_path)
    r = AA.fill_job(conn, j, "review", settings, A.load_bank(answer_path))
    assert r["status"] == "ready_to_submit" and r["fields"][0]["source"] == "bank:question" and r["fields"][0]["answer"] == "No", r

    for case in ("correct", "missing", "missing_name", "wrong_name", "wrong_dial", "qualified", "duplicate", "mismatch",
                 "shared", "shared_confirmed", "shared_wrong"):
        conn = new_db()
        phone_bank = react_phone_bank()
        if case == "missing":
            phone_bank["answers"].pop("phone_country")
        elif case == "missing_name":
            phone_bank["answers"]["phone_country"].pop("name")
        elif case.startswith("shared"):
            phone_bank["answers"]["phone"] = "+1 202 555 0100"
            phone_bank["answers"]["phone_country"] = {"iso": "us", "name": "United States", "dial_code": "1"}
        j = job(conn, "gh-phone-react", f"{base}/gh-phone-react.html?mode={case}")
        r = AA.fill_job(conn, j, "review", settings, phone_bank)
        f = by_q(r)
        assert set(f) == {"Country", "Phone"}, f  # the hidden iti must not become another field
        if case in ("correct", "shared_confirmed"):
            assert r["status"] == "ready_to_submit", r
            assert f["Country"]["answer"] == ("Brazil +55" if case == "correct" else "United States +1") and f["Country"]["source"] == "bank:phone_country", f
            assert f["Phone"]["answer"].replace("(", "").replace(")", "").replace(" ", "").replace("-", "") == ("11900000000" if case == "correct" else "2025550100"), f
        else:
            assert r["status"] == "needs_input", r
            assert all(e["outcome"] == "needs_input" for e in f.values()), f

    for case in ("correct", "search", "missing", "inconsistent", "mismatch"):
        conn = new_db()
        phone_bank = bank()
        phone_bank["answers"]["phone_country"] = {"iso": "br", "dial_code": "55"}
        if case == "missing":
            phone_bank["answers"].pop("phone_country")
        elif case == "inconsistent":
            phone_bank["answers"]["phone_country"]["dial_code"] = "1"
        j = job(conn, "gh-phone-widget", f"{base}/gh-phone-widget.html?mode={case}")
        r = AA.fill_job(conn, j, "review", settings, phone_bank)
        f = by_q(r)
        if case in ("correct", "search"):
            assert r["status"] == "ready_to_submit", r
            assert f["Phone country"]["outcome"] == "filled" and f["Phone country"]["answer"] == "br +55", f
            assert f["Phone"]["outcome"] == "filled" and f["Phone"]["answer"] == "(11) 90000-0000", f
        else:
            assert r["status"] == "needs_input", r
            assert f["Phone country"]["outcome"] == "needs_input", f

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
    qualified_path = os.path.join(tempfile.mkdtemp(), "answers.json")
    A.save_bank(qualified_bank, qualified_path)
    AA.resolve_pending_answer(conn, j, AA.pending_questions(conn, j)[0]["ref"], "1", bank_path=qualified_path)
    qualified_bank = A.load_bank(qualified_path)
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
    lever_path = os.path.join(tempfile.mkdtemp(), "answers.json")
    A.save_bank(b, lever_path)
    AA.resolve_pending_answer(conn, lv, AA.pending_questions(conn, lv)[0]["ref"], "Metabase", bank_path=lever_path)
    b = A.load_bank(lever_path)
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
