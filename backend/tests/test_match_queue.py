"""Stage 2D.9B: the durable AI matching queue for discovered jobs. Fictional profile and postings, scripted model,
the test database only (no network)."""

import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Connection, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.agent.provider import ProviderError, ScriptedProvider
from app.config import MatchingQueueEnv, get_ai_settings
from app.main import app
from app.models import AgentRun, Application, DiscoveredJob, JobMatch, MatchingQueueState, MatchTask
from app.services import match_queue as mq
from tests.conftest import _session
from tests.test_discovery_ux import lead
from tests.test_matching import SETTINGS, fill_my_profile, happy_script

LOCAL = replace(SETTINGS, base_url="http://ollama:11434/v1", max_runs_per_day=100)
ENV = MatchingQueueEnv(worker_enabled=False, retry_base_seconds=60)
POSTING = ("We are hiring a backend engineer to build Python services and PostgreSQL data pipelines for logistics "
           "customers. Required: Python, PostgreSQL. Preferred: Kubernetes. You will design APIs, review code and work "
           "with product managers on planning. 3+ years of professional experience.")


@pytest.fixture
def factory(connection: Connection) -> Callable[[], Session]:
    return lambda: _session(connection)


@pytest.fixture
def setup(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    fill_my_profile(client)
    monkeypatch.setattr("app.services.matching.configured_model", lambda settings=None: ("fake", "scripted"))
    app.dependency_overrides[get_ai_settings] = lambda: LOCAL


def posting(db: Session, **kw: Any) -> DiscoveredJob:
    return lead(db, description=POSTING, **kw)


class AnyJob(ScriptedProvider):
    """A scripted model that assesses whichever job the queue claimed (the job id is in the first user message)."""

    def __init__(self, replies: list | None = None, assessment: dict[str, Any] | None = None) -> None:
        super().__init__(replies or [])
        self._assessment = assessment

    def complete(self, messages: list[dict[str, Any]], *a: Any, **kw: Any) -> Any:
        if not self.calls:
            job_id = messages[1]["content"].rsplit(" ", 1)[-1].rstrip(".")
            self._replies = happy_script(job_id, self._assessment) if self._assessment else happy_script(job_id)
        return super().complete(messages, *a, **kw)


def run(factory: Callable[[], Session], job: DiscoveredJob | None = None, script: list | None = None,
        env: MatchingQueueEnv = ENV, settings: Any = LOCAL) -> tuple[dict[str, Any] | None, ScriptedProvider]:
    """Processes the next task; the default script assesses whatever job was claimed."""
    provider = AnyJob() if script is None else ScriptedProvider(script)
    return mq.run_next(factory, provider, settings, env), provider


def tasks(db: Session, job: DiscoveredJob) -> list[MatchTask]:
    db.expire_all()
    return list(db.scalars(select(MatchTask).where(MatchTask.discovered_job_id == job.id).order_by(MatchTask.created_at)))


def count(db: Session, model: type, *where: Any) -> int:
    return db.scalar(select(func.count()).select_from(model).where(*where)) or 0


def test_every_visible_posting_is_eligible_saved_or_not_whatever_its_preference_fit(
        setup: None, client: TestClient, db_session: Session) -> None:
    unsaved = posting(db_session)
    rejected = posting(db_session, filter_result="rejected", filter_reasons=["location"])
    saved = posting(db_session)
    assert client.post(f"/api/discovery/jobs/{saved.id}/save").status_code == 200
    posting(db_session, closed_at=datetime.now(timezone.utc))  # no longer listed
    posting(db_session, non_vacancy_reason="Talent pool")
    duplicate = posting(db_session, duplicate_of_id=unsaved.id)  # the same posting through another source
    thin = lead(db_session, description="Python role.")
    counts = mq.enqueue(db_session, "reassess", ENV, settings=LOCAL)
    db_session.commit()
    assert counts == {"eligible": 4, "queued": 3, "already_queued": 0, "current": 0, "insufficient": 1, "deferred": 0}
    queued = set(db_session.scalars(select(MatchTask.discovered_job_id).where(MatchTask.status == "queued")))
    assert queued == {unsaved.id, rejected.id, saved.id} and duplicate.id not in queued and thin.id not in queued
    again = mq.enqueue(db_session, "discovery", ENV, settings=LOCAL)  # a second click or a racing action
    assert again["queued"] == 0 and again["already_queued"] == 3
    with pytest.raises(IntegrityError), db_session.begin_nested():  # the database itself refuses a second queued task
        db_session.add(MatchTask(discovered_job_id=unsaved.id, status="queued", origin="job", priority=0, attempts=0))
        db_session.flush()


def test_an_assessment_is_stored_for_the_discovered_job_and_then_reused(
        setup: None, factory: Callable[[], Session], db_session: Session) -> None:
    job = posting(db_session)
    mq.enqueue(db_session, "discovery", ENV, settings=LOCAL)
    db_session.commit()
    result, provider = run(factory, job)
    assert result is not None and result["result"] == "assessed" and len(provider.calls) == 3
    match = db_session.get_one(JobMatch, result["match_id"])
    assert (match.discovered_job_id, match.job_id, match.profile_source) == (job.id, None, "my_profile")
    assert db_session.get_one(AgentRun, match.run_id).discovered_job_id == job.id
    [task] = tasks(db_session, job)
    assert (task.status, task.outcome, task.match_id, task.attempts) == ("done", "assessed", match.id, 1)
    assert "We are hiring a backend engineer" in provider.calls[-1][3]["content"]  # the posting itself was assessed
    # Current now: nothing to queue, no model call.
    assert mq.enqueue(db_session, "reassess", ENV, settings=LOCAL)["current"] == 1
    # The same inputs queued again (e.g. queued while it ran): reused, no model call, no quota used.
    db_session.add(MatchTask(discovered_job_id=job.id, status="queued", origin="job", priority=0, attempts=0))
    db_session.commit()
    reused, provider = run(factory, job, script=[])
    assert reused is not None and reused["result"] == "reused" and provider.calls == []
    assert count(db_session, AgentRun) == 1 and count(db_session, Application) == 0


def test_failures_retry_with_backoff_then_stop(setup: None, factory: Callable[[], Session], db_session: Session) -> None:
    job = posting(db_session)
    mq.enqueue(db_session, "discovery", ENV, settings=LOCAL)
    db_session.commit()
    for attempt in (1, 2, 3):
        result, _ = run(factory, job, script=[ProviderError("invalid_response", "bad")])
        assert result is not None and result["result"] == "failed"
        [task] = tasks(db_session, job)
        assert task.attempts == attempt and task.error_type == "invalid_response"
        if attempt < 3:
            assert task.status == "queued" and task.run_after > datetime.now(timezone.utc)  # backoff
            assert run(factory, job, script=[])[0] is None  # not due yet
            db_session.execute(update(MatchTask).where(MatchTask.id == task.id).values(run_after=func.now() - timedelta(seconds=1)))
            db_session.commit()
    assert task.status == "failed"  # out of attempts: no runaway retries
    assert run(factory, job, script=[])[0] is None
    assert mq.progress(db_session, ENV, LOCAL)["by_state"]["failed"] == 1
    assert mq.retry_failed(db_session, ENV, LOCAL)["queued"] == 1  # explicit retry: a new task


def test_an_unreachable_model_pauses_the_queue_without_using_attempts(
        setup: None, factory: Callable[[], Session], db_session: Session) -> None:
    jobs = [posting(db_session) for _ in range(3)]
    mq.enqueue(db_session, "discovery", ENV, settings=LOCAL)
    db_session.commit()
    result, _ = run(factory, jobs[0], script=[ProviderError("provider_unreachable", "down")])
    assert result is not None and result["result"] == "failed"
    db_session.expire_all()
    state = db_session.get_one(MatchingQueueState, 1)
    assert state.provider_unavailable_until is not None and state.provider_error_type == "provider_unreachable"
    assert count(db_session, MatchTask, MatchTask.status == "queued", MatchTask.attempts == 0) == 3
    provider = ScriptedProvider([])
    assert mq.run_next(factory, provider, LOCAL, ENV) is None and provider.calls == []  # no request while it's down
    assert mq.idle_reason(db_session, ENV, LOCAL) == "provider_unavailable"


def test_a_crashed_worker_is_recovered_and_a_superseded_one_stores_nothing(
        setup: None, factory: Callable[[], Session], db_session: Session) -> None:
    job = posting(db_session)
    mq.enqueue(db_session, "discovery", ENV, settings=LOCAL)
    db_session.commit()
    old = datetime.now(timezone.utc) - timedelta(hours=2)  # far past the lease
    db_session.execute(update(MatchTask).values(status="running", locked_at=old, attempts=1))
    db_session.commit()
    result, _ = run(factory, job)  # recovered, then claimed and processed
    assert result is not None and result["result"] == "assessed"
    [task] = tasks(db_session, job)
    assert (task.status, task.attempts) == ("done", 2)

    # A worker whose lease was taken over: its result is discarded, the run is recorded as superseded.
    other = posting(db_session)
    mq.enqueue(db_session, "job", ENV, ids=[other.id], settings=LOCAL)
    db_session.commit()

    class Takeover(ScriptedProvider):
        def complete(self, *a: Any, **kw: Any) -> Any:
            if len(self.calls) == 2:  # while the model works, the task is reclaimed by another worker
                with factory() as s:
                    s.execute(update(MatchTask).where(MatchTask.discovered_job_id == other.id, MatchTask.status == "running")
                              .values(locked_at=func.now() + timedelta(seconds=5)))
                    s.commit()
            return super().complete(*a, **kw)

    result = mq.run_next(factory, Takeover(happy_script(str(other.id))), LOCAL, ENV)
    assert result is not None and result["result"] == "superseded"
    assert count(db_session, JobMatch, JobMatch.discovered_job_id == other.id) == 0
    assert db_session.scalar(select(AgentRun.error_type).where(AgentRun.discovered_job_id == other.id)) == "superseded"


def test_concurrency_pause_cancel_and_daily_limit(setup: None, factory: Callable[[], Session], db_session: Session) -> None:
    a, b = posting(db_session), posting(db_session)
    mq.enqueue(db_session, "discovery", ENV, settings=LOCAL)
    db_session.commit()
    # Another worker is assessing one job: with concurrency 1 nothing else starts.
    db_session.execute(update(MatchTask).where(MatchTask.discovered_job_id == a.id)
                       .values(status="running", locked_at=func.now(), attempts=1))
    db_session.commit()
    assert run(factory, b, script=[])[0] is None
    db_session.execute(update(MatchTask).where(MatchTask.discovered_job_id == a.id).values(status="done", locked_at=None))
    db_session.commit()

    mq.set_paused(db_session, True)
    assert run(factory, b, script=[])[0] is None and mq.idle_reason(db_session, ENV, LOCAL) == "paused"
    mq.set_paused(db_session, False)
    limited = replace(LOCAL, max_runs_per_day=0)
    assert run(factory, b, script=[], settings=limited)[0] is None
    assert mq.idle_reason(db_session, ENV, limited) == "daily_limit"
    assert count(db_session, MatchTask, MatchTask.status == "queued") == 1  # kept for later

    assert mq.cancel_queued(db_session) == 1
    assert run(factory, b, script=[])[0] is None  # cancelled work doesn't continue
    assert [t.status for t in tasks(db_session, b)] == ["cancelled"]


def test_only_a_local_model_and_a_filled_profile(client: TestClient, db_session: Session) -> None:
    posting(db_session)
    with pytest.raises(mq.NotLocalError):
        mq.enqueue(db_session, "reassess", ENV, settings=SETTINGS)  # http://llm.invalid: not local
    assert mq.is_local("http://ollama:11434/v1") and mq.is_local("http://127.0.0.1:11434") and mq.is_local("http://192.168.1.5")
    assert not mq.is_local("https://openrouter.ai/api/v1") and not mq.is_local("http://8.8.8.8")
    app.dependency_overrides[get_ai_settings] = lambda: LOCAL
    r = client.post("/api/matching/queue/reassess")
    assert r.status_code == 409 and "My Profile" in r.json()["detail"]  # empty profile: nothing to assess with
    assert count(db_session, MatchTask) == 0


def test_queue_api(setup: None, client: TestClient, db_session: Session) -> None:
    job = posting(db_session)
    r = client.post("/api/matching/queue/reassess")
    assert r.status_code == 200 and r.json()["queued"] == 1
    status = client.get("/api/matching/queue").json()
    assert status["eligible"] == 1 and status["by_state"]["queued"] == 1 and status["idle_reason"] is None
    assert status["model"] == "test-model" and status["concurrency"] == 1
    assert client.post("/api/matching/queue/pause").status_code == 204
    assert client.get("/api/matching/queue").json()["paused"] is True
    assert client.post("/api/matching/queue/resume").status_code == 204
    assert client.post(f"/api/matching/queue/jobs/{job.id}").json()["already_queued"] == 1
    assert client.post(f"/api/matching/queue/jobs/{uuid.uuid4()}").status_code == 404
    assert client.post("/api/matching/queue/cancel").json() == {"cancelled": 1}


def test_queued_work_never_goes_to_a_cloud_endpoint(setup: None, factory: Callable[[], Session], db_session: Session) -> None:
    posting(db_session)
    mq.enqueue(db_session, "reassess", ENV, settings=LOCAL)
    db_session.commit()
    cloud = replace(LOCAL, base_url="https://openrouter.ai/api/v1")  # configuration changed after queueing
    provider = ScriptedProvider([])
    assert mq.run_next(factory, provider, cloud, ENV) is None and provider.calls == []
    assert mq.idle_reason(db_session, ENV, cloud) == "not_local"
    assert count(db_session, MatchTask, MatchTask.status == "queued") == 1  # kept until a local model is configured
