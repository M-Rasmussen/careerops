"""Cover letters: written only on the applicant's click with the configured résumé writer model (one request), reviewed,
edited by hand, revised with changes from the conversation, restored, rendered as a PDF whose preview is the download,
stored as the application's own cover letter document (First_Last_Company_Cover_Letter.pdf), and kept apart from the
résumé everywhere. Failures keep the previous letter and the requests; repeated clicks never start a second letter.
Fictional records only; scripted models (no network)."""
import dataclasses
import io
import json
import uuid
from datetime import date, timedelta
from typing import Any, Callable

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent import cover_letter
from app.agent.provider import ProviderError
from app.config import get_generation_settings
from app.main import app
from app.models import AgentRun, CoverLetter, Document, DocumentDraft, RenderedDocumentVersion, ResumePreparation
from app.services import cover_letter_render, cover_letters
from app.services.resume_render import RenderError
from tests.test_ai_usage import CHEAP, DEAR, SETTINGS, factory  # noqa: F401 (fixture)
from tests.test_applicant_info import PROFILE, ok
from tests.test_conversations import answer, application, send
from tests.test_document_drafts import FakeCatalog, model, reply  # noqa: F401 (fixture)
from tests.test_resume_assistant import V5, prep_url, work

WRITER_SETTINGS = dataclasses.replace(SETTINGS, writer_model=CHEAP.id)  # the default (LOCAL) is never the writer
LETTER = {"paragraphs": [
    {"text": "The Backend Engineer role at Example Robotics centres on dependable APIs, the work I have done at "
             "Fictional Analytics Co.", "facts": ["X1.1"]},
    {"text": "There I maintained the company's APIs and cut their latency by 40%, which maps to the services you "
             "describe.", "facts": ["X1.1", "X1.2"]},
    {"text": "I would welcome the chance to discuss how I could contribute to your team.", "facts": []},
]}
REVISED = {"paragraphs": [*LETTER["paragraphs"][:2],
                          {"text": "I would be glad to talk about how this experience could help your platform team.",
                           "facts": []}]}


def url(app_id: str, suffix: str = "") -> str:
    return f"/api/applications/{app_id}/cover-letter{suffix}"


def write(client: TestClient, app_id: str, task: str = "generate", key: uuid.UUID | None = None) -> Any:
    return client.post(url(app_id), json={"task": task, "idempotency_key": str(key or uuid.uuid4())})


def payload(provider: Any, n: int = -1) -> dict:
    return json.loads(provider.calls[n][1]["content"])  # the writer's user message (context JSON)


@pytest.fixture
def writer(client: TestClient, model: Any) -> Callable[..., Any]:  # noqa: F811
    def install(*script: Any) -> Any:
        provider = model(*script)
        app.dependency_overrides[get_generation_settings] = lambda: WRITER_SETTINGS
        return provider
    return install


@pytest.fixture
def app_id(client: TestClient) -> str:
    app_id = application(client)  # fictional: Jordan Sample, two jobs with "- Maintained APIs", a posting
    job = ok(client.get(f"{PROFILE}/experience"))[0]
    ok(client.patch(f"{PROFILE}/experience/{job['id']}", json={"description": "- Maintained APIs\n"
                                                                              "- Cut API latency by 40%"}))
    return app_id


def letter(client: TestClient, app_id: str) -> dict:
    return ok(client.get(url(app_id)))


