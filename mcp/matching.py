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


def merge_duplicates(jobs: list) -> list:
    """Keep the best-scored copy of each posting; the others become its "also_on" links.

    jobs: dicts with title, company, location, source, url, score and breakdown. Only copies on
    different boards whose country and city agree (or are unknown) merge: one board listing the same
    title twice means two vacancies. Jobs without a company are kept as is. A US-only
    restriction found in any copy stays on the kept one.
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


# "US" stays case-sensitive: "join us only" is not a requirement.
_US = r"(?:(?i:united states)|U\.S\.A?\.?|USA?)(?!\w)"
_US_ONLY = re.compile(
    rf"(?i:authori[sz]ed to work in (?:the )?){_US}"
    rf"|(?i:must (?:reside|live|be (?:based|located)) in (?:the )?){_US}"
    rf"|(?i:must be (?:an? )?){_US}(?i: citizens?)"
    rf"|{_US}(?i: (?:citizens?(?:hip)? (?:only|(?:is )?required)|residents? only|only))"
)
_NOT_REQUIRED = re.compile(r"(?:\bnot|n't|\bno need|\bwithout)\s+(?:(?!must|candidate|applicant)\w+\s+){0,4}$", re.I)
_OPEN_ELSEWHERE = re.compile(r"latam|latin america|south america|bra[sz]il|worldwide|anywhere", re.I)


def work_auth_blocker(text: str) -> str:
    """The sentence that limits a job to people in the US, or ""."""
    # "U.S." ends a sentence only before a capital letter
    for sentence in re.split(r"(?<=[.!?])(?<!U\.S\.)\s+|(?<=U\.S\.)\s+(?=[A-Z])(?!(?i:citizen|resident|only))|\n", text):
        hit = _US_ONLY.search(sentence)
        if hit and not _NOT_REQUIRED.search(sentence[:hit.start()]) and not _OPEN_ELSEWHERE.search(sentence):
            return sentence.strip()[:200]
    return ""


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


def score_job(job_text: str, job_title: str, fp: dict) -> tuple:
    """Score a job against the profile fingerprint. Returns (score, pct, breakdown)."""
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

    total = skill_score + tech_score + title_score + seniority_score + domain_score + exp_score + depth_score
    max_possible = 85
    pct = round(total / max_possible * 100)
    breakdown["pct"] = pct

    # --- Hard blocker: US-only role, candidate elsewhere ---
    if "united states" not in fp["location"].lower():
        blocker = work_auth_blocker(f"{job_title}\n{job_text}")
        if blocker:
            breakdown["blocked"] = blocker

    return total, pct, breakdown
