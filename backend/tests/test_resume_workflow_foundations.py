"""Phase 1A: a change request revises the résumé the workspace shows (also drafts made before preparations existed),
a restored revision stays the baseline, invalid drafts never become one, and nothing adds model calls or duplicates
work. Fictional records only; scripted models (no network)."""
import json
import uuid
from datetime import UTC, datetime
from typing import Any, Callable

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models import DocumentDraft, ResumePreparation
from app.services import document_drafts as drafts_service
from app.services import resume_preparation
from tests.test_ai_usage import CHEAP, factory  # noqa: F401 (fixture)
from tests.test_applicant_info import fill_profile, new_draft, ok
from tests.test_conversations import answer, send
from tests.test_document_drafts import GOOD, model, post, reply  # noqa: F401 (fixture)
from tests.test_resume_assistant import V5, prep_url, work

REVISED = {**V5, "experience": [{"ref": "X1", "bullets": [{"text": "Maintained and documented Python APIs",
                                                           "facts": ["X1.1"]}]}, V5["experience"][1]]}


def legacy_draft(client: TestClient, app_id: str) -> str:
    """A résumé generated directly (the older draft workflow): no preparation row names it."""
    draft = ok(post(client, app_id), 202)
    assert ok(client.get(f"/api/applications/{app_id}/document-drafts/{draft['id']}"))["status"] == "ready"
    return draft["id"]


def ask_change(client: TestClient, app_id: str, text: str = "Mention documentation in the first bullet") -> dict:
    return ok(send(client, app_id, f"Please {text.lower()}."))


def generate(client: TestClient, app_id: str) -> dict:
    return ok(client.post(prep_url(app_id), json={"model": CHEAP.id, "task": "generate"}), 202)


@pytest.fixture
def app_id(client: TestClient) -> str:
    fill_profile(client)  # fictional: two jobs with "- Maintained APIs", Python, one school
    return new_draft(client, "Example Robotics")


def test_a_legacy_resume_without_a_preparation_is_revised_not_regenerated(
        client: TestClient, db_session: Session, factory: Callable[[], Session], model: Any, app_id: str) -> None:  # noqa: F811
    provider = model(reply(V5), answer("Added to the pending changes.", resume_change="Mention documentation in the first bullet"),
                     reply(REVISED))
    legacy = legacy_draft(client, app_id)
    assert db_session.get(ResumePreparation, uuid.UUID(app_id)) is None  # drafts made before preparations existed: no preparation row

    chat = ask_change(client, app_id)
    # The pending change waits to revise the existing résumé (before: "ready to generate" a new one).
    prep = chat["preparation"]
    assert (prep["status"], prep["draft_id"], prep["pending_requests"]) == ("ready", legacy, 1)
    assert not work(factory, provider)  # recording a change never starts work

    assert generate(client, app_id)["task"] == "revise"
    calls = len(provider.calls)
    assert work(factory, provider)
    assert len(provider.calls) == calls + 1  # one writer call: no extra generation
    done = ok(client.get(prep_url(app_id)))
    draft = db_session.get(DocumentDraft, uuid.UUID(done["draft_id"]))
    assert draft.prompt_version == "resume-revise-v6" and str(draft.revision_of) == legacy
    sent = json.loads(provider.calls[-1][1]["content"])
    assert sent["current_resume"]["experience"][0]["bullets"][0]["text"] == "Maintained Python APIs"
    assert [r["verbatim"] for r in sent["requests"]] == ["Please mention documentation in the first bullet."]
    assert done["pending_requests"] == 0  # consumed once, after the revision succeeded
    assert draft.verification["writer_calls"] <= resume_preparation.MAX_WRITER_CALLS
    # Preview and download follow the same current draft.
    assert client.get(f"/api/applications/{app_id}/document-drafts/{done['draft_id']}/preview").status_code == 200
    assert not work(factory, provider)  # nothing re-queues itself


def test_a_restored_revision_stays_the_baseline(
        client: TestClient, db_session: Session, factory: Callable[[], Session], model: Any, app_id: str) -> None:  # noqa: F811
    provider = model(reply(V5), reply(V5), answer("Added.", resume_change="Mention documentation in the first bullet"),
                     reply(REVISED))
    older = legacy_draft(client, app_id)
    newer = legacy_draft(client, app_id)
    ok(client.post(prep_url(app_id) + "/restore", json={"draft_id": older}))
    assert ask_change(client, app_id)["preparation"]["draft_id"] == older  # never silently the newest
    generate(client, app_id)
    work(factory, provider)
    current = ok(client.get(prep_url(app_id)))["draft_id"]
    assert current not in (older, newer)
    assert str(db_session.get(DocumentDraft, uuid.UUID(current)).revision_of) == older


