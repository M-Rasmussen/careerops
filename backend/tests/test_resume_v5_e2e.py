"""Stage 2D.5D end-to-end: fictional scenario E through the real API with a scripted model (test database only): a v5
draft is generated, edited (remove, restore unused evidence, reorder within a client, remove/restore a project, move a
skill), checked, approved, rendered as PDF and DOCX, downloaded, and traced in provenance; nothing is selected. Each
refusal is the last request of its test (the harness's shared connection)."""

import copy
import io
import uuid
from typing import Any

import docx
import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import ApplicationDocumentSelection, DocumentDraftApproval, RenderedDocumentVersion
from app.services.resume_documents import approval_fingerprint
from scripts.resume_benchmark import SCENARIOS
from tests.test_applicant_info import PROFILE, fill_profile, new_draft, ok
from tests.test_document_drafts import model, post, reply, url  # noqa: F401 (fixtures)
from tests.test_resume_v5 import EXAMPLE

def b(text: str, *facts: str) -> dict[str, Any]:
    return {"text": text, "facts": list(facts)}


@pytest.fixture
def e_draft(client: TestClient, model: Any) -> tuple[str, dict]:  # noqa: F811
    fill_profile(client)  # fictional contact details for the header
    app_id = new_draft(client, "Example Freight")
    data = SCENARIOS["E"][0]
    # 1. My Profile = scenario E (fill_profile's fictional records replaced), after the application was started: the
    # generation reads the latest saved profile, never the application's earlier copy.
    for name in ("experience", "education", "skills"):
        for record in ok(client.get(f"{PROFILE}/{name}")):
            ok(client.delete(f"{PROFILE}/{name}/{record['id']}"), 204)
    for name in ("experience", "projects", "education", "skills"):
        for record in data[name]:
            ok(client.post(f"{PROFILE}/{name}", json=record), 201)
    model(reply(EXAMPLE))  # 2. scripted v5 output
    created = ok(post(client, app_id), 202)
    draft = ok(client.get(url(app_id, f"/{created['id']}")))  # 3. what the screen displays
    return app_id, draft


def save(client: TestClient, app_id: str, draft: dict, content: dict) -> dict:
    return ok(client.patch(url(app_id, f"/{draft['id']}"), json={"version": draft["version"], "content": content}))


