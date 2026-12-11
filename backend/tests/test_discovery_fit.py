"""Stage 2D.9F: Job Discovery's experience fit, filter and "Best experience fit" sort, read from the automatic
assessments and the matching queue. Fictional postings; assessments are inserted directly (no model)."""

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.matching_profile import fingerprint
from app.agent.orchestrator import PROMPT_VERSION
from app.models import AgentRun, DiscoveredJob, JobMatch, MatchTask
from app.services import match_queue as mq
from app.services import matching
from tests.test_discovery_ux import get, lead
from tests.test_match_queue import POSTING
from tests.test_matching import fill_my_profile


def assess(db: Session, job: DiscoveredJob, classification: str, why: str = "Fictional reason.", ago: int = 0) -> JobMatch:
    profile = matching.current_profile(db)
    posting_fp = db.scalar(select(mq.posting_fingerprint()).where(DiscoveredJob.id == job.id))
    run = AgentRun(kind="job_match", discovered_job_id=job.id, status="succeeded", provider="openai", model="m", steps=3,
                   tool_calls=[], started_at=datetime.now(timezone.utc) - timedelta(seconds=ago))
    db.add(run)
    db.flush()
    body = {"classification": classification, "recommendation": why, "strongest_evidence": [], "supported": [],
            "partial": [], "missing": [], "uncertainties": []}
    m = JobMatch(run_id=run.id, discovered_job_id=job.id, classification=classification, assessment=body,
                 job_description=job.description, input_hash=uuid.uuid4().hex * 2, profile_source="my_profile",
                 profile_fingerprint=fingerprint(profile), job_fingerprint=posting_fp, profile_snapshot=profile,
                 prompt_version=PROMPT_VERSION, created_at=datetime.now(timezone.utc) - timedelta(seconds=ago))
    db.add(m)
    db.commit()
    return m


def task(db: Session, job: DiscoveredJob, status: str, **kw: Any) -> None:
    db.add(MatchTask(discovered_job_id=job.id, status=status, origin="reassess", priority=0, attempts=kw.pop("attempts", 1),
                     locked_at=datetime.now(timezone.utc) if status == "running" else None, **kw))
    db.commit()


def fit(client: TestClient, job: DiscoveredJob) -> dict[str, Any]:
    return get(client, f"/api/discovery/jobs/{job.id}")["experience_match"]


def test_cards_show_the_actual_state_saved_or_not(client: TestClient, db_session: Session) -> None:
    fill_my_profile(client)
    current, stale, queued, running, failed = (lead(db_session, description=POSTING, title=f"Job {i}") for i in range(5))
    thin, untouched = lead(db_session, description="Short."), lead(db_session, description=POSTING)
    assert client.post(f"/api/discovery/jobs/{current.id}/save").status_code == 200
    m = assess(db_session, current, "strong_match", "Relevant enterprise JavaScript work and REST API development.")
    em = fit(client, current)
    assert (em["status"], em["classification"], em["match_id"], em["stale_reasons"]) == ("current", "strong_match", str(m.id), [])
    assert em["recommendation"].startswith("Relevant enterprise JavaScript")
    assess(db_session, stale, "good_match")
    db_session.execute(DiscoveredJob.__table__.update().where(DiscoveredJob.id == stale.id).values(description=POSTING + " Go."))
    db_session.commit()
    assert (fit(client, stale)["status"], fit(client, stale)["stale_reasons"]) == ("stale", ["The job posting changed since this assessment."])
    task(db_session, queued, "queued", attempts=0)
    assess(db_session, running, "stretch", ago=60)
    task(db_session, running, "running")
    em = fit(client, running)
    assert (em["status"], em["classification"]) == ("running", "stretch")  # the previous result stays readable
    task(db_session, failed, "failed", error_type="invalid_response")
    assert (fit(client, failed)["status"], fit(client, failed)["error_type"]) == ("failed", "invalid_response")
    assert fit(client, queued)["status"] == "queued"  # never "not assessed" once queued
    assert fit(client, thin)["status"] == "insufficient"
    assert fit(client, untouched)["status"] == "not_evaluated"
    # A profile change makes every result stale, with the reason; nothing is rewritten.
    assert client.post("/api/applicant-profile/skills", json={"name": "Rust", "category": "Languages"}).status_code == 201
    em = fit(client, current)
    assert (em["status"], em["classification"]) == ("stale", "strong_match")
    assert em["stale_reasons"] == ["My Profile changed since this assessment."]
    assert db_session.scalar(select(MatchTask.id).where(MatchTask.discovered_job_id == untouched.id)) is None  # reading never queues


def test_filter_and_best_experience_fit_sort(client: TestClient, db_session: Session) -> None:
    fill_my_profile(client)
    jobs = {c: lead(db_session, description=POSTING, title=c) for c in
            ("unlikely", "strong_match", "insufficient_information", "stretch", "good_match")}
    for c, j in jobs.items():
        assess(db_session, j, c)
    thin = lead(db_session, description="Short.", title="thin")
    waiting = lead(db_session, description=POSTING, title="waiting")
    task(db_session, waiting, "queued", attempts=0)
    nothing = lead(db_session, description=POSTING, title="nothing", filter_result="rejected", filter_reasons=["location"])
    titles = lambda **p: [j["title"] for j in get(client, "/api/discovery/jobs", **p)]  # noqa: E731
    assert titles(experience_fit="strong_match") == ["strong_match"]
    assert set(titles(experience_fit="insufficient_information")) == {"insufficient_information", "thin"}
    assert titles(experience_fit="pending") == ["waiting"]
    assert titles(experience_fit="not_evaluated") == ["nothing"]
    assert titles(experience_fit="not_evaluated", filter_result="match") == []  # combines with the other filters
    assert titles(experience_fit="stretch", q="stretch") == ["stretch"]
    ranked = titles(sort="experience")
    assert ranked[:5] == ["strong_match", "good_match", "stretch", "unlikely", "insufficient_information"]
    assert set(ranked[5:]) == {"thin", "waiting", "nothing"}  # unassessed last, never hidden
    assert get(client, "/api/discovery/jobs/summary", experience_fit="strong_match")["matching"] == 1
    assert client.get("/api/discovery/jobs", params={"experience_fit": "excellent"}).status_code == 422
    assert thin.id and nothing.id


def test_a_different_model_or_instructions_make_results_stale_and_requeueable(client: TestClient, db_session: Session,
                                                                               monkeypatch: Any) -> None:
    from tests.test_match_queue import ENV, LOCAL

    fill_my_profile(client)
    job = lead(db_session, description=POSTING)
    m = assess(db_session, job, "good_match")
    monkeypatch.setattr("app.services.matching.configured_model", lambda settings=None: ("openai", "m"))
    assert fit(client, job)["status"] == "current"
    assert mq.enqueue(db_session, "reassess", ENV, settings=LOCAL)["current"] == 1  # reused: nothing queued
    monkeypatch.setattr("app.services.matching.configured_model", lambda settings=None: ("openai", "a-bigger-model"))
    em = fit(client, job)
    assert (em["status"], em["stale_reasons"]) == ("stale", ["A different matching model is configured now."])
    assert mq.enqueue(db_session, "reassess", ENV, settings=LOCAL)["queued"] == 1
    db_session.execute(JobMatch.__table__.update().where(JobMatch.id == m.id).values(prompt_version="job-match-v3"))
    db_session.commit()
    assert "The matching instructions changed since this assessment." in fit(client, job)["stale_reasons"]
    assert db_session.get_one(JobMatch, m.id).classification == "good_match"  # kept as it was
