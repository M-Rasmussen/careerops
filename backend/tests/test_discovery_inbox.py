"""The discovery inbox: Save and Ignore decisions survive later syncs (including the same job appearing again through
another source), ignored jobs stay recoverable, and excluded occupations are hidden by default before paging and in the
counts. Fictional postings; no network."""

from datetime import timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.models import Application, DiscoveredJob
from app.schemas import DiscoveryFilters
from app.services.discovery import active_generation, persist_jobs
from tests.test_role_eligibility import posting

DEFAULT = DiscoveryFilters().model_dump()
URL = "https://job-boards.greenhouse.io/examplefreight/jobs/{}"


def sync(db: Session, *jobs: Any) -> None:
    persist_jobs(db, list(jobs), DEFAULT, None, None, active_generation(db), "employer_ats")
    db.commit()


def row(db: Session, provider: str, posting_id: str) -> DiscoveredJob:
    db.expire_all()
    return db.scalars(select(DiscoveredJob).where(DiscoveredJob.provider == provider,
                                                  DiscoveredJob.source_posting_id == posting_id)).one()


def needs_review(client: TestClient, **params: Any) -> list[str]:
    return [j["title"] for j in client.get("/api/discovery/jobs", params={"review_status": "new", **params}).json()]


def test_saved_and_ignored_jobs_never_return_to_needs_review(client: TestClient, db_session: Session) -> None:
    jobs = [posting(i, f"Backend Engineer {i}", canonical_url=URL.format(i)) for i in ("a", "b", "c")]
    sync(db_session, *jobs)
    a, b = row(db_session, "greenhouse", "a"), row(db_session, "greenhouse", "b")
    assert client.post(f"/api/discovery/jobs/{a.id}/save").status_code == 200
    assert client.patch(f"/api/discovery/jobs/{b.id}", json={"review_status": "skipped"}).json()["review_status"] == "skipped"
    assert needs_review(client) == ["Backend Engineer c"]

    # The next syncs list them again (same identity, updated text): decisions are kept.
    sync(db_session, *[posting(i, f"Backend Engineer {i}", canonical_url=URL.format(i), description="Updated.") for i in ("a", "b", "c")])
    sync(db_session, *[posting(i, f"Backend Engineer {i}", canonical_url=URL.format(i), description="Updated.") for i in ("a", "b", "c")])
    assert (row(db_session, "greenhouse", "a").review_status, row(db_session, "greenhouse", "b").review_status) == ("saved", "skipped")
    assert needs_review(client) == ["Backend Engineer c"]

    # The same jobs seen through another source (new rows, flagged as duplicates) take the earlier decision. (One test
    # transaction has one now(): the originals are made earlier, as they would be.)
    db_session.execute(update(DiscoveredJob).where(DiscoveredJob.provider == "greenhouse")
                       .values(first_seen_at=func.now() - timedelta(days=1)))
    db_session.commit()
    sync(db_session, posting("a", "Backend Engineer a", provider="lever", canonical_url=URL.format("a")),
         posting("b", "Backend Engineer b", provider="lever", canonical_url=URL.format("b")))
    dup_a, dup_b = row(db_session, "lever", "a"), row(db_session, "lever", "b")
    assert (dup_a.duplicate_of_id, dup_b.duplicate_of_id) == (a.id, b.id)
    assert (dup_a.review_status, dup_a.saved_job_id) == ("saved", row(db_session, "greenhouse", "a").saved_job_id)
    assert dup_b.review_status == "skipped" and dup_b.review_history[-1]["via"] == "duplicate"
    assert needs_review(client, show_duplicates=True) == needs_review(client) == ["Backend Engineer c"]
    assert db_session.scalar(select(Application.id)) is None  # saving never starts an application


def test_ignored_jobs_are_recoverable(client: TestClient, db_session: Session) -> None:
    sync(db_session, posting("i1", "Platform Engineer"))
    job = row(db_session, "greenhouse", "i1")
    client.patch(f"/api/discovery/jobs/{job.id}", json={"review_status": "skipped"})
    assert needs_review(client) == []
    assert [j["title"] for j in client.get("/api/discovery/jobs", params={"review_status": "skipped"}).json()] == ["Platform Engineer"]
    assert client.patch(f"/api/discovery/jobs/{job.id}", json={"review_status": "new"}).json()["review_status"] == "new"
    assert needs_review(client) == ["Platform Engineer"]
    assert [h["action"] for h in row(db_session, "greenhouse", "i1").review_history] == ["skipped", "new"]


def test_excluded_occupations_are_hidden_by_default_before_paging(client: TestClient, db_session: Session) -> None:
    sync(db_session, posting("o1", "Software Engineer"), posting("o2", "Account Executive"), posting("o3", "Systems Engineer"),
         posting("o4", "Engineering Manager"))
    db_session.add(DiscoveredJob(provider="lever", source_posting_id="old", company="Example Co", title="Recruiter",
                                 filter_result="unknown", filter_reasons=[], review_status="new", review_history=[],
                                 generation=active_generation(db_session)))  # not classified yet: stays visible
    db_session.commit()
    assert sorted(needs_review(client)) == ["Recruiter", "Software Engineer", "Systems Engineer"]  # eligible, unclear, unclassified
    assert sorted(needs_review(client, occupations="excluded")) == ["Account Executive", "Engineering Manager"]
    assert len(needs_review(client, occupations="all")) == 5
    assert len(client.get("/api/discovery/jobs", params={"limit": 2, "offset": 2}).json()) == 1  # paging follows the filter
    counts = client.get("/api/discovery/jobs/summary").json()
    assert (counts["matching"], counts["excluded_occupations"]) == (3, 2)
    card = next(j for j in client.get("/api/discovery/jobs").json() if j["title"] == "Systems Engineer")
    assert (card["role_eligibility"], card["role_reasons"][0]) == ("unclear", "Generic engineering title; department and description don't settle it")
    assert client.get("/api/discovery/jobs", params={"occupations": "some"}).status_code == 422