def test_without_a_resume_a_change_waits_for_the_first_generation(
        client: TestClient, db_session: Session, factory: Callable[[], Session], model: Any, app_id: str) -> None:  # noqa: F811
    provider = model(answer("Added.", resume_change="Mention documentation in the first bullet"), reply(V5))
    prep = ask_change(client, app_id)["preparation"]
    assert (prep["status"], prep["draft_id"]) == ("ready_to_generate", None)
    assert generate(client, app_id)["task"] == "generate"
    work(factory, provider)
    draft = db_session.get(DocumentDraft, uuid.UUID(ok(client.get(prep_url(app_id)))["draft_id"]))
    assert draft.revision_of is None and draft.prompt_version == "resume-draft-v12"
    assert [r["verbatim"] for r in json.loads(provider.calls[-1][1]["content"])["requests"]] == \
        ["Please mention documentation in the first bullet."]  # the waiting request went into the first résumé


def test_failed_other_applications_and_unrevisable_drafts_are_never_the_baseline(
        client: TestClient, db_session: Session, model: Any, app_id: str, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    other = new_draft(client, "Example Analytics")
    model(reply(V5), reply("not json"), answer("Added.", resume_change="Mention documentation"))
    legacy_draft(client, other)  # another application's résumé
    failed = ok(post(client, app_id), 202)["id"]
    assert db_session.get(DocumentDraft, uuid.UUID(failed)).status == "failed"
    assert ask_change(client, app_id)["preparation"]["draft_id"] is None

    # A text-only (v4) draft can't be read by the revision writer: it isn't adopted; the next step generates.
    third = new_draft(client, "Example Logistics")
    monkeypatch.setattr(drafts_service, "PROMPT_VERSION", "resume-draft-v4")
    model(reply(GOOD), answer("Added.", resume_change="Mention documentation"))
    legacy_draft(client, third)
    prep = ask_change(client, third)["preparation"]
    assert (prep["status"], prep["draft_id"]) == ("ready_to_generate", None)
    assert generate(client, third)["task"] == "generate"


def test_repeated_requests_queue_one_revision_and_never_duplicate_work(
        client: TestClient, db_session: Session, factory: Callable[[], Session], model: Any, app_id: str) -> None:  # noqa: F811
    provider = model(reply(V5), answer("Added.", resume_change="Mention documentation in the first bullet"), reply(REVISED))
    legacy = legacy_draft(client, app_id)
    ask_change(client, app_id)
    first, second = generate(client, app_id), generate(client, app_id)
    assert first["task"] == second["task"] == "revise" and second["status"] == "queued"
    assert len(ok(client.get(prep_url(app_id)))["requests"]) == 1  # the request isn't recorded twice
    calls = len(provider.calls)
    assert work(factory, provider) and not work(factory, provider)  # one claim, one revision
    assert len(provider.calls) == calls + 1
    revisions = [d for d in db_session.query(DocumentDraft).filter_by(application_id=uuid.UUID(app_id))
                 if d.revision_of is not None]
    assert len(revisions) == 1 and str(revisions[0].revision_of) == legacy


def test_adoption_never_replaces_a_valid_current_draft_or_a_running_one(
        client: TestClient, db_session: Session, model: Any, app_id: str) -> None:  # noqa: F811
    model(reply(V5), reply(V5), reply("not json"))
    older, newer = legacy_draft(client, app_id), legacy_draft(client, app_id)
    failed = ok(post(client, app_id), 202)["id"]
    prep = ResumePreparation(application_id=uuid.UUID(app_id), status="ready", task="generate", model_id=CHEAP.id,
                             questions_asked=True, draft_id=uuid.UUID(older), requests=[])
    db_session.add(prep)
    db_session.commit()
    resume_preparation.adopt_current(db_session, prep)
    assert str(prep.draft_id) == older  # still ready: kept (another ready draft exists)
    prep.draft_id = uuid.UUID(failed)  # names a draft that isn't ready: the résumé the workspace shows replaces it
    resume_preparation.adopt_current(db_session, prep)
    assert str(prep.draft_id) in (older, newer) and db_session.get(DocumentDraft, prep.draft_id).status == "ready"

    # While a worker runs, a request never changes the résumé it claimed (nor queues a second run).
    prep.status, prep.draft_id, prep.runner, prep.claimed_at = "preparing", None, resume_preparation.RUNNER, datetime.now(UTC)
    db_session.commit()
    running = generate(client, app_id)
    assert (running["status"], running["draft_id"]) == ("preparing", None)
