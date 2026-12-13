"""Verified answer bank for application forms, the question classifier and strict option matching.

The bank (~/.joberator/answers.json) holds the user's own answers under canonical keys
(answers.example.json shows them) plus exact questions the user answered once ("questions").
A form question is classified (English and Portuguese) to a canonical key; the answer comes
from the bank, never from a model. Selects and radios take only an offered option that
matches strictly; anything unknown or ambiguous is left for the human (needs_input).
Stdlib only.
"""
import json
import os
import re
import unicodedata

BANK_PATH = os.path.expanduser("~/.joberator/answers.json")

# Keys whose answer must come from the human (or the bank, once they gave it): never inferred
ASK_HUMAN = {"referral", "background_check", "how_did_you_hear", "privacy_consent", "worked_here_before"}
# Self-identification questions: decline by default
EEO = {"gender", "race", "hispanic", "veteran", "disability", "pronouns", "sexual_orientation", "transgender"}
FREE_TEXT = {"cover_letter", "why_us"}  # only the prep-application cover note; review-only

DECLINE = re.compile(r"\b(decline|prefer not|do not wish|don ?t wish|not wish|rather not|choose not|"
                     r"not to (answer|disclose|say|self)|(do not|don ?t) want to (answer|disclose|say)|prefiro nao|nao (desejo|quero) (informar|responder|declarar))")


def fold(text) -> str:
    """Lowercase, no accents, punctuation as spaces, single spaces."""
    text = unicodedata.normalize("NFKD", str(text or "").lower()).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9+#.]+", " ", text)).strip(" .")


AUTH = re.compile(r"(authori[sz]ed|eligible|legally|right|permitted|permission) to work|work permit|autorizad.*trabalh|"
                  r"permissao (de|para) trabalh")
SPONSOR = re.compile(r"sponsor|visa|patrocinio")


# (key, pattern on the folded question). First match wins, so specific patterns come first.
RULES = [
    ("pronouns", r"\bpronoun|pronome"),
    ("transgender", r"\btransgender|\btrans\b"),
    ("sexual_orientation", r"sexual orientation|orientacao sexual"),
    ("hispanic", r"hispanic|latino|latinx"),
    ("race", r"\brace\b|ethnicity|ethnic|raca|etnia|\bcor\b"),
    ("veteran", r"veteran|military|protected veteran"),
    ("disability", r"disabilit|deficiencia|\bpcd\b"),
    ("gender", r"\bgender\b|\bsex\b|genero|\bsexo\b"),
    ("referral", r"referr|refer you|indicad|indicacao|who referred|employee referral"),
    ("how_did_you_hear", r"how did you (hear|find|learn)|where did you (hear|find|learn)|como (voce )?(soube|conheceu|ficou sabendo)|\bsource\b"),
    ("background_check", r"background check|background screening|antecedentes"),
    ("privacy_consent", r"privacy|data processing|gdpr|consent|lgpd|personal data|dados pessoais|i agree|concordo|retain my (data|information)"),
    ("worked_here_before", r"(previously|ever|before) (been )?(work|employ)|worked (for|at) .* before|ja trabalhou"),
    ("work_authorization", SPONSOR.pattern + "|" + AUTH.pattern),
    ("citizenship", r"citizenship|nationality|nacionalidade"),
    ("age_18", r"(18|eighteen) years|at least 18|maior de idade|mais de 18"),
    ("relocate", r"relocat|mudar de cidade|mudanca|realocar"),
    ("remote_ok", r"work(ing)? remotely|remote work|fully remote|trabalho remoto|trabalhar remotamente"),
    ("contractor_ok", r"contractor|independent contract|\bpj\b|pessoa juridica|\b1099\b"),
    ("timezone_overlap", r"overlap|working hours|business hours|time ?zone.*(work|hours)|(est|pst|cet) hours|fuso.*horario"),
    ("timezone", r"time ?zone|fuso"),
    ("notice_period", r"notice period|start date|when can you start|earliest .*start|available to start|availability|aviso previo|disponibilidade|data de inicio|quando (voce )?pode comecar"),
    ("salary", r"salary|compensation|pay expectation|desired pay|rate expectation|hourly rate|pretensao|remuneracao|expectativa salarial|salario"),
    ("english_level", r"english|ingles"),
    ("languages", r"languages? (do you )?speak|idiomas|languages"),
    ("years_tech", r"years? (of )?(professional )?(experience )?(do you have )?(with|in|using) (?P<tech>[a-z0-9+#. ]+?)\??$|anos de experiencia (com|em) (?P<tech_pt>[a-z0-9+#. ]+?)\??$|how (many|much) years? .*(with|in|using) (?P<tech2>[a-z0-9+#. ]+?)\??$"),
    ("years_experience", r"years of (professional |relevant |total )?experience|how many years|anos de experiencia"),
    ("linkedin", r"linkedin"),
    ("github", r"github"),
    ("portfolio", r"portfolio|personal (web)?site|website|\bblog\b|other (website|link)"),
    ("first_name", r"^(legal )?first name|^given name|^primeiro nome|^nome$|^nome proprio"),
    ("last_name", r"^(legal )?last name|^surname|^family name|^sobrenome|^ultimo nome"),
    ("preferred_name", r"preferred (first )?name|nome social"),
    ("full_name", r"^(full |legal )?name$|^nome completo|^your name"),
    ("email", r"e ?mail"),
    ("phone", r"phone|mobile|celular|telefone|whatsapp"),
    ("current_company", r"^(your )?current (company|employer)( name)?$|^empresa atual"),
    ("current_title", r"^(your )?current (job )?(title|role|position)$|^cargo atual"),
    ("cover_letter", r"cover letter|carta de apresentacao|additional information|anything else|informacoes adicionais"),
    ("why_us", r"why (do )?(you want|are you interested|us|this role|join)|por que (voce )?(quer|deseja|gostaria)|motivation|motivacao"),
    ("country", r"^country|country of residence|^pais|which country"),
    ("location", r"location|city|where are you (located|based)|cidade|localizacao|address|endereco"),
    ("resume", r"resume|\bcv\b|curriculo"),
]
_COMPILED = [(k, re.compile(p)) for k, p in RULES]