def test_a_letter_is_written_on_click_by_the_writer_model_and_nothing_else_changes(
        client: TestClient, db_session: Session, writer: Any, app_id: str) -> None:
    provider = writer(reply(LETTER))
    profile_before = ok(client.get(PROFILE))
    assert letter(client, app_id)["current"] is None and provider.calls == []  # nothing is written by itself

    started = ok(write(client, app_id), 202)
    assert started["generating"]["status"] == "generating" and started["current"] is None
    state = letter(client, app_id)
    current = state["current"]
    assert current["paragraphs"] == [p["text"] for p in LETTER["paragraphs"]] and current["edited"] == [False] * 3
    assert (current["kind"], current["model_id"], current["prompt_version"]) == ("cover_letter", CHEAP.id, "cover-letter-v1")
    assert current["report"] == {"issues": []} and state["generating"] is None and state["failed"] is None
    assert [h["id"] for h in state["history"]] == [current["id"]] and state["preparing"] is True

    assert len(provider.calls) == 1  # one writer request
    assert provider.requests[0]["response_format"]["json_schema"] == {**cover_letter.response_format()["json_schema"]}
    sent = payload(provider)
    assert sent["job_posting"]["company"] == "Example Robotics" and sent["job_posting"]["title"] == "Backend Engineer"
    assert sent["job_posting"]["description"].startswith("We need a backend engineer")  # the complete posting
    assert "Cut API latency by 40%" in json.dumps(sent["applicant_evidence"]) and sent["current_resume"] is None
    for private in ("Jordan", "jordan.sample@example.com", "555", "Springfield", "Negotiable"):
        assert private not in json.dumps(provider.calls[0])  # contact details are added when rendering
    [run] = db_session.scalars(select(AgentRun))
    assert (run.kind, run.operation_id) == ("cover_letter", uuid.UUID(current["id"]))

    # The résumé, its preparation and My Profile are untouched.
    assert ok(client.get(f"/api/applications/{app_id}/document-drafts")) == []
    assert db_session.get(ResumePreparation, uuid.UUID(app_id)) is None
    assert ok(client.get(prep_url(app_id)))["draft_id"] is None
    assert ok(client.get(PROFILE)) == profile_before


def test_the_current_resume_is_context_when_there_is_one(
        client: TestClient, db_session: Session, factory: Callable[[], Session], writer: Any, app_id: str) -> None:  # noqa: F811
    provider = writer(reply(V5), reply(LETTER))
    ok(client.post(prep_url(app_id), json={"model": CHEAP.id}), 202)
    assert work(factory, provider)
    resume = ok(client.get(prep_url(app_id)))["draft_id"]
    before = {d.id: (d.status, d.version, json.dumps(d.content)) for d in db_session.scalars(select(DocumentDraft))}

    ok(write(client, app_id), 202)
    sent = payload(provider)
    assert sent["current_resume"]["experience"][0]["groups"][0]["bullets"] == ["Maintained Python APIs"]
    db_session.expire_all()
    drafts = {d.id: d for d in db_session.scalars(select(DocumentDraft))}
    assert {i: (d.status, d.version, json.dumps(d.content)) for i, d in drafts.items() if d.kind == "resume"} == before
    assert ok(client.get(prep_url(app_id)))["draft_id"] == resume  # the résumé stays current
    assert [d["id"] for d in ok(client.get(f"/api/applications/{app_id}/document-drafts"))] == [resume]


def test_repeated_clicks_never_start_a_second_letter(
        client: TestClient, db_session: Session, factory: Callable[[], Session], writer: Any, app_id: str) -> None:  # noqa: F811
    provider = writer(reply(LETTER))
    key = uuid.uuid4()
    started = cover_letters.start(db_session, factory, WRITER_SETTINGS, uuid.UUID(app_id), "generate", key,
                                  provider=provider, catalog=FakeCatalog())
    assert started.created and started.run is not None  # recorded; its background step hasn't run

    refused = write(client, app_id)
    assert refused.status_code == 409 and "already being generated" in refused.json()["detail"]
    repeat = write(client, app_id, key=key)  # the same click again: the same letter
    assert repeat.status_code == 200 and repeat.json()["generating"]["id"] == str(started.draft.id)
    assert provider.calls == [] and db_session.scalar(select(DocumentDraft.id).where(
        DocumentDraft.kind == "cover_letter", DocumentDraft.id != started.draft.id)) is None
    started.run()
    assert letter(client, app_id)["current"]["id"] == str(started.draft.id) and len(provider.calls) == 1


