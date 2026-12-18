"""The "Generate new résumé" action (task "fresh"): a new résumé from the current My Profile and job with the latest writer and
renderer, never a revision of the current one; earlier drafts and history stay; a failure keeps the current résumé;
pending changes are applied to the new résumé (kept if it fails); repeated clicks queue one operation. Fictional records
only; scripted models (no network)."""
import json
import uuid
from typing import Any, Callable

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.agent import resume_versions
from app.models import DocumentDraft, ResumePreparation
from app.services import document_drafts as drafts_service
from app.services.resume_documents import renderer_for
from tests.test_ai_usage import CHEAP, factory  # noqa: F401 (fixture)
from tests.test_conversations import answer
from tests.test_applicant_info import PROFILE, fill_profile, new_draft, ok
from tests.test_document_drafts import model, reply  # noqa: F401 (fixture)
from tests.test_resume_assistant import V5, prep_url, work
from tests.test_resume_workflow_foundations import ask_change, legacy_draft

NEW_LINE = "Documented the billing service for new engineers"


def fresh(client: TestClient, app_id: str) -> dict:
    return ok(client.post(prep_url(app_id), json={"model": CHEAP.id, "task": "fresh"}), 202)


def sent(provider: Any) -> dict:
    return json.loads(provider.calls[-1][1]["content"])  # the writer's user message (context JSON)


def drafts(db: Session, app_id: str) -> dict[str, DocumentDraft]:
    db.expire_all()
    return {str(d.id): d for d in db.query(DocumentDraft).filter_by(application_id=uuid.UUID(app_id))}


@pytest.fixture
def app_id(client: TestClient) -> str:
    fill_profile(client)  # fictional: two jobs with "- Maintained APIs", Python, one school
    return new_draft(client, "Example Robotics")


@pytest.fixture
def historical(client: TestClient, app_id: str, monkeypatch: pytest.MonkeyPatch, model: Any) -> str:  # noqa: F811
    """A résumé written directly with an older writer (v5, renderer v2) before preparations existed."""
    model(reply(V5))
    monkeypatch.setattr(drafts_service, "PROMPT_VERSION", "resume-draft-v5")
    draft = legacy_draft(client, app_id)
    monkeypatch.setattr(drafts_service, "PROMPT_VERSION", resume_versions.PROMPT_VERSION)
    return draft


def update_profile(client: TestClient) -> None:
    job = ok(client.get(f"{PROFILE}/experience"))[0]
    ok(client.patch(f"{PROFILE}/experience/{job['id']}", json={"description": f"- Maintained APIs\n- {NEW_LINE}"}))


def test_fresh_generation_replaces_a_historical_resume_without_revising_it(
        client: TestClient, db_session: Session, factory: Callable[[], Session], model: Any, app_id: str,  # noqa: F811
        historical: str) -> None:
    provider = model(reply(V5))
    old_evidence = json.dumps(drafts(db_session, app_id)[historical].evidence)
    update_profile(client)

    queued = fresh(client, app_id)
    assert (queued["status"], queued["task"], queued["draft_id"]) == ("queued", "generate", historical)  # still shown
    calls = len(provider.calls)
    assert work(factory, provider) and not work(factory, provider)
    assert len(provider.calls) == calls + 1  # one writer call

    done = ok(client.get(prep_url(app_id)))
    rows = drafts(db_session, app_id)
    new = rows[done["draft_id"]]
    assert done["status"] == "ready" and done["draft_id"] != historical
    assert new.prompt_version == resume_versions.PROMPT_VERSION == "resume-draft-v12" and new.revision_of is None
    assert renderer_for(new.prompt_version).RENDERER_VERSION == "resume-render-v4"
    payload = sent(provider)
    assert "current_resume" not in payload and NEW_LINE in json.dumps(payload)  # the current My Profile, no baseline
    assert NEW_LINE in json.dumps(new.evidence) and NEW_LINE not in old_evidence
    old = rows[historical]  # kept as it was, still in the history
    assert (old.status, old.prompt_version, json.dumps(old.evidence)) == ("ready", "resume-draft-v5", old_evidence)
    listed = {d["id"] for d in ok(client.get(f"/api/applications/{app_id}/document-drafts"))}
    assert {historical, str(new.id)} <= listed
    assert ok(client.post(f"{prep_url(app_id)}/restore", json={"draft_id": historical}))["draft_id"] == historical


