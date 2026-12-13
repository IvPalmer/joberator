"""
Profile fingerprinting, query generation, and job scoring engine.
No external dependencies — importable from both MCP server and dashboard.
"""

import re
import unicodedata
from datetime import datetime


def has_term(term: str, text: str) -> bool:
    """Whole-word match (plural allowed), so "go" is not in "ongoing" nor "sql" in "nosql"."""
    if not term.strip():  # a skill in another script folds to nothing
        return False
    plural = "s?" if len(term) > 3 else ""
    return re.search(rf"(?<![\w+#&]){re.escape(term)}{plural}(?![\w+#&])", text) is not None


def fold(text: str) -> str:
    """Lower case without accents: "Sênior" and "senior" compare equal."""
    return unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()


# Portuguese title words and their English equivalents, so "Engenheiro de Dados"
# earns the title points of "Data Engineer". Keys are folded.
_TITLE_EN = {
    "engenheiro": "engineer", "engenheira": "engineer", "engenharia": "engineering",
    "dados": "data", "analista": "analyst", "analise": "analytics",
    "desenvolvedor": "developer", "desenvolvedora": "developer", "cientista": "scientist",
    "arquiteto": "architect", "arquiteta": "architect", "gerente": "manager",
    "produto": "product", "projetos": "project", "negocios": "business",
    "inteligencia": "intelligence", "lider": "lead", "especialista": "specialist",
    "coordenador": "coordinator", "coordenadora": "coordinator", "plataforma": "platform",
}


def english_title(title: str) -> str:
    """The title with English equivalents of its Portuguese words appended."""
    words = re.findall(r"\w+", fold(title))
    extra = [_TITLE_EN[w] for w in words if w in _TITLE_EN]
    return f"{title} {' '.join(extra)}" if extra else title


def job_key(title: str, company: str) -> tuple:
    """Identity of a posting across boards: same company and title, ignoring case and punctuation."""
    def norm(text):  # keeps + and #: "C++ Developer" is not "C# Developer"
        return " ".join(re.findall(r"[\w+#]+", fold(clean(text))))
    return norm(company), norm(title)


_NOT_A_CITY = {"remote", "remoto", "hybrid", "hibrido", "home office", "brazil", "brasil",
               "united states", "usa", "us", "anywhere", "worldwide"}


def _place(job: dict) -> tuple:
    """(country, city) of a posting, each "" when unknown. Gupy and Vagas list only Brazil."""
    loc = fold(clean(job.get("location")))
    if job.get("source") in ("gupy", "vagas") or re.search(r"\bbra[sz]il\b", loc):
        country = "br"
    elif re.search(r"united states|\busa?\b", loc):
        country = "us"
    else:
        country = ""
    parts = [p.strip() for p in re.split(r"[,/|()]", loc) if p.strip()]
    city = parts[0] if parts and parts[0] not in _NOT_A_CITY else ""
    return country, city


def _fits(a: str, b: str) -> bool:
    return not a or not b or a == b


_RANK = {"uncertain": 1, "eligible": 2, "excluded": 3}


def merge_duplicates(jobs: list) -> list:
    """Keep the best-scored copy of each posting; the others become its "also_on" links.

    jobs: dicts with title, company, location, source, url, score and breakdown. Only copies on
    different boards whose country and city agree (or are unknown) merge: one board listing the same
    title twice means two vacancies. Jobs without a company are kept as is. A country
    restriction found in any copy stays on the kept one, and so does eligibility another copy proves.
    """
    kept, groups = [], {}
    for job in sorted(jobs, key=lambda j: j["score"], reverse=True):
        key = job_key(job["title"], job["company"])
        country, city = _place(job)
        first = next((g for g in groups.get(key, []) if key[0] and job["source"] not in g["_boards"]
                      and _fits(country, g["_country"]) and _fits(city, g["_city"])), None)
        if first is None:
            job.setdefault("also_on", [])
            groups.setdefault(key, []).append({"job": job, "_boards": {job["source"]},
                                                  "_country": country, "_city": city})
            kept.append(job)
            continue
        first["_boards"].add(job["source"])
        first["_country"], first["_city"] = first["_country"] or country, first["_city"] or city
        first = first["job"]
        first["also_on"].append({"source": job["source"], "url": job["url"]})
        if job["breakdown"].get("blocked") and not first["breakdown"].get("blocked"):
            first["breakdown"]["blocked"] = job["breakdown"]["blocked"]
        # the copy that says most about who can apply: excluded, then eligible, then uncertain
        mine, theirs = (j["breakdown"].get("eligibility", {}) for j in (first, job))
        if _RANK.get(theirs.get("status"), 0) > _RANK.get(mine.get("status"), 0):
            first["breakdown"]["eligibility"] = theirs
    return kept


def clean(value) -> str:
    """Text of a scraped field; "" for the None/NaN that pandas leaves in empty ones."""
    text = "" if value is None else str(value).strip()
    return "" if text in ("nan", "None", "NaT", "<NA>") else text


