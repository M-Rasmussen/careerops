"""Phase 3: applicant knowledge and nonblocking preparation. Facts the applicant states are kept despite harmless
differences of representation ("two" / "2"), unsupported ones are still dropped, statements that are no longer true are
withdrawn through the existing statement history (and leave the evidence), application-only requests never change My
Profile, and saving knowledge never starts work. Fictional profile and scripted models only."""

import json
import uuid
from typing import Any, Callable

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agent import assistant_chat
from app.agent.assistant_chat import Fact
from app.models import AgentRun, ProfileStatement
from app.services import conversation_memory, profile_evidence, profile_statements
from app.services.applicant_profile import get_profile
from tests.test_ai_usage import CHEAP, factory  # noqa: F401 (fixture)
from tests.test_applicant_info import PROFILE, fill_profile, new_draft, ok
from tests.test_conversations import answer, send, url
from tests.test_document_drafts import model, reply  # noqa: F401 (fixture)
from tests.test_resume_assistant import V5, prep_url, work

OLD = "The application uses mandatory immutable approval of generated resume drafts"
KEPT = "Runs up to 2 concurrent preparation jobs with leases"


def fact(text: str, about: str = "X1", **kw: Any) -> Fact:
    return Fact.model_validate({"text": text, "about": about, "client_or_context": None, "nature": "experience",
                                "corrects": None, "technologies": [], **kw})


# --- Wording checks (pure) ---

def test_equivalent_numbers_and_formatting_keep_a_stated_fact() -> None:
    refs = {"X1": uuid.uuid4()}
    for message, text in (
            ("At Fictional Analytics I ran two concurrent jobs.", "Ran 2 concurrent jobs"),
            ("It retries three times, then fails.", "Retries 3 times, then fails"),
            ("We processed 1,200 claims a day.", "Processed 1200 claims a day"),
            ("I built the real-time dashboard.", "Built the real time dashboard"),
            ("I wrote the regression tests for the APIs.", "Wrote regression test for the API")):
        assert conversation_memory.assess(fact(text), message, refs, []) is not None, (message, text)


def test_unsupported_numbers_wording_postings_and_resume_wording_are_still_dropped() -> None:
    refs = {"X1": uuid.uuid4()}
    message = "I added three retries to the job runner."
    assert conversation_memory.assess(fact("Added 5 retries to the job runner"), message, refs, []) is None
    assert conversation_memory.assess(fact("Added 30 retries to the job runner"), message, refs, []) is None
    posting = "Designed distributed event-driven microservices on Kubernetes"  # the job's requirement, not theirs
    assert conversation_memory.assess(fact(posting), message, refs, []) is None
    resume_wording = "Architected resilient fault-tolerant orchestration improving platform reliability"  # AI wording
    assert conversation_memory.assess(fact(resume_wording), message, refs, []) is None


def test_the_same_fact_in_another_representation_is_not_saved_twice() -> None:
    record = uuid.uuid4()
    saved = [{"id": uuid.uuid4(), "text": "Implemented 3 retries for failed jobs", "context": None,
              "owner": {"source": "experience", "record_id": record}}]
    message = "I implemented three retries for failed jobs."
    assert conversation_memory.assess(fact("Implemented three retries for failed jobs"), message, {"X1": record},
                                      saved) is None


# --- End to end: retention, withdrawal, corrections ---

def _profile(client: TestClient) -> str:
    fill_profile(client)
    ok(client.post(f"{PROFILE}/projects", json={"name": "Example Tracker", "start_year": 2026,
                                                "description": f"- {OLD}\n- {KEPT}"}), 201)
    return new_draft(client, "Example Robotics")


def _ref(session: Session, text: str) -> str:
    statements = profile_statements.list_statements(session)
    target = next(s["id"] for s in statements if s["text"] == text)
    return next(k for k, v in assistant_chat.refs(get_profile(session), statements).items() if v == target)


def _status(session: Session, text: str) -> str:
    session.expire_all()
    return session.scalar(select(ProfileStatement.status).where(ProfileStatement.text == text)
                          .order_by(ProfileStatement.created_at.desc()))


