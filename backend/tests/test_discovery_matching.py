"""Stage 2D.9C/D: Run discovery queues AI experience matching (backlog at the start, new jobs when the run finishes);
Reassess with My Profile queues missing or stale assessments without contacting any source. Fictional data, fake HTTP,
scripted model; nothing runs a model inside a request."""

from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.discovery import get_http_client
from app.config import DiscoverySettingsEnv, get_discovery_env
from app.main import app
from app.models import AgentRun, Application, DiscoveredJob, JobSource, MatchTask
from app.services import match_queue as mq
from app.services import sync
from tests.discovery_fixtures import fake_client
from tests.test_discovery_ux import lead
from tests.test_employer_discovery import GH_API, company, factory  # noqa: F401 (fixture)
from tests.test_match_queue import ENV, LOCAL, POSTING, run
from tests.test_matching import fill_my_profile

DENV = DiscoverySettingsEnv(min_resync_minutes=0)


def board(db: Session) -> JobSource:
    c = company(db, name="Example Freight", domain="examplefreight.example")
    b = JobSource(provider="greenhouse", board_token="examplefreight", company_name=c.name, company_id=c.id, enabled=True,
                  verification_status="verified", ownership_verified_at=datetime.now(timezone.utc))
    db.add(b)
    db.commit()
    return b


def postings(*ids: int) -> dict[str, Any]:
    return {"jobs": [{"id": i, "title": f"Backend Engineer {i}", "absolute_url": f"https://job-boards.greenhouse.io/x/jobs/{i}",
                      "content": f"&lt;p&gt;{POSTING} Team {i}.&lt;/p&gt;"} for i in ids]}


