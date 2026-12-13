"""
Scrapers for Brazilian job platforms: Gupy and Vagas.com.br.
No external dependencies beyond requests + BeautifulSoup (stdlib-compatible fallback).
"""

import json
import re
import html as html_mod
import unicodedata
from datetime import datetime, timedelta
from urllib.parse import quote

import requests

# The job search the public Gupy portal itself calls; no auth required
GUPY_API = "https://portal.gupy.io/api/job-search/jobs"

# Vagas.com.br — HTML scraping
VAGAS_BASE = "https://www.vagas.com.br"


# Portuguese equivalents of common English titles, for the Brazilian boards
_TITLE_PT = {
    "analytics engineer": "engenheiro de dados",
    "data engineer": "engenheiro de dados",
    "data analyst": "analista de dados",
    "data analytics": "analista de dados",
    "data scientist": "cientista de dados",
    "business intelligence analyst": "analista BI",
    "software engineer": "engenheiro de software",
    "full stack developer": "desenvolvedor full stack",
    "frontend developer": "desenvolvedor frontend",
    "backend developer": "desenvolvedor backend",
    "web developer": "desenvolvedor web",
    "product manager": "gerente de produto",
    "project manager": "gerente de projetos",
    "devops engineer": "engenheiro devops",
    "qa engineer": "analista de qualidade",
}


def portuguese_queries(query):
    """The query and, when it names a known English title, its Portuguese form."""
    variants = [query]
    for en, pt in _TITLE_PT.items():
        if en in query.lower():
            variants.append(pt)
            break
    return list(dict.fromkeys(variants))


# Gupy vacancy types as jobspy job types; types missing here match no job_type filter
_GUPY_TYPES = {
    "vacancy_type_effective": "fulltime",
    "vacancy_type_internship": "internship",
    "vacancy_type_temporary": "contract",
    "vacancy_legal_entity": "contract",
    "vacancy_type_outsource": "contract",
    "vacancy_type_autonomous": "contract",
    "vacancy_type_freelancer": "contract",
}


def search_gupy(query, results_wanted=15, is_remote=False, location="", job_type=""):
    """Search Gupy's public job search. Returns list of job dicts; raises if it fails."""
    jobs = []
    offset = 0
    per_page = 20

    while len(jobs) < results_wanted:
        params = {"jobName": query, "offset": offset, "limit": per_page}
        if is_remote:
            params["workplaceType"] = "remote"
        if location and location.lower() not in ("brazil", "brasil", "remote"):
            params["state"] = location

        resp = requests.get(GUPY_API, params=params, timeout=15)
        resp.raise_for_status()
        data = resp.json()

        items = data.get("data", [])
        total = data.get("pagination", {}).get("total", 0)

        if not items:
            break

        for item in items:
            workplace = item.get("workplaceType", "")
            # Extract salary from description HTML if present
            desc_html = item.get("description", "")
            salary = _extract_salary_from_html(desc_html)
            desc_text = _html_to_text(desc_html)

            job_url = item.get("jobUrl", "")
            kind = _GUPY_TYPES.get(item.get("type", ""), "")
            if job_type and kind != job_type:
                continue

            # Skip inactive listings with broken URLs
            if "&" in job_url.split("?")[0] or "inactive.gupy.io" in job_url:
                continue

            jobs.append({
                "title": item.get("name", ""),
                "company": item.get("careerPageName", ""),
                "location": _gupy_location(item),
                "job_url": job_url,
                "job_url_direct": job_url,  # Gupy apply is always on their site
                "salary": salary,
                "site": "gupy",
                "date_posted": _parse_date(item.get("publishedDate", "")),
                "description": desc_text,  # whole text: scoring reads the requirements at the end
                "is_remote": workplace == "remote",
                "workplace_type": workplace,
                "job_type": kind,
            })

            if len(jobs) >= results_wanted:
                break

        offset += per_page
        if offset >= total:
            break

    return jobs


def search_vagas(query, results_wanted=15, is_remote=False):
    """Scrape Vagas.com.br search results. Returns list of job dicts; raises if it fails.

    The site refuses its home-office filter to scripts, so remote roles are
    picked from the description instead. Its search also matches loosely
    ("engenheiro de dados" returns civil engineers), so titles are checked.
    """
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        print("[Vagas] BeautifulSoup not available, skipping")
        return []

    jobs = []
    page = 1
    looked_up = 0  # detail pages fetched, capped to stay polite
    slug = quote(query.replace(" ", "-"))

    while len(jobs) < results_wanted and page <= 3:
        url = f"{VAGAS_BASE}/vagas-de-{slug}?pagina={page}"
        resp = requests.get(url, timeout=15, headers={
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
        })
        resp.raise_for_status()

        soup = BeautifulSoup(resp.text, "html.parser")
        listings = soup.select("li.vaga")

        if not listings:
            break

        for li in listings:
            title_el = li.select_one("a.link-detalhes-vaga")
            if not title_el:
                continue

            title = title_el.get("title", "") or title_el.get_text(strip=True)
            if not _matches_query(title, query):
                continue
            href = title_el.get("href", "")
            job_url = VAGAS_BASE + href if href.startswith("/") else href

            company_el = li.select_one("span.emprVaga")
            company = company_el.get_text(strip=True) if company_el else ""

            location_el = li.select_one(".vaga-local")
            location = next(location_el.stripped_strings, "") if location_el else ""

            date_el = li.select_one(".data-publicacao")
            date_text = date_el.get_text(strip=True) if date_el else ""

            desc_el = li.select_one("div.detalhes")
            description = desc_el.get_text(strip=True) if desc_el else ""

            job = {
                "title": title,
                "company": company,
                "location": location,
                "job_url": job_url,
                "job_url_direct": job_url,
                "salary": "",
                "site": "vagas",
                "date_posted": _parse_br_date(date_text),
                "description": description,
                "is_remote": is_remote,
            }

            # The detail page has the full description (JSON-LD)
            if looked_up >= 40:
                return jobs
            looked_up += 1
            try:
                _enrich_vagas_detail(job)
            except Exception:
                pass
            if is_remote and not re.search(
                    r"home[\s-]?office|remot[oa]|anywhere", f"{job['title']} {job['description']}", re.I):
                continue
            jobs.append(job)

            if len(jobs) >= results_wanted:
                break

        page += 1

    return jobs