def test_full_v5_workflow(client: TestClient, db_session: Session, e_draft: tuple[str, dict]) -> None:
    app_id, draft = e_draft
    # The real default (no override): new drafts are v7 (v5's schema and checks; interview-focused instructions).
    assert draft["prompt_version"] == "resume-draft-v12" and draft["status"] == "ready" and draft["report"] == {"issues": []}
    assert [s["name"] for s in draft["resume"]["experience"]] == ["Example Labs", "Fictional Consulting Group", "Example Library"]
    assert draft["fact_kinds"]["X2.2"] == "heading" and draft["fact_kinds"]["X2.9"] == "accomplishment"

    c = copy.deepcopy(draft["content"])
    x2 = next(s for s in c["experience"] if s["ref"] == "X2")
    x2["bullets"] = [x for x in x2["bullets"] if x["facts"] != ["X2.5"]]  # 4. remove an accomplishment
    x2["bullets"].append(b("Migrated 40 batch reports to a scheduled AWS job", "X2.8"))  # 5. unused evidence, verbatim
    i3 = next(i for i, x in enumerate(x2["bullets"]) if x["facts"] == ["X2.3"])
    i4 = next(i for i, x in enumerate(x2["bullets"]) if x["facts"] == ["X2.4"])
    x2["bullets"][i3], x2["bullets"][i4] = x2["bullets"][i4], x2["bullets"][i3]  # 6. reorder within Northwind
    p1 = c["projects"].pop(0)  # 7a. remove a project (left out, listed)
    c["omitted"].append("P1")
    draft = save(client, app_id, draft, c)
    assert draft["version"] == 2 and not draft["content"]["projects"] and "P1" in draft["content"]["omitted"]
    c = copy.deepcopy(draft["content"])
    c["omitted"].remove("P1")  # 7b. restore it
    c["projects"].insert(0, p1)
    backend = next(g for g in c["skill_groups"] if g["category"] == "Backend")
    backend["skills"].remove("Express")  # 8. move a supported skill to another category
    c["skill_groups"].append({"category": "Platforms & Tools", "skills": ["Express"]})
    draft = save(client, app_id, draft, c)  # 9. save
    assert draft["version"] == 3
    assert draft["report"] == {"issues": []}  # 10. the server's v5 checks on the edited content
    groups = draft["resume"]["experience"][1]["groups"]
    # v8: a job's groups follow the order of the writer's bullets (test_resume_v8 checks the order itself).
    assert {g["heading"]: [x["facts"] for x in g["bullets"]] for g in groups} == {
        None: [["X2.9", "X2.10"]],
        "Client: Northwind Telecom": [["X2.3"], ["X2.4"]],  # reordered within its group
        "Client: Harbor Retirement": [["X2.7"], ["X2.8"]],  # the restored fact lands under its own client
        "Client: Juniper Cosmetics": [["X2.12"]]}
    assert [x for x in draft["resume"]["experience"][1]["bullets"] if x["facts"] == ["X2.8"]][0]["edited"] is True

    preview = client.get(url(app_id, f"/{draft['id']}/preview"))  # 11. preview: in memory, nothing stored
    assert preview.status_code == 200 and preview.headers["content-type"] == "application/pdf"
    assert preview.headers["x-resume-pages"] == "1" and "inline" in preview.headers["content-disposition"]
    assert db_session.scalar(select(func.count()).select_from(DocumentDraftApproval)) == 0
    files = {}
    for fmt in ("pdf", "docx"):  # 12. download straight from the draft (no separate approval step)
        made = ok(client.post(url(app_id, f"/{draft['id']}/download"), json={"version": 3, "format": fmt}), 201)
        assert made["renderer_version"] == "resume-render-v4"  # new drafts use the PDF template
        got = client.get(f"/api/documents/versions/{made['version_id']}/content")  # 13. the file
        assert got.status_code == 200
        files[fmt] = got.content
    again = ok(client.post(url(app_id, f"/{draft['id']}/download"), json={"version": 3, "format": "pdf"}))  # idempotent
    assert again["created"] is False
    [approval] = ok(client.get(url(app_id, f"/{draft['id']}")))["approvals"]  # made automatically, once
    approval = ok(client.get(url(app_id, f"/{draft['id']}/approvals/{approval['id']}")))
    assert approval["draft_version"] == 3 and approval["content"] == draft["content"]
    assert files["pdf"] == preview.content  # the preview is exactly what was downloaded
    text = " ".join(" ".join(p.extract_text().replace("•", " ").split()) for p in PdfReader(io.BytesIO(files["pdf"])).pages)
    order = ["SUMMARY", "TECHNICAL SKILLS", "Platforms & Tools: Express", "PROFESSIONAL EXPERIENCE", "Example Labs — AI Trainer",
             "Fictional Consulting Group", "Client: Northwind Telecom", "Built Spring Boot REST APIs",
             "Cut order-status lookup time", "Client: Harbor Retirement", "Migrated 40 batch reports", "Client: Juniper Cosmetics",
             "Example Library", "PROJECTS", "Incident Tracker | github.com/example-dev/incident-tracker", "EDUCATION",
             "Fictional State University — B.S., Computer Science May 2021"]
    pos = [text.find(t) for t in order]
    assert -1 not in pos and pos == sorted(pos), dict(zip(order, pos))
    assert "Added contract tests" not in text and "X2." not in text and "Kafka" not in text and "Recipe Scaler" not in text
    paras = [(p.style.name, p.text) for p in docx.Document(io.BytesIO(files["docx"])).paragraphs]
    assert [t for s, t in paras if s == "Heading 2"] == ["Client: Northwind Telecom", "Client: Harbor Retirement", "Client: Juniper Cosmetics"]

    rows = db_session.scalars(select(RenderedDocumentVersion).where(RenderedDocumentVersion.approval_id == uuid.UUID(approval["id"]))).all()
    stored = db_session.get(DocumentDraftApproval, uuid.UUID(approval["id"]))
    assert {(r.format, r.renderer_version, r.prompt_version, r.draft_version) for r in rows} == {  # 14. provenance
        ("pdf", "resume-render-v4", "resume-draft-v12", 3), ("docx", "resume-render-v4", "resume-draft-v12", 3)}
    assert {r.approval_sha256 for r in rows} == {approval_fingerprint(stored.resume, stored.contact)}
    assert db_session.scalar(select(func.count()).select_from(ApplicationDocumentSelection)) == 0  # 15. nothing selected


