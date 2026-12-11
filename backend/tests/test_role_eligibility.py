"""Stage 1: career-role eligibility of discovered postings. Fictional titles, departments and descriptions; no network."""

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Application, DiscoveredJob, Job
from app.schemas import DiscoveryFilters
from app.services.discovery import active_generation, persist_jobs, reclassify_roles
from app.services.job_sources import NormalizedJob, parse_ashby, parse_greenhouse, parse_lever
from app.services.role_eligibility import CLASSIFIER_VERSION, classify

DEFAULT = DiscoveryFilters().model_dump()  # every role family, every geography (the app's defaults)
SOFTWARE_TEXT = ("You will design and build backend services and APIs in Python and Go, run them on Kubernetes and AWS, "
                 "review code and write unit tests with PostgreSQL-backed integration tests.")
PRESALES_TEXT = "Partner with account executives through the sales cycle and run product demos for prospects."


@pytest.mark.parametrize("title, family", [
    ("Senior Software Engineer, Payments", "software"),
    ("Backend Engineer (Ruby)", "backend"),
    ("Salesforce Developer", "software"),  # a software role whose platform name contains "sales"
    ("Software Engineer, Sales Platform", "software"),  # the qualifier doesn't change the occupation
    ("Software Engineer II (mentors junior engineers)", "software"),
    ("Production Support Engineer", "support"),
    ("Application Support Analyst", "support"),
    ("Site Reliability Engineer", "devops"),
    ("Software Development Engineer in Test", "sdet"),
    ("SDET II", "sdet"),
    ("QA Automation Engineer", "sdet"),
    ("Full-Stack Developer", "fullstack"),
    ("Platform Engineer, Developer Tools", "platform"),
    ("Frontend Engineer", "software"),  # a software specialty without its own family
    ("Machine Learning Engineer", "software"),
    ("Data Engineer", "software"),
    ("Forward Deployed Engineer", "software"),
    ("Tech Lead, Payments", "software"),
    ("Software Engineering Intern (Summer 2027)", "software"),
    ("Lead Engineer, Applied AI (Customer Agent)", "software"),  # the specialty is in the qualifier
    ("Member of Technical Staff, Financial Data", "software"),
    ("Senior, Backend Engineer", "backend"),  # a leading label isn't the role
    ("Intern, Software Engineering", "software"),
    ("Senior Staff SRE", "devops"),
    ("Senior Assigned Support Engineer-", "support"),  # a domain qualifier doesn't change the occupation
])
def test_target_and_related_technical_roles_are_eligible(title: str, family: str) -> None:
    r = classify(title, None, None, DEFAULT)
    assert (r.eligibility, r.family) == ("eligible", family), r.reasons
    assert r.reasons


@pytest.mark.parametrize("title, reason", [
    ("Engineering Manager", "Management role"),
    ("Manager, Software Engineering", "Management role"),
    ("Technical Program Manager", "Management role"),
    ("Director of Engineering", "Management role"),
    ("Head of Platform", "Management role"),
    ("Account Executive", "Sales role"),
    ("Sales Engineer", "Pre-sales engineering"),
    ("Customer Engineer (Pre-Sales)", "Pre-sales engineering"),
    ("Technical Recruiter", "Recruiting role"),
    ("Marketing Specialist", "Marketing role"),
    ("Senior Accountant", "Finance and accounting role"),
    ("Executive Assistant", "Administration role"),
    ("Mechanical Engineer", "Engineering outside software"),
    ("Hardware Systems Engineer", "Engineering outside software"),
    ("Product Designer", "Design role"),
    ("Deal Desk Analyst", "Sales role"),
    ("HR Business Partner", "Recruiting and HR role"),
    ("Office Manager", "Management role"),
    ("Operations Associate", "Not a hands-on technical role"),
    ("Senior Hardware Engineer, Server Infrastructure", "Engineering outside software"),  # not DevOps via the qualifier
    ("Senior Lead, Public Relations", "Marketing role"),
    ("Large Enterprise, Account Executive", "Sales role"),
    ("Senior People Business Partner, Engineering", "Recruiting and HR role"),  # ", Engineering" is the client group
    ("Compensation Specialist, Executive", "Recruiting and HR role"),
    ("Senior Director Digital Native, Customer Engineering", "Management role"),
])
def test_unrelated_occupations_are_excluded(title: str, reason: str) -> None:
    r = classify(title, None, None, DEFAULT)
    assert r.eligibility == "excluded" and r.reasons[0].startswith(reason), r.reasons


