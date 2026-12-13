"""Matching, salary and scraper-parsing checks. No network.

    mcp/.venv/bin/python tests/test_matching.py
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mcp"))

from brazil_scrapers import _matches_query, _parse_br_date
from brazil_scrapers import portuguese_queries
from matching import (SCORE_VERSION, annual_usd, below_min_salary, build_profile_fingerprint, clean, eligibility,
                      format_salary, merge_duplicates, score_job, split_requirements, work_auth_blocker)


def test_portuguese_titles_score_like_english():
    f = fp(location="Brazil", positions=[pos("2020-01", None, "Senior Data Engineer")])
    en = score_job("", "Senior Data Engineer", f)[2]
    pt = score_job("", "Engenheiro(a) de Dados Sênior", f)[2]
    assert pt["title_match"] == en["title_match"] == "Senior Data Engineer", pt
    assert pt["seniority"] == "senior"
    f = fp(location="Brazil", skills=["Análise de Dados"], positions=[pos("2020-01", None, "Analista de Dados Sênior")])
    score, _, bd = score_job("", "Analista de Dados Sênior", f)
    assert bd["title_match"] and bd["seniority"] == "senior" and score == 15 + 10, (score, bd)
    assert score_job("", "Especialista em Análise de Dados", f)[2]["skills"] == ["análise de dados"]
    assert portuguese_queries("Senior Data Engineer") == ["Senior Data Engineer", "engenheiro de dados"]


def test_merge_duplicates():
    def job(url, source, score, title="Data Engineer | PL", company="Air Company", blocked=""):
        return {"title": title, "company": company, "source": source, "url": url, "score": score,
                "breakdown": {"blocked": blocked} if blocked else {}}
    kept = merge_duplicates([
        job("a", "indeed", 30, company="AIR COMPANY", blocked="US citizens only"), job("b", "gupy", 33),
        job("c", "linkedin", 9, company=""), job("d", "indeed", 9, company=""),  # no company: cannot tell
        job("e", "gupy", 20, title="C++ Developer"), job("f", "indeed", 20, title="C# Developer"),
        job("g", "gupy", 10, title="QA"), job("h", "gupy", 10, title="QA")])  # one board, two vacancies
    assert sorted(j["url"] for j in kept) == ["b", "c", "d", "e", "f", "g", "h"], kept
    assert kept[0]["also_on"] == [{"source": "indeed", "url": "a"}]
    assert kept[0]["breakdown"]["blocked"] == "US citizens only"  # a restriction in any copy stays
    # two vacancies, one per country, each on two boards: two postings, restriction on the US one only
    jobs = [dict(job(u, src, sc), location=loc, breakdown={"blocked": "US only"} if loc == "Austin, TX, USA" else {})
            for u, src, sc, loc in [("1", "linkedin", 90, "Brazil"), ("2", "linkedin", 80, "Austin, TX, USA"),
                                    ("3", "indeed", 70, "São Paulo, Brasil"), ("4", "indeed", 60, "United States")]]
    kept = merge_duplicates(jobs)
    assert [(j["url"], [o["url"] for o in j["also_on"]], bool(j["breakdown"])) for j in kept] == [
        ("1", ["3"], False), ("2", ["4"], True)], kept
    # Gupy omits the country; another city is another vacancy; remote copies still merge
    jobs = [dict(job(u, src, sc), location=loc) for u, src, sc, loc in [
        ("5", "gupy", 80, "São Paulo / SP / Remote"), ("6", "linkedin", 70, "Austin, TX, USA"),
        ("7", "indeed", 60, "Rio de Janeiro, Brazil"), ("8", "indeed", 50, "Remote")]]
    assert [(j["url"], [o["url"] for o in j["also_on"]]) for j in merge_duplicates(jobs)] == [
        ("5", ["8"]), ("6", []), ("7", [])]
    assert score_job("", "Data Engineer (Remote)", fp(skills=["数据分析"]))[2]["skills"] == []


def fp(**profile):
    return build_profile_fingerprint(profile)


def pos(start, end, title="Senior Data Engineer"):
    return {"title": title, "start_date": start, "end_date": end}


def test_terms_match_whole_words():
    f = fp(skills=["Go", "R", "SQL", "SQL"])
    assert score_job("Ongoing training and NoSQL. R&D team.", "Recruiter", f)[0] == 0
    assert score_job("We use Go, R and SQL.", "Dev", f)[2]["skills"] == ["go", "r", "sql"]
    # plurals still count
    assert score_job("Build dashboards", "x", fp(skills=["dashboard"]))[2]["skills"] == ["dashboard"]


def test_symbol_languages():
    assert {"c++", "c#"} <= set(fp(summary="C++ C# python")["desc_techs"])
    assert score_job("C++ only", "x", fp(skills=["C"]))[2]["skills"] == []


def test_years_merge_overlaps():
    assert fp(positions=[pos("2020-01", "2025-01")] * 2)["years_exp"] == 5
    assert fp(positions=[pos("2010-01", "2012-01"), pos("2015-01", "2018-01")])["years_exp"] == 5
    # LinkedIn data-export dates
    assert fp(positions=[{"title": "x", "started_on": "Jan 2020", "finished_on": "Jan 2023"}])["years_exp"] == 3


def test_seniority_comes_from_the_advertised_role():
    f = fp(positions=[pos("2020-01", "2025-01")])
    assert "seniority" not in score_job("Junior role reporting to a senior engineer", "Junior Data Engineer", f)[2]
    assert score_job("", "Sr. Data Engineer", f)[2]["seniority"] == "senior"
    assert score_job("", "Engenheiro de Dados Sênior", f)[2]["seniority"] == "senior"


def test_work_auth_blocker():
    blocked = ["Must be authorized to work in the United States.", "US citizens only", "Remote (US only)",
               "You must reside in the U.S. to apply",
               "Candidates must be US citizens.", "U.S. Residents Only", "Candidates must be U.S. CITIZENS.",
               "Must be authorized to work in the U.S. We are a global company.",
               "We do not offer visa sponsorship, candidates must be authorized to work in the United States.",
               "We do not sponsor visas and you must be authorized to work in the US.", "Candidates must reside in the US. We work worldwide."]
    fine = ["Remote worldwide", "Join us only if you like data", "No visa sponsorship is provided",
            "Must be based in the US, Canada or Latin America", "Authorized to work in Brazil",
            "You do not need to be authorized to work in the United States.",
            "You don't have to be authorized to work in the U.S. for this role."]
    for t in blocked:
        assert work_auth_blocker(t), t
    for t in fine:
        assert not work_auth_blocker(t), t
    f = fp(location="Brasília, Brazil")
    assert score_job(blocked[0], "Data Engineer", f)[2]["blocked"]
    assert "blocked" not in score_job(blocked[0], "Data Engineer", fp(location="Austin, Texas, United States"))[2]


def test_salary():
    nan = float("nan")
    assert format_salary({"min_amount": nan, "max_amount": nan}) == ""
    assert format_salary({"min_amount": 5000, "max_amount": 8000, "currency": "BRL", "interval": "monthly"}) == "BRL 5,000 - 8,000 / monthly"
    assert format_salary({"min_amount": nan, "salary": "R$ 9.000"}) == "R$ 9.000"
    assert annual_usd({"max_amount": 60, "min_amount": 50, "currency": "USD", "interval": "hourly"}) == 124800
    # unknown currency or period is unknown, never zero
    assert annual_usd({"min_amount": 5000, "currency": "BRL", "interval": "monthly"}) is None
    assert annual_usd({"max_amount": 5000, "currency": "USD"}) is None
    # "50,000+" may still pay more than the minimum asked
    assert not below_min_salary({"min_amount": 50000, "currency": "USD", "interval": "yearly"}, 60000)
    assert below_min_salary({"max_amount": 50000, "currency": "USD", "interval": "yearly"}, 60000)


def test_clean():
    for v in (None, float("nan"), "nan", "None", "NaT"):
        assert clean(v) == ""
    assert clean("Acme") == "Acme"


def test_vagas_helpers():
    assert _matches_query("Analista de Engenharia de Dados III", "engenheiro de dados")
    assert not _matches_query("Engenheiro Civil Pleno", "engenheiro de dados")
    assert _parse_br_date("27/11/2026") == "2026-11-27"
    assert len(_parse_br_date("Há 4 dias")) == 10 and len(_parse_br_date("Hoje")) == 10
    assert _parse_br_date("?") == ""


def test_vagas_remote_is_filtered_before_the_limit():
    import brazil_scrapers as br
    row = '<li class="vaga"><a class="link-detalhes-vaga" title="Engenheiro de Dados" href="/v{0}"></a><div class="detalhes">{1}</div></li>'
    real = br.requests, br._enrich_vagas_detail
    br.requests = type("R", (), {"get": staticmethod(lambda *a, **k: type("P", (), {
        "text": row.format(1, "Presencial") + row.format(2, "100% Home Office"), "raise_for_status": lambda self: None})())})
    br._enrich_vagas_detail = lambda job: None
    try:
        assert [j["job_url"][-2:] for j in br.search_vagas("engenheiro de dados", 1, is_remote=True)] == ["v2"]
    finally:
        br.requests, br._enrich_vagas_detail = real


def test_gupy_job_type():
    import brazil_scrapers as br
    items = [{"name": "Estágio", "type": "vacancy_type_internship", "jobUrl": "https://x.gupy.io/1"},
             {"name": "Dados", "type": "vacancy_type_effective", "jobUrl": "https://x.gupy.io/2"}]
    real = br.requests
    br.requests = type("R", (), {"get": staticmethod(lambda *a, **k: type("P", (), {
        "json": lambda self: {"data": items, "pagination": {"total": 2}}, "raise_for_status": lambda self: None})())})
    try:
        assert [j["title"] for j in br.search_gupy("x", 5, job_type="fulltime")] == ["Dados"]
        assert len(br.search_gupy("x", 5)) == 2
    finally:
        br.requests = real


def test_other_countries_block_too():
    for t in ["Candidates must reside in Canada.", "Remote (UK only)", "This role is open to EU residents only",
              "You must be based in Germany to apply.", "Remote, anywhere in the US.",
              "We are only accepting candidates based in Mexico, Argentina or Colombia."]:
        assert work_auth_blocker(t), t
    for t in ["Must be based in Mexico or Brazil", "Eu tenho experiência", "Remote from anywhere in LATAM"]:
        assert not work_auth_blocker(t), t
    # a restriction to where the candidate lives is no blocker
    assert not work_auth_blocker("Candidates must reside in Canada.", home="Toronto, Canada")
    assert not work_auth_blocker("Remote (UK only)", home="London, United Kingdom")


def test_eligibility_from_brazil():
    home = "São Paulo, Brazil"
    excluded = [
        "Senior Data Engineer. Remote. You must be authorized to work in the United States. We do not sponsor visas.",
        "We hire in Canada only.\nRequirements: Python, SQL",
        "Analytics Engineer (Remote, US only). Benefits include 401k.",
        "Must reside in the UK. Hybrid in London twice a month.",
    ]
    eligible = [
        ("We are a fully remote team hiring worldwide. Requirements: dbt, Snowflake.", "worldwide"),
        ("Open to candidates in LATAM; you will overlap 4 hours with EST.", "LATAM"),
        ("Remote position for professionals based in Brazil, paid in USD via Deel.", "Brazil"),
        ("Contratação PJ, 100% remoto, para todo o Brasil.", "Brazilian contract"),
        ("Work hours aligned with UTC-3.", "Brazil time zone"),
    ]
    ambiguous = [
        "Fully remote. You will work closely with our New York team during EST business hours.",
        "We are an equal opportunity employer. Contractor role via an employer of record.",
        "Join our data platform team building pipelines in Python and Airflow.",
    ]
    for t in excluded:
        e = eligibility(t, "Data Engineer", home=home)
        assert e["status"] == "excluded" and e["evidence"] in t, (t, e)
    for t, signal in eligible:
        e = eligibility(t, "Data Engineer", home=home)
        assert e["status"] == "eligible" and signal in e["signals"] and e["evidence"] in t, (t, e)
    for t in ambiguous:  # unknown is never eligible
        assert eligibility(t, "Data Engineer", home=home)["status"] == "uncertain", t
    e = eligibility(ambiguous[0], "Data Engineer", home=home)
    assert e["signals"] == ["US hours overlap"] and e["evidence"] == ambiguous[0][len("Fully remote. "):], e
    assert "contractor/EOR" in eligibility(ambiguous[1], "x", home=home)["signals"]
    # the board or the location says Brazil
    assert eligibility("", "Engenheiro de Dados", source="gupy", home=home)["evidence"] == "listed on gupy"
    assert eligibility("", "Data Engineer", location="Remote, Brazil", home=home)["status"] == "eligible"
    assert eligibility("", "Data Engineer", location="Remote, United States", home=home) == {
        "status": "uncertain", "evidence": "location: Remote, United States", "signals": []}
    # "anywhere in the US" is a limit, not an opening
    assert eligibility("Remote: work from anywhere in the US.", "x", home=home)["status"] == "excluded"
    # scoring keeps the old "blocked" key for excluded jobs
    bd = score_job(excluded[0], "Data Engineer", fp(location=home))[2]
    assert bd["eligibility"]["status"] == "excluded" and bd["blocked"] == bd["eligibility"]["evidence"]
    bd = score_job(eligible[0][0], "Data Engineer", fp(location=home))[2]
    assert "blocked" not in bd and bd["eligibility"]["status"] == "eligible"


# Every example from the reviews: precision over recall, so anything not clearly about where the
# applicant may be is uncertain.
ELIGIBILITY_CASES = [
    ("This role is not open to candidates in Brazil.", "excluded"),
    ("We cannot hire in Brazil at this time.", "excluded"),
    ("Remote across LATAM, excluding Brazil.", "excluded"),
    ("Open to all of South America except Brazil.", "excluded"),
    ("Não aceitamos candidatos do Brasil para esta vaga.", "excluded"),
    ("Must reside in the US to support clients in Brazil.", "excluded"),
    ("Candidates must be located outside Brazil.", "excluded"),
    ("Open only to applicants outside of Brazil.", "excluded"),
    ("We are not hiring in Brazil.", "excluded"),
    ("You are not eligible to work in Brazil.", "excluded"),
    ("We can't hire in Brazil", "excluded"),
    ("Não contratamos no Brasil", "excluded"),
    ("Not open to LATAM", "excluded"),
    ("We aren't hiring in Brazil", "excluded"),
    ("We won't be hiring in Brazil", "excluded"),
    ("We cannot currently accept applications from candidates based in Brazil.", "excluded"),
    ("We are not currently able to hire candidates based in Brazil.", "excluded"),
    ("Unfortunately we do not offer relocation packages to professionals based in Brazil.", "uncertain"),
    ("No relocation is required and we are hiring in Brazil.", "eligible"),
    ("We do not discriminate and are open to candidates in Brazil.", "eligible"),
    ("We are not only open to candidates in Brazil but also Argentina.", "eligible"),
    ("Our customers are in Brazil.", "uncertain"),
    ("Our customers are in Brazil and Mexico.", "uncertain"),
    ("We recently opened an office in São Paulo, Brazil.", "uncertain"),
    ("You will support our LATAM clients.", "uncertain"),
    ("Our clients are based in Brazil. Fully remote role.", "uncertain"),
    ("Our engineering team is located in Brazil.", "uncertain"),
    ("We have offices across LATAM.", "uncertain"),
    ("A Brazil-based fintech is hiring.", "uncertain"),
    ("You will support clients based in Brazil.", "uncertain"),
    ("Candidates will work with a team located in Brazil.", "uncertain"),
    ("Based in Brazil, you will collaborate with teams outside Brazil.", "uncertain"),
    ("Based in Brazil, you must work with teams outside Brazil.", "uncertain"),
    ("Remote position.", "uncertain"),
    ("We are hiring in Brazil.", "eligible"),
    ("Brasil-based candidates welcome.", "eligible"),
    ("Remote from Brazil or Argentina.", "eligible"),
    ("Open to candidates in Brazil.", "eligible"),
    ("Must be based in Mexico or Brazil", "eligible"),
    ("Must be based in the US, Canada or LATAM", "eligible"),
    ("Remote, open to candidates in LATAM.", "eligible"),
    ("Remote from anywhere in LATAM", "eligible"),
    ("Remote - Brazil", "eligible"),
    ("We are hiring in Brazil and do not require candidates to live outside Brazil.", "eligible"),
    ("Candidates must not be located outside Brazil.", "eligible"),
    ("Vaga remota para profissionais de todo o Brasil.", "eligible"),
]


def test_eligibility_cases_from_reviews():
    home = "São Paulo, Brazil"
    wrong = [(t, want, e) for t, want in ELIGIBILITY_CASES
             if (e := eligibility(t, "Data Engineer", home=home))["status"] != want]
    assert not wrong, "\n".join(map(str, wrong))
    for t, want in ELIGIBILITY_CASES:
        if want != "uncertain":
            assert eligibility(t, "Data Engineer", home=home)["evidence"] in t, t
    # naming Brazil elsewhere in the sentence does not lift a US restriction
    t = "Must reside in the US to support clients in Brazil."
    assert work_auth_blocker(t, home) and eligibility(t, "x", home=home)["status"] == "excluded"


def test_merge_keeps_what_copies_prove_about_eligibility():
    def job(url, source, score, status):
        return {"title": "Data Engineer", "company": "Acme", "source": source, "url": url, "score": score,
                "breakdown": {"eligibility": {"status": status, "evidence": url, "signals": []}}}
    kept = merge_duplicates([job("l", "linkedin", 50, "uncertain"), job("g", "gupy", 40, "eligible")])
    assert len(kept) == 1 and kept[0]["breakdown"]["eligibility"]["evidence"] == "g"
    kept = merge_duplicates([job("l", "linkedin", 50, "eligible"), job("i", "indeed", 40, "excluded")])
    assert kept[0]["breakdown"]["eligibility"]["status"] == "excluded"


POSTING_EN = """About the role
We build data products with Python and Kafka.

