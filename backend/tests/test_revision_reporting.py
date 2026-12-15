"""Phase 1B: the résumé in the workspace is the only résumé; the chat never claims a change or writes a competing
résumé; the status of a request comes from the stored state; verification reads the section a change names and
reports what it can't establish; optional and unsupported (employment-heading) changes never cause a correction.
Fictional profile (Example Consulting with Telecom/Bank client groups, a "Test Framework" project); scripted models."""

import uuid
from typing import Any, Callable

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.agent import assistant_chat
from app.agent.provider import ProviderError
from app.agent.revision_check import ChecklistItem, verify
from app.models import DocumentDraft, ResumePreparation
from app.services import resume_preparation
from tests.test_ai_usage import CHEAP, SETTINGS, factory  # noqa: F401 (fixture)
from tests.test_applicant_info import ok
from tests.test_conversations import answer, send, url
from tests.test_document_drafts import model, reply  # noqa: F401 (fixture)
from tests.test_resume_assistant import prep_url, work
from tests.test_resume_v8 import FIRST, b, change, ready

REMOVE_JIRA = {"action": "remove", "where": "Example Telecom", "old": "Jira", "new": ""}
NO_JIRA = {**FIRST, "experience": [{"ref": "X1", "bullets": [*FIRST["experience"][0]["bullets"][:2],
                                                             b("Packaged services with Docker", "X1.3")]}]}


def item(action: str, where: str = "", old: str = "", new: str = "", optional: bool = False) -> ChecklistItem:
    return ChecklistItem(action=action, where=where, old=old, new=new, optional=optional)  # type: ignore[arg-type]


def last_message(client: TestClient, app_id: str) -> str:
    return ok(client.get(url(app_id)))["messages"][-1]["content"]


def current(factory: Callable[[], Session], app_id: str) -> DocumentDraft:  # noqa: F811
    with factory() as session:
        prep = session.get(ResumePreparation, uuid.UUID(app_id))
        draft = session.get(DocumentDraft, prep.draft_id)
        session.expunge(draft)
        return draft


# --- Verification ---

