"""Stage 2D.9I: automatic matching end to end on one fictional profile, fake job boards and a scripted local model.

Run discovery (nothing queued) -> Reassess with My Profile queues the backlog and new jobs (none saved) -> the worker assesses them one at a time -> Job Discovery shows
classifications, filters and sorts by them -> a saved job shows the same result -> AI Matching lists them -> detailed
experience is added to My Profile -> Reassess with My Profile (no job source contacted) requeues exactly the stale ones
-> the new evidence reaches the model -> earlier assessments are kept -> nothing is saved, applied for or selected."""

import uuid
from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.discovery import get_http_client
from app.main import app
from app.models import AgentRun, Application, ApplicationDocumentSelection, DiscoveredJob, JobMatch, MatchTask
from app.services import match_queue as mq
from tests.test_discovery_matching import board, discover, local_ai, postings  # noqa: F401 (fixture)
from tests.test_discovery_ux import lead
from tests.test_employer_discovery import factory  # noqa: F401 (fixture)
from tests.test_match_queue import ENV, LOCAL, POSTING, AnyJob
from tests.test_matching import fill_my_profile

CLASSES = {"1": "strong_match", "2": "stretch", "backlog": "unlikely"}


def verdict(classification: str, quote: str = "5 years of Python and FastAPI") -> dict[str, Any]:
    essential = classification in ("stretch", "unlikely")
    return {"classification": classification, "recommendation": f"Fictional {classification} reasoning.",
            "strongest_evidence": [] if classification == "unlikely" else [quote],
            "supported": [{"requirement": "Python", "category": "required_skill", "evidence": [quote], "note": "Professional work."},
                          *([] if essential else [{"requirement": "PostgreSQL", "category": "required_skill",
                                                   "evidence": ["built postgresql   data pipelines"], "note": ""}])],
            "partial": [], "uncertainties": [],
            "missing": [{"requirement": "Kubernetes", "category": "required_skill" if essential else "preferred_skill"}]}


def drain(db: Session, factory: Callable[[], Session], by_job: dict[uuid.UUID, str]) -> list[AnyJob]:  # noqa: F811
    """Runs the worker until the queue is empty; each job gets its scripted classification."""
    used = []
    while True:
        db.expire_all()
        nxt = db.scalar(select(MatchTask.discovered_job_id).where(MatchTask.status == "queued")
                        .order_by(MatchTask.priority.desc(), MatchTask.run_after, MatchTask.created_at, MatchTask.id).limit(1))
        if nxt is None:
            return used
        provider = AnyJob(assessment=verdict(by_job[nxt]))
        result = mq.run_next(factory, provider, LOCAL, ENV)
        assert result is not None and result["result"] in ("assessed", "reused"), result
        used.append(provider)


def test_discovery_to_classified_jobs_and_profile_reassessment(local_ai: None, client: TestClient, db_session: Session,  # noqa: F811
                                                                factory: Callable[[], Session]) -> None:  # noqa: F811
    fill_my_profile(client)
    board(db_session)
    backlog = lead(db_session, description=POSTING, title="Industrial Security Analyst", filter_result="rejected",
                   filter_reasons=["Role family"])  # same company, different job; doesn't match preferences
    thin = lead(db_session, description="Apply now.", title="Thin posting")

    discover(client, postings(1, 2))
    assert db_session.scalar(select(func.count()).select_from(MatchTask)) == 0  # discovery never queues AI work
    queued = client.post("/api/matching/queue/reassess").json()  # the explicit action does
    assert (queued["queued"], queued["insufficient"]) == (3, 1)
    jobs = {j.source_posting_id: j for j in db_session.scalars(select(DiscoveredJob).where(DiscoveredJob.provider == "greenhouse",
                                                                                        DiscoveredJob.source_posting_id.in_(["1", "2"])))}
    by_job = {jobs["1"].id: CLASSES["1"], jobs["2"].id: CLASSES["2"], backlog.id: CLASSES["backlog"]}
    assert {t for t in db_session.scalars(select(MatchTask.discovered_job_id))} == set(by_job)
    assert db_session.scalar(select(func.count()).select_from(AgentRun)) == 0  # nothing ran during the request

    providers = drain(db_session, factory, by_job)
    assert len(providers) == 3 and all(len(p.calls) == 3 for p in providers)  # one model call sequence per job
    fit = lambda j: client.get(f"/api/discovery/jobs/{j.id}").json()["experience_match"]  # noqa: E731
    assert (fit(jobs["1"])["status"], fit(jobs["1"])["classification"]) == ("current", "strong_match")
    assert fit(backlog)["classification"] == "unlikely" and fit(thin)["status"] == "insufficient"
    titles = lambda **p: [j["title"] for j in client.get("/api/discovery/jobs", params={"review_status": "new", **p}).json()]  # noqa: E731
    assert titles(sort="experience")[:3] == ["Backend Engineer 1", "Backend Engineer 2", "Industrial Security Analyst"]
    assert titles(experience_fit="unlikely") == ["Industrial Security Analyst"]  # shown, never hidden or deleted
    status = client.get("/api/matching/queue").json()
    assert status["by_state"]["current"] == 3 and status["by_state"]["insufficient"] == 1
    assert status["by_result"] == {"strong_match": 1, "stretch": 1, "unlikely": 1}

    # Saving a job shows the same assessment; AI Matching lists the automatic assessments.
    saved = client.post(f"/api/discovery/jobs/{jobs['1'].id}/save").json()
    assert saved["experience_match"]["classification"] == "strong_match"
    listed = client.get("/api/matches").json()
    assert {m["classification"] for m in listed} == {"strong_match", "stretch", "unlikely"}
    assert all(m["job"] is None and m["posting"] for m in listed)
    first_ids = {m["id"] for m in listed}

    # New detailed experience in My Profile -> Reassess with My Profile, which never contacts a job source.
    exp = client.get("/api/applicant-profile/experience").json()[0]
    body = {"source": "experience", "record_id": exp["id"], "body": "Ran the Kubernetes cluster for the billing platform."}
    preview = client.post("/api/applicant-profile/evidence/preview", json=body).json()
    assert client.post("/api/applicant-profile/evidence", json={**body, "base_sha256": preview["base_sha256"],
                       "idempotency_key": str(uuid.uuid4()), "confirmed": True}).status_code == 201
    assert fit(jobs["2"])["status"] == "stale"
    app.dependency_overrides[get_http_client] = lambda: (_ for _ in ()).throw(AssertionError("no job source"))
    again = client.post("/api/matching/queue/reassess").json()
    assert (again["queued"], again["current"], again["insufficient"]) == (3, 0, 1)
    assert client.post("/api/matching/queue/reassess").json()["queued"] == 0  # a second click adds nothing

    by_job[jobs["2"].id] = "good_match"
    providers = drain(db_session, factory, by_job)
    profile_tool = [m for m in providers[0].calls[-1] if m["role"] == "tool"][1]["content"]
    assert "Ran the Kubernetes cluster for the billing platform." in profile_tool
    assert fit(jobs["2"])["classification"] == "good_match"
    assert first_ids <= {m["id"] for m in client.get("/api/matches").json()}  # earlier assessments kept
    assert db_session.scalar(select(func.count()).select_from(JobMatch)) == 6

    # Nothing saved, applied for or selected automatically.
    assert db_session.scalar(select(func.count()).select_from(Application)) == 0
    assert db_session.scalar(select(func.count()).select_from(ApplicationDocumentSelection)) == 0
    assert db_session.get_one(DiscoveredJob, backlog.id).review_status == "new"
    assert db_session.get_one(DiscoveredJob, jobs["2"].id).review_status == "new"