def test_a_failed_revision_keeps_the_letter_and_its_requests_then_a_revision_applies_them(
        client: TestClient, db_session: Session, writer: Any, app_id: str) -> None:
    provider = writer(reply(LETTER), ProviderError("timeout", "timed out", reason="timeout"), reply(REVISED))
    ok(write(client, app_id), 202)
    first = letter(client, app_id)["current"]["id"]
    cover_letters.record_request(db_session, uuid.UUID(app_id), {"verbatim": "Make the cover letter's close warmer",
                                                                  "instruction": "Make the closing warmer."})
    assert write(client, app_id, "revise").status_code == 202
    state = letter(client, app_id)
    assert state["current"]["id"] == first and state["failed"]["error_type"] == "timeout"
    assert [r["verbatim"] for r in state["requests"]] == ["Make the cover letter's close warmer"]  # kept
    assert len(state["history"]) == 1 and len(provider.calls) == 2  # no automatic retry

    ok(write(client, app_id, "revise"), 202)
    sent = payload(provider)
    assert sent["current_letter"] == [p["text"] for p in LETTER["paragraphs"]]
    assert sent["requests"] == [{"verbatim": "Make the cover letter's close warmer", "summary": "Make the closing warmer."}]
    assert provider.calls[-1][0]["content"] == cover_letter.REVISE_PROMPT
    state = letter(client, app_id)
    assert state["current"]["revision_of"] == first and state["current"]["prompt_version"] == "cover-letter-revise-v1"
    assert state["current"]["instruction"] == "Make the closing warmer." and state["requests"] == []
    assert state["failed"] is None and [h["id"] for h in state["history"]][1] == first  # the first is kept

    nothing = write(client, app_id, "revise")  # no pending changes left
    assert nothing.status_code == 409 and len(provider.calls) == 3


def test_requests_arriving_while_a_letter_is_written_wait_for_the_next(
        client: TestClient, db_session: Session, factory: Callable[[], Session], writer: Any, app_id: str) -> None:  # noqa: F811
    provider = writer(reply(LETTER), reply(REVISED))
    ok(write(client, app_id), 202)
    application_id = uuid.UUID(app_id)
    cover_letters.record_request(db_session, application_id, {"verbatim": "Shorter letter", "instruction": "Shorten it."})
    started = cover_letters.start(db_session, factory, WRITER_SETTINGS, application_id, "revise", uuid.uuid4(),
                                  provider=provider, catalog=FakeCatalog())
    cover_letters.record_request(db_session, application_id, {"verbatim": "Mention Python", "instruction": "Mention Python."})
    removing = client.delete(url(app_id, f"/requests/{letter(client, app_id)['requests'][0]['id']}"))
    assert removing.status_code == 409  # never while a letter including it is being written
    started.run()
    assert [r["verbatim"] for r in letter(client, app_id)["requests"]] == ["Mention Python"]
    request_id = letter(client, app_id)["requests"][0]["id"]
    assert ok(client.delete(url(app_id, f"/requests/{request_id}")))["requests"] == []
    assert client.delete(url(app_id, f"/requests/{request_id}")).status_code == 404


def test_manual_edits_are_kept_apart_from_the_generated_letter(
        client: TestClient, db_session: Session, writer: Any, app_id: str) -> None:
    invented = {"paragraphs": [*LETTER["paragraphs"][:2], {"text": "I also cut costs by 55% using Kubernetes.",
                                                           "facts": ["X1.1"]}]}
    writer(reply(invented))
    ok(write(client, app_id), 202)
    current = letter(client, app_id)["current"]
    assert {i["code"] for i in current["report"]["issues"]} == {"unsupported_number", "technology_not_shown"}

    body = (f"{LETTER['paragraphs'][0]['text']}\n\nI cut API latency by 90% at Fictional Analytics Co.\n\n"
            "Thank you for your time.")
    edited = ok(client.patch(url(app_id, f"/drafts/{current['id']}"), json={"version": 1, "text": body}))["current"]
    assert edited["version"] == 2 and edited["edited"] == [False, True, True]
    assert edited["paragraphs"][1] == "I cut API latency by 90% at Fictional Analytics Co."
    assert edited["report"] == {"issues": []}  # the applicant's own words aren't checked as claims
    stale = client.patch(url(app_id, f"/drafts/{current['id']}"), json={"version": 1, "text": "Hello."})
    assert stale.status_code == 409
    assert client.patch(url(app_id, f"/drafts/{current['id']}"), json={"version": 2, "text": " \n\n "}).status_code == 422
    db_session.expire_all()
    draft = db_session.get(DocumentDraft, uuid.UUID(current["id"]))
    assert draft.generated == invented and draft.content["paragraphs"][1]["facts"] == []  # the original is kept