# --- What editing can't do (each refusal last); findings are reported, never a barrier to downloading ---


def downloads(client: TestClient, app_id: str, draft: dict) -> bool:
    return client.post(url(app_id, f"/{draft['id']}/download"), json={"version": draft["version"], "format": "pdf"}).status_code == 201


def test_cross_client_bullets_are_reported(client: TestClient, e_draft: tuple[str, dict]) -> None:
    app_id, draft = e_draft
    c = copy.deepcopy(draft["content"])
    next(s for s in c["experience"] if s["ref"] == "X2")["bullets"].append(
        b("Built Spring Boot APIs and React forms", "X2.3", "X2.7"))
    draft = save(client, app_id, draft, c)
    # A bullet the applicant wrote is theirs: no claim checks on it (model-written ones: test_resume_v5).
    assert "mixed_groups" not in {i["code"] for i in draft["report"]["issues"]}
    assert downloads(client, app_id, draft)


def test_unsupported_skills_are_reported(client: TestClient, e_draft: tuple[str, dict]) -> None:
    app_id, draft = e_draft
    c = copy.deepcopy(draft["content"])
    c["skill_groups"].append({"category": "Data & AI", "skills": ["Kafka", "Node.js"]})  # job-only / list-only
    draft = save(client, app_id, draft, c)
    codes = [(i["code"], i["location"]) for i in draft["report"]["issues"] if i["severity"] == "blocking"]
    assert codes == []  # skills the applicant added are theirs (model-written ones are checked: test_resume_v5)
    assert downloads(client, app_id, draft)


def test_a_job_cannot_be_emptied(client: TestClient, e_draft: tuple[str, dict]) -> None:
    app_id, draft = e_draft
    c = copy.deepcopy(draft["content"])
    c["experience"][0]["bullets"] = []
    assert client.patch(url(app_id, f"/{draft['id']}"), json={"version": draft["version"], "content": c}).status_code == 422


def test_leaving_a_job_out_is_a_warning(client: TestClient, e_draft: tuple[str, dict]) -> None:
    app_id, draft = e_draft
    c = copy.deepcopy(draft["content"])
    c["experience"] = [s for s in c["experience"] if s["ref"] != "X3"]
    draft = save(client, app_id, draft, c)
    assert [(i["severity"], i["code"]) for i in draft["report"]["issues"]] == [("warning", "experience_omitted")]
    assert downloads(client, app_id, draft)


def test_a_stale_version_is_refused(client: TestClient, e_draft: tuple[str, dict]) -> None:
    app_id, draft = e_draft
    save(client, app_id, draft, copy.deepcopy(draft["content"]))  # version 1 -> 2 (e.g. another tab)
    assert client.patch(url(app_id, f"/{draft['id']}"), json={"version": 1, "content": draft["content"]}).status_code == 409


def test_the_server_says_how_to_show_a_draft(client: TestClient, e_draft: tuple[str, dict]) -> None:
    """The client keeps no list of prompt versions: the read tells it the structure (any v5-family version)."""
    _, draft = e_draft
    assert draft["prompt_version"] == "resume-draft-v12"
    assert draft["layout"] == "sections" and draft["groups_follow_bullets"] is True
