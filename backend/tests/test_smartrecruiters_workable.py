"""SmartRecruiters and Workable employer boards: parsing the public posting endpoints, paging, bounded per-posting
detail requests (reused while a posting is unchanged), verification, URL detection on employer sites, the full
discover -> verify -> import pipeline, closed postings, duplicates and failures. Synthetic responses; no network."""
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.models import DiscoveredJob, JobSource
from app.services import career_discovery as cd
from app.services import job_sources as js
from app.services import sync
from app.services.job_sources import SourceError, fetch_jobs, parse_ats_url, parse_workable, verify_board
from tests import test_board_sync
from tests.conftest import drain_runs
from tests.discovery_fixtures import fake_client, http_error
from tests.test_board_sync import ENV, run_now
from tests.test_board_sync import _factory  # noqa: F401 (autouse fixture: run_now's sessions)
from tests.test_employer_discovery import FakeSite, company, factory, page, summary  # noqa: F401 (fixture)

SR = "https://api.smartrecruiters.com/v1/companies/ExampleLabs/postings"
WK = "https://apply.workable.com/api/v1/widget/accounts/examplelabs"


def sr_item(i: int, title: str = "Backend Engineer", city: str = "New York", region: str = "NY", remote: bool = False,
            released: str = "2026-12-01T10:00:00.000Z", **extra: Any) -> dict[str, Any]:
    return {"id": str(744000000000000 + i), "uuid": f"u-{i}", "name": f"{title} {i}", "refNumber": f"REF{i}",
            "releasedDate": released, "company": {"identifier": "ExampleLabs", "name": "Example Labs"},
            "location": {"city": city, "region": region, "country": "us", "remote": remote, "hybrid": False,
                         "fullLocation": f"{city}, {region}, United States"},
            "typeOfEmployment": {"id": "permanent", "label": "Full-time"},
            "experienceLevel": {"id": "entry_level", "label": "Entry Level"},
            "department": {"id": "1", "label": "Engineering"}, **extra}


def sr_page(*items: dict[str, Any], total: int | None = None) -> dict[str, Any]:
    return {"offset": 0, "limit": 100, "totalFound": len(items) if total is None else total, "content": list(items)}


def sr_detail(i: int, active: bool = True, **extra: Any) -> dict[str, Any]:
    pid = str(744000000000000 + i)
    return {"id": pid, "active": active, "postingUrl": f"https://jobs.smartrecruiters.com/ExampleLabs/{pid}-backend-engineer",
            "applyUrl": f"https://jobs.smartrecruiters.com/ExampleLabs/{pid}-backend-engineer?oga=true",
            "compensation": {"min": 120000, "max": 150000, "currency": "USD", "period": "YEARLY"},
            "jobAd": {"sections": {
                "companyDescription": {"title": "Company Description", "text": "<p>We build tools.</p>"},
                "jobDescription": {"title": "Job Description", "text": "<p>Build <b>Python</b> APIs.</p><ul><li>Own services</li></ul>"},
                "qualifications": {"title": "Qualifications", "text": "<p>3+ years with PostgreSQL.</p>"},
                "additionalInformation": {"title": "Additional Information", "text": ""}}}, **extra}


def wk_job(code: str, title: str = "Platform Engineer", **extra: Any) -> dict[str, Any]:
    return {"title": title, "shortcode": code, "code": f"REQ-{code}", "employment_type": "Full-time", "telecommuting": False,
            "department": "Engineering", "url": f"https://apply.workable.com/j/{code}", "shortlink": f"https://apply.workable.com/j/{code}",
            "application_url": f"https://apply.workable.com/j/{code}/apply", "published_on": "2026-12-03", "created_at": "2026-12-02",
            "country": "United States", "city": "Jersey City", "state": "New Jersey",
            "locations": [{"country": "United States", "countryCode": "US", "city": "Jersey City", "region": "New Jersey", "hidden": False}],
            "description": "<p>Run our <strong>Kubernetes</strong> platform.</p>", **extra}


def sr_routes(*items: dict[str, Any], details: dict[int, Any] | None = None) -> dict[str, list[Any]]:
    routes: dict[str, list[Any]] = {f"{SR}/{744000000000000 + i}": [d] for i, d in (details or {}).items()}
    routes[f"{SR}?"] = [sr_page(*items)]  # list pages ("...postings?limit=..."); details are ".../postings/<id>"
    return routes


# --- Parsing and fetching ---