def pdf_text(data: bytes) -> str:
    return "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(data)).pages)


def test_the_preview_is_the_downloaded_pdf_with_the_application_filename(
        client: TestClient, db_session: Session, writer: Any, app_id: str) -> None:
    writer(reply(LETTER))
    ok(write(client, app_id), 202)
    current = letter(client, app_id)["current"]
    today = date.today().isoformat()
    shown = client.get(url(app_id, f"/drafts/{current['id']}/preview"), params={"date": today})
    assert shown.status_code == 200 and shown.headers["content-type"] == "application/pdf"
    assert shown.headers["X-Pages"] == "1"
    text = pdf_text(shown.content)
    for expected in ("Jordan Sample", "jordan.sample@example.com", "Dear Hiring Manager,", "Example Robotics",
                     "Re: Backend Engineer", "cut their latency by 40%", "Sincerely,"):
        assert expected in text.replace("\n", " "), expected

    made = client.post(url(app_id, f"/drafts/{current['id']}/download"), json={"version": 1, "date": today})
    assert made.status_code == 201, made.text
    document = made.json()["document"]
    assert (document["kind"], document["application_id"], document["is_master"]) == ("cover_letter", app_id, False)
    assert document["title"] == "Generated cover letter, draft revision 1 (PDF)"
    file = client.get(f"/api/documents/versions/{made.json()['version_id']}/content")
    assert file.content == shown.content  # the preview is the download
    assert 'filename="Jordan_Sample_Example_Robotics_Cover_Letter.pdf"' in file.headers["content-disposition"]
    again = client.post(url(app_id, f"/drafts/{current['id']}/download"), json={"version": 1})
    assert again.status_code == 200 and again.json()["version_id"] == made.json()["version_id"]  # one per revision
    later = (date.today() + timedelta(days=1)).isoformat()
    assert client.get(url(app_id, f"/drafts/{current['id']}/preview"), params={"date": later}).content == file.content
    [provenance] = db_session.scalars(select(RenderedDocumentVersion))
    assert (provenance.renderer_version, provenance.format, provenance.prompt_version) == (
        "cover-letter-render-v1", "pdf", "cover-letter-v1")
    assert ok(client.get(f"/api/applications/{app_id}/documents"))["selections"] == []  # never selected
    assert client.post(url(app_id, f"/drafts/{current['id']}/download"), json={"version": 9}).status_code == 409


def test_every_revision_is_kept_and_an_earlier_one_can_be_restored(
        client: TestClient, db_session: Session, writer: Any, app_id: str) -> None:
    writer(reply(LETTER), reply(REVISED))
    ok(write(client, app_id), 202)
    first = letter(client, app_id)["current"]["id"]
    one = client.post(url(app_id, f"/drafts/{first}/download"), json={"version": 1}).json()["version_id"]
    ok(write(client, app_id), 202)  # Generate new cover letter
    second = letter(client, app_id)["current"]
    assert second["id"] != first and second["revision_of"] is None

    restored = ok(client.post(url(app_id, "/restore"), json={"draft_id": first}))
    assert restored["current"]["id"] == first and restored["restored"] is True
    assert [h["id"] for h in restored["history"]] == [second["id"], first]
    two = client.post(url(app_id, f"/drafts/{second['id']}/download"), json={"version": 1}).json()["version_id"]
    assert one != two and db_session.scalar(select(Document.id).where(Document.kind == "cover_letter")) is not None
    assert len(list(db_session.scalars(select(Document).where(Document.kind == "cover_letter")))) == 2
    assert client.post(url(app_id, "/restore"), json={"draft_id": str(uuid.uuid4())}).status_code == 404


