"""Stage 2D.4B: explicit, immutable approval of one exact resume draft revision. Fictional applicants and jobs, scripted
model replies, the test database only; approving never calls a model."""

import copy
import uuid
from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.agent.resume_draft import ResumeDraftOutput
from app.models import AgentRun, Application, ApplicationDocumentSelection, Document, DocumentDraft, DocumentDraftApproval
from app.services import document_drafts as service
from tests.test_applicant_info import new_draft, ok
from tests.test_document_drafts import GOOD, _cleanup, _fixture, _parallel, _start, generated, model, reply, url  # noqa: F401
from tests.test_document_drafts import app_id  # noqa: F401 (fixture)
from tests.test_resume_generation import GOOD as SNAPSHOT_GOOD  # a valid output for the race fixtures' snapshot


@pytest.fixture(autouse=True)
def _v4_drafts(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests cover v4 drafts (the generation default until Stage 2D.5G) with v4-shaped scripted output."""
    monkeypatch.setattr(service, "PROMPT_VERSION", "resume-draft-v4")



def approve(client: TestClient, app: str, draft: dict, version: int | None = None, ack: bool = False) -> Any:
    return client.post(url(app, f"/{draft['id']}/approve"),
                       json={"version": draft["version"] if version is None else version, "acknowledge_warnings": ack})


def edit(client: TestClient, app: str, draft: dict, text_: str) -> dict:
    content = copy.deepcopy(draft["content"])
    content["experience"][0]["bullets"][0]["text"] = text_
    return ok(client.patch(url(app, f"/{draft['id']}"), json={"version": draft["version"], "content": content}))


def approval_rows(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(DocumentDraftApproval))


def test_approval_freezes_the_exact_reviewed_revision(client: TestClient, db_session: Session, app_id: str,
                                                      model: Any) -> None:  # noqa: F811
    draft = generated(client, app_id, reply(), model=model)
    runs, docs, selections = (db_session.scalar(select(func.count()).select_from(t))
                              for t in (AgentRun, Document, ApplicationDocumentSelection))
    provider = model()  # any model call from here on would show up here
    approval = ok(approve(client, app_id, draft), 201)
    assert (approval["draft_id"], approval["draft_version"], approval["application_id"]) == (draft["id"], 1, app_id)
    assert approval["content"] == draft["content"] and approval["evidence"] == draft["evidence"]
    assert (approval["model_id"], approval["prompt_version"], approval["snapshot_version"]) == (
        draft["model_id"], draft["prompt_version"], draft["snapshot_version"])
    assert approval["resume"]["experience"][0]["name"] == "Fictional Analytics Co."  # under the recorded records
    assert approval["report"] == {"issues": []} and approval["warnings"] == 0 and not approval["warnings_acknowledged"]
    contact = approval["contact"]
    assert (contact["first_name"], contact["email"], contact["city"]) == ("Jordan", "jordan.sample@example.com", "Springfield")
    assert contact["links"] == [{"kind": "github", "label": None, "url": "https://github.com/jordan-sample-demo"}]
    assert "desired_compensation" not in contact and "street_address" not in contact  # header fields only
    assert approval["approved_at"]
    # Listed on the draft, readable by id, and nothing else changed: no model call, document or selection.
    again = ok(client.get(url(app_id, f"/{draft['id']}")))
    assert [(a["id"], a["draft_version"]) for a in again["approvals"]] == [(approval["id"], 1)]
    assert ok(client.get(url(app_id, f"/{draft['id']}/approvals/{approval['id']}"))) == approval
    assert provider.calls == []
    assert [db_session.scalar(select(func.count()).select_from(t)) for t in (AgentRun, Document, ApplicationDocumentSelection)] == [
        runs, docs, selections]


def test_repeating_an_approval_returns_the_same_one(client: TestClient, db_session: Session, app_id: str, model: Any) -> None:  # noqa: F811
    draft = generated(client, app_id, reply(), model=model)
    first = ok(approve(client, app_id, draft), 201)
    second = ok(approve(client, app_id, draft), 200)
    assert second == first and approval_rows(db_session) == 1


def test_later_edits_never_change_an_approval(client: TestClient, db_session: Session, app_id: str, model: Any) -> None:  # noqa: F811
    draft = generated(client, app_id, reply(), model=model)
    first = ok(approve(client, app_id, draft), 201)
    edited = edit(client, app_id, draft, "Maintained and documented Python APIs")
    assert ok(client.get(url(app_id, f"/{draft['id']}/approvals/{first['id']}")))["content"] == draft["content"]
    second = ok(approve(client, app_id, edited), 201)
    assert second["draft_version"] == 2 and second["content"]["experience"][0]["bullets"][0]["text"] == (
        "Maintained and documented Python APIs")
    listed = ok(client.get(url(app_id, f"/{draft['id']}")))["approvals"]
    assert [a["draft_version"] for a in listed] == [2, 1]
    with pytest.raises(DBAPIError, match="immutable"):  # the database refuses any change to an approval
        with db_session.begin_nested():
            db_session.execute(update(DocumentDraftApproval).where(DocumentDraftApproval.id == uuid.UUID(first["id"]))
                               .values(content={"summary": []}))


# In these API tests every session shares one rolled-back connection, so a refused request (which rolls back) also
# undoes the background step that made the draft ready: each refusal is the last request of its test.


def test_only_the_current_revision_can_be_approved(client: TestClient, db_session: Session, app_id: str, model: Any) -> None:  # noqa: F811
    draft = generated(client, app_id, reply(), model=model)
    edit(client, app_id, draft, "Maintained and documented Python APIs")  # version 2 now
    stale = approve(client, app_id, draft, version=1)  # what the user reviewed is no longer current
    assert stale.status_code == 409 and "changed after you reviewed it" in stale.json()["detail"]
    assert approval_rows(db_session) == 0


def test_a_revision_that_does_not_exist_yet_is_refused(client: TestClient, db_session: Session, app_id: str, model: Any) -> None:  # noqa: F811
    draft = generated(client, app_id, reply(), model=model)
    assert approve(client, app_id, draft, version=2).status_code == 409 and approval_rows(db_session) == 0


def test_findings_are_advisory_and_recorded_with_the_approval(client: TestClient, db_session: Session, app_id: str,
                                                              model: Any) -> None:  # noqa: F811
    """The applicant is responsible for the résumé: an unsupported line is reported, never a barrier."""
    invented = copy.deepcopy(GOOD)
    invented["experience"][0]["bullets"][0]["text"] = "Maintained Python APIs for 40 teams"
    draft = generated(client, app_id, reply(invented), model=model)
    approval = ok(approve(client, app_id, draft), 201)
    assert approval_rows(db_session) == 1 and approval["warnings_acknowledged"] is True
    assert [i["code"] for i in approval["report"]["issues"] if i["severity"] == "blocking"] == ["unsupported_number"]


def test_a_draft_fixed_by_editing_can_be_approved(client: TestClient, app_id: str, model: Any) -> None:  # noqa: F811
    invented = copy.deepcopy(GOOD)
    invented["experience"][0]["bullets"][0]["text"] = "Maintained Python APIs for 40 teams"
    draft = generated(client, app_id, reply(invented), model=model)
    fixed = edit(client, app_id, draft, "Maintained Python APIs")  # the user removes the unsupported number
    assert fixed["blocking_issues"] == 0 and ok(approve(client, app_id, fixed), 201)["draft_version"] == 2


ONE_JOB = {**GOOD, "experience": GOOD["experience"][:1]}  # the second job left out: a warning


def test_warnings_need_no_separate_acknowledgement(client: TestClient, db_session: Session, app_id: str, model: Any) -> None:  # noqa: F811
    draft = generated(client, app_id, reply(ONE_JOB), model=model)
    approval = ok(approve(client, app_id, draft), 201)
    assert (approval["warnings"], approval["warnings_acknowledged"], approval_rows(db_session)) == (1, True, 1)


def test_acknowledged_warnings_are_recorded_with_the_approval(client: TestClient, app_id: str, model: Any) -> None:  # noqa: F811
    draft = generated(client, app_id, reply(ONE_JOB), model=model)
    approval = ok(approve(client, app_id, draft, ack=True), 201)
    assert (approval["warnings"], approval["warnings_acknowledged"]) == (1, True)
    assert approval["report"]["issues"][0]["code"] == "experience_omitted"


def test_a_failed_draft_cannot_be_approved(client: TestClient, db_session: Session, app_id: str, model: Any) -> None:  # noqa: F811
    failed = generated(client, app_id, reply("{not json"), model=model)
    assert failed["status"] == "failed"
    assert approve(client, app_id, failed).status_code == 409 and approval_rows(db_session) == 0


def test_a_discarded_draft_cannot_be_approved(client: TestClient, db_session: Session, app_id: str, model: Any) -> None:  # noqa: F811
    ready = generated(client, app_id, reply(), model=model)
    discarded = ok(client.post(url(app_id, f"/{ready['id']}/discard")))
    refused = approve(client, app_id, discarded)
    assert refused.status_code == 409 and "Only a ready draft" in refused.json()["detail"] and approval_rows(db_session) == 0


def test_submitted_applications_cannot_be_approved(client: TestClient, db_session: Session, app_id: str, model: Any) -> None:  # noqa: F811
    draft = generated(client, app_id, reply(), model=model)
    db_session.execute(update(Application).where(Application.id == uuid.UUID(app_id))
                       .values(status="applied", applied_date=func.current_date()))
    refused = approve(client, app_id, draft)
    assert refused.status_code == 409 and "submitted" in refused.json()["detail"] and approval_rows(db_session) == 0


def test_approvals_are_scoped_to_their_application(client: TestClient, db_session: Session, app_id: str, model: Any) -> None:  # noqa: F811
    draft = generated(client, app_id, reply(), model=model)
    other = new_draft(client, "Another Fictional Co")
    assert approve(client, other, draft).status_code == 404  # another application's draft
    approval = ok(approve(client, app_id, draft), 201)
    assert client.get(url(other, f"/{draft['id']}/approvals/{approval['id']}")).status_code == 404
    assert client.get(url(app_id, f"/{uuid.uuid4()}/approvals/{approval['id']}")).status_code == 404
    assert client.get(url(app_id, f"/{draft['id']}/approvals/{uuid.uuid4()}")).status_code == 404
    assert client.post(url(app_id, f"/{draft['id']}/approve"), json={"version": 1, "extra": True}).status_code == 422


def test_approving_needs_the_csrf_header(client: TestClient, app_id: str, model: Any) -> None:  # noqa: F811
    draft = generated(client, app_id, reply(), model=model)
    refused = client.post(url(app_id, f"/{draft['id']}/approve"), json={"version": 1}, headers={"X-CareerOps-Request": ""})
    assert refused.status_code == 403


# --- Separate connections: an edit and an approval racing, and duplicate approvals ---


def _ready(engine: Engine) -> tuple[dict[str, Any], uuid.UUID]:
    f = _fixture(engine)
    started = _start(engine, f["app"], uuid.uuid4())
    service.finish(lambda: Session(engine), started.draft.id, output=ResumeDraftOutput.model_validate(SNAPSHOT_GOOD))
    return f, started.draft.id


def test_an_edit_racing_an_approval_never_approves_other_content(engine: Engine) -> None:
    f, draft_id = _ready(engine)
    changed = copy.deepcopy(SNAPSHOT_GOOD)
    changed["experience"][0]["bullets"][0]["text"] = "Moved nightly batch jobs to a task queue, cutting runtime by 40%"
    edited = ResumeDraftOutput.model_validate(changed)

    def act(i: int) -> Any:
        with Session(engine, expire_on_commit=False) as s:
            return (service.edit(s, f["app"], draft_id, 1, edited) if i == 0
                    else service.approve(s, f["app"], draft_id, 1, acknowledge_warnings=True))
    try:
        edit_result, approve_result = _parallel(2, act)
        assert isinstance(edit_result, DocumentDraft)  # the edit always lands (version 1 -> 2)
        with Session(engine) as s:
            rows = list(s.scalars(select(DocumentDraftApproval).where(DocumentDraftApproval.draft_id == draft_id)))
        if isinstance(approve_result, service.Approved):  # it went first: it froze version 1 exactly as reviewed
            assert [(r.draft_version, r.content) for r in rows] == [(1, ResumeDraftOutput.model_validate(SNAPSHOT_GOOD).model_dump(mode="json"))]
        else:  # the edit went first: the reviewed revision is gone, so nothing is approved
            assert isinstance(approve_result, service.DraftConflictError) and rows == []
    finally:
        _cleanup(engine, f)


def test_simultaneous_approvals_create_one(engine: Engine) -> None:
    f, draft_id = _ready(engine)

    def act(i: int) -> Any:
        with Session(engine, expire_on_commit=False) as s:
            return service.approve(s, f["app"], draft_id, 1, acknowledge_warnings=True)
    try:
        results = _parallel(4, act)
        assert all(isinstance(r, service.Approved) for r in results), results
        assert sum(r.created for r in results) == 1 and len({r.approval.id for r in results}) == 1
    finally:
        _cleanup(engine, f)


def test_deleting_a_preparing_draft_application_removes_its_approvals(engine: Engine) -> None:
    f, draft_id = _ready(engine)
    with Session(engine, expire_on_commit=False) as s:
        service.approve(s, f["app"], draft_id, 1, acknowledge_warnings=True)
    _cleanup(engine, f)  # deletes the application: drafts and approvals go with it (no orphan, no trigger refusal)
    with Session(engine) as s:
        assert s.scalar(select(func.count()).select_from(DocumentDraftApproval)
                        .where(DocumentDraftApproval.draft_id == draft_id)) == 0
        assert s.execute(text("SELECT 1")).scalar() == 1
