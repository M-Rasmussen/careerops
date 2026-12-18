"""Stage A of the résumé quality plan (resume-draft-v8 / resume-revise-v2): revision requests are durable and
verified, the writer gets the applicant's exact words, standing preferences and withdrawn statements; client groups
follow the writer's order; the applicant's own lines stay theirs across revisions. Fictional profile."""

import json
import uuid
from typing import Any, Callable

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent import resume_draft_v5 as v5
from app.agent.resume_facts import evidence_from_json
from app.agent.revision_check import ChecklistItem, verify
from app.models import DocumentDraft, ResumePreparation
from app.services import resume_preparation
from tests.test_ai_usage import CHEAP, SETTINGS, FakeCatalog, factory  # noqa: F401 (fixture)
from tests.test_applicant_info import PROFILE, new_draft, ok
from tests.test_conversations import answer, send, url
from tests.test_document_drafts import model, reply  # noqa: F401 (fixture)
from tests.test_resume_assistant import prep_url, work
from tests.test_resume_evidence_review import profile


def b(text: str, *facts: str) -> dict:
    return {"text": text, "facts": list(facts)}


# X1.1 heading Telecom, X1.2 converted, X1.3 Jira/Docker, X1.4 heading Bank, X1.5 resolved; P1.1-P1.2 the framework.
FIRST = {"summary": [b("Engineer who converts legacy automations and keeps test suites green.", "X1.2", "X1.5")],
         "experience": [{"ref": "X1", "bullets": [b("Resolved failures across 152 daily automated tests", "X1.5"),
                                                  b("Converted 50+ legacy process automations to flows", "X1.2"),
                                                  b("Tracked the work in Jira and packaged services with Docker", "X1.3")]}],
         "projects": [{"ref": "P1", "bullets": [b("Implemented parallel test execution with two threads", "P1.1")]}],
         "skill_groups": [{"category": "Testing", "skills": ["Selenium", "TestNG"]}],
         "education": [], "omitted": [], "gaps": []}


def ready(client: TestClient, factory: Callable[[], Session], model: Any, *script: Any) -> tuple[str, Any]:  # noqa: F811
    profile(client)
    app_id = new_draft(client, "Example Health")
    provider = model(reply(FIRST), *script)
    ok(client.post(prep_url(app_id), json={"model": CHEAP.id}), 202)
    work(factory, provider)
    return app_id, provider


def change(verbatim: str, *items: dict) -> dict:
    return {"verbatim": verbatim, "instruction": verbatim, "checklist": list(items), "message_id": None, "at": "2026-12-10T00:00:00Z"}


