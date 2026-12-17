"""The AI résumé assistant (Stages 3-4): background preparation (questions at most once, then generation), memory of
what the applicant says (checked, auto-saved or confirmed, undoable, outliving the application), conversational
revisions saved as new drafts, restoring an earlier revision, and queue recovery. Fictional data only."""

import json
import uuid
from typing import Any, Callable

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.assistant_chat import Fact
from app.agent.provider import ModelReply, ScriptedProvider
from app.agent.resume_facts import evidence_from_json
from app.agent.resume_revision import remap
from app.models import DocumentDraft, ProfileStatement, ResumePreparation
from app.services import conversation_memory, profile_evidence, resume_preparation
from tests.test_ai_usage import CHEAP, SETTINGS, FakeCatalog, factory  # noqa: F401 (fixture)
from tests.test_applicant_info import PROFILE, fill_profile, new_draft, ok
from tests.test_conversations import answer, send, url
from tests.test_document_drafts import model, reply  # noqa: F401 (fixture)

V5 = {"summary": [], "experience": [{"ref": "X1", "bullets": [{"text": "Maintained Python APIs", "facts": ["X1.1"]}]},
                                    {"ref": "X2", "bullets": [{"text": "Maintained APIs", "facts": ["X2.1"]}]}],
      "projects": [], "skill_groups": [{"category": "Languages", "skills": ["Python"]}], "education": ["E1"],
      "omitted": [], "gaps": []}


def questions(*qs: str) -> ModelReply:
    return reply({"questions": list(qs)})


def prep_url(app_id: str) -> str:
    return f"/api/applications/{app_id}/resume-preparation"


def work(factory: Callable[[], Session], provider: ScriptedProvider) -> bool:  # noqa: F811
    return resume_preparation.run_next(factory, SETTINGS, provider=provider, catalog=FakeCatalog())


def learned(client: TestClient, app_id: str) -> list[dict]:
    return ok(client.get(url(app_id)))["learned"]