def _evidence_texts(session: Session) -> list[str]:
    evidence = profile_evidence.current_evidence(session)
    return [f.text for r in (*evidence.experience, *evidence.projects) for f in r.facts]


def test_a_confirmed_fact_is_saved_for_every_application_and_starts_no_work(
        client: TestClient, db_session: Session, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    app_id = _profile(client)
    provider = model(answer("Good detail.", remember=[{
        "text": "Deployed releases to production 2 times a month", "about": "X1", "client_or_context": None,
        "nature": "experience", "corrects": None}]))
    ok(send(client, app_id, "At Fictional Analytics I deployed releases to production two times a month."))
    assert _status(db_session, "Deployed releases to production 2 times a month") == "active"
    assert "Deployed releases to production 2 times a month" in _evidence_texts(db_session)  # every application
    assert ok(client.get(prep_url(app_id)))["status"] == "not_started" and not work(factory, provider)
    assert db_session.scalar(select(func.count()).select_from(AgentRun)) == 1  # the chat reply only


def test_a_statement_that_is_no_longer_true_is_withdrawn_and_leaves_the_evidence(
        client: TestClient, db_session: Session, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    app_id = _profile(client)
    ref = _ref(db_session, OLD)
    provider = model(answer("Understood.", withdraw=[ref]), reply(V5), answer("Noted."))
    chat = ok(send(client, app_id, "The mandatory immutable approval step was removed from the application. Don't "
                                   "describe that as part of the current application."))
    [learned] = chat["learned"]
    assert learned["action"] == "correct" and learned["status"] == "accepted" and learned["payload"]["retract"]
    assert _status(db_session, OLD) == "retracted" and _status(db_session, KEPT) == "active"
    history = profile_statements.list_statements(db_session, history=True)
    assert [s["status"] for s in history if s["text"] == OLD] == ["retracted"]  # history kept, nothing deleted
    assert OLD not in _evidence_texts(db_session) and KEPT in _evidence_texts(db_session)
    assert OLD in profile_statements.withdrawn_texts(db_session)
    assert ok(client.get(prep_url(app_id)))["status"] == "not_started" and not work(factory, provider)  # nothing queued

    # The next résumé (any application) gets it only as withdrawn; the chat sees it as withdrawn too.
    other = new_draft(client, "Other Robotics")
    ok(client.post(prep_url(other), json={"model": CHEAP.id}), 202)
    assert work(factory, provider)
    sent = json.loads(provider.calls[-1][1]["content"])
    assert OLD in sent["withdrawn_statements"] and OLD not in json.dumps(sent["applicant_evidence"])
    ok(send(client, other, "Thanks."))
    assert '"withdrawn_statements": ["' + OLD in provider.calls[-1][0]["content"]

    # Undo brings it back (statement history, not a new copy).
    ok(client.post(url(app_id, f"/learned/{learned['id']}/undo")))
    assert _status(db_session, OLD) == "active" and OLD in _evidence_texts(db_session)


def test_a_request_about_one_resume_never_changes_my_profile(
        client: TestClient, db_session: Session, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    app_id = _profile(client)
    ref = _ref(db_session, OLD)
    # The model proposes a withdrawal, but the applicant never said it isn't true: dropped; the résumé change is kept.
    provider = model(answer("Sure.", withdraw=[ref], resume_change={"instruction": "Leave the approval step out", "checklist": [
        {"action": "remove", "where": "Example Tracker", "old": "approval", "new": "", "optional": False}]}))
    chat = ok(send(client, app_id, "Don't mention the approval step on this résumé, it's not relevant to this job."))
    assert chat["learned"] == [] and _status(db_session, OLD) == "active" and OLD in _evidence_texts(db_session)
    assert chat["preparation"]["pending_requests"] == 1 and not work(factory, provider)


def test_an_unclear_withdrawal_or_correction_waits_for_confirmation(
        client: TestClient, db_session: Session, model: Any) -> None:  # noqa: F811
    app_id = _profile(client)
    ref = _ref(db_session, OLD)
    model(answer("Got it.", withdraw=[ref]))
    chat = ok(send(client, app_id, "That part is outdated now."))  # says it isn't true, but doesn't name it
    [waiting] = chat["learned"]
    assert waiting["status"] == "pending" and "Should this be removed from My Profile" in waiting["reason"]
    assert _status(db_session, OLD) == "active"
    ok(client.post(url(app_id, f"/learned/{waiting['id']}/confirm")))  # the applicant confirms: then it's withdrawn
    assert _status(db_session, OLD) == "retracted"


def test_a_clear_correction_supersedes_and_a_conflicting_one_waits(
        client: TestClient, db_session: Session, model: Any) -> None:  # noqa: F811
    app_id = _profile(client)
    ref = _ref(db_session, KEPT)
    new = "Runs up to 3 concurrent preparation jobs with leases"
    model(answer("Thanks.", remember=[{"text": new, "about": "P1", "client_or_context": None, "nature": "project",
                                       "corrects": ref}]),
          answer("Thanks.", remember=[{"text": "Runs up to 4 concurrent jobs", "about": "P1", "client_or_context": None,
                                       "nature": "project", "corrects": None}]))
    chat = ok(send(client, app_id, "Correction: it no longer runs 2 concurrent preparation jobs with leases; it runs up "
                                   "to three concurrent preparation jobs with leases."))
    assert chat["learned"][0]["status"] == "accepted"
    assert _status(db_session, KEPT) == "superseded" and _status(db_session, new) == "active"
    assert new in _evidence_texts(db_session) and KEPT not in _evidence_texts(db_session)
    # A different number for something similar, without saying the saved one is wrong: waits (conflict).
    chat = ok(send(client, app_id, "It runs up to 4 concurrent jobs."))
    assert chat["learned"][-1]["status"] == "pending" and "differs from what's saved" in chat["learned"][-1]["reason"]
    assert _status(db_session, new) == "active"


def test_with_no_experience_at_all_preparation_fails_clearly_without_a_model_call(
        client: TestClient, db_session: Session, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    ok(client.patch(PROFILE, json={"first_name": "Sam", "last_name": "Example"}))
    app_id = new_draft(client, "Example Robotics")
    provider = model()
    ok(client.post(prep_url(app_id), json={"model": CHEAP.id}), 202)
    assert work(factory, provider)
    failed = ok(client.get(prep_url(app_id)))
    assert failed["status"] == "failed" and "My Profile" in failed["error"] and provider.calls == []


# --- When a correction or withdrawal may change My Profile without asking (pure) ---

def _st(text: str, owner: str, source: str = "projects", context: str | None = None) -> dict[str, Any]:
    return {"id": uuid.uuid4(), "text": text, "context": {"name": context} if context else None,
            "owner": {"source": source, "record_id": uuid.uuid5(uuid.NAMESPACE_URL, owner), "name": owner}}


def _withdraw(target: dict[str, Any], message: str, statements: list[dict[str, Any]]) -> dict[str, Any] | None:
    refs = {f"S{i}": s["id"] for i, s in enumerate(statements, 1)}
    ref = next(k for k, v in refs.items() if v == target["id"])
    return conversation_memory.assess_withdrawal(assistant_chat.Withdrawal(statement=ref), message, refs, statements)


def _correct(target: dict[str, Any], text: str, message: str, statements: list[dict[str, Any]]) -> dict[str, Any] | None:
    refs = {f"S{i}": s["id"] for i, s in enumerate(statements, 1)}
    refs["X1"] = target["owner"]["record_id"]
    ref = next(k for k, v in refs.items() if v == target["id"])
    nature = "project" if target["owner"]["source"] == "projects" else "experience"
    return conversation_memory.assess(fact(text, "X1", corrects=ref, nature=nature,
                                           client_or_context=(target["context"] or {}).get("name")),
                                      message, refs, statements)


def test_a_removed_project_feature_is_withdrawn_at_once() -> None:
    old = _st(OLD, "Example Tracker")
    other = _st("Built the job search API with FastAPI", "Example Tracker")
    decision = _withdraw(old, "The mandatory immutable approval step was removed from the application.", [old, other])
    assert decision is not None and decision["auto"] and decision["payload"]["retract"]


def test_an_explicit_quantified_correction_supersedes_at_once() -> None:
    old = _st("Reduced release preparation time by 30%", "Fictional Analytics", "experience")
    decision = _correct(old, "Reduced release preparation time by 40%",
                        "Correction: release preparation time went down by 40%, not 30%.", [old])
    assert decision is not None and decision["auto"] and decision["action"] == "correct"
    assert _correct(old, "Reduced release preparation time by 50%",  # a number the applicant never wrote
                    "Correction: release preparation time went down by 40%, not 30%.", [old]) is None


def test_similar_statements_under_different_projects_wait_unless_the_project_is_named() -> None:
    mine = _st("Uses mandatory immutable approval of generated drafts", "Example Tracker")
    theirs = _st("Uses mandatory immutable approval of generated drafts for invoices", "Sample Ledger")
    both = [mine, theirs]
    vague = _withdraw(mine, "The mandatory immutable approval step was removed.", both)
    assert vague is not None and not vague["auto"]  # which project? the applicant confirms
    named = _withdraw(mine, "The mandatory immutable approval step was removed from Example Tracker.", both)
    assert named is not None and named["auto"]
    elsewhere = _withdraw(mine, "The mandatory immutable approval step was removed from Sample Ledger.", both)
    assert elsewhere is not None and not elsewhere["auto"]  # the model picked the other project's statement


def test_requests_about_this_resume_or_job_never_withdraw() -> None:
    old = _st(OLD, "Example Tracker")
    for message in ("Please take the immutable approval bullet off this résumé.",
                    "The immutable approval of generated drafts is not right for this job, leave it out.",
                    "Describing the mandatory immutable approval is inappropriate for this role."):
        assert _withdraw(old, message, [old]) is None, message
    # Truth stated, but tied to this résumé: never at once.
    decision = _withdraw(old, "The immutable approval of generated drafts was removed, so drop it from this résumé.", [old])
    assert decision is not None and not decision["auto"]


def test_correcting_part_of_a_statement_keeps_the_rest_and_never_withdraws_it_all() -> None:
    old = _st("Built CI/CD pipelines with Jenkins and GitHub Actions for 3 teams", "Fictional Analytics", "experience")
    message = "Correction: GitHub Actions is wrong, it was GitLab CI. The Jenkins part is right."
    decision = _correct(old, "Built CI/CD pipelines with Jenkins and GitLab CI for 3 teams", message, [old])
    assert decision is not None and decision["auto"] and "Jenkins" in decision["payload"]["text"]
    whole = _withdraw(old, message, [old])
    assert whole is not None and not whole["auto"]  # a replacement was given: removing it all waits


def test_an_ambiguous_correction_waits() -> None:
    jobs = _st("Added retries for failed jobs", "Example Tracker")
    hooks = _st("Added retries for failed webhooks", "Example Tracker")
    decision = _withdraw(jobs, "The retries for failed tasks were removed.", [jobs, hooks])
    assert decision is not None and not decision["auto"]


def test_a_partial_correction_end_to_end_keeps_history_and_undo(
        client: TestClient, db_session: Session, model: Any) -> None:  # noqa: F811
    app_id = _profile(client)
    ref = _ref(db_session, KEPT)
    new = "Runs up to 2 concurrent preparation jobs with database leases"
    model(answer("Thanks.", remember=[{"text": new, "about": "P1", "client_or_context": None, "nature": "project",
                                       "corrects": ref}]))
    chat = ok(send(client, app_id, "Correction for Example Tracker: the leases part is wrong, they're database leases. "
                                   "The 2 concurrent jobs part is right."))
    [saved] = chat["learned"]
    assert saved["status"] == "accepted" and _status(db_session, KEPT) == "superseded" and _status(db_session, new) == "active"
    ok(client.post(url(app_id, f"/learned/{saved['id']}/undo")))
    assert _status(db_session, KEPT) == "active" and _status(db_session, new) == "retracted"  # history kept
    history = [s["text"] for s in profile_statements.list_statements(db_session, history=True)]
    assert KEPT in history and new in history