def _amount(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None  # NaN compares false


def format_salary(job) -> str:
    """Salary with its own currency and period. Falls back to the board's text."""
    low, high = _amount(job.get("min_amount")), _amount(job.get("max_amount"))
    if not low and not high:
        return clean(job.get("salary"))
    if low and high:
        amount = f"{low:,.0f} - {high:,.0f}"
    else:
        amount = f"{low:,.0f}+" if low else f"up to {high:,.0f}"
    interval = clean(job.get("interval"))
    return f"{clean(job.get('currency'))} {amount}".strip() + (f" / {interval}" if interval else "")


_PER_YEAR = {"yearly": 1, "monthly": 12, "weekly": 52, "daily": 260, "hourly": 2080}


def annual_usd(job):
    """Top of the range in USD per year, or None when the top, currency or period is unknown."""
    amount = _amount(job.get("max_amount"))
    factor = _PER_YEAR.get(clean(job.get("interval")))
    if not amount or not factor or clean(job.get("currency")) != "USD":
        return None
    return amount * factor


def below_min_salary(job, min_salary: int) -> bool:
    """True only when the job is known to pay less; unknown salaries are kept."""
    pay = annual_usd(job)
    return bool(min_salary) and pay is not None and pay < min_salary


# Places a posting can be limited to. "US", "UK" and "EU" stay case-sensitive:
# "join us only" is not a requirement and "eu" is Portuguese for "I".
_US = r"(?:(?i:united states)|U\.S\.A?\.?|USA?)(?!\w)"
_REGION = (rf"(?:{_US}|U\.?K\.?(?!\w)|EU(?!\w)|EEA(?!\w)|(?i:united kingdom|canada|europe(?:an union)?|germany"
           r"|spain|portugal|france|the netherlands|poland|ireland|india|australia|mexico|argentina|colombia"
           r"|chile|philippines)(?!\w))")
_US_ONLY = re.compile(  # name kept from when it only knew the US
    rf"(?i:(?:authori[sz]ed|eligible) to work in (?:the )?){_REGION}"
    rf"|(?i:must (?:reside|live|be (?:based|located)|work from) in (?:the )?){_REGION}"
    rf"|(?i:must be (?:an? )?){_REGION}(?i: citizens?)"
    rf"|(?i:anywhere in (?:the )?){_REGION}"
    rf"|(?i:only (?:open to |accepting )?(?:candidates|applicants|residents) (?:based |located )?in (?:the )?){_REGION}"
    rf"|(?<![\w.]){_REGION}(?i: (?:citizens?(?:hip)? (?:only|(?:is )?required)|residents? only|only))"
)
_NOT_REQUIRED = re.compile(r"(?:\bnot|n't|\bno need|\bwithout)\s+(?:(?!must|candidate|applicant)\w+\s+){0,4}$", re.I)
# A place listed next to the restricted one ("the US, Canada or LATAM") opens it; checked on the
# folded text right after the restriction, so "in the US to support clients in Brazil" stays closed.
_OPEN_ELSEWHERE = re.compile(r"\s*(?:(?:,|/|\bor\b|\band\b)\s*(?:the\s+)?[a-z]+(?:\s[a-z]+)?\s*)*?(?:,|/|\bor\b)\s*"
                             r"(?:the\s+)?(?:latam|latin america|south america|bra[sz]il|worldwide|anywhere(?! in))")
_HOME_NAMES = {"uk": "united kingdom", "u.k.": "united kingdom", "u.k": "united kingdom",
               "eu": "europe", "eea": "europe", "european union": "europe"}


def _sentences(text: str) -> list:
    # "U.S." ends a sentence only before a capital letter
    return re.split(r"(?<=[.!?])(?<!U\.S\.)\s+|(?<=U\.S\.)\s+(?=[A-Z])(?!(?i:citizen|resident|only))|\n", text)


def _is_home(region: str, home: str) -> bool:
    """Whether the restricted region is where the candidate lives."""
    home = fold(home)
    if re.fullmatch(_US, region.strip()):
        return re.search(r"united states|\busa?\b", home) is not None
    name = fold(region).removeprefix("the ")
    return bool(home) and _HOME_NAMES.get(name, name) in home


def work_auth_blocker(text: str, home: str = "") -> str:
    """The sentence that limits a job to people in one country or region, or "".

    home: the candidate's location; a restriction to where they live is not a blocker.
    """
    for sentence in _sentences(text):
        hit = _US_ONLY.search(sentence)
        if (hit and not _NOT_REQUIRED.search(sentence[:hit.start()]) and not _OPEN_ELSEWHERE.match(fold(sentence[hit.end():]))
                and not _is_home(re.search(_REGION, hit.group()).group(), home)):
            return sentence.strip()[:200]
    return ""


_BRAZIL = r"bra[sz]il"
_LATAM = r"latam|latin america|america latina|south america|the americas"


# Eligibility reads a short list of strong phrases in which the place attaches directly to the
# hiring or applicant words ("open to candidates in Brazil", "Brazil-based candidates", "remote
# from LATAM"). Anything looser ("clients based in Brazil", "teams outside Brazil") stays uncertain:
# precision over recall. All patterns run on folded text.
_WHO = r"(?:candidates|applicants|people|professionals|talent|residents)"
_PLACES = r"(?:[a-z]+(?:,| or| and|/) ?){0,3}"  # "in the US, Canada or LATAM": the place may close a list


def _hiring_in(place: str) -> str:
    """Strong phrases that open the role to applicants in a place."""
    return (rf"\bopen to (?:{_WHO} )?(?:(?:based|located|residing) )?(?:(?:in|from) )?(?:the )?{_PLACES}(?:{place})\b"
            rf"|\bhiring (?:in|from|across) (?:the )?{_PLACES}(?:{place})\b"
            rf"|\b(?:{_WHO} |you )?(?:must|should|need to) (?:be (?:based|located)|reside|live) in (?:the )?{_PLACES}(?:{place})\b"
            rf"|\b{_WHO} (?:based|located|residing) in (?:the )?{_PLACES}(?:{place})\b"
            rf"|\b(?:authori[sz]ed|eligible) to work in (?:the )?(?:{place})\b"
            rf"|\b(?:{place})[- ]based {_WHO}"
            rf"|\bremote (?:from|in) (?:anywhere in )?(?:the )?{_PLACES}(?:{place})\b"
            rf"|\bremote ?[-:(] ?(?:{place})\b|\b(?:{place}) ?[-(] ?remote\b"
            rf"|\banywhere in (?:the )?(?:{place})\b"
            rf"|\b(?:must not|cannot) be (?:based|located) outside (?:of )?(?:the )?(?:{place})\b"
            rf"|\b(?:profissionais|candidat[oa]s|pessoas) (?:de|em|residentes no|baseadas no) (?:todo o )?(?:{place})\b")


# Strong phrases that close the role to Brazil.
_NOT_BRAZIL = (rf"\bnot open to (?:{_WHO} )?(?:(?:based|located) )?(?:in|from) (?:the )?(?:{_BRAZIL}|{_LATAM})\b"
               rf"|\b(?:cannot|can't|can not|unable to|do not|don't|will not|won't) (?:hire|accept|consider|employ) "
               rf"(?:{_WHO} )?(?:(?:based|located) )?(?:in|from) (?:the )?(?:{_BRAZIL}|{_LATAM})\b"
               rf"|\b(?:excluding|except(?: for)?) (?:{_BRAZIL})\b"
               rf"|\b(?:{_WHO} |you )?(?:must|need to) (?:be (?:based|located)|reside|live) outside (?:of )?(?:{_BRAZIL})\b"
               rf"|\bonly to {_WHO} (?:(?:based|located) )?outside (?:of )?(?:{_BRAZIL})\b"
               rf"|\bnao (?:aceitamos|contratamos) (?:candidat[oa]s |profissionais |pessoas )?(?:do|no|de|em) (?:{_BRAZIL})\b"
               rf"|\b(?:{_BRAZIL}) (?:{_WHO} )?(?:are )?not eligible")
# Text that opens a role to someone in Brazil, checked on folded text.
_OPEN_TO_BRAZIL = [
    ("Brazil", _hiring_in(_BRAZIL)),
    ("LATAM", _hiring_in(_LATAM)),
    ("worldwide", r"\b(?:hiring|remote|open)\b[^.;\n]{0,20}\bworldwide|\bworldwide[- ]remote|work from anywhere"
                  r"|anywhere in the world|\bglobal(?:ly)? remote"),
    ("Brazil time zone", r"\butc ?-?3\b|\bgmt ?-?3\b|\bbrt\b|brasilia time|horario de brasilia"),
    ("Brazilian contract", r"\bclt\b|\bpj\b|vale[- ](?:refeicao|alimentacao)|todo o brasil"),
]
# Text that neither opens nor closes it, shown as context.
_CONTEXT = [
    ("US hours overlap", r"\b(?:est|edt|pst|pdt|cst|et|pt)\b[^.\n]{0,30}(?:time ?zone|hours)"
                         r"|(?:us|north america[n]?) (?:time ?zones?|business hours|hours)"),
    ("contractor/EOR", r"independent contractor|\bcontractor\b|\beor\b|employer of record|\bdeel\b|\bremote\.com\b|\boyster\b"),
    ("English required", r"(?:fluent|advanced|proficient|professional)[^.\n]{0,15}english|english[^.\n]{0,15}(?:fluen|advanced|proficien)"
                         r"|ingles (?:avancado|fluente)"),
]
_PORTUGUESE = re.compile(r"\b(?:voce|experiencia|conhecimento|vaga|empresa|requisitos|beneficios)\b")


def _quote(text: str, pattern: str) -> str:
    """The first sentence of text (folded for matching) that matches, as written, or ""."""
    for sentence in _sentences(text):
        if re.search(pattern, fold(sentence)):
            return sentence.strip()[:200]
    return ""


# A negation shortly before an opening, in the same clause; "not only" is no negation.
_NEGATION = re.compile(r"\b(?:not(?! only)|never|no longer|no|nao|nem|unable|cannot|\w+n't)\b")
_CLAUSE_END = re.compile(r"[,;:]|\b(?:and|but|e|mas|while)\b")


_NEGATED_HIRING = re.compile(rf"{_NEGATION.pattern}.*\b(?:accept|hir(?:e|ing)|consider|employ|open)")


def _negated_opening(text: str) -> tuple:
    """("excluded", sentence) when a Brazil or LATAM opening is negated in its clause: within the
    four words before it ("we aren't hiring in Brazil") or by a negated hiring verb ("cannot
    currently accept applications from candidates based in Brazil"). ("uncertain", sentence) when
    some other negation comes earlier in the clause. ("", "") otherwise."""
    for sentence in _sentences(text):
        folded = fold(sentence.replace("\u2019", "'"))
        for _, pattern in _OPEN_TO_BRAZIL[:2]:
            for m in re.finditer(pattern, folded):
                clause = _CLAUSE_END.split(folded[:m.start()])[-1]
                if _NEGATION.search(" ".join(clause.split()[-4:])) or _NEGATED_HIRING.search(clause):
                    return "excluded", sentence.strip()[:200]
                if _NEGATION.search(clause):
                    return "uncertain", sentence.strip()[:200]
    return "", ""


def eligibility(text: str, title: str = "", location: str = "", source: str = "", home: str = "") -> dict:
    """Whether someone living in Brazil can take the job, with the text that says so.

    {"status": "eligible" | "uncertain" | "excluded", "evidence": quoted snippet, "signals": [...]}.
    A restriction to another country, or text closing it to Brazil ("not open to", "excluding",
    "não aceitamos"), excludes it; hiring in Brazil or LATAM (not merely naming them), worldwide, a Brazilian time zone or
    contract, a Brazilian board or a Brazilian location makes it eligible; anything else is uncertain:
    unknown is never eligible.
    """
    full = f"{title}\n{text}"
    signals = []
    blocker = work_auth_blocker(full, home)
    if blocker:
        return {"status": "excluded", "evidence": blocker, "signals": ["restricted to another country"]}
    negated, sentence = _negated_opening(full)
    closed = _quote(full, _NOT_BRAZIL) or (sentence if negated == "excluded" else "")
    if closed:
        return {"status": "excluded", "evidence": closed, "signals": ["not open to Brazil"]}
    if negated:  # a negation somewhere before the opening: never eligible
        return {"status": "uncertain", "evidence": sentence, "signals": ["negated opening"]}
    evidence = ""
    if source in ("gupy", "vagas"):
        signals.append("Brazilian board")
        evidence = f"listed on {source}"
    if re.search(r"\bbra[sz]il\b", fold(location)):
        signals.append("Brazil location")
        evidence = evidence or f"location: {location}"
    for label, pattern in _OPEN_TO_BRAZIL:
        quote = _quote(full, pattern)
        if quote:
            signals.append(label)
            evidence = evidence or quote
    if not evidence and len(_PORTUGUESE.findall(fold(text))) >= 3 and "portugal" not in fold(full + location):
        signals.append("posting in Portuguese")
        evidence = "posting in Portuguese"
    status = "eligible" if evidence else "uncertain"
    for label, pattern in _CONTEXT:
        quote = _quote(full, pattern)
        if quote:
            signals.append(label)
            evidence = evidence or quote
    if not evidence and location:
        evidence = f"location: {location}"
    return {"status": status, "evidence": evidence or "no location requirement found", "signals": signals}


_MONTHS = {m: i for i, m in enumerate(
    "jan feb mar apr may jun jul aug sep oct nov dec".split())}


def _month_index(value):
    """Months since year 0 for "2020-03", "2020" or "Mar 2020"; None if there is no year."""
    value = str(value)
    year = re.search(r"\d{4}", value)
    if not year:
        return None
    iso = re.match(r"\d{4}-(\d{1,2})", value)
    month = int(iso.group(1)) - 1 if iso else _MONTHS.get(value[:3].lower(), 0)
    return int(year.group()) * 12 + month


def _years_experience(positions) -> int:
    """Years worked, counting overlapping positions once."""
    now = datetime.now()
    spans = []
    for pos in positions:
        start = _month_index(pos.get("start_date", "") or pos.get("started_on", ""))
        end = pos.get("end_date", "") or pos.get("finished_on", "")
        end = now.year * 12 + now.month - 1 if end in ("", "Present") else _month_index(end)
        if start is not None and end is not None:
            spans.append((start, end))
    months = covered = 0
    for start, end in sorted(spans):
        months += max(0, end - max(start, covered))
        covered = max(covered, end)
    return round(months / 12)


_LEVELS = {
    "senior": r"senior|s[eê]nior|sr",
    "lead": r"lead|l[ií]der",
    "principal": r"principal",
    "staff": r"staff",
    "director": r"director|diretora?",
    "manager": r"manager|gerente",
    "head": r"head",
}


def build_profile_fingerprint(profile: dict) -> dict:
    """Extract a rich matching fingerprint from the full profile."""

    skills = list(dict.fromkeys(s.lower().strip() for s in profile.get("skills", []) if s.strip()))

    # Extract tech/tools from experience descriptions
    all_desc_text = " ".join(
        pos.get("description", "") for pos in profile.get("positions", [])
    ).lower()
    # Also include summary
    all_desc_text += " " + (profile.get("summary", "") or "").lower()

    # Common tech patterns to extract from descriptions
    tech_patterns = [
        r'(?<!\w)(?:c\+\+|c#)(?!\w)',
        r'\b(?:python|javascript|typescript|java|ruby|go|rust|php|scala|kotlin|swift)\b',
        r'\b(?:react|angular|vue|node\.?js|express|django|flask|fastapi|spring|rails)\b',
        r'\b(?:aws|gcp|azure|docker|kubernetes|terraform|jenkins|circleci|github\s*actions)\b',
        r'\b(?:postgresql|mysql|mongodb|redis|elasticsearch|snowflake|bigquery|redshift)\b',
        r'\b(?:tableau|power\s*bi|metabase|looker|quicksight|d3\.?js|streamlit)\b',
        r'\b(?:airflow|dbt|spark|kafka|flink|etl|elt|data\s*pipeline)\b',
        r'\b(?:obiee|oracle|sql\s*server|informatica|qlik)\b',
        r'\b(?:html|css|sass|tailwind|figma|ux|ui)\b',
    ]
    desc_techs = set()
    for pattern in tech_patterns:
        for match in re.findall(pattern, all_desc_text):
            desc_techs.add(match.strip())

    # Unique job titles
    titles = list({
        pos.get("title", "").strip()
        for pos in profile.get("positions", [])
        if pos.get("title", "").strip()
    })

    # Current title (end_date is Present or empty)
    current_title = ""
    for pos in profile.get("positions", []):
        end = pos.get("end_date", "") or pos.get("finished_on", "")
        if end in ("Present", ""):
            current_title = pos.get("title", "").strip()
            if current_title:
                break

    # Headline parts
    headline_parts = []
    if profile.get("headline"):
        headline_parts = [
            p.strip() for p in re.split(r'[|/,]', profile["headline"])
            if p.strip() and len(p.strip()) > 3
        ]

    # Seniority level from titles
    seniority_keywords = []
    all_titles = fold(" ".join(titles))  # Portuguese titles too: "Analista Sênior"
    for level, pattern in _LEVELS.items():
        if re.search(rf"\b(?:{pattern})\b", all_titles):
            seniority_keywords.append(level)

    # Domain/industry keywords from descriptions
    domain_keywords = set()
    domain_patterns = [
        r'\b(?:healthcare|pharma|fintech|e-?commerce|saas|media|telecom|government)\b',
        r'\b(?:business\s*intelligence|data\s*analytics|data\s*engineering|data\s*viz)\b',
        r'\b(?:full\s*stack|front.?end|back.?end|devops|mlops|machine\s*learning)\b',
        r'\b(?:dashboard|reporting|visualization|analytics|etl|pipeline|warehouse)\b',
    ]
    for pattern in domain_patterns:
        for match in re.findall(pattern, all_desc_text):
            domain_keywords.add(match.strip())

    # Companies worked at (for industry signal)
    companies = [
        pos.get("company", "").strip()
        for pos in profile.get("positions", [])
        if pos.get("company", "").strip()
    ]

    # Years of experience (rough estimate from positions)
    years_exp = _years_experience(profile.get("positions", []))

    return {
        "skills": skills,
        "desc_techs": list(desc_techs),
        "titles": titles,
        "current_title": current_title,
        "headline_parts": headline_parts,
        "seniority": seniority_keywords,
        "domains": list(domain_keywords),
        "companies": companies,
        "location": profile.get("location", "") or "",
        "years_exp": years_exp,
        "languages": [l.get("name", "").lower() for l in profile.get("languages", [])],
        "_positions": profile.get("positions", []),  # raw positions for query generation
    }


def generate_search_queries(fp: dict) -> list:
    """Generate diverse search queries from profile fingerprint.

    Prioritizes current role and recent titles. Skips intern/junior/old
    titles that would waste a search slot for senior candidates.
    """
    queries = []
    skip_keywords = {"intern", "student", "trainee", "apprentice", "junior", "assistant"}

    def _is_relevant_title(title: str) -> bool:
        """Skip titles that are too junior for a senior candidate."""
        words = set(title.lower().split())
        if fp["seniority"] and words & skip_keywords:
            return False
        return True

    # Current/most recent title (highest priority)
    if fp["current_title"]:
        queries.append(fp["current_title"])

    # Headline parts that differ from current title
    for part in fp["headline_parts"]:
        if part.lower() != (fp["current_title"] or "").lower() and _is_relevant_title(part):
            queries.append(part)

    # Recent titles only — skip roles older than 7 years and irrelevant ones
    seen_lower = {q.lower() for q in queries}
    current_year = datetime.now().year
    for pos in fp.get("_positions", []):
        title = (pos.get("title") or "").strip()
        if not title or title.lower() in seen_lower:
            continue
        # Check recency
        end = pos.get("end_date", "") or pos.get("finished_on", "") or "Present"
        try:
            end_year = current_year if end == "Present" else int(str(end)[:4])
        except (ValueError, IndexError):
            end_year = current_year
        if current_year - end_year > 7:
            continue
        if not _is_relevant_title(title):
            continue
        queries.append(title)
        seen_lower.add(title.lower())

    # Tech-stack combo (top 3 desc_techs that are most distinctive)
    top_techs = [t for t in fp["desc_techs"] if t not in ("ui", "ux", "css", "html")][:3]
    if top_techs and len(queries) < 5:
        queries.append(" ".join(top_techs))

    # Cap at 5 queries to avoid excessive API calls
    return queries[:5]


# Bump when a change moves scores, so stored scores from another version are not compared as equals.
SCORE_VERSION = 2

# Section headings, folded, in English and Portuguese.
_REQUIRED_HEAD = (r"requirements?|requisitos?(?: (?:e qualificacoes|obrigatorios|tecnicos))?|pre-?requisitos"
                  r"|(?:minimum |basic |required )?qualifications|required(?: skills)?|must[- ]haves?"
                  r"|what you(?:'ll| will)? need|what we(?:'re| are) looking for|what you bring|who you are"
                  r"|you have|you should have|o que (?:buscamos|esperamos(?: de voce)?)|qualificacoes")
_NICE_HEAD = (r"nice[- ]to[- ]haves?|bonus(?: points)?|preferred(?: qualifications| skills)?|diferenciais"
              r"|(?:requisitos )?desejaveis?|plus|(?:it'?s )?a plus|good to have|extra points|pontos extras"
              r"|(?:sera|seria) um diferencial")
_OTHER_HEAD = (r"responsibilities|responsabilidades(?: e atribuicoes)?|atribuicoes|what you(?:'ll| will)? do"
               r"|about (?:us|the (?:role|job|team|company))|sobre (?:nos|a vaga|a empresa|o time)|benefits"
               r"|beneficios|perks|what we offer|o que oferecemos|informacoes adicionais|etapas do processo"
               r"|how to apply|the role|your role|descricao da vaga|job description|compensation")
# A required-section line that says it is optional.
_NICE_LINE = re.compile(r"\b(?:is a plus|a plus|nice to have|preferred|preferably|bonus|desejavel|diferencial"
                        r"|preferencialmente)\b")


def _heading(line: str):
    """(kind, rest of the line) when the line opens a section, else None."""
    bare = re.sub(r"^[\s#*_>\-•·]+|[\s*_]+$", "", fold(line))
    for kind, pattern in (("nice", _NICE_HEAD), ("required", _REQUIRED_HEAD), ("other", _OTHER_HEAD)):
        hit = re.match(rf"(?:{pattern})\s*[*_]*\s*(?::|$)", bare)
        if hit and len(bare) < 80:
            return kind, bare[hit.end():].strip()
    return None


def split_requirements(text: str) -> dict:
    """The required and nice-to-have parts of a posting, folded.

    Sections start at headings like "Requirements", "Requisitos", "Nice to have" or "Diferenciais".
    A required line that says "is a plus" or "desejável" counts as nice to have. Without any such
    heading the whole text counts as required, and "sectioned" is False.
    """
    parts = {"required": [], "nice": [], "other": []}
    kind, sectioned = "other", False
    for line in text.splitlines():
        head = _heading(line)
        if head:
            kind, line = head
            sectioned = sectioned or kind != "other"
        parts["nice" if kind == "required" and _NICE_LINE.search(fold(line)) else kind].append(fold(line))
    if not sectioned:
        lines = [fold(l) for l in text.splitlines()]
        parts = {"required": [l for l in lines if not _NICE_LINE.search(l)],
                 "nice": [l for l in lines if _NICE_LINE.search(l)]}
    return {"required": "\n".join(parts["required"]), "nice": "\n".join(parts["nice"]), "sectioned": sectioned}


# Skills a data posting asks for: the name shown, then the folded ways postings write it.
# Words that are also plain prose ("go", "R", "excel at") are left out.
_SKILLS = {
    "python": ["python"], "sql": ["sql"], "scala": ["scala"], "java": ["java"],
    "javascript": ["javascript"], "typescript": ["typescript"], "rust": ["rust"],
    "spark": ["spark", "pyspark"], "airflow": ["airflow"], "dbt": ["dbt"], "kafka": ["kafka"],
    "flink": ["flink"], "hadoop": ["hadoop"], "hive": ["hive"], "databricks": ["databricks"],
    "snowflake": ["snowflake"], "bigquery": ["bigquery"], "redshift": ["redshift"],
    "postgresql": ["postgresql", "postgres"], "mysql": ["mysql"], "mongodb": ["mongodb"],
    "aws": ["aws", "amazon web services"], "gcp": ["gcp", "google cloud"], "azure": ["azure"],
    "docker": ["docker"], "kubernetes": ["kubernetes", "k8s"], "terraform": ["terraform"], "git": ["git"],
    "tableau": ["tableau"], "power bi": ["power bi", "powerbi"], "looker": ["looker"],
    "metabase": ["metabase"], "qlik": ["qlik"], "pandas": ["pandas"],
    "fivetran": ["fivetran"], "dagster": ["dagster"], "etl": ["etl", "elt"],
    "machine learning": ["machine learning", "aprendizado de maquina"],
    "statistics": ["statistics", "estatistica"], "a/b testing": ["a/b testing", "testes a/b"],
    "data modeling": ["data modeling", "data modelling", "modelagem de dados"],
    "data warehouse": ["data warehouse", "data warehousing"], "ci/cd": ["ci/cd"],
}


def skills_in(text: str) -> list:
    """The known skills a folded text names."""
    return [name for name, forms in _SKILLS.items() if any(has_term(f, text) for f in forms)]


# A list of examples ("e.g. Airflow, Dagster", "such as ...", "como ..."), to the end of its clause.
_EXAMPLES = re.compile(r"(?:\be\.g\.|\bsuch as|\bfor example|\bpor exemplo|\bcomo|\bex\.)[:,]?\s*(.*?)(?=[;)\n]|\.(?:\s|$)|$)")
_OR_GAP = re.compile(r"\s*,?\s*(?:\bor\b|\bou\b|/)\s*")


def skill_groups(text: str, extra=(), alt=()) -> list:
    """The known skills a folded text names, as groups any one of which meets the requirement.

    "Airflow or Dagster", "Airflow/Dagster", "Airflow ou Dagster", "Python, Scala or Java" and the
    examples after "e.g." or "such as" are one group each; every other skill is a group of its own.
    extra: more folded terms (the candidate's own skills) that can be an alternative in a group
    ("Airflow or Prefect") or a requirement of their own. alt: terms that only meet a group with
    a known or extra term in it (techs read from the candidate's experience).
    """
    vocab = {**{t: [t] for t in [*alt, *extra] if t.strip()}, **_SKILLS}
    found = sorted((m.start(), -m.end(), name not in _SKILLS, name) for name, forms in vocab.items() for f in forms
                   for m in re.finditer(rf"(?<![\w+#&]){re.escape(f)}{'s?' if len(f) > 3 else ''}(?![\w+#&])", text))
    spans, end = [], 0
    for start, neg_end, _, name in found:  # overlapping matches: the longest, then the known skill
        if start >= end:
            spans.append((start, -neg_end, name))
            end = -neg_end
    groups, used = [], set()
    for ex in _EXAMPLES.finditer(text):
        inside = [i for i, (start, _, _) in enumerate(spans) if ex.start(1) <= start < ex.end(1) and i not in used]
        if inside:
            groups.append([spans[i][2] for i in inside])
            used.update(inside)
    run, joined = [], False
    for i, span in enumerate(spans + [None]):
        gap = text[run[-1][1]:span[0]] if run and span else None
        if span and i not in used and gap is not None and (_OR_GAP.fullmatch(gap) or re.fullmatch(r"\s*,\s*", gap)):
            joined = joined or bool(_OR_GAP.fullmatch(gap))
            run.append(span)
            continue
        groups += [[s[2] for s in run]] if joined else [[s[2]] for s in run]
        run, joined = ([span], False) if span and i not in used else ([], False)
    unique = []
    for g in groups:
        g = list(dict.fromkeys(g))
        if g not in unique and any(n not in alt or n in _SKILLS or n in extra for n in g):
            unique.append(g)
    return unique


def score_job(job_text: str, job_title: str, fp: dict, location: str = "", source: str = "") -> tuple:
    """Score a job against the profile fingerprint. Returns (score, pct, breakdown).

    Points: skills 20, techs from experience 15, title 15, seniority 10, domain 10, years 10,
    depth 5, then required skills covered 15 and nice-to-have covered 5 (max 105). breakdown
    holds each component's points, what matched, the skills missing and the eligibility.
    """
    text = job_text.lower()
    title = fold(english_title(job_title))  # accents folded on both sides of each comparison
    breakdown = {}

    # --- Skills match (0-20 pts) ---
    matched_skills = [s for s in fp["skills"] if has_term(s, text) or has_term(fold(s), title)]
    skill_score = min(len(matched_skills) * 2, 20)
    breakdown["skills"] = matched_skills

    # --- Tech from descriptions match (0-15 pts) ---
    matched_techs = [t for t in fp["desc_techs"] if has_term(t, text)]
    tech_score = min(len(matched_techs) * 2, 15)
    breakdown["techs"] = matched_techs

    # --- Title/role match (0-15 pts) ---
    title_score = 0
    matched_title = ""
    for past_title in fp["titles"]:
        past_words = [w for w in re.findall(r"[\w+#]+", fold(past_title)) if len(w) > 2]
        if not past_words:
            continue
        overlap = sum(1 for w in past_words if has_term(w, title))
        ratio = overlap / len(past_words)
        pts = round(ratio * 15)
        if pts > title_score:
            title_score = pts
            matched_title = past_title
    if matched_title:
        breakdown["title_match"] = matched_title

    # --- Seniority match (0-10 pts) ---
    # Title only: descriptions mention seniors the role merely works with.
    seniority_score = 0
    for level in fp["seniority"]:
        if re.search(rf"\b(?:{_LEVELS[level]})\b", title):
            seniority_score = 10
            breakdown["seniority"] = level
            break

    # --- Domain overlap (0-10 pts) ---
    matched_domains = [d for d in fp["domains"] if has_term(d, text)]
    domain_score = min(len(matched_domains) * 3, 10)
    if matched_domains:
        breakdown["domains"] = matched_domains

    # --- Experience level alignment (0-10 pts) ---
    exp_score = 0
    years_mentioned = re.findall(r'(\d+)\+?\s*(?:years?|yrs?)\s*(?:of\s+)?(?:experience|exp)', text)
    if years_mentioned:
        required_years = max(int(y) for y in years_mentioned)
        if fp["years_exp"] >= required_years:
            exp_score = 10
        elif fp["years_exp"] >= required_years - 2:
            exp_score = 5
        breakdown["years_required"] = required_years
        breakdown["years_have"] = fp["years_exp"]

    # --- Bonus: description depth (0-5 pts) ---
    all_profile_terms = set(fp["skills"] + fp["desc_techs"] + [d for d in fp["domains"]])
    unique_hits = sum(1 for t in all_profile_terms if has_term(t, text))
    depth_score = min(unique_hits, 5)

    # --- Requirements covered (0-15 required, 0-5 nice to have) ---
    have = fold(" ".join(fp["skills"] + fp["desc_techs"] + fp["domains"]))
    parts = split_requirements(job_text)
    # Profile skills the dictionary does not know ("Prefect") are requirements too; ones holding a
    # known skill ("Apache Airflow", "SQL Server") are that skill. Two letters are too vague ("Go").
    known = [f for forms in _SKILLS.values() for f in forms]
    own = [t for t in map(fold, fp["skills"]) if len(t) > 2 and not any(has_term(f, t) for f in known)]
    # techs from the experience text ("Oracle") only meet an alternative: "PostgreSQL or Oracle"
    alt = [t for t in map(fold, fp["desc_techs"]) if len(t) > 2 and t not in own and not any(has_term(f, t) for f in known)]
    req_groups = skill_groups(parts["required"], own, alt)
    required = list(dict.fromkeys(skills_in(parts["required"]) + [n for g in req_groups for n in g]))
    nice_groups = [g for g in ([n for n in g if n not in required] for g in skill_groups(parts["nice"], own, alt))
                   if any(n not in alt for n in g)]
    nice = list(dict.fromkeys([s for s in skills_in(parts["nice"]) if s not in required]
                              + [n for g in nice_groups for n in g]))

    def met(group):  # "Airflow or Dagster" is met by either
        return any(has_term(f, have) for n in group for f in _SKILLS.get(n, [n]))

    def missing(names, groups):
        unmet = {n for g in groups if not met(g) for n in g}
        return [n for n in names if n in unmet]
    breakdown["missing_required"] = missing(required, req_groups)
    breakdown["missing_nice"] = missing(nice, nice_groups)
    breakdown["required_skills"] = required
    breakdown["requirements_sectioned"] = parts["sectioned"]
    req_score = round(15 * sum(map(met, req_groups)) / len(req_groups)) if req_groups else 0
    nice_score = round(5 * sum(map(met, nice_groups)) / len(nice_groups)) if nice_groups else 0

    breakdown["points"] = {"skills": skill_score, "techs": tech_score, "title": title_score,
                           "seniority": seniority_score, "domain": domain_score, "years": exp_score,
                           "depth": depth_score, "required": req_score, "nice": nice_score}
    total = sum(breakdown["points"].values())
    max_possible = 105
    pct = round(total / max_possible * 100)
    breakdown["pct"] = pct
    breakdown["score_version"] = SCORE_VERSION

    # --- Who can take it: a restriction to another country blocks it ---
    breakdown["eligibility"] = eligibility(job_text, job_title, location, source, fp["location"])
    if breakdown["eligibility"]["status"] == "excluded":
        breakdown["blocked"] = breakdown["eligibility"]["evidence"]

    return total, pct, breakdown