def test_consultation_asks_together_converses_and_generates_one_resume_only_when_asked(
        client: TestClient, db_session: Session, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    fill_profile(client)
    app_id = new_draft(client, "Example Robotics")
    assert ok(client.get(prep_url(app_id)))["status"] == "not_started"
    first = ok(client.post(prep_url(app_id), json={"model": CHEAP.id}), 202)
    assert first["status"] == "queued"
    assert ok(client.post(prep_url(app_id), json={"model": CHEAP.id}), 202)["status"] == "queued"  # no duplicate
    provider = model(questions("At Fictional Analytics, how many APIs did you maintain?", "Which team?", "Third?", "Fourth?"),
                     answer("Thanks. Which client was that for?"), answer("Great, I have what I need.", ready=True),
                     reply(V5))
    assert work(factory, provider)
    conversation = ok(client.get(url(app_id)))
    assert conversation["preparation"]["status"] == "needs_attention"  # consulting
    note = conversation["messages"][-1]["content"]
    assert "how many APIs" in note and "Third?" in note and "Fourth?" not in note  # up to three, asked together
    # Several messages: knowledge is gathered, nothing is written in between.
    ok(send(client, app_id, "I maintained 12 APIs at Fictional Analytics."))
    assert ok(client.get(prep_url(app_id)))["status"] == "needs_attention" and not work(factory, provider)
    ok(send(client, app_id, "For the logistics client."))
    assert ok(client.get(prep_url(app_id)))["status"] == "ready_to_generate" and not work(factory, provider)
    assert db_session.scalar(select(DocumentDraft).where(DocumentDraft.application_id == uuid.UUID(app_id))) is None
    # Generate: one initial résumé.
    assert ok(client.post(prep_url(app_id), json={"model": CHEAP.id, "task": "generate"}), 202)["status"] == "queued"
    assert work(factory, provider) and not work(factory, provider)
    done = ok(client.get(prep_url(app_id)))
    assert done["status"] == "ready" and done["draft_id"]
    draft = db_session.get(DocumentDraft, uuid.UUID(done["draft_id"]))
    assert draft.status == "ready" and draft.prompt_version == "resume-draft-v10"
    assert draft.verification["page"] == {"pages": 1, "attempted": False, "corrected": False, "fits": True}
    assert len(provider.calls) == 4  # one question call, two replies, one generation


def test_preparation_generates_at_once_without_questions_and_skip_writes_now(
        client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    fill_profile(client)
    app_id = new_draft(client, "Example Robotics")
    provider = model(questions(), reply(V5))
    ok(client.post(prep_url(app_id), json={"model": CHEAP.id}), 202)
    work(factory, provider)
    assert ok(client.get(prep_url(app_id)))["status"] == "ready"
    other = new_draft(client, "Other Robotics")
    provider = model(questions("How large was the team?"), reply(V5))
    ok(client.post(prep_url(other), json={"model": CHEAP.id}), 202)
    work(factory, provider)
    assert ok(client.post(prep_url(other), json={"model": CHEAP.id, "task": "generate"}), 202)["status"] == "queued"
    work(factory, provider)
    assert ok(client.get(prep_url(other)))["status"] == "ready" and len(provider.calls) == 2


def test_failures_are_reported_and_retry_works(client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    fill_profile(client)
    app_id = new_draft(client, "Example Robotics")
    # An unreadable answer is tried once more automatically; two in a row fail the run.
    provider = model(questions(), reply("not json"), reply("not json"), reply("not json"), reply(V5))
    ok(client.post(prep_url(app_id), json={"model": CHEAP.id}), 202)
    work(factory, provider)
    failed = ok(client.get(prep_url(app_id)))
    assert failed["status"] == "failed" and failed["error"]
    ok(client.post(prep_url(app_id), json={"model": CHEAP.id, "task": "generate"}), 202)
    work(factory, provider)  # Retry: one more unreadable answer, then the automatic second attempt succeeds
    assert ok(client.get(prep_url(app_id)))["status"] == "ready"
    drafts = ok(client.get(f"/api/applications/{app_id}/document-drafts"))
    assert sorted(d["status"] for d in drafts) == ["failed", "failed", "failed", "ready"]


def test_interrupted_work_is_queued_again(client: TestClient, db_session: Session, factory: Callable[[], Session]) -> None:  # noqa: F811
    fill_profile(client)
    app_id = new_draft(client, "Example Robotics")
    db_session.add(ResumePreparation(application_id=uuid.UUID(app_id), status="preparing", task="generate",
                                     model_id=CHEAP.id, runner="another-process", attempts=1))
    db_session.flush()
    claimed = resume_preparation.claim(factory)
    assert claimed is not None and claimed.application_id == uuid.UUID(app_id)


def test_refusals(client: TestClient, model: Any) -> None:  # noqa: F811
    fill_profile(client)
    app_id = new_draft(client, "Example Robotics")
    model()
    assert client.post(prep_url(app_id), json={"model": "openrouter:not/allowed"}).status_code == 422
    assert client.post(prep_url(str(uuid.uuid4())), json={"model": CHEAP.id}).status_code == 404


def fact(text: str, about: str = "X1", nature: str = "experience", corrects: str | None = None,
         client_or_context: str | None = None) -> dict:
    return {"text": text, "about": about, "client_or_context": client_or_context, "nature": nature, "corrects": corrects,
            "technologies": []}


def test_clear_facts_are_saved_to_my_profile_and_can_be_undone(
        client: TestClient, db_session: Session, model: Any) -> None:  # noqa: F811
    fill_profile(client)
    app_id = new_draft(client, "Example Robotics")
    model(answer("Noted.", remember=[fact("Migrated 3 services to Kubernetes"),
                                     fact("Reduced costs by 40%"),  # a number the applicant didn't say: dropped
                                     fact("Maintained APIs")]))  # already known: dropped
    ok(send(client, app_id, "At Fictional Analytics I migrated 3 services to Kubernetes."))
    [item] = learned(client, app_id)
    assert item["status"] == "accepted" and item["auto"] and item["payload"]["text"] == "Migrated 3 services to Kubernetes"
    statement = db_session.scalar(select(ProfileStatement).where(ProfileStatement.source == "conversation"))
    assert statement.status == "active" and statement.source_detail["quote"].startswith("At Fictional Analytics")
    experience = ok(client.get(PROFILE))["experience"]
    assert "Migrated 3 services to Kubernetes" in experience[0]["description"]
    # Available to every application at once, and it outlives this one.
    assert any(f.text == "Migrated 3 services to Kubernetes" for f in profile_evidence.current_evidence(db_session).facts.values())
    undone = ok(client.post(url(app_id, f"/learned/{item['id']}/undo")))["learned"][0]
    assert undone["status"] == "undone"
    db_session.refresh(statement)
    assert statement.status == "retracted"
    assert client.post(url(app_id, f"/learned/{item['id']}/undo")).status_code == 409


def test_corrections_and_uncertain_facts_wait_for_confirmation(
        client: TestClient, db_session: Session, model: Any) -> None:  # noqa: F811
    fill_profile(client)
    app_id = new_draft(client, "Example Robotics")
    model(answer("Should I update that?", remember=[fact("Maintained REST APIs in Python", corrects="S1")]),
          answer("OK.", remember=[fact("Built a Kafka consumer", nature="experience")]))
    ok(send(client, app_id, "Actually at Fictional Analytics I maintained REST APIs in Python."))
    [correction] = learned(client, app_id)
    assert correction["status"] == "pending" and "Maintained APIs" in correction["reason"]
    ok(client.post(url(app_id, f"/learned/{correction['id']}/confirm")))
    texts = [s.text for s in db_session.scalars(select(ProfileStatement).where(ProfileStatement.status == "active"))]
    assert "Maintained REST APIs in Python" in texts and texts.count("Maintained APIs") == 1  # only the other job's
    ok(client.post(url(app_id, f"/learned/{correction['id']}/undo")))
    texts = [s.text for s in db_session.scalars(select(ProfileStatement).where(ProfileStatement.status == "active"))]
    assert texts.count("Maintained APIs") == 2 and "Maintained REST APIs in Python" not in texts
    ok(send(client, app_id, "I think I built a Kafka consumer at some point, not sure."))
    unsure = learned(client, app_id)[-1]
    assert unsure["status"] == "pending" and "unsure" in unsure["reason"]
    ok(client.post(url(app_id, f"/learned/{unsure['id']}/dismiss")))
    assert learned(client, app_id)[-1]["status"] == "dismissed"


def test_knowledge_survives_deleting_the_application(client: TestClient, db_session: Session, model: Any) -> None:  # noqa: F811
    fill_profile(client)
    app_id = new_draft(client, "Example Robotics")
    model(answer("Noted.", remember=[fact("Currently learning Rust", about="general", nature="learning")]))
    ok(send(client, app_id, "I'm currently learning Rust in the evenings."))
    assert client.delete(f"/api/applications/{app_id}").status_code == 204
    s = db_session.scalar(select(ProfileStatement).where(ProfileStatement.source == "conversation"))
    assert s.kind == "learning" and s.status == "active" and s.source_detail["nature"] == "learning"


def test_assess_rejects_assumptions_and_requirements() -> None:
    refs = {"X1": uuid.uuid4()}
    statements: list[dict] = []
    assert conversation_memory.assess(Fact(**fact("Led a team of 5")), "I worked on a team.", refs, statements) is None
    assert conversation_memory.assess(Fact(**fact("Expert in distributed systems")), "Do I need distributed systems?",
                                      refs, statements) is None
    ok_ = conversation_memory.assess(Fact(**fact("Wrote Terraform modules")), "I wrote Terraform modules there.", refs, statements)
    assert ok_ and ok_["auto"]
    hypothetical = conversation_memory.assess(Fact(**fact("Wrote Terraform modules")),
                                              "If I had wrote Terraform modules would that help?", refs, statements)
    assert hypothetical and not hypothetical["auto"]


def test_a_change_request_revises_the_resume_as_a_new_revision_and_earlier_ones_can_be_restored(
        client: TestClient, db_session: Session, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    fill_profile(client)
    app_id = new_draft(client, "Example Robotics")
    revised = {**V5, "experience": [{"ref": "X1", "bullets": [{"text": "Maintained and documented Python APIs",
                                                               "facts": ["X1.1"]}]}, V5["experience"][1]]}
    provider = model(questions(), reply(V5), answer("Updating it now.", resume_change="Mention documentation in the first bullet"),
                     reply(revised))
    ok(client.post(prep_url(app_id), json={"model": CHEAP.id}), 202)
    work(factory, provider)
    first = ok(client.get(prep_url(app_id)))["draft_id"]
    chat = ok(send(client, app_id, "Can you mention documentation in the first bullet?"))
    assert chat["preparation"]["status"] == "ready" and chat["preparation"]["pending_requests"] == 1  # pending only
    assert chat["preparation"]["requests"][0]["instruction"] == "Mention documentation in the first bullet"
    sent = json.loads(provider.calls[2][0]["content"].split("Context (JSON):\n", 1)[1])
    assert sent["current_resume"]["experience"][0]["groups"][0]["bullets"] == ["Maintained Python APIs"]
    assert not work(factory, provider)  # the conversation never starts a revision by itself
    assert ok(client.post(prep_url(app_id), json={"model": CHEAP.id, "task": "generate"}), 202)["task"] == "revise"
    work(factory, provider)
    second = ok(client.get(prep_url(app_id)))
    assert second["status"] == "ready" and second["draft_id"] != first
    draft = db_session.get(DocumentDraft, uuid.UUID(second["draft_id"]))
    assert draft.prompt_version == "resume-revise-v4" and str(draft.revision_of) == first
    assert draft.instruction == "Mention documentation in the first bullet"
    revision_input = json.loads(provider.calls[3][1]["content"])
    # The writer gets the applicant's exact words (and the assistant's checklist).
    assert revision_input["requests"] == [{"verbatim": "Can you mention documentation in the first bullet?", "checklist": []}]
    assert revision_input["current_resume"]["experience"][0]["bullets"][0]["text"] == "Maintained Python APIs"
    assert "The updated résumé is ready" in ok(client.get(url(app_id)))["messages"][-1]["content"]
    preview = client.get(f"/api/applications/{app_id}/document-drafts/{second['draft_id']}/preview")
    assert preview.status_code == 200  # rendered with the compact renderer like v7
    restored = ok(client.post(prep_url(app_id) + "/restore", json={"draft_id": first}))
    assert restored["draft_id"] == first and restored["status"] == "ready"
    assert client.post(prep_url(app_id) + "/restore", json={"draft_id": str(uuid.uuid4())}).status_code == 404


def test_remap_carries_a_resume_onto_newer_evidence(client: TestClient, db_session: Session, model: Any) -> None:  # noqa: F811
    fill_profile(client)
    old = profile_evidence.current_evidence(db_session)
    first_job = ok(client.get(PROFILE))["experience"][0]
    ok(client.patch(f"{PROFILE}/experience/{first_job['id']}",
                    json={"description": "- Wrote the onboarding guide\n- Maintained APIs"}))
    db_session.expire_all()
    new = profile_evidence.current_evidence(db_session)
    mapped = remap(evidence_from_json(json.loads(json.dumps(__import__("app.agent.resume_facts", fromlist=["x"])
                                                            .evidence_to_json(old)))), new, V5)
    x1 = next(f for f in new.facts.values() if f.text == "Maintained APIs" and new.record(f.record).ref == "X1")
    assert mapped["experience"][0]["bullets"][0]["facts"] == [x1.id] and x1.id == "X1.2"


def test_a_directly_generated_draft_reads_as_the_ready_resume(client: TestClient, model: Any) -> None:  # noqa: F811
    from tests.test_document_drafts import post, url as drafts_url
    fill_profile(client)
    app_id = new_draft(client, "Example Robotics")
    model(reply(V5))
    draft = ok(post(client, app_id), 202)
    assert ok(client.get(drafts_url(app_id, f"/{draft['id']}")))["status"] == "ready"
    shown = ok(client.get(prep_url(app_id)))
    assert shown["status"] == "ready" and shown["draft_id"] == draft["id"]
    assert [p["application_id"] for p in ok(client.get("/api/resume-preparations"))] == [app_id]
    assert ok(client.get(url(app_id)))["preparation"]["draft_id"] == draft["id"]


def test_marking_a_prepared_application_applied_keeps_everything(
        client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    """Mark as applied = the existing confirmed submission: the same record becomes Applied, nothing is lost."""
    fill_profile(client)
    app_id = new_draft(client, "Example Robotics")
    provider = model(answer("Glad to help."), questions(), reply(V5))
    ok(send(client, app_id, "Please focus on my API work."))
    ok(client.post(prep_url(app_id), json={"model": CHEAP.id}), 202)
    work(factory, provider)
    before = (ok(client.get(url(app_id)))["messages"], ok(client.get(prep_url(app_id))),
              ok(client.get(f"/api/applications/{app_id}/document-drafts")))
    job_id = ok(client.get(f"/api/applications/{app_id}"))["job_id"]

    marked = ok(client.post("/api/applications", json={"job_id": job_id, "submission_confirmed": True,
                                                       "applied_date": "2026-12-10"}), 201)
    assert marked["id"] == app_id and marked["status"] == "applied" and marked["applied_date"] == "2026-12-10"
    assert ok(client.get(url(app_id)))["messages"] == before[0]
    assert ok(client.get(prep_url(app_id)))["draft_id"] == before[1]["draft_id"]
    drafts = ok(client.get(f"/api/applications/{app_id}/document-drafts"))
    assert [d["id"] for d in drafts] == [d["id"] for d in before[2]]
    # No second record, and the counts see it as applied.
    again = client.post("/api/applications", json={"job_id": job_id, "submission_confirmed": True, "applied_date": "2026-12-10"})
    assert again.status_code == 409
    assert [a["id"] for a in ok(client.get("/api/applications"))] == [app_id]
    assert ok(client.get("/api/applications", params={"status": "preparing"})) == []
