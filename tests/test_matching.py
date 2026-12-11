"""Matching, salary and scraper-parsing checks. No network.

    mcp/.venv/bin/python tests/test_matching.py
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mcp"))

from brazil_scrapers import _matches_query, _parse_br_date
from matching import (annual_usd, build_profile_fingerprint, clean, format_salary,
                      score_job, work_auth_blocker)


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
               "You must reside in the U.S. to apply"]
    fine = ["Remote worldwide", "Join us only if you like data", "No visa sponsorship is provided",
            "Must be based in the US, Canada or Latin America", "Authorized to work in Brazil"]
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
    assert annual_usd({"min_amount": 5000, "currency": "USD"}) is None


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


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print(name, "OK")
