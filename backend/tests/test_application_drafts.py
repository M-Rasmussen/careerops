"""Application Workflow Stage 1: Saved Job -> Start Application -> 'preparing' draft -> Preparation page.
A draft is never a submission: no applied_date, not listed/exported/counted as an application."""

import uuid
from io import BytesIO
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from threading import Barrier
from typing import Any

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import Engine, delete, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Application, Job
from app.services import applications as service
from tests.test_discovery_ux import lead


def saved_lead_job(client: TestClient, db: Session, **kw: Any) -> str:
    """A greenhouse lead saved through the real Save endpoint; returns the saved job id."""
    found = lead(db, **kw)
    r = client.post(f"/api/discovery/jobs/{found.id}/save")
    assert r.status_code == 200, r.text
    return r.json()["saved_job_id"]


def manual_job(client: TestClient) -> str:
    r = client.post("/api/jobs", json={"company": "Example Corp", "title": "Backend Engineer",
                                       "description": "Requires 3+ years of experience with Python."})
    assert r.status_code == 201
    return r.json()["id"]


def start(client: TestClient, job_id: str, expected: int = 201) -> dict:
    r = client.post(f"/api/jobs/{job_id}/application-draft")
    assert r.status_code == expected, r.text
    return r.json()


def test_start_creates_a_preparing_draft_without_submission_date(client: TestClient, db_session: Session) -> None:
    job_id = saved_lead_job(client, db_session)
    body = start(client, job_id)
    app = body["application"]
    assert body["created"] is True
    assert body["preparation_url"] == f"/applications/drafts/{app['id']}"
    assert app["status"] == "preparing"
    assert app["applied_date"] is None and app["follow_up_date"] is None
    assert datetime.fromisoformat(app["preparation_started_at"]).utcoffset().total_seconds() == 0
    assert app["job"]["id"] == job_id
    row = db_session.get(Application, uuid.UUID(app["id"]))
    assert row is not None and row.status == "preparing" and row.applied_date is None


def test_reopening_and_repeated_clicks_return_the_same_draft(client: TestClient, db_session: Session) -> None:
    job_id = saved_lead_job(client, db_session)
    first = start(client, job_id)
    again = [start(client, job_id, expected=200) for _ in range(3)]
    assert all(a["created"] is False and a["application"]["id"] == first["application"]["id"] for a in again)
    assert again[-1]["application"]["preparation_started_at"] == first["application"]["preparation_started_at"]
    count = db_session.scalar(select(func.count()).select_from(Application).where(Application.job_id == uuid.UUID(job_id)))
    assert count == 1


def test_missing_and_unsaved_jobs_are_refused(client: TestClient, db_session: Session) -> None:
    assert client.post(f"/api/jobs/{uuid.uuid4()}/application-draft").status_code == 404
    assert client.post("/api/jobs/not-a-uuid/application-draft").status_code == 422
    job_id = manual_job(client)
    assert client.post(f"/api/jobs/{job_id}/unsave").status_code == 200
    r = client.post(f"/api/jobs/{job_id}/application-draft")
    assert r.status_code == 409 and "isn't in Saved Jobs" in r.json()["detail"]
    assert db_session.scalar(select(Application).where(Application.job_id == uuid.UUID(job_id))) is None


def test_submitted_application_is_preserved_and_never_duplicated(client: TestClient, db_session: Session) -> None:
    job_id = manual_job(client)
    created = client.post("/api/applications", json={
        "job_id": job_id, "submission_confirmed": True, "applied_date": "2026-11-01", "status": "interviewing", "notes": "x"})
    assert created.status_code == 201
    before = created.json()
    r = client.post(f"/api/jobs/{job_id}/application-draft")
    assert r.status_code == 409
    assert r.json()["detail"]["application_id"] == before["id"]
    after = client.get(f"/api/applications/{before['id']}").json()
    assert after == before  # untouched


def test_drafts_never_count_as_submitted(client: TestClient, db_session: Session) -> None:
    submitted_job = manual_job(client)
    client.post("/api/applications", json={"job_id": submitted_job, "submission_confirmed": True, "applied_date": "2026-11-01"})
    draft = start(client, saved_lead_job(client, db_session))["application"]
    listed = client.get("/api/applications").json()
    assert [a["job_id"] for a in listed] == [submitted_job]
    for s in ("applied", "interviewing"):
        assert all(a["id"] != draft["id"] for a in client.get("/api/applications", params={"status": s}).json())
    preparing = client.get("/api/applications", params={"status": "preparing"}).json()
    assert [a["id"] for a in preparing] == [draft["id"]]
    # The export never includes drafts, even when asked for them.
    for params in ({}, {"status": "preparing"}):
        ws = load_workbook(BytesIO(client.get("/api/applications/export.xlsx", params=params).content)).active
        titles = [row[1] for row in ws.iter_rows(min_row=2, values_only=True)]
        assert len(titles) == (1 if not params else 0)


