"""Stage 2D.2B: persistent AI resume drafts. Fictional applicants and jobs, scripted model replies, the test database
only; no live or paid model calls."""

import copy
import json
import logging
import threading
import uuid
from collections.abc import Callable, Iterator
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from app.agent.provider import ModelReply, ProviderError, ScriptedProvider, http_error
from app.agent.resume_draft import ResumeDraftOutput
from app.agent.resume_facts import build_evidence
from app.api.document_drafts import get_generation_provider, get_price_catalog
from app.config import get_generation_settings
from app.main import app
from app.models import (
    AgentRun, ApplicantEducation, ApplicantExperience, ApplicantLink, ApplicantProfile, ApplicantProject, ApplicantSkill,
    Application, ApplicationApplicantInfo, DocumentDraft, Job,
)
from app.services.applicant_profile import PROFILE_ID
from app.schemas import ApplicantSnapshot
from app.services import document_drafts as service
from app.services.resume_generation import JobPosting
from tests.test_ai_usage import CHEAP, DEAR, SETTINGS, FakeCatalog, factory  # noqa: F401 (fixture)
from tests.test_applicant_info import PROFILE, fill_profile, info_url, new_draft, ok
from tests.test_resume_generation import SNAPSHOT


@pytest.fixture(autouse=True)
def _v4_drafts(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests cover v4 drafts (the generation default until Stage 2D.5G) with v4-shaped scripted output."""
    monkeypatch.setattr(service, "PROMPT_VERSION", "resume-draft-v4")


GOOD = {
    "summary": [],
    "experience": [{"ref": "X1", "bullets": [{"text": "Maintained Python APIs", "facts": ["X1.1"]}]},
                   {"ref": "X2", "bullets": [{"text": "Maintained APIs", "facts": ["X2.1"]}]}],
    "projects": [], "skills": ["Python"], "education": ["E1"], "omitted": [], "gaps": [],
}


def reply(output: Any = GOOD, cost: str | None = "0.0012", finish: str = "stop") -> ModelReply:
    content = output if isinstance(output, str) else json.dumps(output)
    return ModelReply(content=content, input_tokens=500, output_tokens=120,
                      cost_usd=None if cost is None else Decimal(cost), finish_reason=finish, response_id="gen-x")


NO_CHANGES = {"correction_recommended": False, "weaknesses": [], "recommendations": [], "factual_concerns": [],
              "layout": [], "gaps": [], "preserve": []}


class Reviewed(ScriptedProvider):
    """The scripted writer, plus the Phase 5 independent review answered from its own script (`reviews`; by default
    "no changes needed"). Review requests are recorded in `review_calls`, not `calls`, so writer tests keep counting
    writer calls; the review still runs and is metered (agent_runs kind resume_review)."""

    def __init__(self, replies: list[Any], reviews: list[Any] | None = None) -> None:
        super().__init__(replies)
        self.reviews = list(reviews or [])
        self.review_calls: list[list[dict[str, Any]]] = []

    def complete(self, messages: list[dict[str, Any]], tools: Any = (), *, response_format: dict[str, Any] | None = None,
                 extra: dict[str, Any] | None = None) -> ModelReply:
        if (response_format or {}).get("json_schema", {}).get("name") != "resume_review":
            return super().complete(messages, tools, response_format=response_format, extra=extra)
        self.review_calls.append([dict(m) for m in messages])
        answer = self.reviews.pop(0) if self.reviews else reply(NO_CHANGES)
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def model(client: TestClient) -> Iterator[Callable[..., ScriptedProvider]]:
    """Installs settings, a fake price list and a scripted model for the API under test (see Reviewed)."""
    def install(*script: Any, reviews: list[Any] | None = None) -> ScriptedProvider:
        provider = Reviewed(list(script), reviews)
        app.dependency_overrides[get_generation_settings] = lambda: SETTINGS
        app.dependency_overrides[get_generation_provider] = lambda: provider
        app.dependency_overrides[get_price_catalog] = lambda: FakeCatalog()
        return provider
    install()
    yield install


@pytest.fixture
def app_id(client: TestClient) -> str:
    fill_profile(client)  # fictional: two jobs with "- Maintained APIs", Python, one school
    return new_draft(client, "Example Robotics")


def url(app_id: str, suffix: str = "") -> str:
    return f"/api/applications/{app_id}/document-drafts{suffix}"


def post(client: TestClient, app_id: str, key: uuid.UUID | None = None, model_id: str = CHEAP.id) -> Any:
    return client.post(url(app_id), json={"model": model_id, "idempotency_key": str(key or uuid.uuid4())})


def generated(client: TestClient, app_id: str, *script: Any, model: Callable[..., ScriptedProvider]) -> dict:
    model(*script)
    created = ok(post(client, app_id), 202)
    assert created["status"] == "generating"  # the response is sent before the background step
    return ok(client.get(url(app_id, f"/{created['id']}")))


# --- Generation through the API ---


def test_generate_poll_and_read_a_ready_draft(client: TestClient, db_session: Session, app_id: str, model: Any) -> None:
    draft = generated(client, app_id, reply(), model=model)
    assert (draft["status"], draft["version"], draft["editable"], draft["blocking_issues"]) == ("ready", 1, True, 0)
    assert draft["generated"] == draft["content"] and draft["generated"]["experience"][0]["ref"] == "X1"
    x1 = draft["resume"]["experience"][0]
    assert (x1["name"], x1["title"]) == ("Fictional Analytics Co.", "Software Engineer")  # from the snapshot
    assert x1["bullets"] == [{"text": "Maintained Python APIs", "facts": ["X1.1"], "edited": False}]
    [fact] = draft["evidence"]["experience"][0]["facts"]
    assert fact.pop("source").startswith("statement:")  # the stable id of the My Profile statement
    assert fact == {"id": "X1.1", "kind": "accomplishment", "text": "Maintained APIs"}
    assert draft["usage"]["cost_status"] == "reported" and draft["usage"]["reported_cost_usd"] == "0.001200"
    assert draft["report"] == {"issues": []} and draft["snapshot_version"] == 0  # 0: generated from My Profile (2D.6B)
    for private in ("jordan.sample@example.com", "+1 555", "Springfield", "Negotiable"):
        assert private not in json.dumps(draft)  # no contact details or answers
    row = db_session.get(DocumentDraft, uuid.UUID(draft["id"]))
    run = db_session.get(AgentRun, row.run_id)
    assert (run.operation_id, run.kind) == (row.id, "resume_generation")  # the ledger row of this draft
    assert [d["id"] for d in ok(client.get(url(app_id)))] == [draft["id"]]


def test_findings_are_stored_with_a_ready_draft_not_hidden(client: TestClient, app_id: str, model: Any) -> None:
    invented = copy.deepcopy(GOOD)
    invented["experience"][0]["bullets"][0]["text"] = "Maintained Python APIs for 40 teams with Kubernetes"
    draft = generated(client, app_id, reply(invented), model=model)
    assert draft["status"] == "ready" and draft["blocking_issues"] == 2  # stored, flagged, not "verified"
    assert {i["code"] for i in draft["report"]["issues"] if i["severity"] == "blocking"} == {
        "unsupported_number", "unsupported_technology"}


@pytest.mark.parametrize("outcome, error_type, cost_status", [
    (http_error(402), "credits", "none"),
    (http_error(503), "no_provider", "none"),
    (ProviderError("timeout", "Provider timed out after 300s"), "timeout", "assumed"),
    (reply("{not json"), "invalid_response", "reported"),
    (reply(json.dumps(GOOD)[:80], finish="length"), "truncated", "reported"),
    (reply({**GOOD, "experience": [{"ref": "X1", "employer": "Famous Co", "bullets": []}]}), "invalid_response", "reported"),
    (RuntimeError("Fictional Analytics Co. jordan.sample@example.com"), "internal_error", "assumed"),
])
def test_failures_end_in_a_failed_draft_with_a_safe_reason(client: TestClient, app_id: str, model: Any, outcome: Any,
                                                            error_type: str, cost_status: str,
                                                            caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    draft = generated(client, app_id, outcome, model=model)
    assert (draft["status"], draft["error_type"], draft["content"], draft["generated"]) == ("failed", error_type, None, None)
    assert draft["usage"]["cost_status"] == cost_status
    for private in ("Fictional", "jordan.sample", "Famous", "Maintained"):
        assert private not in (draft["error"] or "") and private not in caplog.text
    assert ok(post(client, app_id), 202)["status"] == "generating"  # a new attempt is the user's choice (no auto retry)


def test_missing_cost_stays_charged_at_the_estimate(client: TestClient, app_id: str, model: Any) -> None:
    draft = generated(client, app_id, reply(cost=None), model=model)
    assert draft["status"] == "ready" and draft["usage"]["cost_status"] == "assumed"
    assert Decimal(draft["usage"]["estimated_cost_usd"]) > 0 and draft["usage"]["reported_cost_usd"] is None
    assert (draft["layout"], draft["groups_follow_bullets"]) == ("text", False)  # v4: flat skills


def test_budget_refusals_fail_the_draft_without_a_model_call(client: TestClient, app_id: str, model: Any) -> None:
    provider = model(reply())
    created = ok(post(client, app_id, model_id=DEAR.id), 202)
    draft = ok(client.get(url(app_id, f"/{created['id']}")))
    assert (draft["status"], draft["error_type"], draft["usage"]) == ("failed", "cost_cap", None)
    assert "$0.25" in draft["error"] and provider.calls == []


def test_requests_are_validated_before_anything_is_stored(client: TestClient, db_session: Session, model: Any) -> None:
    empty_app = new_draft(client, "Empty Profile Co")  # no profile at all: nothing to tailor
    assert post(client, empty_app).status_code == 422
    fill_profile(client)
    app_id = new_draft(client, "Example Robotics")
    assert post(client, app_id, model_id="openrouter:not/allowed").status_code == 422
    assert client.post(url(app_id), json={"model": CHEAP.id, "idempotency_key": "x"}).status_code == 422
    assert post(client, str(uuid.uuid4())).status_code == 404
    assert db_session.scalar(select(func.count()).select_from(DocumentDraft)) == 0


# --- Idempotency and one generation at a time ---


def test_a_repeated_request_returns_the_same_draft_without_a_new_call(client: TestClient, app_id: str, model: Any) -> None:
    provider = model(reply(), reply())
    key = uuid.uuid4()
    first = ok(post(client, app_id, key), 202)
    again = ok(post(client, app_id, key), 200)
    assert again["id"] == first["id"] and again["status"] == "ready" and len(provider.calls) == 1
    assert again["editable"] is True and again["content"] == again["generated"]  # the draft as it is now
    assert post(client, app_id, key, model_id=DEAR.id).status_code == 409  # same key, different request
    other = new_draft(client, "Other Co")
    assert post(client, other, key).status_code == 409  # same key, another application


def test_one_generating_draft_per_application(client: TestClient, db_session: Session, app_id: str, model: Any) -> None:
    held = service.start(db_session, SETTINGS, uuid.UUID(app_id), CHEAP.id, uuid.uuid4())  # started, not yet run
    r = post(client, app_id)
    assert r.status_code == 409 and "already being generated" in r.json()["detail"]
    assert client.post(url(app_id, f"/{held.draft.id}/discard")).status_code == 409  # no cancellation of a running call
    with pytest.raises(IntegrityError):  # the database backstop
        with db_session.begin_nested():
            db_session.add(DocumentDraft(application_id=uuid.UUID(app_id), kind="resume", status="generating", version=1,
                                         model_id=CHEAP.id, prompt_version="x", idempotency_key=uuid.uuid4(),
                                         snapshot_version=1, job_description_sha256="0" * 64, evidence={}))


# --- Editing ---


def edited_content(draft: dict) -> dict:
    content = copy.deepcopy(draft["content"])
    content["experience"].reverse()  # reorder
    content["experience"][1]["bullets"][0]["text"] = "Maintained and documented Python APIs"  # reword (X1)
    content["skills"] = []  # remove
    return content


def test_edits_keep_the_original_and_are_rechecked(client: TestClient, db_session: Session, app_id: str, model: Any) -> None:
    draft = generated(client, app_id, reply(), model=model)
    edited = ok(client.patch(url(app_id, f"/{draft['id']}"), json={"version": 1, "content": edited_content(draft)}))
    assert edited["version"] == 2 and edited["generated"] == draft["generated"]  # the original never changes
    assert [s["ref"] for s in edited["content"]["experience"]] == ["X2", "X1"]
    x1 = edited["resume"]["experience"][1]
    assert x1["name"] == "Fictional Analytics Co." and x1["bullets"][0]["edited"] is True
    assert edited["resume"]["experience"][0]["bullets"][0]["edited"] is False  # moved, not changed
    # An edited claim is checked exactly like a generated one: editing never makes it "verified".
    content = edited["content"]
    content["experience"][0]["bullets"][0]["text"] = "Maintained APIs serving 40% of traffic on Kubernetes"
    rechecked = ok(client.patch(url(app_id, f"/{draft['id']}"), json={"version": 2, "content": content}))
    assert {i["code"] for i in rechecked["report"]["issues"] if i["severity"] == "blocking"} == {
        "unsupported_number", "unsupported_technology"}
    stale = client.patch(url(app_id, f"/{draft['id']}"), json={"version": 2, "content": content})
    assert stale.status_code == 409 and "changed elsewhere" in stale.json()["detail"]
    db_session.expire_all()
    assert db_session.get(DocumentDraft, uuid.UUID(draft["id"])).generated == draft["generated"]


@pytest.mark.parametrize("change", [
    lambda c: c["experience"].append({"ref": "X9", "bullets": [{"text": "Invented job", "facts": ["X1.1"]}]}),
    lambda c: c["experience"][0]["bullets"].append({"text": "x", "facts": ["X1.7"]}),
    lambda c: c["experience"][0].update(ref="P1"),
    lambda c: c["experience"][0].update(employer="Famous Co"),  # identity is not editable
    lambda c: c["experience"][0].update(record_id=str(uuid.uuid4())),
    lambda c: c["education"].append("E5"),
    lambda c: c.update(contact={"email": "x@example.com"}),
])
def test_edits_cannot_change_identity_or_sources(client: TestClient, app_id: str, model: Any, change: Callable) -> None:
    draft = generated(client, app_id, reply(), model=model)
    content = copy.deepcopy(draft["content"])
    change(content)
    assert client.patch(url(app_id, f"/{draft['id']}"), json={"version": 1, "content": content}).status_code == 422
    assert ok(client.get(url(app_id, f"/{draft['id']}")))["version"] == 1


def test_discard(client: TestClient, app_id: str, model: Any) -> None:
    draft = generated(client, app_id, reply(), model=model)
    discarded = ok(client.post(url(app_id, f"/{draft['id']}/discard")))
    assert (discarded["status"], discarded["editable"], discarded["generated"]) == ("discarded", False, draft["generated"])
    assert ok(client.post(url(app_id, f"/{draft['id']}/discard")))["status"] == "discarded"  # repeatable
    assert client.patch(url(app_id, f"/{draft['id']}"), json={"version": 2, "content": draft["content"]}).status_code == 409
    failed = generated(client, app_id, http_error(500), model=model)
    assert ok(client.post(url(app_id, f"/{failed['id']}/discard")))["status"] == "discarded"


# --- Ownership and submitted applications ---


def test_drafts_belong_to_their_application(client: TestClient, app_id: str, model: Any) -> None:
    draft = generated(client, app_id, reply(), model=model)
    other = new_draft(client, "Other Co")
    for method, path, body in (("GET", "", None), ("PATCH", "", {"version": 1, "content": draft["content"]}),
                               ("POST", "/discard", None)):
        assert client.request(method, url(other, f"/{draft['id']}{path}"), json=body).status_code == 404
    assert ok(client.get(url(other))) == []


def test_submitted_applications_keep_drafts_read_only(client: TestClient, db_session: Session, app_id: str, model: Any) -> None:
    draft = generated(client, app_id, reply(), model=model)
    job_id = db_session.get(Application, uuid.UUID(app_id)).job_id
    ok(client.post("/api/applications", json={"job_id": str(job_id), "applied_date": "2026-11-30", "submission_confirmed": True}), 201)
    read = ok(client.get(url(app_id, f"/{draft['id']}")))
    assert (read["status"], read["editable"]) == ("ready", False)
    assert client.patch(url(app_id, f"/{draft['id']}"), json={"version": 1, "content": draft["content"]}).status_code == 409
    assert client.post(url(app_id, f"/{draft['id']}/discard")).status_code == 409
    assert post(client, app_id).status_code == 409
    assert client.delete(f"/api/applications/{app_id}").status_code == 409  # submitted records stay protected
    info = ok(client.get(info_url(app_id)))
    assert info["editable"] is False and info["version"] == 1  # the snapshot was never touched


def test_a_result_arriving_after_submission_is_not_kept(client: TestClient, db_session: Session, app_id: str,
                                                        factory: Callable[[], Session]) -> None:
    started = service.start(db_session, SETTINGS, uuid.UUID(app_id), CHEAP.id, uuid.uuid4())
    job_id = db_session.get(Application, uuid.UUID(app_id)).job_id
    ok(client.post("/api/applications", json={"job_id": str(job_id), "applied_date": "2026-11-30", "submission_confirmed": True}), 201)
    service.run(factory, SETTINGS, started.draft.id, CHEAP.id, started.evidence, started.job,
                catalog=FakeCatalog(), provider=ScriptedProvider([reply()]))
    db_session.expire_all()
    draft = db_session.get(DocumentDraft, started.draft.id)
    assert (draft.status, draft.error_type, draft.generated, draft.content) == ("failed", "application_submitted", None, None)
    assert db_session.get(AgentRun, draft.run_id).cost_status == "reported"  # the cost is still recorded


def test_deleting_a_draft_application_removes_its_drafts(client: TestClient, db_session: Session, app_id: str, model: Any) -> None:
    draft = generated(client, app_id, reply(), model=model)
    assert client.delete(f"/api/applications/{app_id}").status_code == 204
    assert db_session.get(DocumentDraft, uuid.UUID(draft["id"])) is None
    assert db_session.scalar(select(func.count()).select_from(AgentRun)) == 1  # the usage ledger is kept


# --- Restarts, stale drafts and database rules ---


def test_interrupted_generations_become_failed(client: TestClient, db_session: Session, app_id: str, model: Any,
                                               factory: Callable[[], Session]) -> None:
    orphan = service.start(db_session, SETTINGS, uuid.UUID(app_id), CHEAP.id, uuid.uuid4()).draft
    db_session.execute(update(DocumentDraft).where(DocumentDraft.id == orphan.id).values(runner="a-previous-process"))
    db_session.commit()
    read = ok(client.get(url(app_id, f"/{orphan.id}")))
    assert (read["status"], read["error_type"]) == ("failed", "interrupted") and "stays recorded" in read["error"]
    stale = DocumentDraft(  # started by this process, but long ago (created_at itself can't be changed later)
        id=uuid.uuid4(), application_id=uuid.UUID(app_id), kind="resume", status="generating", version=1, model_id=CHEAP.id,
        prompt_version="x", idempotency_key=uuid.uuid4(), snapshot_version=1, job_description_sha256="0" * 64,
        runner=service.RUNNER, evidence={}, created_at=datetime.now(timezone.utc) - timedelta(hours=2))
    db_session.add(stale)
    db_session.commit()
    assert ok(post(client, app_id), 202)["status"] == "generating"  # the stale one no longer blocks
    db_session.expire_all()
    assert db_session.get(DocumentDraft, stale.id).status == "failed"
    # A late result for an interrupted draft doesn't overwrite that outcome.
    assert service.finish(factory, orphan.id, output=ResumeDraftOutput.model_validate(GOOD)) == "failed"


@pytest.mark.parametrize("sql", [
    "UPDATE document_drafts SET generated = '{}'::jsonb WHERE id = :id",  # the original output is immutable
    "UPDATE document_drafts SET evidence = '{}'::jsonb WHERE id = :id",
    "UPDATE document_drafts SET application_id = gen_random_uuid() WHERE id = :id",
    "UPDATE document_drafts SET status = 'generating', generated = NULL WHERE id = :id",
    "UPDATE document_drafts SET status = 'ready', content = NULL WHERE id = :id",
])
def test_database_guards(client: TestClient, db_session: Session, app_id: str, model: Any, sql: str) -> None:
    draft = generated(client, app_id, reply(), model=model)
    with pytest.raises(DBAPIError):
        with db_session.begin_nested():
            db_session.execute(text(sql), {"id": draft["id"]})


def test_failed_and_discarded_are_final(client: TestClient, db_session: Session, app_id: str, model: Any) -> None:
    failed = generated(client, app_id, http_error(500), model=model)
    with pytest.raises(DBAPIError):
        with db_session.begin_nested():
            db_session.execute(text("UPDATE document_drafts SET status = 'discarded' WHERE id = :id"), {"id": failed["id"]})
            db_session.execute(text("UPDATE document_drafts SET status = 'failed', error_type = 'x' WHERE id = :id"),
                               {"id": failed["id"]})


# --- Separate connections: real concurrency, and no connection during inference ---


def _seed_profile(s: Session, snapshot: dict[str, Any]) -> None:
    """My Profile (the generation source since 2D.6B) with exactly the snapshot's fictional content."""
    s.execute(delete(ApplicantProfile))  # its records cascade
    s.add(ApplicantProfile(id=PROFILE_ID, **snapshot["profile"]))
    s.flush()
    for name, model in (("links", ApplicantLink), ("education", ApplicantEducation), ("experience", ApplicantExperience),
                        ("skills", ApplicantSkill), ("projects", ApplicantProject)):
        for position, record in enumerate(snapshot.get(name, []), start=1):
            values = {k: v for k, v in record.items() if k not in ("id", "source_id")}
            extra = {"position": position} if hasattr(model, "position") else {}
            s.add(model(id=uuid.UUID(record["id"]) if record.get("id") else uuid.uuid4(), profile_id=PROFILE_ID, **values, **extra))


def _fixture(engine: Engine) -> dict[str, Any]:
    with Session(engine) as s:
        _seed_profile(s, SNAPSHOT)
        job = Job(company="Race Robotics", title="Backend Engineer", description="Python role.")
        s.add(job)
        s.flush()
        application = Application(job_id=job.id, status="preparing", preparation_started_at=datetime.now(timezone.utc))
        s.add(application)
        s.flush()
        s.add(ApplicationApplicantInfo(application_id=application.id, snapshot=copy.deepcopy(SNAPSHOT), version=1))
        s.commit()
        return {"app": application.id, "job": job.id}


def _cleanup(engine: Engine, f: dict[str, Any]) -> None:
    with Session(engine) as s:
        drafts = list(s.scalars(select(DocumentDraft.id).where(DocumentDraft.application_id == f["app"])))
        s.execute(delete(Application).where(Application.id == f["app"]))  # drafts and applicant info cascade
        if drafts:
            s.execute(delete(AgentRun).where(AgentRun.operation_id.in_(drafts)))
        s.execute(delete(Job).where(Job.id == f["job"]))
        s.execute(delete(ApplicantProfile))
        s.commit()


def _start(engine: Engine, app: uuid.UUID, key: uuid.UUID) -> service.Started:
    with Session(engine, expire_on_commit=False) as s:  # closed: no connection kept after the transaction
        return service.start(s, SETTINGS, app, CHEAP.id, key)


def _parallel(n: int, fn: Callable[[int], Any]) -> list[Any]:
    barrier, results = threading.Barrier(n), [None] * n

    def go(i: int) -> None:
        barrier.wait()
        try:
            results[i] = fn(i)
        except Exception as exc:  # noqa: BLE001
            results[i] = exc

    threads = [threading.Thread(target=go, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)
    return results


def test_simultaneous_requests_start_one_generation(engine: Engine) -> None:
    f = _fixture(engine)
    try:
        key = uuid.uuid4()
        same_key = _parallel(4, lambda i: _start(engine, f["app"], key))
        assert sum(r.created for r in same_key) == 1 and len({r.draft.id for r in same_key}) == 1, same_key
        _cleanup(engine, f)
        f = _fixture(engine)
        new_keys = _parallel(4, lambda i: _start(engine, f["app"], uuid.uuid4()))
        created = [r for r in new_keys if isinstance(r, service.Started)]
        assert len(created) == 1 and all(isinstance(r, service.DraftConflictError) for r in new_keys if r not in created)
    finally:
        _cleanup(engine, f)


def test_submission_racing_the_finish_wins(engine: Engine) -> None:
    """The submission holds the application row; finishing waits for it, then sees "submitted" and keeps nothing."""
    f = _fixture(engine)
    try:
        started = _start(engine, f["app"], uuid.uuid4())
        output = ResumeDraftOutput.model_validate({**GOOD, "experience": [
            {"ref": "X1", "bullets": [{"text": "Built FastAPI REST APIs", "facts": ["X1.3"]}]}], "education": []})
        result: list[Any] = []
        with Session(engine) as submission:
            submission.execute(update(Application).where(Application.id == f["app"])
                               .values(status="applied", applied_date=date(2026, 11, 30)))
            finisher = threading.Thread(target=lambda: result.append(
                service.finish(lambda: Session(engine), started.draft.id, output=output)))
            finisher.start()
            finisher.join(timeout=1.0)
            assert finisher.is_alive() and result == []  # waiting for the application lock
            submission.commit()
        finisher.join(timeout=10)
        assert result == ["failed"]
        with Session(engine) as s:
            draft = s.get(DocumentDraft, started.draft.id)
            assert (draft.error_type, draft.generated) == ("application_submitted", None)
    finally:
        _cleanup(engine, f)


def test_no_database_connection_is_held_during_inference(engine: Engine) -> None:
    f = _fixture(engine)
    seen: list[int] = []

    class Watching(ScriptedProvider):
        def complete(self, *args: Any, **kwargs: Any) -> ModelReply:
            seen.append(engine.pool.checkedout())
            return super().complete(*args, **kwargs)

    try:
        started = _start(engine, f["app"], uuid.uuid4())
        service.run(lambda: Session(engine), SETTINGS, started.draft.id, CHEAP.id, started.evidence, started.job,
                    catalog=FakeCatalog(), provider=Watching([reply({**GOOD, "experience": [
                        {"ref": "X1", "bullets": [{"text": "Built FastAPI REST APIs", "facts": ["X1.3"]}]}],
                        "education": []})]))
        assert seen == [0]
        with Session(engine) as s:
            assert s.get(DocumentDraft, started.draft.id).status == "ready"
    finally:
        _cleanup(engine, f)


def test_evidence_round_trips_exactly() -> None:
    from app.agent.resume_facts import evidence_from_json, evidence_to_json
    ev = build_evidence(ApplicantSnapshot.model_validate(SNAPSHOT))
    assert evidence_from_json(json.loads(json.dumps(evidence_to_json(ev)))) == ev
    assert "jordan" not in json.dumps(evidence_to_json(ev)).lower()