def test_cover_letters_never_reach_the_resume_routes(client: TestClient, writer: Any, app_id: str) -> None:
    writer(reply(LETTER))
    ok(write(client, app_id), 202)
    draft_id = letter(client, app_id)["current"]["id"]
    assert client.get(f"/api/applications/{app_id}/document-drafts/{draft_id}").status_code == 404
    assert client.get(f"/api/applications/{app_id}/document-drafts/{draft_id}/preview").status_code == 404
    assert client.post(f"/api/applications/{app_id}/document-drafts/{draft_id}/download",
                       json={"version": 1, "format": "pdf"}).status_code == 404
    assert client.post(f"{prep_url(app_id)}/restore", json={"draft_id": draft_id}).status_code == 404
    assert ok(client.get(prep_url(app_id)))["draft_id"] is None
    assert ok(client.get("/api/resume-preparations")) == []


def test_the_assistant_keeps_cover_letter_and_resume_requests_apart(
        client: TestClient, db_session: Session, writer: Any, app_id: str) -> None:
    provider = writer(reply(LETTER),
                      # names only the cover letter: a résumé change or "write it now" from the model is dropped
                      answer("Good idea.", resume_change="Shorten the summary", write_now=True,
                             cover_letter_change="Emphasize the API latency work."),
                      # names only the résumé: a cover letter change is dropped
                      answer("Sure.", resume_change="Shorten the summary", cover_letter_change="Shorten the letter."),
                      # names both: both are recorded
                      answer("Both noted.", resume_change="Mention Python", cover_letter_change="Mention Python."))
    ok(write(client, app_id), 202)

    reply_text = ok(send(client, app_id, "Make my cover letter emphasize the API latency work"))["messages"][-1]["content"]
    assert "Recorded as a cover letter change (1 pending)" in reply_text and "Update cover letter" in reply_text
    assert db_session.get(ResumePreparation, uuid.UUID(app_id)) is None  # no résumé request, no résumé work
    context = provider.calls[-1][0]["content"]
    assert '"current_cover_letter": ["The Backend Engineer role' in context and '"cover_letter": "ready"' in context

    ok(send(client, app_id, "Please shorten the résumé summary"))
    db_session.expire_all()
    assert [r["instruction"] for r in db_session.get(ResumePreparation, uuid.UUID(app_id)).requests] == ["Shorten the summary"]
    assert [r["instruction"] for r in letter(client, app_id)["requests"]] == ["Emphasize the API latency work."]

    ok(send(client, app_id, "Mention Python in both the résumé and the cover letter"))
    db_session.expire_all()
    assert len(db_session.get(ResumePreparation, uuid.UUID(app_id)).requests) == 2
    assert [r["instruction"] for r in letter(client, app_id)["requests"]][-1] == "Mention Python."
    assert len(provider.calls) == 4  # three replies; no letter or résumé was written by the conversation


def test_a_submitted_application_is_read_only(client: TestClient, writer: Any, app_id: str) -> None:
    provider = writer(reply(LETTER))
    ok(write(client, app_id), 202)
    current = letter(client, app_id)["current"]
    job_id = ok(client.get(f"/api/applications/{app_id}"))["job_id"]
    ok(client.post("/api/applications", json={"job_id": job_id, "applied_date": "2026-12-01",
                                              "submission_confirmed": True}), 201)
    state = letter(client, app_id)
    assert state["preparing"] is False and state["current"]["editable"] is False
    assert write(client, app_id).status_code == 409 and len(provider.calls) == 1
    assert client.patch(url(app_id, f"/drafts/{current['id']}"), json={"version": 1, "text": "Hi."}).status_code == 409
    assert client.post(url(app_id, f"/drafts/{current['id']}/download"), json={"version": 1}).status_code == 409
    assert client.get(url(app_id, f"/drafts/{current['id']}/preview")).status_code == 200  # still viewable