def test_smartrecruiters_list_and_details_are_normalized() -> None:
    client, opener, _ = fake_client(sr_routes(sr_item(1, remote=True), details={1: sr_detail(1)}))
    [job] = fetch_jobs(client, "smartrecruiters", "ExampleLabs", "Example Labs")
    assert (job.provider, job.source_posting_id, job.ats_job_key) == ("smartrecruiters", "744000000000001", "smartrecruiters:744000000000001")
    assert (job.company, job.title, job.location, job.workplace_type) == ("Example Labs", "Backend Engineer 1", "New York, NY, United States", "remote")
    assert (job.employment_type, job.seniority, job.department, job.requisition_id) == ("Full-time", "entry", "Engineering", "REF1")
    assert job.posted_at is not None and job.posted_at.isoformat() == "2026-12-01T10:00:00+00:00"
    assert job.description.startswith("Job Description\nBuild Python APIs.\nOwn services\n\nQualifications\n3+ years")
    assert job.description.endswith("Company Description\nWe build tools.")  # the employer's blurb last; empty sections dropped
    assert job.posting_url == "https://jobs.smartrecruiters.com/ExampleLabs/744000000000001-backend-engineer"
    assert job.application_url.endswith("?oga=true") and job.canonical_url == job.posting_url
    assert (job.salary_min, job.salary_max, job.salary_currency, job.salary_interval) == (120000, 150000, "USD", "yearly")
    assert opener.urls == [f"{SR}?limit=100&offset=0", f"{SR}/744000000000001"]


def test_smartrecruiters_paging_stops_at_the_total_and_is_bounded() -> None:
    first = sr_page(*(sr_item(i) for i in range(100)), total=150)
    second = sr_page(*(sr_item(i) for i in range(100, 150)), total=150)
    client, opener, _ = fake_client({f"{SR}?": [first, second]})
    jobs = fetch_jobs(client, "smartrecruiters", "ExampleLabs", "Example Labs", wanted=lambda j: False)
    assert len(jobs) == 150 and opener.urls == [f"{SR}?limit=100&offset=0", f"{SR}?limit=100&offset=100"]
    full = sr_page(*(sr_item(i) for i in range(100)), total=10_000)
    client, opener, _ = fake_client({f"{SR}?": [full]})
    with pytest.raises(SourceError, match="stopped paging"):
        fetch_jobs(client, "smartrecruiters", "ExampleLabs", "Example Labs", wanted=lambda j: False)
    assert len(opener.urls) == js.SMARTRECRUITERS_MAX_PAGES


def test_smartrecruiters_details_are_bounded_prioritized_and_reused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(js, "SMARTRECRUITERS_MAX_DETAILS", 2)
    items = [sr_item(1), sr_item(2, title="Account Executive"), sr_item(3), sr_item(4)]
    client, opener, _ = fake_client(sr_routes(*items, details={i: sr_detail(i) for i in (1, 3, 4)}))
    jobs = {j.source_posting_id[-1]: j for j in fetch_jobs(client, "smartrecruiters", "ExampleLabs", "Example Labs",
                                                            wanted=lambda j: "Engineer" in j.title)}
    details = [u for u in opener.urls if "/postings/" in u]
    assert details == [f"{SR}/744000000000001", f"{SR}/744000000000003"]  # wanted first, at most 2 per sync
    assert jobs["1"].description and jobs["3"].description and jobs["2"].description is None and jobs["4"].description is None
    assert len(jobs) == 4  # every listed posting is kept, with or without its details

    # Next sync: stored details are reused while the posting is unchanged; a re-posted one is read again.
    known = {j.source_posting_id: j for j in jobs.values()}
    reposted = sr_item(3, released="2026-12-15T09:00:00.000Z")
    client, opener, _ = fake_client(sr_routes(sr_item(1), sr_item(2, title="Account Executive"), reposted, sr_item(4),
                                              details={i: sr_detail(i) for i in (3, 4)}))
    again = {j.source_posting_id[-1]: j for j in fetch_jobs(client, "smartrecruiters", "ExampleLabs", "Example Labs",
                                                             known=known, wanted=lambda j: "Engineer" in j.title)}
    assert [u for u in opener.urls if "/postings/" in u] == [f"{SR}/744000000000003", f"{SR}/744000000000004"]
    assert again["1"].description == jobs["1"].description and again["1"].posting_url == jobs["1"].posting_url


def test_smartrecruiters_detail_failures_keep_the_posting_and_stop_on_rate_limits() -> None:
    items = [sr_item(1), sr_item(2), sr_item(3)]
    routes = sr_routes(*items, details={2: sr_detail(2)})
    routes[f"{SR}/744000000000001"] = [http_error(f"{SR}/744000000000001", 404)]  # gone since the list: skipped
    routes[f"{SR}/744000000000002"] = [http_error(f"{SR}/744000000000002", 429)]  # rate-limited: stop reading details
    client, opener, _ = fake_client(routes)
    jobs = fetch_jobs(client, "smartrecruiters", "ExampleLabs", "Example Labs")
    assert len(jobs) == 3 and all(j.description is None for j in jobs)
    assert not any(u.endswith("744000000000003") for u in opener.urls)

    inactive = sr_routes(sr_item(1), details={1: sr_detail(1, active=False)})  # closed between list and detail
    assert fetch_jobs(fake_client(inactive)[0], "smartrecruiters", "ExampleLabs", "Example Labs") == []