def test_keywords_elsewhere_never_prove_a_change(client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    app_id, _ = ready(client, factory, model)
    resume = resume_preparation._load(factory, current(factory, app_id).id)
    assert resume is not None
    results = verify(resume, [
        # Selenium/TestNG are only in the Technical skills list (a term in skills proves nothing elsewhere).
        item("edit", "Test Framework", new="Show Selenium and TestNG in the framework bullets"),
        item("edit", "", new="Selenium"),
        item("add", "", new="Selenium and TestNG regression suites"),
        item("remove", "", old="Selenium"),  # still listed in the skills: not removed
        item("add", "Example Telecom", new="Jira"),  # an existing reliable check still works
    ])
    assert [r["status"] for r in results] == ["unverified", "unverified", "unverified", "not_applied", "applied"]


def test_qualitative_edits_stay_unverified_even_when_new_technologies_appear(
        client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    # The revision added Selenium and TestNG to the project's bullets; that doesn't show the description got stronger.
    deeper = {**FIRST, "projects": [{"ref": "P1", "bullets": [
        b("Designed a Selenium and TestNG framework with parallel test execution on two threads", "P1.1")]}]}
    app_id, provider = ready(client, factory, model, reply(deeper))
    with factory() as session:
        resume_preparation.request(session, SETTINGS, uuid.UUID(app_id), task="revise", model_id=CHEAP.id, change=change(
            "Strengthen the framework's architecture description.",
            {"action": "edit", "where": "Test Framework", "old": "", "new": "Stronger Selenium and TestNG architecture"}))
    calls = len(provider.calls)
    work(factory, provider)
    assert len(provider.calls) == calls + 1  # no correction for an unverifiable edit
    assert current(factory, app_id).verification["requests"][0]["status"] == "unverified"
    resume = resume_preparation._load(factory, current(factory, app_id).id)
    for request in ("Consolidate the Telecom bullets", "Use stronger action verbs", "Position me as a backend engineer",
                    "Show more technical depth with Selenium"):
        assert verify(resume, [item("edit", "Test Framework", new=request)])[0]["status"] == "unverified"  # type: ignore[arg-type]
    # Explicit additions, removals and exact replacements stay objectively checked.
    assert [r["status"] for r in verify(resume, [  # type: ignore[arg-type]
        item("add", "Test Framework", new="Selenium and TestNG"),
        item("remove", "Example Telecom", old="Jira"),
        item("replace", "Example Telecom", old="Jira", new="Linear")])] == ["applied", "not_applied", "not_applied"]


def test_heading_and_conditional_requests_are_classified(
        client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    app_id, _ = ready(client, factory, model)
    resume = resume_preparation._load(factory, current(factory, app_id).id)
    results = verify(resume, [  # type: ignore[arg-type]
        item("edit", "Example Consulting", new="contract work"),  # an employment-type label is a heading change
        item("heading", "Example Consulting", new="Senior Developer"),
        item("add", "Example Bank", new="Example Retail stakeholder collaboration if space permits"),
        item("add", "Example Bank", new="Stakeholder workshops", optional=True),
        item("add", "Example Consulting", new="Negotiated contract renewals with vendors across three regions"),
    ])
    assert [(r["status"], r["optional"]) for r in results] == [
        ("unsupported", False), ("unsupported", False), ("not_applied", True), ("not_applied", True),
        ("not_applied", False)]  # a real bullet that mentions contracts is content, not a heading


def test_optional_and_unsupported_changes_never_cause_a_correction(
        client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    app_id, provider = ready(client, factory, model, reply(NO_JIRA))
    first = current(factory, app_id).id
    with factory() as session:
        resume_preparation.request(session, SETTINGS, uuid.UUID(app_id), task="revise", model_id=CHEAP.id, change=change(
            "Remove Jira from Telecom, show Example Consulting as contract work, and add stakeholder workshops if space permits.",
            REMOVE_JIRA, {"action": "heading", "where": "Example Consulting", "old": "", "new": "contract"},
            {"action": "add", "where": "Example Bank", "old": "", "new": "stakeholder workshops", "optional": True}))
    calls = len(provider.calls)
    assert work(factory, provider)
    assert len(provider.calls) == calls + 1  # one writer call: no correction for the optional or unsupported items
    draft = current(factory, app_id)
    assert draft.revision_of == first and draft.verification["retried"] is False
    assert [r["status"] for r in draft.verification["requests"]] == ["applied", "unsupported", "not_applied"]
    assert draft.verification["writer_calls"] == 1
    note = last_message(client, app_id)
    assert "Confirmed in the résumé:\n- remove Jira (Example Telecom)" in note
    assert "can't change an employment heading" in note and "Optional suggestions not included" in note
    assert "Not applied" not in note
    assert ok(client.get(prep_url(app_id)))["pending_requests"] == 0  # nothing left to retry by itself
    assert not work(factory, provider)


def test_unverified_and_partial_changes_are_disclosed_not_confirmed(
        client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    app_id, provider = ready(client, factory, model, reply(FIRST))
    with factory() as session:
        resume_preparation.request(session, SETTINGS, uuid.UUID(app_id), task="revise", model_id=CHEAP.id, change=change(
            "Make the summary sound more senior, and mention the Jira vendor dashboards I tracked.",
            {"action": "edit", "where": "summary", "old": "", "new": "more senior"},
            {"action": "add", "where": "Example Consulting", "old": "", "new": "Tracked Jira vendor dashboards"}))
    calls = len(provider.calls)
    work(factory, provider)
    assert len(provider.calls) == calls + 1  # required but partial/unverified: reported, never regenerated
    draft = current(factory, app_id)
    assert [r["status"] for r in draft.verification["requests"]] == ["unverified", "partial"]
    assert draft.verification["retried"] is False
    note = last_message(client, app_id)
    assert "Couldn't be verified automatically, please check the preview:\n- edit more senior (summary)" in note
    assert "Partly found, please check:\n- add Tracked Jira vendor dashboards (Example Consulting)" in note
    assert "Confirmed" not in note
    assert not work(factory, provider)  # nothing re-queues itself


def test_a_failed_revision_keeps_the_resume_and_reports_no_success(
        client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    app_id, provider = ready(client, factory, model, ProviderError("timeout", "slow", reason="timeout"))
    before, note_before = current(factory, app_id).id, last_message(client, app_id)
    with factory() as session:
        resume_preparation.request(session, SETTINGS, uuid.UUID(app_id), task="revise", model_id=CHEAP.id,
                                   change=change("Remove Jira from Telecom.", REMOVE_JIRA))
    work(factory, provider)
    prep = ok(client.get(prep_url(app_id)))
    assert prep["status"] == "failed" and prep["draft_id"] == str(before) and prep["pending_requests"] == 1
    assert last_message(client, app_id) == note_before  # no success message
    preview = client.get(f"/api/applications/{app_id}/document-drafts/{before}/preview")
    assert preview.status_code == 200  # the preview and downloads still show the previous résumé


# --- The conversation ---

FULL_RESUME = """I've updated your résumé to identify Example Consulting as contract work. Here's the full version:

SUMMARY
Engineer who converts legacy automations.

PROFESSIONAL EXPERIENCE
Example Consulting — Developer (Contract)
- Converted 50+ legacy process automations

TECHNICAL SKILLS
Selenium, TestNG"""


def test_the_chat_never_claims_a_change_or_writes_a_competing_resume(
        client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    app_id, provider = ready(client, factory, model)
    draft = current(factory, app_id).id
    provider._replies.append(answer(FULL_RESUME, resume_change={"instruction": "Show Example Consulting as contract work",
        "checklist": [{"action": "heading", "where": "Example Consulting", "old": "", "new": "contract", "optional": False}]}))
    calls = len(provider.calls)
    ok(send(client, app_id, "Can you show Example Consulting as contract work?"))
    text = last_message(client, app_id)
    assert "I've updated" not in text and "PROFESSIONAL EXPERIENCE" not in text and "(Contract)" not in text
    assert assistant_chat.LEFT_OUT in text
    assert "can't change an employment heading, so this wasn't added to Pending changes." in text
    prep = ok(client.get(prep_url(app_id)))
    assert prep["pending_requests"] == 0 and prep["draft_id"] == str(draft) and prep["status"] == "ready"
    assert len(provider.calls) == calls + 1 and not work(factory, provider)  # the chat call only: no writer call


def test_a_recorded_change_is_reported_as_pending_then_by_its_verification(
        client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    app_id, provider = ready(client, factory, model)
    draft = current(factory, app_id).id
    provider._replies.append(answer("Good idea. I've removed Jira from the Telecom bullets.",
                                    resume_change={"instruction": "Remove Jira from Telecom", "checklist": [REMOVE_JIRA]}))
    ok(send(client, app_id, "Please remove Jira from the Telecom work."))
    text = last_message(client, app_id)
    assert "I've removed" not in text and text.startswith("Good idea.")
    assert "Recorded in Pending changes (1 change waiting). It isn't in the résumé yet" in text
    assert ok(client.get(prep_url(app_id)))["draft_id"] == str(draft)  # nothing changed yet

    provider._replies.extend([answer("Sure.", write_now=True), reply(NO_JIRA)])
    ok(send(client, app_id, "Apply it now."))
    assert "Writing the résumé now with your pending changes (1 change waiting)" in last_message(client, app_id)
    assert ok(client.get(prep_url(app_id)))["draft_id"] == str(draft)  # still the previous résumé until it's done
    work(factory, provider)
    done = ok(client.get(prep_url(app_id)))
    assert done["draft_id"] != str(draft) and done["pending_requests"] == 0
    note = last_message(client, app_id)
    assert note.startswith("The updated résumé is ready") and "Confirmed in the résumé:\n- remove Jira" in note


def test_a_request_while_a_revision_runs_is_reported_as_waiting(
        client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    app_id, provider = ready(client, factory, model)
    with factory() as session:
        resume_preparation.request(session, SETTINGS, uuid.UUID(app_id), task="revise", model_id=CHEAP.id,
                                   change=change("Remove Jira from Telecom.", REMOVE_JIRA))
    assert resume_preparation.claim(factory) is not None  # a revision is running
    provider._replies.append(answer("Noted.", resume_change="Mention flows in the summary"))
    ok(send(client, app_id, "Also mention flows in the summary."))
    assert "The revision running now doesn't include it" in last_message(client, app_id)
    assert ok(client.get(prep_url(app_id)))["status"] == "preparing"  # no duplicate job queued


def test_guard_keeps_suggestions_and_future_tense() -> None:
    kept = ("A stronger first bullet could be: \"Converted 50+ legacy automations to flows.\"\n"
            "I'd suggest leading with the Telecom work. Once you choose Generate updated résumé, the writer will apply it.")
    assert assistant_chat.guard(kept) == kept
    assert assistant_chat.guard("I've updated the summary. Anything else?") == "Anything else?"
    assert assistant_chat.guard("Your résumé now shows the contract role.") == assistant_chat.NO_CLAIM
    schema = assistant_chat.response_format()["json_schema"]["schema"]
    item_schema = schema["$defs"]["ChecklistItem"]
    assert set(item_schema["required"]) == {"action", "where", "old", "new", "optional"} and "heading" in str(item_schema)
