"""resume-draft-v7: written to maximize interview chances, starting from the applicant's original résumé (the master
résumé in the Document Library, contact details removed) with the complete job posting; rendered compact
(resume-render-v3). Fictional data, scripted model, the test database only."""

import io
import json
from typing import Any

from fastapi.testclient import TestClient
from pypdf import PdfReader
from sqlalchemy.orm import Session

from app.agent import resume_draft_v5 as v5
from app.agent import resume_versions as versions
from app.agent.resume_facts import evidence_from_json, evidence_to_json
from app.services import resume_documents, resume_render_v2, resume_render_v3
from app.services.resume_baseline import redact
from tests.resume_fixtures import FICTIONAL_RESUME, make_pdf
from tests.test_applicant_info import fill_profile, new_draft, ok
from tests.test_document_drafts import model, post, reply, url  # noqa: F401 (fixtures)
from tests.test_documents_api import up
from tests.test_resume_v5 import E, EXAMPLE

LONG_POSTING = "Responsibilities: build backend services. " + "Requirement: Java and distributed systems. " * 400 + "END-OF-POSTING"


def test_redaction_keeps_the_resume_and_removes_contact_details() -> None:
    text = "\n".join(FICTIONAL_RESUME)
    out = redact(text, ["Jordan", "Sample"])
    assert out.startswith("SUMMARY") and "Backend engineer who likes boring, reliable systems." in out
    for gone in ("jordan.sample@example.com", "(555) 010-0199", "linkedin.com", "github.com", "Jordan", "Sample"):
        assert gone not in out, gone
    assert "Springfield, OR | " not in out  # the contact header line (an employer's location below is résumé content)
    assert "Project at github.com/x and http://demo.app" not in redact("SKILLS\nProject at github.com/x and http://demo.app", [])


def test_v7_is_the_default_and_shares_v5_schema_checks_and_assembly() -> None:
    assert versions.PROMPT_VERSION == "resume-draft-v12"  # v8, v9, v10 (v9 + render-v4), v11 (interview-first), then v12 (measured length) replaced v7 as the default; v7 drafts keep v7
    parsed = versions.parse("resume-draft-v7", EXAMPLE)
    assert versions.check(E, parsed).model_dump() == v5.check(E, parsed).model_dump()
    assert versions.response_format("resume-draft-v7") == v5.response_format()
    assert resume_documents.renderer_for("resume-draft-v7") is resume_render_v3
    assert resume_documents.renderer_for("resume-draft-v6") is resume_render_v2  # earlier drafts keep their layout


def test_v7_instructions() -> None:
    p = v5.SYSTEM_PROMPT_V7
    for phrase in ("maximize the applicant's chances", "Improve and tailor it rather than rewriting it from scratch".lower(),
                   "transferable experience", "Do not remove valuable accomplishments simply", "advocate for the applicant",
                   "Before you answer, plan briefly against the original resume", "write the resume once", v5.PAGE_WORDS_V7,
                   "there is no fixed number of bullets or", "must fit on one page: a firm requirement",
                   "consolidate related accomplishments", "original resume's length and content density",
                   "Say each thing once", "Don't restate"):
        assert phrase.lower() in p.lower(), phrase
    assert "at most 2, with 2-3 bullets" not in p and "1-8 bullets each" not in p  # no quotas
    hard = v5.SYSTEM_PROMPT.split("Hard limits")[1].split("Other fields")[0]
    for line in hard.splitlines():  # v5's non-fabrication limits, word for word
        assert line in p, line


def test_messages_carry_the_whole_posting_the_original_resume_and_the_profile() -> None:
    ev = evidence_from_json({**evidence_to_json(E), "baseline_resume": "SUMMARY\nBackend engineer.\nSKILLS\nGrafanix"})
    system, user = versions.build_messages(ev, "Example Freight", "Backend Engineer", LONG_POSTING, "resume-draft-v7")
    payload = json.loads(user["content"])
    assert system["content"] == v5.SYSTEM_PROMPT_V7
    assert list(payload) == ["job_posting", "original_resume", "applicant_evidence"]
    assert payload["job_posting"]["description"] == LONG_POSTING  # complete (was cut at 12,000 characters)
    assert (payload["job_posting"]["company"], payload["job_posting"]["title"]) == ("Example Freight", "Backend Engineer")
    assert payload["original_resume"].startswith("SUMMARY") and payload["applicant_evidence"]["experience"]
    # A skill the original résumé lists is the applicant's own (no unsupported_skill finding).
    out = versions.parse("resume-draft-v7", {**EXAMPLE, "skill_groups": [{"category": "Platforms & Tools", "skills": ["Grafanix"]}]})
    assert "unsupported_skill" not in [i.code for i in versions.check(ev, out).issues]


def test_generation_sends_the_master_resume_without_contact_details(client: TestClient, db_session: Session,
                                                                      model: Any) -> None:  # noqa: F811
    fill_profile(client)
    doc = ok(up(client, make_pdf([FICTIONAL_RESUME]), title="Original resume"), 201)
    ok(client.patch(f"/api/documents/{doc['id']}", json={"is_master": True}))
    app_id = new_draft(client, "Example Freight")
    provider = model(reply(EXAMPLE))
    draft = ok(client.get(url(app_id, f"/{ok(post(client, app_id), 202)['id']}")))
    assert draft["prompt_version"] == "resume-draft-v12"  # v12 keeps v7's original résumé input
    sent = json.loads(provider.calls[0][1]["content"])
    assert "Backend engineer who likes boring, reliable systems." in sent["original_resume"]
    assert "jordan.sample@example.com" not in provider.calls[0][1]["content"] and "Jordan" not in sent["original_resume"]
    assert draft["evidence"]["baseline_resume"] == sent["original_resume"]  # frozen with the draft


def test_generation_without_a_master_resume_still_works(client: TestClient, model: Any) -> None:  # noqa: F811
    fill_profile(client)
    app_id = new_draft(client, "Example Freight")
    provider = model(reply(EXAMPLE))
    draft = ok(client.get(url(app_id, f"/{ok(post(client, app_id), 202)['id']}")))
    assert draft["status"] == "ready" and json.loads(provider.calls[0][1]["content"])["original_resume"] is None


def test_compact_renderer_fits_more_and_keeps_project_headings_concise() -> None:
    res = versions.assemble(E, versions.parse("resume-draft-v7", EXAMPLE), None, "resume-draft-v7").model_dump(mode="json")
    contact = {"first_name": "Sam", "last_name": "Example", "email": "sam@example.com"}
    text3 = " ".join(p.extract_text() for p in PdfReader(io.BytesIO(resume_render_v3.render("pdf", res, contact))).pages)
    text2 = " ".join(p.extract_text() for p in PdfReader(io.BytesIO(resume_render_v2.render("pdf", res, contact))).pages)
    project = res["projects"][0]
    assert project["title"] and project["title"] in text2 and project["title"] not in text3  # name only, then links
    assert resume_render_v3.render("pdf", res, contact) == resume_render_v3.render("pdf", res, contact)  # deterministic
    assert resume_render_v3.render("docx", res, contact)[:2] == b"PK"