def test_workable_is_one_request_with_descriptions() -> None:
    remote = wk_job("ABC2", title="Senior SDET", telecommuting=True, locations=[
        {"country": "United States", "city": "New York", "region": "New York", "hidden": False},
        {"country": "Canada", "city": "Toronto", "region": "Ontario", "hidden": True}])
    client, opener, _ = fake_client({WK: [{"name": "Example Labs", "description": "", "jobs": [wk_job("ABC1"), remote, {"title": "x"}]}]})
    one, two = fetch_jobs(client, "workable", "examplelabs", "Example Labs")
    assert opener.urls == [f"{WK}?details=true"]
    assert (one.provider, one.source_posting_id, one.ats_job_key) == ("workable", "ABC1", "workable:ABC1")
    assert (one.location, one.workplace_type, one.description) == ("Jersey City, New Jersey, United States", None, "Run our Kubernetes platform.")
    assert (one.posting_url, one.application_url) == ("https://apply.workable.com/j/ABC1", "https://apply.workable.com/j/ABC1/apply")
    assert one.posted_at.isoformat() == "2026-12-03T00:00:00+00:00" and one.employment_type == "Full-time"
    assert one.salary_min is None and one.department == "Engineering" and one.requisition_id == "REQ-ABC1"
    assert (two.location, two.workplace_type) == ("New York, New York, United States", "remote")  # hidden location left out
    assert parse_workable({"name": "x", "jobs": [wk_job("Q1", workplace_type="hybrid")]}, "X")[0].workplace_type == "hybrid"
    with pytest.raises(SourceError):
        parse_workable({"error": "not-found"}, "X")


def test_verification_needs_a_listed_posting_of_that_company() -> None:
    client, _, _ = fake_client({SR.replace("ExampleLabs", "examplelabs"): [sr_page(sr_item(1))]})
    assert verify_board(client, "smartrecruiters", "examplelabs") == "Example Labs"  # identifiers are case-insensitive
    client, _, _ = fake_client({SR: [sr_page()]})  # the API answers any identifier with an empty list
    with pytest.raises(SourceError, match="No public SmartRecruiters postings"):
        verify_board(client, "smartrecruiters", "ExampleLabs")
    client, _, _ = fake_client({WK: [{"name": "Example Labs", "jobs": []}]})
    assert verify_board(client, "workable", "examplelabs") == "Example Labs"
    with pytest.raises(SourceError):
        verify_board(fake_client({})[0], "workable", "examplelabs")  # 404


def test_urls_name_the_board_and_posting_only_on_exact_hosts() -> None:
    cases = {
        "https://jobs.smartrecruiters.com/ExampleLabs/744000000000001-backend-engineer": ("smartrecruiters", "ExampleLabs", "744000000000001"),
        "https://careers.smartrecruiters.com/ExampleLabs": ("smartrecruiters", "ExampleLabs", None),
        "https://apply.workable.com/examplelabs/j/ABC1/": ("workable", "examplelabs", "ABC1"),
        "https://examplelabs.workable.com/j/ABC1": ("workable", "examplelabs", "ABC1"),
        "https://apply.workable.com/examplelabs/": ("workable", "examplelabs", None),
    }
    for url, want in cases.items():
        ref = parse_ats_url(url)
        assert ref is not None and (ref.provider, ref.board, ref.posting_id) == want, url
    for url in ("https://apply.workable.com/j/ABC1", "https://www.workable.com/pricing", "https://examplelabs.workable.com.evil.io/j/1",
                "https://smartrecruiters.com.evil.io/ExampleLabs", "https://api.smartrecruiters.com/v1/companies/x/postings"):
        assert parse_ats_url(url) is None, url
    assert js.ALLOWED_HOSTS >= {"api.smartrecruiters.com", "apply.workable.com"}
    with pytest.raises(SourceError):
        fetch_jobs(fake_client({})[0], "smartrecruiters", "../admin", "x")  # identifiers are validated before any request


def test_careers_pages_and_scripts_reveal_these_boards() -> None:
    careers = page("https://examplelabs.com/careers", """
        <a href="https://jobs.smartrecruiters.com/ExampleLabs/744000000000001-backend-engineer">Role</a>
        <a href="https://apply.workable.com/examplelabs-uk/">UK roles</a>
        <script>fetch("https://api.smartrecruiters.com/v1/companies/ExampleLabsEU/postings")</script>
        <script>load("apply.workable.com/api/v1/widget/accounts/examplelabs-de")</script>""")
    found = cd.analyze(careers, "examplelabs.com")
    assert [(b.provider, b.board) for b in found.boards] == [
        ("smartrecruiters", "ExampleLabs"), ("workable", "examplelabs-uk"), ("smartrecruiters", "ExampleLabsEU"), ("workable", "examplelabs-de")]
    assert found.unsupported == []  # no longer recorded as unsupported platforms