def test_fresh_generation_with_a_current_resume(
        client: TestClient, db_session: Session, factory: Callable[[], Session], model: Any, app_id: str) -> None:  # noqa: F811
    provider = model(reply(V5), reply(V5))
    ok(client.post(prep_url(app_id), json={"model": CHEAP.id}), 202)
    assert work(factory, provider)
    current = ok(client.get(prep_url(app_id)))["draft_id"]
    update_profile(client)

    assert fresh(client, app_id)["task"] == "generate"
    assert work(factory, provider)
    done = ok(client.get(prep_url(app_id)))
    rows = drafts(db_session, app_id)
    assert done["draft_id"] != current and rows[done["draft_id"]].revision_of is None
    assert rows[current].status == "ready" and "current_resume" not in sent(provider)
    assert NEW_LINE in json.dumps(sent(provider))


def test_a_failed_fresh_generation_keeps_the_current_resume_and_pending_changes(
        client: TestClient, db_session: Session, factory: Callable[[], Session], model: Any, app_id: str,  # noqa: F811
        historical: str) -> None:
    provider = model(answer("Added.", resume_change="Mention documentation in the first bullet"),
                     reply("not json"), reply("not json"))  # unreadable twice: the one extra write is used
    ask_change(client, app_id)
    assert fresh(client, app_id)["task"] == "generate"  # pending changes don't turn it into a revision
    assert work(factory, provider)
    prep = ok(client.get(prep_url(app_id)))
    assert (prep["status"], prep["draft_id"], prep["pending_requests"]) == ("failed", historical, 1)
    assert drafts(db_session, app_id)[historical].status == "ready"
    assert client.get(f"/api/applications/{app_id}/document-drafts/{historical}/preview").status_code == 200
    assert not work(factory, provider)  # no automatic retry


def test_pending_changes_are_applied_to_the_fresh_resume(
        client: TestClient, db_session: Session, factory: Callable[[], Session], model: Any, app_id: str,  # noqa: F811
        historical: str) -> None:
    provider = model(answer("Added.", resume_change="Mention documentation in the first bullet"), reply(V5))
    ask_change(client, app_id)
    assert fresh(client, app_id)["task"] == "generate"
    assert work(factory, provider)
    payload = sent(provider)
    assert [r["verbatim"] for r in payload["requests"]] == ["Please mention documentation in the first bullet."]
    assert "current_resume" not in payload
    done = ok(client.get(prep_url(app_id)))
    assert done["status"] == "ready" and done["pending_requests"] == 0  # applied, then consumed
    assert drafts(db_session, app_id)[done["draft_id"]].revision_of is None


def test_repeated_clicks_queue_one_fresh_generation_that_stays_fresh(
        client: TestClient, db_session: Session, factory: Callable[[], Session], model: Any, app_id: str,  # noqa: F811
        historical: str) -> None:
    provider = model(answer("Added.", resume_change="Mention documentation in the first bullet"), reply(V5))
    first, second = fresh(client, app_id), fresh(client, app_id)
    assert first["status"] == second["status"] == "queued" and second["task"] == "generate"
    ask_change(client, app_id)  # a change arriving while it waits joins it; it never becomes a revision
    assert ok(client.get(prep_url(app_id)))["task"] == "generate"
    assert ok(client.post(prep_url(app_id), json={"model": CHEAP.id, "task": "generate"}), 202)["task"] == "generate"
    calls = len(provider.calls)
    assert work(factory, provider) and not work(factory, provider)  # one claim, one writer call
    assert len(provider.calls) == calls + 1 and "current_resume" not in sent(provider)
    new = [d for d in drafts(db_session, app_id).values() if str(d.id) != historical]
    assert len(new) == 1 and new[0].revision_of is None
    prep = ok(client.get(prep_url(app_id)))
    assert prep["pending_requests"] == 0 and prep["draft_id"] == str(new[0].id)
    assert db_session.get(ResumePreparation, uuid.UUID(app_id)).provider_calls == 1  # within the operation's ceiling
