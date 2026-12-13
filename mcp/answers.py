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


# Countries a work-authorization question may name (on the folded text; "US" also as uppercase in the
# original). A question is answered only for one named country that the bank holds answers for.
COUNTRIES = {
    "united states": r"united states|\bu\.s\b|\busa\b|\bamerica\b|h ?1 ?b|green card",
    "brazil": r"\bbra[sz]il",
    "canada": r"\bcanad", "united kingdom": r"united kingdom|\buk\b|britain|england", "ireland": r"\bireland",
    "portugal": r"\bportugal", "spain": r"\bspain|espanha", "germany": r"\bgermany|alemanha", "france": r"\bfrance",
    "netherlands": r"netherlands|holland", "poland": r"\bpoland", "european union": r"\beu\b|european union|\beurope",
    "mexico": r"\bmexic", "argentina": r"\bargentin", "colombia": r"\bcolombia", "chile": r"\bchile",
    "india": r"\bindia\b", "australia": r"\baustralia", "israel": r"\bisrael", "singapore": r"\bsingapore",
    "switzerland": r"switzerland", "sweden": r"\bsweden", "japan": r"\bjapan",
}
RESIDENCE = re.compile(r"current (location|country)|country (where )?you (currently )?(live|reside)|country of residence|"
                       r"where you (currently )?(live|reside)|pais (onde|de residencia)")
AUTH = re.compile(r"(authori[sz]ed|eligible|legally|right|permitted|permission) to work|work permit|autorizad.*trabalh|"
                  r"permissao (de|para) trabalh")
SPONSOR = re.compile(r"sponsor|visa|patrocinio")


def mentioned_countries(question: str) -> set:
    q = fold(question)
    found = {name for name, rx in COUNTRIES.items() if re.search(rx, q)}
    if re.search(r"\bUS\b", question or ""):
        found.add("united states")
    return found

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


def set_answer(bank: dict, value, key: str = None, question: str = None) -> dict:
    """Store a canonical answer (key) or the answer to one exact question (question)."""
    if key:
        bank["answers"][key] = value
    elif question:
        bank["questions"][fold(question)] = value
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
    cur, per, amount = salary["currency"].upper(), salary.get("period", "year"), salary["amount"]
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


def resolve_work_authorization(question: str, answers: dict):
    """Authorization or sponsorship for the one country a question names (or the country of residence)."""
    q = fold(question)
    auth, spons = AUTH.search(q), SPONSOR.search(q)
    if auth and spons:
        return None, "authorization and sponsorship in one question: ask the human"
    countries = mentioned_countries(question)
    if not countries and RESIDENCE.search(q) and answers.get("country"):
        countries = {fold(answers["country"])}
    if len(countries) != 1:
        return None, "the question names no single country: ask the human"
    country = countries.pop()
    table = {fold(k): v for k, v in (answers.get("work_authorization") or {}).items()}
    field = "sponsorship" if spons else "authorized"
    value = (table.get(country) or {}).get(field)
    if value in (None, ""):
        return None, f"no banked {field} answer for {country}"
    return _yes_no(value), f"bank:work_authorization.{country}.{field}"


def _yes_no(value) -> str:
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return str(value)


def resolve(question: str, bank: dict, field_type: str = "text", cover_note: str = ""):
    """The answer to a form question: (answer, source) or (None, reason).

    source names where it came from ("bank:<key>", "bank:question", "prep:cover_note",
    "default:decline"). answer for a decline is the marker DECLINE_MARK, picked among the options later.
    """
    exact = bank.get("questions", {}).get(fold(question))
    if exact not in (None, ""):
        return exact, "bank:question"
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

_RANGE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:-|to|a|–)\s*(\d+(?:\.\d+)?)")


def _range_contains(option: str, n: float):
    o = unicodedata.normalize("NFKD", option.lower()).encode("ascii", "ignore").decode()
    m = _RANGE.search(o)
    if m:
        return float(m.group(1)) <= n <= float(m.group(2))
    m = re.search(r"(\d+(?:\.\d+)?)\s*(\+|or more|and above|plus|ou mais)", o)
    if m:
        return n >= float(m.group(1))
    m = re.search(r"(less than|under|fewer than|menos de|<)\s*(\d+(?:\.\d+)?)", o)
    if m:
        return n < float(m.group(2))
    return None


def match_option(answer, options: list):
    """The one option that strictly matches the answer, or None.

    Exact match (accents, case and punctuation ignored) first; then an option that starts with
    the answer as a word ("Yes" -> "Yes, I am authorized"); then a numeric answer inside a range
    option ("5" -> "3-5 years"); a decline marker picks the single "decline to self-identify"
    option. Two candidates, or none, give None: never a guess.
    """
    opts = [o for o in options if fold(o)]
    if answer == DECLINE_MARK:
        hits = [o for o in opts if DECLINE.search(fold(o))]
        return hits[0] if len(hits) == 1 else None
    candidates = answer if isinstance(answer, list) else [answer]
    for cand in candidates:
        a = fold(cand)
        if not a:
            continue
        aliases = {a} | ({"sim"} if a == "yes" else {"nao"} if a == "no" else set())
        hits = [o for o in opts if fold(o) in aliases]
        if len(hits) == 1:
            return hits[0]
        if re.fullmatch(r"\d+(\.\d+)?", a):  # a number only falls inside a range option
            hits = [o for o in opts if _range_contains(o, float(a))]
            if len(hits) == 1:
                return hits[0]
            continue
        hits = [o for o in opts if any(re.match(re.escape(x) + r"\b", fold(o)) for x in aliases)]
        if len(hits) == 1:
            return hits[0]
    return None
