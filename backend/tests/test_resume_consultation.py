"""Résumé consultation, pending changes, one-page enforcement and the bounded writer budget (the acceptance scenarios
of the consultation stage). Scripted models and a fictional profile only: nothing reaches a real model."""

import json
import uuid
from dataclasses import replace
from typing import Any, Callable

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agent.provider import ProviderError
from app.config import get_generation_settings
from app.main import app
from app.models import AgentRun, DocumentDraft, ProfileStatement, ResumePreparation
from app.services import resume_preparation
from tests.test_ai_usage import CHEAP, LOCAL, SETTINGS, FakeCatalog, factory  # noqa: F401 (fixture)
from tests.test_applicant_info import ok
from tests.test_conversations import answer, send, url
from tests.test_document_drafts import model, reply  # noqa: F401 (fixture)
from tests.test_resume_assistant import prep_url, questions, work
from tests.test_resume_v8 import FIRST, b, change, ready


def drafts(session: Session, app_id: str) -> list[DocumentDraft]:
    session.expire_all()
    return list(session.scalars(select(DocumentDraft).where(DocumentDraft.application_id == uuid.UUID(app_id))))


def writer_calls(provider: Any) -> int:
    return sum(1 for m in provider.calls if "resume writer" in m[0]["content"] and "hiring manager" in m[0]["content"])


