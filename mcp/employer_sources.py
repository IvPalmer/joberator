"""
Direct employer boards and remote job feeds, stdlib only.

- Greenhouse, Lever and Ashby public job-board APIs, for the companies listed in
  ~/.joberator/employers.json (falls back to the shipped employers.example.json).
- We Work Remotely category RSS feeds and the Remotive public API.

Each board is fetched once per search and filtered locally by the search queries, so
more queries never mean more requests. Remotive asks for at most four calls a day, a
link back to its listing and a mention of it as the source: its responses are cached
for six hours, and its jobs keep the Remotive URL and "remotive" as their source.

collect() is the one entry point: jobs in the shape the other scrapers produce, plus
one note per board with its count or its error. A failing board never hides the others.
"""

import hashlib
import html as html_mod
import json
import os
import re
import time
import unicodedata
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

SITES = ("greenhouse", "lever", "ashby", "weworkremotely", "remotive")

EXAMPLE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "employers.example.json")
USER_AGENT = "joberator (+https://github.com/IvPalmer/joberator)"

URLS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{}/jobs?content=true",
    "lever": "https://api.lever.co/v0/postings/{}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{}?includeCompensation=true",
    "weworkremotely": "https://weworkremotely.com/categories/{}.rss",
    "remotive": "https://remotive.com/api/remote-jobs?category={}",
}
# Seconds a feed response is reused: Remotive asks for at most 4 calls a day; the WWR feed sets <ttl>60</ttl>
CACHE_TTL = {"remotive": 6 * 3600, "weworkremotely": 3600}


def config_path():
    return os.path.expanduser("~/.joberator/employers.json")


def load_targets():
    """Boards per site: the user's ~/.joberator/employers.json, else the shipped example."""
    path = config_path() if os.path.exists(config_path()) else EXAMPLE_PATH
    with open(path) as f:
        data = json.load(f)
    return {site: [str(b) for b in data.get(site, []) if str(b).strip()] for site in SITES}


# --- HTTP ---

def _get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as res:  # raises HTTPError on 4xx/5xx
        return res.read()


def _cached_get(url, ttl):
    """The response body, reused from ~/.joberator/cache while younger than ttl seconds."""
    cache_dir = os.path.expanduser("~/.joberator/cache")
    path = os.path.join(cache_dir, hashlib.sha1(url.encode()).hexdigest())
    if os.path.exists(path) and time.time() - os.path.getmtime(path) < ttl:
        with open(path, "rb") as f:
            return f.read()
    body = _get(url)
    os.makedirs(cache_dir, exist_ok=True)
    with open(path, "wb") as f:
        f.write(body)
    return body


def fetch(site, board):
    """Raw response body for one board (a company token or a feed category)."""
    url = URLS[site].format(urllib.request.quote(board))
    return _cached_get(url, CACHE_TTL[site]) if site in CACHE_TTL else _get(url)


# --- Parsers: response body -> job dicts ---

def parse_greenhouse(body, board):
    jobs = []
    for item in json.loads(body).get("jobs", []):
        location = (item.get("location") or {}).get("name", "")
        jobs.append(_job(
            "greenhouse", item.get("title"), item.get("company_name") or board, location,
            item.get("absolute_url"), _iso_date(item.get("first_published") or item.get("updated_at")),
            # Greenhouse escapes the HTML once more
            _html_to_text(html_mod.unescape(item.get("content") or "")),
            is_remote=_says_remote(location)))
    return jobs


def parse_lever(body, board):
    jobs = []
    for item in json.loads(body):
        cats = item.get("categories") or {}
        location = " / ".join(cats.get("allLocations") or [cats.get("location") or ""])
        parts = [item.get("descriptionPlain") or _html_to_text(item.get("description") or "")]
        for section in item.get("lists") or []:
            parts.append(f"{section.get('text', '')}\n{_html_to_text(section.get('content') or '')}")
        parts += [item.get("additionalPlain") or "", item.get("salaryDescriptionPlain") or ""]
        pay = item.get("salaryRange") or {}
        created = item.get("createdAt")
        jobs.append(_job(
            "lever", item.get("text"), board, location, item.get("hostedUrl"),
            datetime.fromtimestamp(created / 1000, timezone.utc).strftime("%Y-%m-%d") if created else "",
            "\n\n".join(p.strip() for p in parts if p and p.strip()),
            direct=item.get("applyUrl"),
            is_remote=item.get("workplaceType") == "remote" or _says_remote(location),
            job_type=_job_type(cats.get("commitment")),
            min_amount=pay.get("min"), max_amount=pay.get("max"), currency=pay.get("currency", ""),
            interval={"per-year-salary": "yearly", "per-month-salary": "monthly",
                      "per-hour-wage": "hourly"}.get(pay.get("interval"), "")))
    return jobs


def parse_ashby(body, board):
    jobs = []
    for item in json.loads(body).get("jobs", []):
        if item.get("isListed") is False:
            continue
        places = [item.get("location") or ""] + [s.get("location", "") for s in item.get("secondaryLocations") or []]
        location = " / ".join(p for p in places if p)
        jobs.append(_job(
            "ashby", item.get("title"), board, location, item.get("jobUrl"), _iso_date(item.get("publishedAt")),
            item.get("descriptionPlain") or _html_to_text(item.get("descriptionHtml") or ""),
            direct=item.get("applyUrl"),
            is_remote=bool(item.get("isRemote")) or item.get("workplaceType") == "Remote",
            job_type=_job_type(item.get("employmentType")),
            salary=((item.get("compensation") or {}).get("compensationTierSummary") or "")))
    return jobs