@pytest.mark.parametrize("title, department, description, expected", [
    ("Systems Engineer", None, None, "unclear"),  # generic: nothing settles it
    ("Systems Engineer", None, SOFTWARE_TEXT, "eligible"),  # the responsibilities describe software work
    ("Engineer", "Engineering", None, "eligible"),  # a technical department settles a generic title
    ("Staff Engineer", "Engineering · Payments", None, "eligible"),
    ("Customer Engineer", None, None, "unclear"),  # customer-facing: often pre-sales
    ("Customer Engineer", "Sales", SOFTWARE_TEXT, "excluded"),  # a go-to-market department settles it
    ("Customer Engineer", "Engineering", SOFTWARE_TEXT, "eligible"),
    ("Solutions Architect", None, SOFTWARE_TEXT, "unclear"),  # software words alone don't settle a customer-facing title
    ("Developer Advocate", None, SOFTWARE_TEXT, "unclear"),  # "developer" here isn't the occupation
    ("Developer Advocate", None, None, "excluded"),
    ("Engineering Lead", None, None, "unclear"),
    ("Design Engineer", None, None, "unclear"),  # UI engineering at software companies, mechanical elsewhere
    ("Design Engineer", None, SOFTWARE_TEXT, "eligible"),
    ("Senior Customer Engineer, Enterprise AI", None, None, "unclear"),  # an AI qualifier doesn't settle pre-sales
    ("Data Scientist, Finance", None, SOFTWARE_TEXT, "unclear"),  # not a finance role; not an engineering title either
    ("Technical Consultant", None, PRESALES_TEXT, "excluded"),
])
def test_ambiguous_titles_use_department_and_responsibilities(title: str, department: str | None, description: str | None,
                                                               expected: str) -> None:
    r = classify(title, department, description, DEFAULT)
    assert r.eligibility == expected, r.reasons
    if department and expected != "unclear":
        assert any(department in x for x in r.reasons)


def test_role_preferences_are_the_target_occupations() -> None:
    backend_only = {**DEFAULT, "role_families": ["backend"]}
    sre = classify("Site Reliability Engineer", None, None, backend_only)
    assert (sre.eligibility, sre.family) == ("excluded", "devops")
    assert sre.reasons[0].startswith("DevOps / infrastructure isn't one of your role families")
    both = classify("Backend Software Engineer", None, None, backend_only)
    assert (both.eligibility, both.family) == ("eligible", "backend")  # any chosen family that applies
    assert classify("Frontend Engineer", None, None, backend_only).eligibility == "excluded"  # software specialty, not chosen
    keyword = classify("Integration Specialist", None, None, {**backend_only, "title_keywords": ["integration"]})
    assert (keyword.eligibility, keyword.family) == ("eligible", "keyword")
    banned = classify("Software Engineering Intern", None, None, {**DEFAULT, "excluded_keywords": ["intern"]})
    assert banned.eligibility == "excluded" and "excluded keyword" in banned.reasons[0]
    none_chosen = classify("Platform Engineer", None, None, {**DEFAULT, "role_families": []})
    assert none_chosen.eligibility == "eligible"  # no preference = every family


def test_location_salary_seniority_and_workplace_never_affect_it() -> None:
    narrow = {**DEFAULT, "geographies": ["nj"], "locations": ["Hoboken"], "workplace_types": ["onsite"],
              "seniority": ["entry"], "min_salary": 400_000}
    for title in ("Staff Backend Engineer", "Account Executive", "Systems Engineer"):
        assert classify(title, None, SOFTWARE_TEXT, narrow) == classify(title, None, SOFTWARE_TEXT, DEFAULT)
    assert classify("Backend Engineer", None, None, DEFAULT) == classify("Backend Engineer", None, None, DEFAULT)  # deterministic


def test_providers_supply_their_department_field() -> None:
    gh = parse_greenhouse({"jobs": [{"id": 1, "title": "Engineer", "departments": [{"name": "Engineering"}, {"name": "Payments"}]}]}, "Acme")
    lever = parse_lever([{"id": "x", "text": "Engineer", "categories": {"department": "R&D", "team": "Platform"}}], "Acme")
    ashby = parse_ashby({"jobs": [{"title": "Engineer", "department": "Sales", "team": "Solutions",
                                   "jobUrl": "https://jobs.ashbyhq.com/acme/0b7c1d2e-aaaa-bbbb-cccc-1234567890ab"}]}, "Acme", "acme")
    assert [gh[0].department, lever[0].department, ashby[0].department] == ["Engineering · Payments", "R&D · Platform", "Sales · Solutions"]
    assert parse_greenhouse({"jobs": [{"id": 2, "title": "Engineer"}]}, "Acme")[0].department is None