# 1. Enough knowledge: written at once, no questions.
def test_enough_knowledge_writes_the_resume_at_once(client: TestClient, db_session: Session,
                                                    factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    app_id, provider = ready(client, factory, model)
    assert ok(client.get(prep_url(app_id)))["status"] == "ready"
    assert len(drafts(db_session, app_id)) == 1 and len(provider.calls) == 2  # the (empty) question check, one résumé


# 4. New experience after a résumé exists: remembered, nothing regenerated.
def test_new_experience_updates_knowledge_without_a_new_resume(client: TestClient, db_session: Session,
                                                               factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    app_id, provider = ready(client, factory, model)
    provider._replies.append(answer("Good to know.", remember=[{
        "text": "Automated nightly regression reports with Python", "about": "X1", "client_or_context": None,
        "nature": "experience", "corrects": None}]))
    ok(send(client, app_id, "I also automated nightly regression reports with Python."))
    assert db_session.scalar(select(func.count()).select_from(ProfileStatement).where(
        ProfileStatement.text == "Automated nightly regression reports with Python")) == 1
    assert ok(client.get(prep_url(app_id)))["status"] == "ready" and not work(factory, provider)
    assert len(drafts(db_session, app_id)) == 1


# 5. Five changes discussed, then "apply them now": one revision with all five.
def test_five_changes_are_applied_together_when_asked(client: TestClient, db_session: Session,
                                                      factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    app_id, provider = ready(client, factory, model)
    asks = ["Shorten the summary.", "Lead with the Bank work.", "Drop Docker.", "Mention flows.", "Tighten the project."]
    for text in asks:
        provider._replies.append(answer("Added to the pending changes.", resume_change=text))
        ok(send(client, app_id, text))
        assert not work(factory, provider)  # nothing is written while they're discussed
    assert ok(client.get(prep_url(app_id)))["pending_requests"] == 5
    provider._replies += [answer("Updating it now.", write_now=True), reply(FIRST)]
    chat = ok(send(client, app_id, "Great, apply all of those now."))
    assert chat["preparation"]["status"] == "queued" and chat["preparation"]["task"] == "revise"
    before = writer_calls(provider)
    assert work(factory, provider) and not work(factory, provider)
    assert writer_calls(provider) - before == 1  # one revision for all five
    sent = json.loads(provider.calls[-1][1]["content"])
    assert [r["verbatim"] for r in sent["requests"]] == asks
    done = ok(client.get(prep_url(app_id)))
    assert done["status"] == "ready" and done["pending_requests"] == 0


# 6/7. Pending changes survive restarts and failures; a failed revision keeps the previous résumé.
def test_pending_changes_survive_restarts_and_failures_and_the_resume_is_kept(
        client: TestClient, db_session: Session, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    app_id, provider = ready(client, factory, model)
    current = ok(client.get(prep_url(app_id)))["draft_id"]
    with factory() as session:
        for text in ("Shorten the summary.", "Mention flows."):
            resume_preparation.request(session, SETTINGS, uuid.UUID(app_id), task="revise", model_id=CHEAP.id,
                                       change=change(text), start=False)
    ok(client.post(prep_url(app_id), json={"model": CHEAP.id, "task": "generate"}), 202)
    resume_preparation.claim(factory)  # a process that then disappears (restart)
    db_session.execute(ResumePreparation.__table__.update().values(runner="gone-process"))
    db_session.flush()
    provider._replies += [ProviderError("timeout", "slow", reason="timeout")]
    assert work(factory, provider)  # recovered and retried after the restart; the model call fails
    prep = ok(client.get(prep_url(app_id)))
    assert prep["status"] == "failed" and prep["draft_id"] == current  # the previous résumé stays
    assert [r["instruction"] for r in prep["requests"]] == ["Shorten the summary.", "Mention flows."]
    provider._replies.append(reply(FIRST))
    ok(client.post(prep_url(app_id), json={"model": CHEAP.id, "task": "generate"}), 202)
    assert work(factory, provider)
    done = ok(client.get(prep_url(app_id)))
    assert done["status"] == "ready" and done["draft_id"] != current and done["requests"] == []


# 8. A two-page result gets exactly one shortening attempt.
@pytest.mark.parametrize("pages, fits", [([2, 1], True), ([2, 2], False)])
def test_one_shortening_attempt_for_an_overflowing_resume(
        client: TestClient, db_session: Session, factory: Callable[[], Session], model: Any,  # noqa: F811
        monkeypatch: pytest.MonkeyPatch, pages: list[int], fits: bool) -> None:
    measured = iter([*pages, 9, 9])
    monkeypatch.setattr(resume_preparation, "_pages", lambda *_: next(measured))
    shorter = {**FIRST, "projects": [], "omitted": ["P1"]}
    app_id, provider = ready(client, factory, model, reply(shorter))
    assert writer_calls(provider) == 2  # the generation and one shortening attempt, never more
    assert json.loads(provider.calls[-1][1]["content"])["fit_to_page"] == {"pages": 2}
    prep = ok(client.get(prep_url(app_id)))
    kept = db_session.get(DocumentDraft, uuid.UUID(prep["draft_id"]))
    assert kept.verification["page"] == {"pages": 1 if fits else 2, "attempted": True, "corrected": fits, "fits": fits}
    assert sorted(d.status for d in drafts(db_session, app_id)) == ["discarded", "ready"]
    assert kept.revision_of is None  # the shortened initial résumé is still the initial résumé
    note = ok(client.get(url(app_id)))["messages"][-1]["content"]
    assert ("shortened it to fit" in note) if fits else ("one-page check failed" in note)


# 9. Manual edits: preview and page count, no model call.
def test_manual_edits_never_call_the_model(client: TestClient, db_session: Session,
                                           factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    app_id, provider = ready(client, factory, model)
    runs = db_session.scalar(select(func.count()).select_from(AgentRun))
    base = f"/api/applications/{app_id}/document-drafts/{ok(client.get(prep_url(app_id)))['draft_id']}"
    draft = ok(client.get(base))
    content = {**draft["content"], "summary": [b("Engineer who keeps test suites green.", "X1.5")]}
    ok(client.patch(base, json={"version": draft["version"], "content": content}))
    preview = client.get(f"{base}/preview")
    assert preview.status_code == 200 and preview.headers["X-Resume-Pages"] == "1"
    assert db_session.scalar(select(func.count()).select_from(AgentRun)) == runs and not work(factory, provider)


# 10. The assistant model consults and converses; the writer model writes.
def test_each_task_uses_its_configured_model(client: TestClient, db_session: Session,
                                             factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    tasks = replace(SETTINGS, writer_model=CHEAP.id, assistant_model=LOCAL.id)
    provider = model(questions("How many APIs?"), answer("Thanks, I have enough.", ready=True), reply(FIRST))
    app.dependency_overrides[get_generation_settings] = lambda: tasks
    from tests.test_resume_evidence_review import profile
    from tests.test_applicant_info import new_draft
    profile(client)
    app_id = new_draft(client, "Example Health")
    ok(client.post(prep_url(app_id), json={"model": CHEAP.id}), 202)  # the client's choice doesn't override tasks
    resume_preparation.run_next(factory, tasks, provider=provider, catalog=FakeCatalog())
    ok(send(client, app_id, "About twelve.", model_id=CHEAP.id))
    ok(client.post(prep_url(app_id), json={"model": LOCAL.id, "task": "generate"}), 202)
    resume_preparation.run_next(factory, tasks, provider=provider, catalog=FakeCatalog())
    used = {(r.kind, r.model) for r in db_session.scalars(select(AgentRun))}
    assert used == {("resume_questions", LOCAL.model), ("assistant_chat", LOCAL.model),
                    ("resume_generation", CHEAP.model)}


# 11. Retries are bounded: never more than MAX_WRITER_CALLS writer calls in one step, and nothing re-queues itself.
def test_retries_are_bounded(client: TestClient, db_session: Session, factory: Callable[[], Session], model: Any,  # noqa: F811
                             monkeypatch: pytest.MonkeyPatch) -> None:
    app_id, provider = ready(client, factory, model)
    # Unreadable twice: two attempts, then failed (the previous résumé stays).
    current = ok(client.get(prep_url(app_id)))["draft_id"]
    with factory() as session:
        resume_preparation.request(session, SETTINGS, uuid.UUID(app_id), task="revise", model_id=CHEAP.id,
                                   change=change("Shorten it."))
    provider._replies += [reply("not json"), reply("not json"), reply(FIRST)]
    before = writer_calls(provider)
    work(factory, provider)
    assert writer_calls(provider) - before == 2
    assert ok(client.get(prep_url(app_id)))["draft_id"] == current and not work(factory, provider)
    # Every corrective step at once (a failure, a missed change, an overflow): at most four calls.
    monkeypatch.setattr(resume_preparation, "_pages", lambda *_: 2)
    with factory() as session:
        resume_preparation.request(session, SETTINGS, uuid.UUID(app_id), task="revise", model_id=CHEAP.id,
                                   change=change("Take Jira out.", {"action": "remove", "where": "Example Telecom",
                                                                    "old": "Jira", "new": ""}))
    provider._replies[:] = [reply("not json"), reply(FIRST), reply(FIRST), reply(FIRST), reply(FIRST), reply(FIRST)]
    before = writer_calls(provider)
    work(factory, provider)
    assert writer_calls(provider) - before == resume_preparation.MAX_WRITER_CALLS == 4
    assert ok(client.get(prep_url(app_id)))["status"] == "ready" and not work(factory, provider)


# E. A change the revision didn't make stays pending (marked), the applied ones leave; page fitting keeps each applied
# change (a shorter version that trades one requested change for another is refused).
def test_unapplied_requests_stay_and_shortening_keeps_each_applied_change(
        client: TestClient, db_session: Session, factory: Callable[[], Session], model: Any,  # noqa: F811
        monkeypatch: pytest.MonkeyPatch) -> None:
    app_id, provider = ready(client, factory, model)
    flows = change("Mention flows.", {"action": "add", "where": "", "old": "", "new": "flows"})
    kafka = change("Add my Kafka streaming work.", {"action": "add", "where": "", "old": "",
                                                    "new": "Built Kafka streaming pipelines for claims"})
    with factory() as session:
        for c in (flows, kafka):
            resume_preparation.request(session, SETTINGS, uuid.UUID(app_id), task="revise", model_id=CHEAP.id,
                                       change=c, start=False)
        session.commit()
    measured = iter([2, 1, 9, 9])
    monkeypatch.setattr(resume_preparation, "_pages", lambda *_: next(measured))
    traded = {**FIRST, "experience": [{"ref": "X1", "bullets": [
        b("Resolved failures across 152 daily automated tests", "X1.5"),
        b("Built Kafka streaming pipelines for claims", "X1.5")]}]}  # shorter, but "flows" is gone
    provider._replies += [reply(FIRST), reply(FIRST), reply(traded)]  # revision, corrected attempt, shortening
    ok(client.post(prep_url(app_id), json={"model": CHEAP.id, "task": "generate"}), 202)
    assert work(factory, provider)
    prep = ok(client.get(prep_url(app_id)))
    kept = db_session.get(DocumentDraft, uuid.UUID(prep["draft_id"]))
    assert "flows" in json.dumps(kept.content)  # the shortened version lost an applied change: not used
    assert kept.verification["page"] == {"pages": 2, "attempted": True, "corrected": False, "fits": False}
    assert [(r["instruction"], r["unapplied"]) for r in prep["requests"]] == [("Add my Kafka streaming work.", True)]
    assert prep["status"] == "ready"  # nothing re-queued by itself
    assert "kept the request" in ok(client.get(url(app_id)))["messages"][-1]["content"]