def parse_weworkremotely(body, board):
    jobs = []
    for item in ET.fromstring(body).iter("item"):
        text = {child.tag: (child.text or "").strip() for child in item}
        company, _, title = text.get("title", "").partition(": ")
        if not title:  # no "Company: " prefix
            company, title = "", company
        try:
            posted = parsedate_to_datetime(text.get("pubDate", "")).strftime("%Y-%m-%d")
        except (TypeError, ValueError):
            posted = ""
        jobs.append(_job(
            "weworkremotely", title, company, text.get("region") or "Remote", text.get("link") or text.get("guid"),
            posted, _html_to_text(text.get("description", "")), is_remote=True,
            job_type=_job_type(text.get("type"))))
    return jobs


def parse_remotive(body, board):
    jobs = []
    for item in json.loads(body).get("jobs", []):
        jobs.append(_job(
            "remotive", item.get("title"), (item.get("company_name") or "").strip(),
            item.get("candidate_required_location") or "Remote",
            item.get("url"),  # Remotive's terms: link back to its listing
            _iso_date(item.get("publication_date")), _html_to_text(item.get("description") or ""),
            is_remote=True, job_type=_job_type(item.get("job_type")), salary=item.get("salary") or ""))
    return jobs


PARSERS = {"greenhouse": parse_greenhouse, "lever": parse_lever, "ashby": parse_ashby,
           "weworkremotely": parse_weworkremotely, "remotive": parse_remotive}


# --- Entry point ---

def collect(sites, queries, is_remote=False, hours_old=0, job_type="", targets=None):
    """Jobs from the asked-for sites whose title matches any query, and one note per board.

    sites: names (others are ignored); queries: titles to match ([] keeps every job).
    Returns (jobs, notes); a note is {"query": "<board> (<site>)", "count": n} plus "error" when
    the board failed.
    """
    wanted = [s for s in dict.fromkeys(s.strip().lower() for s in sites) if s in SITES]
    if not wanted:
        return [], []
    try:
        targets = targets or load_targets()
    except (OSError, ValueError) as e:
        return [], [{"query": f"employer list ({s})", "count": 0, "error": f"cannot read employers.json: {e}"}
                    for s in wanted]
    oldest = (datetime.now() - timedelta(hours=hours_old)).strftime("%Y-%m-%d") if hours_old > 0 else ""
    jobs, notes, urls = [], [], set()
    for site in wanted:
        if not targets.get(site):
            notes.append({"query": f"no boards listed ({site})", "count": 0,
                          "error": f"add {site} entries to {config_path()}"})
        for board in targets.get(site, []):
            label = f"{board} ({site})"
            try:
                found = PARSERS[site](fetch(site, board), board)
            except Exception as e:  # one dead board is reported, the rest still run
                notes.append({"query": label, "count": 0, "error": f"{type(e).__name__}: {e}"})
                continue
            kept = [j for j in found
                    if j["job_url"] and j["job_url"] not in urls
                    and (not queries or any(_matches_query(j["title"], q) for q in queries))
                    and (not is_remote or j["is_remote"])
                    and (not job_type or j["job_type"] == job_type)
                    and (not j["date_posted"] or j["date_posted"] >= oldest)]
            urls.update(j["job_url"] for j in kept)
            jobs += kept
            notes.append({"query": label, "count": len(kept)})
    return jobs, notes


# --- Helpers ---

def _job(site, title, company, location, url, posted, description, direct="", is_remote=False,
         job_type="", salary="", **pay):
    """A job dict in the shape brazil_scrapers and the jobspy rows give."""
    return {
        "title": (title or "").strip(),
        "company": (company or "").strip(),
        "location": location or "",
        "job_url": url or "",
        "job_url_direct": direct or url or "",
        "salary": salary,
        "site": site,
        "date_posted": posted or "",
        "description": description or "",
        "is_remote": is_remote,
        "job_type": job_type,
        **pay,
    }


def _iso_date(text):
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).strftime("%Y-%m-%d")
    except (TypeError, ValueError):
        return ""


def _says_remote(location):
    return bool(re.search(r"remote|anywhere|worldwide", location or "", re.I))


def _job_type(text):
    """jobspy's job type for a board's own label ("Full-time", "FullTime", "full_time", "Contract")."""
    text = re.sub(r"[^a-z]", "", (text or "").lower())
    for needle, kind in (("full", "fulltime"), ("part", "parttime"), ("intern", "internship"),
                         ("contract", "contract"), ("freelance", "contract"), ("temporary", "contract")):
        if needle in text:
            return kind
    return ""


def _fold(text):
    return unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()


_STOP = {"de", "da", "do", "of", "and", "the", "remote", "senior", "sr", "jr", "lead"}


def _matches_query(title, query):
    """Every meaningful query word starts a word in the title, by its first five letters.

    Short words must match whole ("data" is not "database"). Seniority words and "remote" are
    ignored: these boards list every level and are filtered for remote separately.
    "Data Engineer" matches "Senior Data Engineering Manager".
    """
    title = _fold(title)
    words = [w for w in re.findall(r"\w+", _fold(query)) if len(w) > 1 and w not in _STOP]
    return bool(words) and all(
        re.search(rf"\b{re.escape(w)}\b" if len(w) <= 4 else rf"\b{re.escape(w[:5])}", title) for w in words)


def _html_to_text(html_str):
    if not html_str:
        return ""
    text = re.sub(r"<br\s*/?>", "\n", html_str)
    text = re.sub(r"<li[^>]*>", "\n- ", text)
    text = re.sub(r"<(?:p|div|h\d)[^>]*>", "\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = html_mod.unescape(text).replace("\xa0", " ")
    return re.sub(r"\n\s*\n(\s*\n)+", "\n\n", text).strip()