def classify(question: str):
    """(key, detail) for a form question, or (None, None). detail is the technology for years_tech."""
    q = fold(re.sub(r"[*✱]", " ", question or ""))
    for key, rx in _COMPILED:
        m = rx.search(q)
        if m:
            if key == "years_tech":
                tech = (m.groupdict().get("tech") or m.groupdict().get("tech_pt") or m.groupdict().get("tech2") or "").strip()
                tech = re.sub(r"^(the |a |an )", "", tech)
                if not tech or tech in ("this", "it", "similar roles", "a similar role"):
                    return "years_experience", None
                return key, tech
            return key, None
    return None, None


def load_bank(path: str = None) -> dict:
    path = path or BANK_PATH
    if not os.path.exists(path):
        return {"answers": {}, "questions": {}}
    with open(path, encoding="utf-8") as f:
        bank = json.load(f)
    bank.setdefault("answers", {})
    bank.setdefault("questions", {})
    return bank


def save_bank(bank: dict, path: str = None):
    path = path or BANK_PATH
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(bank, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def needs_question_context(question: str) -> bool:
    q = fold(re.sub(r"\s*[*✱]+\s*$", "", question or ""))
    return bool(re.match(r"^(please (specify|explain|elaborate)|if (yes|no)[ ,]*(please )?(specify|explain)|other\b|explain\b)", q)
                or (len(q.split()) < 4 and classify(question)[0] is None))


def can_remember(question: str, companies=()) -> bool:
    """Only employer-independent, specific questions may be explicitly reused globally."""
    if needs_question_context(question):
        return False
    q = fold(question)
    if re.search(r"\b(us|our|ours|we|here|relatives?|referred)\b|\bpreviously worked\b|\bthis (company|role|position)\b", q):
        return False
    if isinstance(companies, str):
        companies = [companies]
    return not any(fold(company) and re.search(r"(?<!\w)" + re.escape(fold(company)) + r"(?!\w)", q)
                   for company in companies)


def context_companies(context):
    return [context.get("company", ""), context.get("application", {}).get("board", "")] if context else []


def question_key(question: str, options=None, context=None) -> str:
    """Keep punctuation and comparisons; v2 invalidates old, potentially ambiguous keys."""
    def normalise(text):
        return " ".join(unicodedata.normalize("NFKC", str(text or "")).casefold().split())

    q = normalise(re.sub(r"\s*[*✱]+\s*$", "", question or ""))
    parts = [q, sorted(normalise(o) for o in options) if options else None]
    if context is not None:
        return "scoped:" + json.dumps(parts + [context], ensure_ascii=False, sort_keys=True)
    return "v2:" + json.dumps(parts, ensure_ascii=False)


def set_answer(bank: dict, value, key: str = None, question: str = None, options=None, context=None,
               remember: bool = False) -> dict:
    """Store a canonical answer (key) or the answer to one exact question (and option set)."""
    if key:
        bank["answers"][key] = value
    elif question:
        if not context or not context.get("application") or not context.get("field"):
            raise ValueError("Human answers need an application context; use answers pending and resolve its reference")
        if remember and (not any(context_companies(context)) or not can_remember(question, context_companies(context))):
            raise ValueError("Cannot remember a generic or employer-relative question globally")
        bank["questions"][question_key(question, options, context)] = value
        if remember:
            bank.setdefault("remembered", {})[question_key(question, options)] = value
    else:
        raise ValueError("pass a key or a question")
    return bank


def format_salary(s) -> str:
    if isinstance(s, dict):
        amount = s.get("amount")
        amount = f"{amount:,}" if isinstance(amount, (int, float)) else str(amount or "")
        return " ".join(x for x in (s.get("currency", ""), amount, f"per {s['period']}" if s.get("period") else "") if x)
    return str(s or "")


CURRENCIES = {"BRL": r"\bbrl\b|r\$|\breais\b|\breal\b", "USD": r"\busd\b|us\$|(?<!r)\$|dollar|dolar",
              "EUR": r"\beur\b|€|\beuros?\b", "GBP": r"\bgbp\b|£|\bpounds?\b"}
PERIODS = {"year": r"annual|\byear|per annum|\banual|\bano\b|/ ?yr\b", "month": r"\bmonth|mensal|\bmes\b|/ ?mo\b",
           "hour": r"\bhour|hourly|\bhora\b|/ ?h(r)?\b"}


def resolve_salary(question: str, salary, field_type: str):
    """Banked salary for a question, only in the currency it asks for; (answer, source) or (None, reason).

    A number field needs the question to name the banked currency and period (a bare number is
    ambiguous). A different period in the same currency is converted only when exact (year <-> month)
    and the source says "converted": such an answer is review-only.
    """
    if isinstance(salary, dict) and salary.get("period") not in ("year", "month", "hour"):
        return None, "the banked salary needs a period (year, month or hour)"
    if not isinstance(salary, dict) or not salary.get("currency") or not isinstance(salary.get("amount"), (int, float)):
        if field_type == "number" or not salary:
            return None, "salary in the bank needs currency, amount and period"
        return str(salary), "bank:salary"
    q = unicodedata.normalize("NFKD", (question or "").lower()).encode("ascii", "ignore").decode()
    if "€" in (question or ""):
        q += " eur"
    if "£" in (question or ""):
        q += " gbp"
    curs = {c for c, rx in CURRENCIES.items() if re.search(rx, q)}
    pers = {p for p, rx in PERIODS.items() if re.search(rx, q)}
    cur, per, amount = salary["currency"].upper(), salary["period"], salary["amount"]
    if len(curs) > 1 or len(pers) > 1:
        return None, "the question names several currencies or periods"
    if curs and curs != {cur}:
        return None, f"asks for {next(iter(curs))}, the bank holds {cur}"
    if field_type == "number" and not (curs and pers):
        return None, "a number field must name the currency and the period"
    source = "bank:salary"
    if pers and pers != {per}:
        want = next(iter(pers))
        if (per, want) == ("year", "month") and amount % 12 == 0:
            amount, per, source = amount // 12, "month", "bank:salary converted year->month"
        elif (per, want) == ("month", "year"):
            amount, per, source = amount * 12, "year", "bank:salary converted month->year"
        else:
            return None, f"asks per {want}, the bank holds per {per}"
    if field_type == "number":
        return str(amount), source
    return format_salary({"currency": cur, "amount": amount, "period": per}), source


COUNTRY_ALIASES = {"united states": ("united states", "the united states", "the u.s", "u.s", "the us", "usa", "us"),
                   "brazil": ("brazil", "brasil")}


def resolve_work_authorization(question: str, answers: dict):
    """Authorization or sponsorship, only for an exact template naming one banked country.

    "Are you (legally) authorized to work in <C>?" and "Will/Do you (now or in the future) require
    (visa) sponsorship to work in <C>?". Anything else (negations, "without", visa wording,
    regions, no country) goes to the human, whose answer is then kept for that exact question.
    """
    q = fold(re.sub(r"[*✱]", " ", question or "")).rstrip("?").strip()
    table = {fold(k): v for k, v in (answers.get("work_authorization") or {}).items()}
    for country, entry in table.items():
        names = "|".join(re.escape(n) for n in COUNTRY_ALIASES.get(country, (country,)))
        if re.fullmatch(rf"are you (legally )?(authori[sz]ed|eligible) to work in ({names})", q):
            field = "authorized"
        elif re.fullmatch(rf"(will|do) you (now or in the future )?require (visa )?sponsorship to work in ({names})", q):
            field = "sponsorship"
        else:
            continue
        value = (entry or {}).get(field)
        if value in (None, ""):
            return None, f"no banked {field} answer for {country}"
        return _yes_no(value), f"bank:work_authorization.{country}.{field}"
    return None, "work authorization in a form the bank does not cover: ask the human"


def _yes_no(value) -> str:
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return str(value)


def resolve(question: str, bank: dict, field_type: str = "text", cover_note: str = "", options=None,
            context=None, ambiguous: bool = False):
    """The answer to a form question: (answer, source) or (None, reason).

    source names where it came from ("bank:<key>", "bank:question", "prep:cover_note",
    "default:decline"). answer for a decline is the marker DECLINE_MARK, picked among the options later.
    """
    cache = bank.get("questions", {})
    k = question_key(question, options, context) if context else None
    if k and cache.get(k) not in (None, ""):
        return cache[k], "bank:question"
    if not ambiguous and can_remember(question, context_companies(context)):
        remembered = bank.get("remembered", {}).get(question_key(question, options))
        if remembered not in (None, ""):
            return remembered, "bank:question"
    if needs_question_context(question) or ambiguous:
        return None, "ask the human for this form and field (ambiguous question)"
    key, detail = classify(question)
    answers = bank.get("answers", {})
    if key is None:
        return None, "unknown question"
    if key == "work_authorization":
        return resolve_work_authorization(question, answers)
    if key == "salary":
        return resolve_salary(question, answers.get("salary"), field_type)
    if answers.get(key) not in (None, ""):
        value = answers[key]
        if isinstance(value, list):
            value = ", ".join(map(str, value))
        return _yes_no(value), f"bank:{key}"
    if key in EEO:
        return DECLINE_MARK, "default:decline"
    if key in ASK_HUMAN:
        return None, f"ask the human ({key})"
    if key in FREE_TEXT:
        if cover_note:
            return cover_note, "prep:cover_note"
        return None, "no checked prep cover note"
    if key == "years_tech":
        years = {fold(k): v for k, v in (answers.get("years_by_technology") or {}).items()}
        v = years.get(fold(detail))
        return (str(v), f"bank:years_by_technology.{detail}") if v is not None else (None, f"no years for '{detail}'")
    if key == "full_name" and answers.get("first_name") and answers.get("last_name"):
        return f"{answers['first_name']} {answers['last_name']}", "bank:first_name+last_name"
    return None, f"no answer for {key}"


DECLINE_MARK = "__decline__"

def match_option(answer, options: list, synonyms=None):
    """The one option that strictly matches the answer, or None.

    Only case and whitespace are ignored. Alternative labels must be explicitly banked for
    this key and value. A decline marker picks a single decline option. Ambiguity needs input.
    """
    opts = [o for o in options if str(o).strip()]
    if answer == DECLINE_MARK:
        hits = [o for o in opts if DECLINE.search(fold(o))]
        return hits[0] if len(hits) == 1 else None
    normalise = lambda text: " ".join(str(text).split()).casefold()  # noqa: E731
    a = normalise(answer)
    if not a:
        return None
    aliases = {a}
    for value, labels in (synonyms or {}).items():
        if normalise(value) == a and isinstance(labels, list):
            aliases.update(normalise(label) for label in labels)
    hits = [o for o in opts if normalise(o) in aliases]
    return hits[0] if len(hits) == 1 else None