# --- The pipeline ---


def test_discovery_verifies_a_smartrecruiters_board_and_imports_it(client: TestClient, db_session: Session, factory: Any) -> None:
    c = company(db_session)
    site = FakeSite({"https://examplelabs.com/": '<a href="https://careers.smartrecruiters.com/ExampleLabs">Careers</a>'})
    routes = sr_routes(sr_item(1), sr_item(2, title="Sales Director", city="Paris", region="IDF"), details={1: sr_detail(1)})
    http, opener, _ = fake_client(routes)
    cd.enqueue_discovery(db_session, [c.id])
    db_session.commit()
    results = cd.run_tasks(factory, http, site.fetcher(), max_tasks=5)
    assert [r["kind"] for r in results] == ["discover", "sync"] and results[1]["inserted"] == 2
    [board] = db_session.scalars(select(JobSource))
    assert (board.provider, board.board_token, board.provider_name) == ("smartrecruiters", "ExampleLabs", "Example Labs")
    assert board.ownership_verified_at is not None and "examplelabs.com" in board.ownership_evidence
    # Only the posting in the preferences' reach got a detail request (the Paris sales role is listed without one).
    assert [u for u in opener.urls if "/postings/7" in u] == [f"{SR}/744000000000001"]
    jobs = {j["source_posting_id"]: j for j in client.get("/api/discovery/jobs", params={"occupations": "all"}).json()}
    assert jobs["744000000000001"]["application_url"].endswith("?oga=true")
    assert summary(client)["by_source"] == {"smartrecruiters": 2}


def wk_board(db: Session) -> JobSource:
    c = company(db)
    b = JobSource(provider="workable", board_token="examplelabs", company_name=c.name, company_id=c.id, enabled=True,
                  verification_status="verified", ownership_verified_at=func.now())
    db.add(b)
    db.commit()
    return b


def test_workable_board_sync_closes_missing_postings_and_keeps_decisions(client: TestClient, db_session: Session) -> None:
    wk_board(db_session)
    run_now(db_session, {WK: [{"name": "Example Labs", "jobs": [wk_job("A1"), wk_job("A2")]}]})
    a1 = db_session.scalar(select(DiscoveredJob).where(DiscoveredJob.source_posting_id == "A1"))
    assert client.patch(f"/api/discovery/jobs/{a1.id}", json={"review_status": "skipped"}).status_code == 200
    for _ in range(2):  # A2 missing twice (and seen 13 h ago): closed
        db_session.execute(update(DiscoveredJob).values(last_seen_at=func.now() - timedelta(hours=13)))
        db_session.commit()
        run = run_now(db_session, {WK: [{"name": "Example Labs", "jobs": [wk_job("A1")]}]})["run"]
    assert run.sources[-1]["closed"] == 1
    db_session.expire_all()
    rows = {j.source_posting_id: j for j in db_session.scalars(select(DiscoveredJob))}
    assert rows["A2"].closed_at is not None and rows["A1"].closed_at is None and rows["A1"].review_status == "skipped"
    assert db_session.scalar(select(func.count()).select_from(DiscoveredJob)) == 2  # never duplicated


def test_smartrecruiters_sync_reuses_stored_details_and_a_failure_backs_off(client: TestClient, db_session: Session) -> None:
    c = company(db_session)
    db_session.add(JobSource(provider="smartrecruiters", board_token="ExampleLabs", company_name=c.name, company_id=c.id,
                             enabled=True, verification_status="verified", ownership_verified_at=func.now()))
    db_session.commit()
    first = run_now(db_session, sr_routes(sr_item(1), details={1: sr_detail(1)}))
    assert first["run"].jobs_inserted == 1
    http, opener, _ = fake_client(sr_routes(sr_item(1)))  # no detail route: a detail request would answer 404
    assert sync.start_run(test_board_sync.FACTORY, ENV, "manual")
    drain_runs(test_board_sync.FACTORY, http, ENV)
    assert opener.urls and not any("/postings/7" in u for u in opener.urls)  # unchanged: its stored details were reused
    job = db_session.scalar(select(DiscoveredJob))
    db_session.refresh(job)
    assert job.description and job.salary_max == 150000 and job.posting_url

    failing = run_now(db_session, {f"{SR}?": [http_error(SR, 503)]})["run"]
    board = db_session.scalar(select(JobSource))
    db_session.refresh(board)
    assert failing.sources[-1]["status"] == "failed" and board.sync_failures == 1 and board.next_sync_at is not None
    db_session.refresh(job)
    assert job.closed_at is None and job.missing_count == 0  # a failed sync closes nothing