def _enrich_vagas_detail(job):
    """Fetch Vagas.com.br detail page for full description and JSON-LD data."""
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        return

    resp = requests.get(job["job_url"], timeout=10, headers={
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
    })
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    # Extract JSON-LD
    ld_script = soup.select_one('script[type="application/ld+json"]')
    if ld_script:
        try:
            ld = json.loads(ld_script.string)
            if ld.get("description"):
                job["description"] = _html_to_text(ld["description"])
            loc = ld.get("jobLocation", {})
            if isinstance(loc, dict):
                addr = loc.get("address", {})
                city = addr.get("addressLocality", "")
                state = addr.get("addressRegion", "")
                if city or state:
                    job["location"] = f"{city} / {state}".strip(" /")
        except (json.JSONDecodeError, AttributeError):
            pass

    # Try to extract salary
    salary_el = soup.select_one("span.info-icon--salary")
    if salary_el:
        salary_text = salary_el.find_next_sibling(string=True)
        if salary_text and "combinar" not in salary_text.lower():
            job["salary"] = salary_text.strip()


# --- Helpers ---

def _gupy_location(item):
    parts = []
    if item.get("city"):
        parts.append(item["city"])
    if item.get("state"):
        parts.append(item["state"])
    if not parts and item.get("country"):
        parts.append(item["country"])
    wt = item.get("workplaceType", "")
    if wt == "remote":
        parts.append("Remote")
    elif wt == "hybrid":
        parts.append("Hybrid")
    return " / ".join(parts) if parts else ""


def _parse_date(iso_str):
    try:
        return datetime.fromisoformat(iso_str.replace("Z", "+00:00")).strftime("%Y-%m-%d")
    except (ValueError, AttributeError):
        return ""


def _fold(text):
    """Lowercase without accents."""
    return unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()


def _matches_query(title, query):
    """Every query word appears in the title by stem (engenheiro ~ engenharia)."""
    title = _fold(title)
    return all(re.search(rf"\b{re.escape(w[:5])}", title)
               for w in re.findall(r"\w+", _fold(query)) if len(w) > 1 and w not in ("de", "da", "do"))


def _parse_br_date(text):
    """Parse '16/01/2026', 'Hoje', 'Ontem' or 'Há 4 dias'."""
    relative = {"hoje": 0, "ontem": 1}.get(_fold(text or "").strip())
    ago = re.match(r"ha (\d+) dia", _fold(text or "").strip())
    if ago:
        relative = int(ago.group(1))
    if relative is not None:
        return (datetime.now() - timedelta(days=relative)).strftime("%Y-%m-%d")
    try:
        return datetime.strptime(text.strip(), "%d/%m/%Y").strftime("%Y-%m-%d")
    except (ValueError, AttributeError):
        return ""


def _html_to_text(html_str):
    """Simple HTML to text conversion."""
    if not html_str:
        return ""
    text = re.sub(r'<br\s*/?>', '\n', html_str)
    text = re.sub(r'<li[^>]*>', '\n- ', text)
    text = re.sub(r'<p[^>]*>|</?h\d[^>]*>', '\n', text)  # headings on their own line mark sections
    text = re.sub(r'<[^>]+>', '', text)
    text = html_mod.unescape(text)
    return re.sub(r'\n{3,}', '\n\n', text).strip()


def _extract_salary_from_html(html_str):
    """Try to find salary info in Gupy description HTML."""
    if not html_str:
        return ""
    text = _html_to_text(html_str).lower()
    patterns = [
        r'(?:sal[aá]rio|remunera[çc][aã]o)\s*:?\s*(r\$[\d\.,]+(?:\s*(?:a|até|-)\s*r\$[\d\.,]+)?)',
        r'(r\$\s*[\d\.,]+(?:\s*(?:a|até|-)\s*r\$\s*[\d\.,]+)?)',
    ]
    for pat in patterns:
        m = re.search(pat, text)
        if m:
            return m.group(1).strip()
    return ""