def posting(i: str, title: str, **kw: Any) -> NormalizedJob:
    values: dict[str, Any] = dict(provider="greenhouse", source_posting_id=i, company="Example Freight", title=title,
                                  location="London, United Kingdom", workplace_type="onsite", description=None,
                                  posting_url=f"https://job-boards.greenhouse.io/examplefreight/jobs/{i}", canonical_url=None,
                                  salary_min=None, salary_max=None, salary_currency=None, salary_interval=None,
                                  source_updated_at=None)
    return NormalizedJob(**{**values, **kw})


def stored(db: Session, i: str) -> DiscoveredJob:
    db.expire_all()
    return db.scalars(select(DiscoveredJob).where(DiscoveredJob.source_posting_id == i)).one()


def test_ingestion_stores_role_separately_from_preference_fit(db_session: Session) -> None:
    gen = active_generation(db_session)
    persist_jobs(db_session, [posting("r1", "Backend Engineer", department="Engineering"), posting("r2", "Account Executive")],
                 DEFAULT, None, None, gen, "employer_ats")
    db_session.commit()
    backend, sales = stored(db_session, "r1"), stored(db_session, "r2")
    assert backend.filter_result == "rejected"  # London is outside the default geographies...
    assert (backend.role_eligibility, backend.role_family, backend.department) == ("eligible", "backend", "Engineering")
    assert backend.role_version == CLASSIFIER_VERSION and backend.role_reasons  # ...but it's still a target occupation
    assert sales.role_eligibility == "excluded"


def test_resync_reclassifies_and_preserves_review_and_saved_state(client: TestClient, db_session: Session) -> None:
    gen = active_generation(db_session)
    persist_jobs(db_session, [posting("r3", "Engineer")], DEFAULT, None, None, gen, "employer_ats")
    db_session.commit()
    assert stored(db_session, "r3").role_eligibility == "unclear"
    saved = client.post(f"/api/discovery/jobs/{stored(db_session, 'r3').id}/save").json()
    first_seen = stored(db_session, "r3").first_seen_at
    persist_jobs(db_session, [posting("r3", "Engineer", department="Engineering")], DEFAULT, None, None, gen, "employer_ats")
    db_session.commit()
    job = stored(db_session, "r3")
    assert (job.role_eligibility, job.department) == ("eligible", "Engineering")  # the department arrived on re-sync
    assert (job.review_status, str(job.saved_job_id), job.first_seen_at) == ("saved", saved["saved_job_id"], first_seen)
    assert job.duplicate_of_id is None and db_session.scalar(select(Application.id)) is None
    card = client.get(f"/api/discovery/jobs/{job.id}").json()
    assert (card["role_eligibility"], card["role_family"], card["department"]) == ("eligible", "software", "Engineering")


def test_saving_preferences_reclassifies_roles(client: TestClient, db_session: Session) -> None:
    gen = active_generation(db_session)
    persist_jobs(db_session, [posting("r4", "Site Reliability Engineer")], DEFAULT, None, None, gen, "employer_ats")
    db_session.commit()
    assert stored(db_session, "r4").role_eligibility == "eligible"
    assert client.put("/api/discovery/filters", json={**DEFAULT, "role_families": ["backend"]}).status_code == 200
    assert stored(db_session, "r4").role_eligibility == "excluded"


def test_backfill_dry_run_apply_and_idempotency(db_session: Session) -> None:
    gen = active_generation(db_session)
    rows = [DiscoveredJob(provider="lever", source_posting_id=f"old{i}", company="Example Co", title=t, filter_result=f,
                          filter_reasons=["kept"], review_status=r, review_history=[], generation=g)
            for i, (t, f, r, g) in enumerate([("Software Engineer", "match", "later", gen), ("Recruiter", "rejected", "skipped", gen),
                                              ("Systems Engineer", "unknown", "new", gen), ("Data Engineer", "unknown", "new", None)])]
    db_session.add_all(rows)
    db_session.commit()
    before = [(j.filter_result, j.filter_reasons, j.review_status, j.title, j.description) for j in rows]
    dry = reclassify_roles(db_session, apply=False)
    assert {j.source_posting_id: r.eligibility for j, _, r in dry if j.source_posting_id.startswith("old")} == \
        {"old0": "eligible", "old1": "excluded", "old2": "unclear", "old3": "eligible"}  # archived rows too
    assert stored(db_session, "old0").role_eligibility is None  # dry run wrote nothing
    reclassify_roles(db_session, apply=True)
    assert stored(db_session, "old0").role_eligibility == "eligible"
    assert reclassify_roles(db_session, apply=False) == []  # idempotent
    db_session.expire_all()
    assert [(j.filter_result, j.filter_reasons, j.review_status, j.title, j.description) for j in rows] == before
    assert db_session.scalar(select(Job.id)) is None  # nothing saved or created