def test_limits_apply_before_any_request(client: TestClient, db_session: Session, writer: Any, app_id: str) -> None:
    provider = writer(reply(LETTER))
    app.dependency_overrides[get_generation_settings] = lambda: dataclasses.replace(SETTINGS, writer_model=DEAR.id)
    ok(write(client, app_id), 202)  # above the per-generation cost cap: refused before any request
    state = letter(client, app_id)
    assert state["current"] is None and state["failed"]["error_type"] == "cost_cap" and provider.calls == []
    app.dependency_overrides[get_generation_settings] = lambda: dataclasses.replace(SETTINGS, models=())
    refused = write(client, app_id)
    assert refused.status_code == 422 and provider.calls == []
    assert db_session.get(CoverLetter, uuid.UUID(app_id)) is None


def test_withdrawn_statements_are_sent_as_never_to_state_and_flagged(
        client: TestClient, writer: Any, app_id: str) -> None:
    job = ok(client.get(f"{PROFILE}/experience"))[0]
    ok(client.patch(f"{PROFILE}/experience/{job['id']}", json={
        "description": "- Maintained APIs\n- Cut API latency by 40%\n- Migrated the billing service to managed clusters"}))
    [old] = [s for s in ok(client.get(f"{PROFILE}/statements")) if s["text"].startswith("Migrated")]
    ok(client.post(f"{PROFILE}/statements/{old['id']}/retract"))
    provider = writer(reply({"paragraphs": [
        {"text": "I migrated the billing service to managed clusters at Fictional Analytics Co.", "facts": ["X1.1"]}]}))
    ok(write(client, app_id), 202)
    assert payload(provider)["withdrawn_statements"] == ["Migrated the billing service to managed clusters"]
    issues = letter(client, app_id)["current"]["report"]["issues"]
    assert [i["code"] for i in issues] == ["withdrawn_fact"]


# --- The renderer ---

CONTACT = {"first_name": "Jordan", "last_name": "Sample", "email": "jordan.sample@example.com", "phone": "+1 555 010 0199",
           "city": "Springfield", "region": "OR", "links": [{"kind": "github", "url": "https://github.com/jordan-sample-demo"}]}


def body(words: int) -> list[str]:
    sentence = "I maintained dependable APIs and improved their latency for the teams that relied on them every day."
    per = len(sentence.split())
    return [" ".join([sentence] * (words // per // 4 + 1))] * 4


def test_the_renderer_is_deterministic_one_page_for_a_normal_letter_and_never_truncates() -> None:
    letter_ = {"date": "December 21, 2026", "company": "Example Robotics", "position": "Backend Engineer",
               "paragraphs": body(380)}
    one = cover_letter_render.render("pdf", letter_, CONTACT)
    assert one == cover_letter_render.render("pdf", letter_, CONTACT)
    assert len(PdfReader(io.BytesIO(one)).pages) == 1
    long = cover_letter_render.render("pdf", {**letter_, "paragraphs": body(900)}, CONTACT)
    assert len(PdfReader(io.BytesIO(long)).pages) == 2 and pdf_text(long).count("every day") >= 30
    with pytest.raises(RenderError):
        cover_letter_render.render("docx", letter_, CONTACT)
    with pytest.raises(RenderError, match="can't show"):
        cover_letter_render.render("pdf", {**letter_, "paragraphs": ["Built 漢字 tooling."]}, CONTACT)


def test_the_letter_date_is_the_applicants_day_within_a_day_of_the_server() -> None:
    today = date(2026, 12, 21)
    assert cover_letters.letter_day(date(2026, 12, 20), today) == date(2026, 12, 20)
    assert cover_letters.letter_day(date(2026, 12, 25), today) == today and cover_letters.letter_day(None, today) == today
    assert cover_letter.letter_date(today) == "December 21, 2026"