def test_groups_follow_the_writers_order_in_v8_only(client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    app_id, _ = ready(client, factory, model)
    draft_id = ok(client.get(prep_url(app_id)))["draft_id"]
    resume = ok(client.get(url(app_id).replace("/conversation", f"/document-drafts/{draft_id}")))["resume"]
    # The writer led with the Bank client's bullet: that group comes first (the applicant's order is Telecom first).
    assert [g["heading"] for g in resume["experience"][0]["groups"]] == ["Client: Example Bank", "Client: Example Telecom"]
    with factory() as session:
        d = session.get(DocumentDraft, uuid.UUID(draft_id))
        ev = evidence_from_json(d.evidence)
    out = v5.ResumeDraftOutputV5.model_validate(FIRST)
    assert [g.heading for g in v5.assemble(ev, out, None, "resume-draft-v7").experience[0].groups] == [
        "Client: Example Telecom", "Client: Example Bank"]


def test_a_request_during_a_revision_is_kept_and_applied_next(
        client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    no_jira = {**FIRST, "experience": [{"ref": "X1", "bullets": [*FIRST["experience"][0]["bullets"][:2],
                                                                 b("Packaged services with Docker", "X1.3")]}]}
    framed = {**no_jira, "summary": [b("Engineer who converts legacy automations to flows and keeps tests green.", "X1.2", "X1.5")]}
    app_id, provider = ready(client, factory, model, reply(no_jira), reply(framed))
    with factory() as session:
        resume_preparation.request(session, SETTINGS, uuid.UUID(app_id), task="revise", model_id=CHEAP.id,
                                   change=change("Remove Jira from Example Telecom.",
                                                 {"action": "remove", "where": "Example Telecom", "old": "Jira", "new": ""}))
    item = resume_preparation.claim(factory)
    assert item is not None and len(item.requests) == 1
    with factory() as session:  # the applicant asks for more while the first revision runs
        prep = resume_preparation.request(session, SETTINGS, uuid.UUID(app_id), task="revise", model_id=CHEAP.id,
                                          change=change("Mention flows in the summary."), start=False)
        assert prep.status == "preparing" and len(prep.requests) == 2
    resume_preparation.process(factory, SETTINGS, item, provider=provider, catalog=FakeCatalog())
    with factory() as session:
        prep = session.get(ResumePreparation, uuid.UUID(app_id))
        assert prep.status == "ready"  # the second request waits as a pending change: never applied by itself
        assert [r["verbatim"] for r in prep.requests] == ["Mention flows in the summary."]
        first = session.get(DocumentDraft, prep.draft_id)
        assert first.verification["requests"][0]["status"] == "applied"
        assert first.verification["unrelated_kept"] == {"unchanged": 2, "of": 2}  # Bank + project bullets untouched
    assert not work(factory, provider)  # nothing queued until the applicant asks
    assert ok(client.post(prep_url(app_id), json={"model": CHEAP.id, "task": "generate"}), 202)["task"] == "revise"
    assert work(factory, provider)
    with factory() as session:
        prep = session.get(ResumePreparation, uuid.UUID(app_id))
        assert prep.status == "ready" and prep.requests == []
        last = session.get(DocumentDraft, prep.draft_id)
        assert last.prompt_version == "resume-revise-v6" and last.revision_of == first.id
    sent = json.loads(provider.calls[-1][1]["content"])
    assert [r["verbatim"] for r in sent["requests"]] == ["Mention flows in the summary."]


def test_requests_survive_failures_and_restarts(client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    from app.agent.provider import ProviderError
    app_id, provider = ready(client, factory, model)
    with factory() as session:
        resume_preparation.request(session, SETTINGS, uuid.UUID(app_id), task="revise", model_id=CHEAP.id,
                                   change=change("Shorten the summary."))
    provider._replies.append(ProviderError("timeout", "slow", reason="timeout"))
    work(factory, provider)
    with factory() as session:
        prep = session.get(ResumePreparation, uuid.UUID(app_id))
        assert prep.status == "failed" and [r["verbatim"] for r in prep.requests] == ["Shorten the summary."]
    # Retry (any task) revises the current résumé with the waiting request.
    assert ok(client.post(prep_url(app_id), json={"model": CHEAP.id, "task": "generate"}), 202)["task"] == "revise"
    assert ok(client.get(prep_url(app_id)))["pending_requests"] == 1


def test_a_change_not_made_is_retried_once_and_reported(
        client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    app_id, provider = ready(client, factory, model, reply(FIRST), reply(FIRST))  # the writer ignores it twice
    with factory() as session:
        resume_preparation.request(session, SETTINGS, uuid.UUID(app_id), task="revise", model_id=CHEAP.id,
                                   change=change("Take Jira out of the Telecom work.",
                                                 {"action": "remove", "where": "Example Telecom", "old": "Jira", "new": ""}))
    work(factory, provider)
    retry_input = json.loads(provider.calls[-1][1]["content"])
    assert retry_input["not_yet_applied"] == [{"action": "remove", "where": "Example Telecom", "old": "Jira", "new": ""}]
    with factory() as session:
        prep = session.get(ResumePreparation, uuid.UUID(app_id))
        drafts = session.scalars(select(DocumentDraft).where(DocumentDraft.application_id == uuid.UUID(app_id))
                                 .order_by(DocumentDraft.created_at)).all()
        final = session.get(DocumentDraft, prep.draft_id)
        attempt = next(d for d in drafts if d.status == "discarded")  # the first attempt, superseded by the corrected one
        assert sorted(d.status for d in drafts) == ["discarded", "ready", "ready"] and attempt.status == "discarded"
        assert final.revision_of == attempt.revision_of != None  # both revise the résumé the change was for  # noqa: E711
        assert final.verification["retried"] is True
        assert final.verification["requests"][0]["status"] == "not_applied"
        # Kept in Pending changes (marked) for the applicant to reword or retry; never retried again by itself.
        assert [(r["verbatim"], r["unapplied"]) for r in prep.requests] == [("Take Jira out of the Telecom work.", True)]
        assert prep.status == "ready"
    note = ok(client.get(url(app_id)))["messages"][-1]["content"]
    assert "Not applied (kept in Pending changes)" in note and "Jira" in note


def test_verify_scopes_removals_to_the_named_client() -> None:
    from tests.test_resume_v5 import E  # scenario E: a consultancy with three client groups
    out = v5.ResumeDraftOutputV5.model_validate({
        "summary": [], "projects": [], "education": [], "omitted": [], "gaps": [],
        "experience": [{"ref": "X2", "bullets": [b("Built Spring Boot REST APIs", "X2.3")]}],
        "skill_groups": [{"category": "Backend", "skills": ["Spring Boot"]}]})
    resume = v5.assemble(E, out, None, "resume-draft-v8")
    heading = resume.experience[0].groups[0].heading
    items = [ChecklistItem(action="remove", where=heading, old="Spring Boot", new=""),
             ChecklistItem(action="add", where="skills", old="", new="Spring Boot"),
             ChecklistItem(action="edit", where="summary", old="", new="")]
    assert [x["status"] for x in verify(resume, items)] == ["not_applied", "applied", "unverified"]


def test_withdrawn_statements_reach_the_writer_and_are_flagged(
        client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    app_id, provider = ready(client, factory, model)
    exp = ok(client.get(f"{PROFILE}/experience"))[0]
    corrected = exp["description"].replace("Converted 50+ legacy process automations to flows",
                                           "Converted 40+ legacy process automations to flows")
    ok(client.patch(f"{PROFILE}/experience/{exp['id']}", json={"description": corrected}))
    restated = {**FIRST, "experience": [{"ref": "X1", "bullets": [b("Converted 50+ legacy process automations to flows", "X1.3")]}]}
    provider._replies += [reply(restated), reply(restated)]  # the revision, then the one correction (no better)
    with factory() as session:
        resume_preparation.request(session, SETTINGS, uuid.UUID(app_id), task="revise", model_id=CHEAP.id,
                                   change=change("Polish the wording."))
    n = len(provider.calls)
    work(factory, provider)
    sent = json.loads(provider.calls[n][1]["content"])  # the revision request
    assert "Converted 50+ legacy process automations to flows" in sent["withdrawn_statements"]
    # The bullet citing the corrected statement is marked for the writer, with the current wording.
    marked = [x for x in sent["current_resume"]["experience"][0]["bullets"] if x.get("outdated")]
    assert marked and marked[0]["now"] == ["Converted 40+ legacy process automations to flows"]
    draft_id = ok(client.get(prep_url(app_id)))["draft_id"]
    view = ok(client.get(url(app_id).replace("/conversation", f"/document-drafts/{draft_id}")))
    assert "withdrawn_fact" in {i["code"] for i in view["report"]["issues"]}
    # A restated withdrawn claim is a concrete problem: it triggered the one correction (which didn't fix it here).
    assert len(provider.calls) == n + 2
    assert "facts" in view["verification"]["review"]["correction_reasons"]
    assert any("may restate something you corrected" in u for u in view["verification"]["review"]["unresolved"])


def test_the_applicants_lines_stay_theirs_across_revisions(
        client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    app_id, provider = ready(client, factory, model)
    drafts = url(app_id).replace("/conversation", "/document-drafts")
    draft = ok(client.get(f"{drafts}/{ok(client.get(prep_url(app_id)))['draft_id']}"))
    mine = "Ran the regression suite on Kubernetes every night"  # Kubernetes: nowhere in the evidence
    content = {**draft["content"], "experience": [{"ref": "X1", "bullets": [*draft["content"]["experience"][0]["bullets"],
                                                                            b(mine, "X1.5")]}]}
    ok(client.patch(f"{drafts}/{draft['id']}", json={"version": draft["version"], "content": content}))
    provider._replies.append(reply(content))  # the revision keeps the applicant's line, as it must
    with factory() as session:
        resume_preparation.request(session, SETTINGS, uuid.UUID(app_id), task="revise", model_id=CHEAP.id,
                                   change=change("Shorten the summary."))
    work(factory, provider)
    sent = json.loads(provider.calls[-1][1]["content"])
    assert [x for x in sent["current_resume"]["experience"][0]["bullets"] if x["text"] == mine][0]["written_by_applicant"]
    revised = ok(client.get(f"{drafts}/{ok(client.get(prep_url(app_id)))['draft_id']}"))
    at = next(f"experience[0].bullets[{j}]" for j, x in enumerate(revised["content"]["experience"][0]["bullets"]) if x["text"] == mine)
    assert not [i for i in revised["report"]["issues"] if i["location"] == at]


def test_standing_preferences_are_kept_and_sent(client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    prefs = f"{PROFILE}/resume-preferences"
    assert ok(client.get(prefs)) == {"text": ""}
    assert ok(client.put(prefs, json={"text": "  Never use the word 'leveraged'.\nLead with test automation.  "})) == {
        "text": "Never use the word 'leveraged'.\nLead with test automation."}
    assert client.put(prefs, json={"text": "x" * 4001}).status_code == 422
    app_id, provider = ready(client, factory, model)
    sent = json.loads(provider.calls[-1][1]["content"])
    assert sent["standing_preferences"].startswith("Never use the word") and list(sent)[0] == "standing_preferences"
    assert provider.calls[-1][0]["content"] == v5.SYSTEM_PROMPT_V12


def test_the_chat_passes_the_applicants_words_and_checklist(
        client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    item = {"action": "remove", "where": "Example Telecom", "old": "Jira", "new": ""}
    app_id, provider = ready(client, factory, model)
    provider._replies.append(answer("Updating it now.", resume_change={"instruction": "Remove Jira from the Telecom work", "checklist": [item]}))
    ok(send(client, app_id, "jira wasn't really mine at telecom, take it out"))
    with factory() as session:
        prep = session.get(ResumePreparation, uuid.UUID(app_id))
        assert prep.status == "ready" and prep.requests[0]["verbatim"] == "jira wasn't really mine at telecom, take it out"
        assert prep.requests[0]["checklist"] == [{**item, "optional": False}] and prep.requests[0]["instruction"] == "Remove Jira from the Telecom work"
        assert prep.requests[0]["id"]  # every request has an id (removable)


def test_v9_edits_v8_instead_of_appending_to_it() -> None:
    p = v5.SYSTEM_PROMPT_V9
    assert "experienced software engineering hiring manager" in p and "Never stitch unrelated accomplishments" in p
    assert "Kinds of experience" in p and "review it as the hiring manager" in p
    assert "Before you answer, decide briefly" not in p  # replaced, not repeated
    assert len(p) < len(v5.SYSTEM_PROMPT_V8) * 1.15  # one set of standards, not a second prompt on top
    for limit in ("Hard limits", "Never strengthen the applicant's part", "withdrawn_statements"):
        assert limit in p
    assert v5.SYSTEM_PROMPT_REVISE_V3.startswith(p) and "fit_to_page" in v5.SYSTEM_PROMPT_REVISE_V3


def test_the_prompts_are_consolidated() -> None:
    p = v5.SYSTEM_PROMPT_V8
    assert "or by the original resume" not in p  # v7's contradiction: the original résumé is supplementary now
    assert "Do not remove valuable accomplishments simply to" not in p
    assert p.index("1. Factual accuracy") < p.index("2. The applicant's requests") < p.index("3. One page")
    assert v5.SYSTEM_PROMPT_REVISE_V2.startswith(p)  # one set of writing standards for generation and revision
    assert "Never ask the applicant" in p


def test_apply_now_during_a_revision_queues_the_next_one(
        client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    app_id, provider = ready(client, factory, model, reply(FIRST), reply(FIRST))
    with factory() as session:
        resume_preparation.request(session, SETTINGS, uuid.UUID(app_id), task="revise", model_id=CHEAP.id,
                                   change=change("Shorten the summary."))
    item = resume_preparation.claim(factory)
    with factory() as session:  # "apply this now" while the first revision runs
        resume_preparation.request(session, SETTINGS, uuid.UUID(app_id), task="revise", model_id=CHEAP.id,
                                   change=change("Mention flows."))
    resume_preparation.process(factory, SETTINGS, item, provider=provider, catalog=FakeCatalog())
    prep = ok(client.get(prep_url(app_id)))
    assert prep["status"] == "queued" and [r["instruction"] for r in prep["requests"]] == ["Mention flows."]


def test_a_pending_change_can_be_removed(client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    app_id, provider = ready(client, factory, model)
    with factory() as session:
        for text in ("Shorten the summary.", "Mention flows."):
            resume_preparation.request(session, SETTINGS, uuid.UUID(app_id), task="revise", model_id=CHEAP.id,
                                       change=change(text), start=False)
    pending = ok(client.get(prep_url(app_id)))["requests"]
    left = ok(client.delete(f"{prep_url(app_id)}/requests/{pending[0]['id']}"))
    assert [r["instruction"] for r in left["requests"]] == ["Mention flows."] and left["status"] == "ready"
    assert client.delete(f"{prep_url(app_id)}/requests/{pending[0]['id']}").status_code == 404
    # A queued revision whose only change is removed is cancelled; the résumé stays.
    ok(client.post(prep_url(app_id), json={"model": CHEAP.id, "task": "generate"}), 202)
    gone = ok(client.delete(f"{prep_url(app_id)}/requests/{pending[1]['id']}"))
    assert gone["status"] == "ready" and gone["draft_id"] and not work(factory, provider)
    # While a revision runs, the change it's applying can't be removed.
    with factory() as session:
        resume_preparation.request(session, SETTINGS, uuid.UUID(app_id), task="revise", model_id=CHEAP.id,
                                   change=change("Shorten it."))
    resume_preparation.claim(factory)
    running = ok(client.get(prep_url(app_id)))["requests"][0]["id"]
    assert client.delete(f"{prep_url(app_id)}/requests/{running}").status_code == 409


def test_verification_reads_wording_by_stem_and_reports_partial_matches() -> None:
    from tests.test_resume_v5 import E
    out = v5.ResumeDraftOutputV5.model_validate({
        "summary": [], "projects": [], "education": [], "omitted": [], "gaps": [],
        "experience": [{"ref": "X2", "bullets": [b("Created test plans for QA engineers and built Spring Boot REST APIs", "X2.3")]}],
        "skill_groups": [{"category": "Backend", "skills": ["Spring Boot"]}]})
    resume = v5.assemble(E, out, None, "resume-draft-v9")
    where = resume.experience[0].groups[0].heading
    items = [ChecklistItem(action="add", where=where, old="", new="Include my experience writing test plans"),
             ChecklistItem(action="add", where=where, old="", new="Test plan writing and collaboration with testers"),
             ChecklistItem(action="add", where=where, old="", new="Kubernetes cluster upgrades"),
             ChecklistItem(action="add", where=where, old="", new="Name Spring Boot directly in the bullets"),
             ChecklistItem(action="edit", where=where, old="", new="Name Spring Boot directly in the bullets"),
             ChecklistItem(action="edit", where="summary", old="", new="Make it warmer")]
    # An explicit addition is checked; an edit (rewording, depth, polish) is never established by the words present.
    assert [x["status"] for x in verify(resume, items)] == ["applied", "partial", "not_applied", "applied", "unverified",
                                                            "unverified"]