**Requirements**
- 5+ years of experience with Python and SQL
- Airflow or Dagster in production
- Experience with Kafka is a plus

**Nice to have**
- dbt, Snowflake
- Looker

Benefits
- Spark training budget
"""

POSTING_PT = """Responsabilidades e atribuições
- Construir pipelines com Spark

Requisitos e qualificações
- Experiência com Python e SQL
- Conhecimento em AWS

Diferenciais:
- Databricks
- Power BI
"""


def test_requirements_split_by_section():
    en = split_requirements(POSTING_EN)
    assert en["sectioned"] and "airflow" in en["required"] and "kafka" in en["nice"]
    assert "dbt" in en["nice"] and "spark" not in en["required"] + en["nice"], en
    pt = split_requirements(POSTING_PT)
    assert "aws" in pt["required"] and "databricks" in pt["nice"] and "spark" not in pt["required"], pt
    inline = split_requirements("Must have: Python, SQL\nBonus: Kafka")
    assert inline["required"] == "python, sql" and inline["nice"] == "kafka", inline
    flat = split_requirements("We use Python.\nKafka experience is a plus.")
    assert not flat["sectioned"] and flat["nice"] == "kafka experience is a plus.", flat


def test_required_skills_weigh_more_than_nice_ones():
    f = fp(location="Brazil", skills=["Python", "SQL", "Airflow"])
    _, _, bd = score_job(POSTING_EN, "Data Engineer", f)
    assert bd["required_skills"] == ["python", "sql", "airflow", "dagster"], bd
    # "Airflow or Dagster" asks for one of them: having Airflow covers it
    assert bd["missing_required"] == [] and bd["missing_nice"] == ["dbt", "kafka", "snowflake", "looker"], bd
    assert bd["points"]["required"] == 15 and bd["points"]["nice"] == 0 and bd["score_version"] == SCORE_VERSION
    # the same skills: having the required ones beats having the nice ones
    has_required = score_job(POSTING_PT, "x", fp(skills=["Python", "SQL", "AWS"]))
    has_nice = score_job(POSTING_PT, "x", fp(skills=["Databricks", "Power BI", "Spark"]))
    assert has_required[0] > has_nice[0], (has_required, has_nice)
    assert has_nice[2]["missing_required"] == ["python", "sql", "aws"] and has_nice[2]["missing_nice"] == []
    # the score is the sum of its parts
    assert sum(bd["points"].values()) == score_job(POSTING_EN, "Data Engineer", f)[0]


def test_alternatives_are_one_requirement():
    f = fp(location="Brazil", skills=["Python", "Dagster"])
    for posting in ["Requirements:\n- Experience with Airflow or Dagster\n- Python",
                    "Requirements:\n- An orchestrator (e.g. Airflow, Dagster)\n- Python",
                    "Requirements:\n- Orchestration tools such as Airflow, Prefect and Dagster\n- Python",
                    "Requisitos:\n- Airflow ou Dagster\n- Python", "Requirements:\n- Airflow/Dagster\n- Python"]:
        bd = score_job(posting, "x", f)[2]
        assert bd["missing_required"] == [] and bd["points"]["required"] == 15, (posting, bd)
    # an alternative the dictionary does not know still meets the group when the profile has it
    for skills, posting in [(["Prefect"], "Requirements:\n- Experience with Airflow or Prefect"),
                            (["ClickHouse"], "Requirements:\n- Snowflake or ClickHouse")]:
        bd = score_job(posting, "x", fp(location="Brazil", skills=skills))[2]
        assert bd["missing_required"] == [] and bd["points"]["required"] == 15, (posting, bd)
    # a requirement only the profile names still counts, and is met
    bd = score_job("Requirements:\n- Experience with Prefect", "x", fp(location="Brazil", skills=["Prefect"]))[2]
    assert bd["required_skills"] == ["prefect"] and bd["points"]["required"] == 15, bd
    bd = score_job("Requirements:\n- Python\n- ClickHouse", "x", fp(skills=["ClickHouse"]))[2]
    assert bd["missing_required"] == ["python"] and bd["points"]["required"] == 8, bd
    # techs from the experience text meet an alternative too, but are no requirement on their own
    for summary, posting in [("Built data platforms using Oracle", "Requirements:\n- Experience with PostgreSQL or Oracle"),
                             ("Cached sessions in Redis", "Requirements:\n- MongoDB or Redis")]:
        bd = score_job(posting, "x", fp(summary=summary))[2]
        assert bd["missing_required"] == [] and bd["points"]["required"] == 15, (posting, bd)
    bd = score_job("Requirements:\n- Oracle\n- Python", "x", fp(summary="Built data platforms using Oracle"))[2]
    assert bd["required_skills"] == ["python"] and bd["points"]["required"] == 0, bd
    # profile names holding a known skill are that skill
    bd = score_job("Requirements:\n- Airflow\n- SQL", "x", fp(skills=["Apache Airflow", "SQL Server"]))[2]
    assert bd["required_skills"] == ["sql", "airflow"] and bd["points"]["required"] == 15, bd
    # none of the alternatives: each is reported missing; a plain list still needs every item
    bd = score_job("Requirements:\n- Airflow or Prefect\n- Python, SQL and Kafka", "x", f)[2]
    assert bd["missing_required"] == ["sql", "airflow", "kafka"], bd
    assert bd["points"]["required"] == round(15 * 1 / 4), bd


def test_gupy_keeps_the_whole_description():
    import brazil_scrapers as br
    html = "<p>" + "Sobre nós. " * 400 + "</p><h3>Requisitos e qualificações</h3><ul><li>Python</li><li>dbt</li></ul>"
    items = [{"name": "Dados", "type": "vacancy_type_effective", "jobUrl": "https://x.gupy.io/2", "description": html}]
    real = br.requests
    br.requests = type("R", (), {"get": staticmethod(lambda *a, **k: type("P", (), {
        "json": lambda self: {"data": items, "pagination": {"total": 1}}, "raise_for_status": lambda self: None})())})
    try:
        desc = br.search_gupy("x", 5)[0]["description"]
    finally:
        br.requests = real
    assert len(desc) > 4000 and split_requirements(desc)["required"].split() == ["-", "python", "-", "dbt"], desc[-80:]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print(name, "OK")