@pytest.fixture
def local_ai(monkeypatch: pytest.MonkeyPatch) -> None:
    for k, v in {"AI_PROVIDER": "openai", "AI_MODEL": "test-model", "AI_BASE_URL": "http://ollama:11434/v1",
                 "AI_MAX_RUNS_PER_DAY": "100"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr("app.services.matching.configured_model", lambda settings=None: ("fake", "scripted"))


def queued(db: Session) -> set[Any]:
    db.expire_all()
    return set(db.scalars(select(MatchTask.discovered_job_id).where(MatchTask.status == "queued")))


def discover(client: TestClient, payload: dict[str, Any]) -> dict[str, Any]:
    client_, _, _ = fake_client({f"{GH_API}examplefreight/jobs": [payload]})
    app.dependency_overrides[get_http_client] = lambda: client_
    app.dependency_overrides[get_discovery_env] = lambda: DENV
    r = client.post("/api/discovery/runs")
    assert r.status_code == 201, r.text
    return r.json()


def test_run_discovery_queues_the_backlog_and_the_new_jobs(local_ai: None, client: TestClient, db_session: Session) -> None:
    fill_my_profile(client)
    board(db_session)
    backlog = lead(db_session, description=POSTING, filter_result="rejected", filter_reasons=["location"])  # never saved
    run = discover(client, postings(1, 2))
    assert run["matching"]["queued"] == 1 and run["matching_note"] is None  # the backlog, at once
    found = set(db_session.scalars(select(DiscoveredJob.id).where(DiscoveredJob.provider == "greenhouse",
                                                                  DiscoveredJob.source_posting_id.in_(["1", "2"]))))
    assert len(found) == 2
    assert queued(db_session) == {backlog.id, *found}  # the new jobs, when the run finished
    assert db_session.scalar(select(func.count()).select_from(AgentRun)) == 0  # no model call in the request
    # Run again: nothing is queued twice; listing never queues anything.
    again = discover(client, postings(1, 2))
    assert again["matching"] == {"eligible": 3, "queued": 0, "already_queued": 3, "current": 0, "insufficient": 0, "deferred": 0}
    client.get("/api/discovery/jobs")
    assert db_session.scalar(select(func.count()).select_from(MatchTask)) == 3
    assert db_session.scalar(select(func.count()).select_from(Application)) == 0
    assert db_session.get_one(DiscoveredJob, backlog.id).review_status == "new"  # never saved or passed


def test_scheduled_syncs_never_queue_matching(local_ai: None, client: TestClient, db_session: Session,
                                              factory: Callable[[], Session]) -> None:  # noqa: F811
    fill_my_profile(client)
    board(db_session)
    lead(db_session, description=POSTING)
    run_id = sync.start_run(factory, DENV, "scheduled")
    assert run_id is not None
    from tests.conftest import drain_runs

    drain_runs(factory, fake_client({f"{GH_API}examplefreight/jobs": [postings(7)]})[0], DENV)
    assert queued(db_session) == set()


def test_discovery_still_runs_when_matching_cannot(client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    board(db_session)
    lead(db_session, description=POSTING)
    monkeypatch.setenv("AI_PROVIDER", "openai")
    monkeypatch.setenv("AI_MODEL", "m")
    monkeypatch.setenv("AI_BASE_URL", "https://api.example-cloud.test/v1")  # not local
    run = discover(client, postings(3))
    assert run["matching"] is None and "local model" in run["matching_note"]
    assert queued(db_session) == set()
    done = client.get(f"/api/discovery/runs/{run['id']}").json()
    assert done["status"] == "succeeded" and any("Experience matching wasn't queued" in w for w in done["warnings"])


def test_reassess_with_my_profile_requeues_only_missing_or_stale(
        local_ai: None, client: TestClient, db_session: Session, factory: Callable[[], Session]) -> None:  # noqa: F811
    fill_my_profile(client)
    a, b = lead(db_session, description=POSTING), lead(db_session, description=POSTING)
    app.dependency_overrides[get_http_client] = lambda: pytest.fail("Reassess must not contact a job source")
    first = client.post("/api/matching/queue/reassess").json()
    assert first["queued"] == 2
    for job in (a, b):
        result, _ = run(factory, job)
        assert result is not None and result["result"] == "assessed"
    unchanged = client.post("/api/matching/queue/reassess").json()
    assert (unchanged["queued"], unchanged["current"]) == (0, 2)  # everything current: nothing to do

    # New detailed experience in My Profile: every assessment is now stale and is queued again; old ones are kept.
    exp = client.get("/api/applicant-profile/experience").json()[0]
    body = {"source": "experience", "record_id": exp["id"], "body": "Migrated the billing service to Salesforce APIs."}
    preview = client.post("/api/applicant-profile/evidence/preview", json=body).json()
    assert client.post("/api/applicant-profile/evidence", json={**body, "base_sha256": preview["base_sha256"],
                       "idempotency_key": "6f1d3c1e-7b55-4a52-8f7e-0d1b2c3d4e5f", "confirmed": True}).status_code == 201
    stale = client.post("/api/matching/queue/reassess").json()
    assert (stale["queued"], stale["current"]) == (2, 0)
    result, provider = run(factory, a)
    assert result is not None and result["result"] == "assessed"
    assert "Salesforce APIs" in [m for m in provider.calls[-1] if m["role"] == "tool"][1]["content"]  # the new evidence reached the model
    status = client.get("/api/matching/queue").json()["by_state"]
    assert (status["current"], status["queued"]) == (1, 1)


def test_profile_change_during_an_assessment_is_never_reported_current(
        local_ai: None, client: TestClient, db_session: Session, factory: Callable[[], Session]) -> None:  # noqa: F811
    fill_my_profile(client)
    job = lead(db_session, description=POSTING)
    mq.enqueue(db_session, "reassess", ENV, settings=LOCAL)
    db_session.commit()
    from app.agent.provider import ScriptedProvider
    from tests.test_matching import happy_script

    class EditsMidway(ScriptedProvider):
        def complete(self, *a: Any, **kw: Any) -> Any:
            if len(self.calls) == 1:  # the applicant adds a skill while the model works
                assert client.post("/api/applicant-profile/skills", json={"name": "Go", "category": "Languages"}).status_code == 201
                assert client.post("/api/matching/queue/reassess").json()["queued"] == 1  # queued behind the running one
            return super().complete(*a, **kw)

    result = mq.run_next(factory, EditsMidway(happy_script(str(job.id))), LOCAL, ENV)
    assert result is not None and result["result"] == "assessed"
    states = client.get("/api/matching/queue").json()["by_state"]
    assert states["current"] == 0 and states["queued"] == 1  # the result used the older profile: not current