def test_preparing_cannot_be_set_or_edited_through_the_submission_api(client: TestClient, db_session: Session) -> None:
    job_id = saved_lead_job(client, db_session)
    r = client.post("/api/applications", json={"job_id": job_id, "submission_confirmed": True,
                                               "applied_date": "2026-11-01", "status": "preparing"})
    assert r.status_code == 422
    draft = start(client, job_id)["application"]
    r = client.patch(f"/api/applications/{draft['id']}", json={"status": "applied", "applied_date": "2026-11-01"})
    assert r.status_code == 409
    assert client.get(f"/api/applications/{draft['id']}").json()["status"] == "preparing"
    other = manual_job(client)
    sub = client.post("/api/applications", json={"job_id": other, "submission_confirmed": True, "applied_date": "2026-11-01"}).json()
    assert client.patch(f"/api/applications/{sub['id']}", json={"status": "preparing"}).status_code == 422


def test_recording_a_confirmed_submission_converts_the_draft(client: TestClient, db_session: Session) -> None:
    """The existing Record application flow (with explicit confirmation) reuses the draft row: one record per job."""
    job_id = saved_lead_job(client, db_session)
    draft = start(client, job_id)["application"]
    r = client.post("/api/applications", json={"job_id": job_id, "submission_confirmed": True, "applied_date": "2026-11-02"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["id"] == draft["id"] and body["status"] == "applied" and body["applied_date"] == "2026-11-02"
    assert body["preparation_started_at"] == draft["preparation_started_at"]
    assert client.post(f"/api/jobs/{job_id}/application-draft").status_code == 409


def test_preparation_has_job_information(client: TestClient, db_session: Session) -> None:
    job_id = saved_lead_job(
        client, db_session, company="Acme", title="Platform Engineer", location="Remote, US", workplace_type="remote",
        employment_type="Full-time", salary_min=120_000, salary_max=150_000, salary_currency="USD", salary_interval="year",
        application_url="https://boards.greenhouse.io/acme/jobs/1/apply",
        description="Requirements:\n- 5+ years of experience building APIs\n- Python",
    )
    draft = start(client, job_id)["application"]
    r = client.get(f"/api/applications/{draft['id']}/preparation")
    assert r.status_code == 200, r.text
    prep = r.json()
    assert prep["status"] == "preparing" and prep["applied_date"] is None
    assert prep["job"]["company"] == "Acme" and prep["job"]["title"] == "Platform Engineer"
    p = prep["posting"]
    assert p["provider"] == "greenhouse" and p["location"] == "Remote, US" and p["workplace_type"] == "remote"
    assert p["employment_type"] == "Full-time"
    assert (p["salary_min"], p["salary_max"], p["salary_currency"]) == (120_000, 150_000, "USD")
    assert p["application_url"] == "https://boards.greenhouse.io/acme/jobs/1/apply"
    assert p["posting_link"]["kind"] == "employer"
    assert "5+ years" in p["description"]
    assert prep["experience_required"] and "5+ years" in prep["experience_required"][0]


def test_preparation_without_a_posting_and_missing_ids(client: TestClient) -> None:
    job_id = manual_job(client)
    draft = start(client, job_id)["application"]
    prep = client.get(f"/api/applications/{draft['id']}/preparation").json()
    assert prep["posting"] is None
    assert prep["job"]["description"].startswith("Requires 3+ years")
    assert prep["experience_required"]  # read from the saved job's own description
    assert client.get(f"/api/applications/{uuid.uuid4()}/preparation").status_code == 404


def test_preparation_survives_a_closed_posting(client: TestClient, db_session: Session) -> None:
    job_id = saved_lead_job(client, db_session, title="Data Engineer")
    draft = start(client, job_id)["application"]
    db_session.execute(text("UPDATE discovered_jobs SET closed_at = now(), title = 'Renamed' WHERE saved_job_id = :j"), {"j": job_id})
    db_session.commit()
    db_session.expire_all()
    prep = client.get(f"/api/applications/{draft['id']}/preparation").json()
    assert prep["posting"]["closed_at"] is not None
    assert prep["job"]["title"] == "Data Engineer"  # the saved job keeps what the user saved


def test_unsave_keeps_the_draft_and_resave_reconnects_it(client: TestClient, db_session: Session) -> None:
    found = lead(db_session)
    job_id = client.post(f"/api/discovery/jobs/{found.id}/save").json()["saved_job_id"]
    draft = start(client, job_id)["application"]
    r = client.post(f"/api/jobs/{job_id}/unsave")
    assert r.status_code == 200 and r.json()["unsaved_at"] is not None
    kept = client.get(f"/api/applications/{draft['id']}/preparation")
    assert kept.status_code == 200 and kept.json()["status"] == "preparing" and kept.json()["applied_date"] is None
    assert [a["id"] for a in client.get("/api/applications", params={"status": "preparing"}).json()] == [draft["id"]]
    # Save again: the same job row, so Continue Application finds the same draft.
    assert client.post(f"/api/discovery/jobs/{found.id}/save").json()["saved_job_id"] == job_id
    again = start(client, job_id, expected=200)
    assert again["application"]["id"] == draft["id"]
    assert db_session.scalar(select(func.count()).select_from(Application).where(Application.job_id == uuid.UUID(job_id))) == 1


def test_unsave_is_still_refused_for_submitted_applications(client: TestClient) -> None:
    job_id = manual_job(client)
    client.post("/api/applications", json={"job_id": job_id, "submission_confirmed": True, "applied_date": "2026-11-01"})
    assert client.post(f"/api/jobs/{job_id}/unsave").status_code == 409


@pytest.mark.parametrize(
    "values",
    [
        {"status": "preparing", "applied_date": date(2026, 11, 1), "preparation_started_at": datetime.now(timezone.utc)},
        {"status": "preparing", "applied_date": None, "preparation_started_at": None},
        {"status": "preparing", "applied_date": None, "follow_up_date": date(2026, 12, 1),
         "preparation_started_at": datetime.now(timezone.utc)},
        {"status": "applied", "applied_date": None},
        {"status": "drafted", "applied_date": date(2026, 11, 1)},
    ],
)
def test_database_constraints_on_drafts(db_session: Session, values: dict) -> None:
    job = Job(company="C", title="T")
    db_session.add(job)
    db_session.flush()
    db_session.add(Application(job_id=job.id, **values))
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_database_allows_one_record_per_job(db_session: Session) -> None:
    job = Job(company="C", title="T")
    db_session.add(job)
    db_session.flush()
    db_session.add(Application(job_id=job.id, status="preparing", preparation_started_at=datetime.now(timezone.utc)))
    db_session.flush()
    db_session.add(Application(job_id=job.id, status="applied", applied_date=date(2026, 11, 1)))
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_concurrent_starts_create_exactly_one_draft(engine: Engine) -> None:
    """Separate connections (as concurrent requests have) racing on the same job. Commits, so it cleans up."""
    with Session(engine) as s:
        job = Job(company=f"Race {uuid.uuid4().hex[:6]}", title="T")
        s.add(job)
        s.commit()
        job_id = job.id
    workers = 6
    barrier = Barrier(workers)

    def run(_: int) -> tuple[uuid.UUID, bool]:
        with Session(engine) as s:
            barrier.wait()
            draft, created = service.start_draft(s, job_id)
            return draft.id, created

    try:
        with ThreadPoolExecutor(workers) as pool:
            results = list(pool.map(run, range(workers)))
        assert len({r[0] for r in results}) == 1
        assert sum(created for _, created in results) == 1
        with Session(engine) as s:
            assert s.scalar(select(func.count()).select_from(Application).where(Application.job_id == job_id)) == 1
    finally:
        with Session(engine) as s:
            s.execute(delete(Application).where(Application.job_id == job_id))
            s.execute(delete(Job).where(Job.id == job_id))
            s.commit()


def test_delete_drafts_removes_only_the_named_drafts_and_keeps_jobs_saved(client: TestClient, db_session: Session) -> None:
    a, b, c = (manual_job(client) for _ in range(3))
    d1, d2 = start(client, a)["application"]["id"], start(client, b)["application"]["id"]
    submitted = client.post("/api/applications", json={"job_id": c, "applied_date": "2026-11-01", "submission_confirmed": True}).json()["id"]
    ids = [uuid.UUID(d1), uuid.UUID(d2)]

    for bad in ([*ids, uuid.UUID(submitted)], [*ids, uuid.uuid4()]):  # one wrong id: nothing at all is deleted
        with pytest.raises(service.DraftDeletionRefused):
            service.delete_drafts(db_session, bad, apply=True)
        assert db_session.scalar(select(func.count()).select_from(Application)) == 3
    report = service.delete_drafts(db_session, ids, apply=False)  # dry run
    assert {r["id"] for r in report} == {d1, d2} and db_session.scalar(select(func.count()).select_from(Application)) == 3

    service.delete_drafts(db_session, ids, apply=True)
    db_session.expire_all()
    assert [str(x.id) for x in db_session.scalars(select(Application))] == [submitted]
    for job_id in (a, b):  # still saved, and a fresh application can be started
        assert db_session.get(Job, uuid.UUID(job_id)).unsaved_at is None
        fresh = start(client, job_id)
        assert fresh["created"] is True and fresh["application"]["id"] not in (d1, d2)
