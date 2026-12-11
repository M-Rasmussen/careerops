"""Stage 2D.5C: resume-render-v2 for resume-draft-v5 approvals, renderer choice and provenance, the read-only page
estimate and the v5 review aids. Fictional data only; output checked with independent parsers (pypdf, python-docx,
zipfile). Visual checks were made separately; these tests don't claim to prove visual quality."""

import copy
import hashlib
import io
import re
import uuid
import zipfile
from typing import Any

import docx
import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agent.resume_draft_v5 import ResumeDraftOutputV5, assemble, review_aids
from app.agent.resume_facts import build_evidence
from app.models import ApplicationDocumentSelection, Document, RenderedDocumentVersion
from app.schemas import ApplicantSnapshot
from app.services import document_drafts as service
from app.services import resume_render, resume_render_v2
from app.services.resume_documents import renderer_for
from app.services.resume_render import RenderError
from scripts.resume_benchmark import SCENARIOS
from tests.test_applicant_info import ok
from tests.test_document_drafts import app_id, generated, model, post, reply, url  # noqa: F401 (fixtures)
from tests.test_resume_render import CONTACT, RESUME
from tests.test_resume_v5 import EXAMPLE, V5_PROFILE_OUTPUT

E = build_evidence(ApplicantSnapshot.model_validate(SCENARIOS["E"][0]))
V5_RESUME = assemble(E, ResumeDraftOutputV5.model_validate(EXAMPLE)).model_dump(mode="json")


def pdf_text(data: bytes) -> str:
    return " ".join(" ".join(p.extract_text().replace("•", " ").split()) for p in PdfReader(io.BytesIO(data)).pages)


def paragraphs(data: bytes) -> list[tuple[str, str]]:
    return [(p.style.name, p.text) for p in docx.Document(io.BytesIO(data)).paragraphs]


# --- v1 stays byte-for-byte what it was ---

V1_SHA = {"pdf": "d2a5ea828b4fe033eb471284401a8b344c634ddea5e6ca4463d5c6bc2fb8151c",
          "docx": "cb747725712f137f2fe2731bc038b644b13443581ca0d9aa64799245fd188ef5"}  # recorded before 2D.5C


def test_renderer_v1_output_is_unchanged() -> None:
    assert resume_render.RENDERER_VERSION == "resume-render-v1"
    for fmt, sha in V1_SHA.items():
        assert hashlib.sha256(resume_render.render(fmt, RESUME, CONTACT)).hexdigest() == sha, fmt


def test_v5_approvals_use_v2_and_every_earlier_version_keeps_v1() -> None:
    assert renderer_for("resume-draft-v5") is resume_render_v2 and resume_render_v2.RENDERER_VERSION == "resume-render-v2"
    for version in ("resume-draft-v2", "resume-draft-v3", "resume-draft-v4"):
        assert renderer_for(version) is resume_render


# --- v2 output ---


def test_v2_is_deterministic() -> None:
    for fmt in ("pdf", "docx"):
        assert resume_render_v2.render(fmt, V5_RESUME, CONTACT) == resume_render_v2.render(fmt, V5_RESUME, CONTACT), fmt


def test_v2_pdf_shows_the_structured_resume_on_one_page() -> None:
    data = resume_render_v2.render("pdf", V5_RESUME, CONTACT)
    reader = PdfReader(io.BytesIO(data))
    assert len(reader.pages) == 1 and resume_render_v2.page_count(V5_RESUME, CONTACT) == 1
    text = pdf_text(data)
    order = ["Morgan Testwell", "SUMMARY", "Backend engineer who builds Java and Spring Boot REST APIs", "TECHNICAL SKILLS",
             "Languages: Java, Python", "Backend: Spring Boot, Express", "Databases: PostgreSQL", "Cloud & DevOps: AWS, Jenkins",
             "PROFESSIONAL EXPERIENCE", "Example Labs — AI Trainer", "Aug 2026 – Present",
             "Fictional Consulting Group — Software Engineer, Analyst → Senior Analyst", "Jun 2021 – Dec 2025",
             "Mentored two analysts and wrote the release runbook", "Client: Northwind Telecom",
             "Cut order-status lookup time from 2 seconds to 300 ms", "Client: Harbor Retirement", "Built React forms",
             "Client: Juniper Cosmetics", "Fixed checkout defects", "Example Library — IT Assistant", "PROJECTS",
             "Incident Tracker — Personal project", "GitHub: github.com/example-dev/incident-tracker | Live demo: incidents.example.com",
             "Built the Express API", "EDUCATION", "Fictional State University — B.S., Computer Science May 2021"]
    positions = [text.find(t) for t in order]
    assert -1 not in positions and positions == sorted(positions), dict(zip(order, positions))
    for internal in ("X2.", "P2", "Kafka", "No Kafka", "omitted", "resume-draft", "Recipe Scaler", "Sep 2017"):
        assert internal not in text, internal
    links = [a["/A"]["/URI"] for page in reader.pages for a in (o.get_object() for o in page.get("/Annots", []))]
    assert links == ["https://github.com/morgan-testwell-demo", "https://github.com/example-dev/incident-tracker",
                     "https://incidents.example.com/"]
    meta = reader.metadata
    assert meta.title == "Resume" and not meta.author and "ReportLab" not in str(meta.producer or "")


def test_v2_docx_has_the_same_structure_as_editable_text() -> None:
    data = resume_render_v2.render("docx", V5_RESUME, CONTACT)
    paras = paragraphs(data)
    assert [t for s, t in paras if s == "Heading 1"] == ["SUMMARY", "TECHNICAL SKILLS", "PROFESSIONAL EXPERIENCE", "PROJECTS",
                                                         "EDUCATION"]
    assert [t for s, t in paras if s == "Heading 2"] == ["Client: Northwind Telecom", "Client: Harbor Retirement",
                                                         "Client: Juniper Cosmetics"]
    assert ("Normal", "Languages: Java, Python") in paras
    assert ("Normal", "Fictional Consulting Group — Software Engineer, Analyst → Senior Analyst\tJun 2021 – Dec 2025") in paras
    assert ("Normal", "Fictional State University — B.S., Computer Science\tMay 2021") in paras
    bullets = [t for s, t in paras if s == "List Bullet"]
    assert bullets == [b["text"] for job in (*V5_RESUME["experience"], *V5_RESUME["projects"])
                       for g in job["groups"] for b in g["bullets"]]
    archive = zipfile.ZipFile(io.BytesIO(data))
    rels = archive.read("word/_rels/document.xml.rels")
    for url in (b"https://github.com/example-dev/incident-tracker", b"https://incidents.example.com/"):
        assert b'Target="' + url + b'" TargetMode="External"' in rels
    blob = b"".join(archive.read(n) for n in archive.namelist())
    for marker in (b"python-docx", b"X2.2", b"Kafka", b"P2"):
        assert marker not in blob, marker
    assert {i.date_time for i in archive.infolist()} == {(1980, 1, 1, 0, 0, 0)}


def test_long_resumes_take_more_pages_and_lose_nothing() -> None:
    long = copy.deepcopy(V5_RESUME)
    extra = [f"Fictional result {i}: naïve café “ordering” — €12k → €9k, ≤ 50 ms, Zürich" for i in range(5)]
    for job in long["experience"]:
        for g in job["groups"]:
            g["bullets"] += [{"text": t, "facts": [], "edited": False} for t in extra]
    long["skill_groups"].append({"category": "Platforms & Tools", "skills": [f"Very long fictional platform name {i}" for i in range(12)]})
    data = resume_render_v2.render("pdf", long, CONTACT)
    assert len(PdfReader(io.BytesIO(data)).pages) >= 2
    text = pdf_text(data)
    expected = [b["text"] for job in long["experience"] for g in job["groups"] for b in g["bullets"]]
    positions = [text.find(t) for t in expected]
    assert -1 not in positions  # nothing dropped; Unicode intact
    assert "Very long fictional platform name 11" in text


def test_missing_optional_sections_and_dates_leave_no_empty_artifacts() -> None:
    sparse = {"summary": [], "skill_groups": [], "skills": [], "projects": [], "education": [{"institution": "Fictional State University"}],
              "experience": [{"name": "Kestrel Freight Co.", "title": None, "dates": "", "location": None, "links": [],
                              "groups": [{"heading": None, "bullets": [{"text": "Built the driver check-in API"}]},
                                         {"heading": "Client: Empty", "bullets": []}]}]}
    assert pdf_text(resume_render_v2.render("pdf", sparse, {"first_name": "Riley"})) == \
        "Riley PROFESSIONAL EXPERIENCE Kestrel Freight Co. Built the driver check-in API EDUCATION Fictional State University"
    assert [t for _, t in paragraphs(resume_render_v2.render("docx", sparse, {}))] == [
        "PROFESSIONAL EXPERIENCE", "Kestrel Freight Co.", "Built the driver check-in API", "EDUCATION", "Fictional State University"]


def test_graduation_date_unsafe_links_and_unsupported_characters() -> None:
    assert resume_render_v2._graduation("Sep 2017 – May 2021") == "May 2021" and resume_render_v2._graduation("") is None
    unsafe = copy.deepcopy(V5_RESUME)
    unsafe["projects"][0]["links"] = [{"kind": "demo", "url": "javascript:alert(1)"}]
    assert resume_render_v2.layout(unsafe, CONTACT).projects[0].links == ()
    cjk = {**V5_RESUME, "skill_groups": [{"category": "Languages", "skills": ["中文"]}]}
    with pytest.raises(RenderError, match="U\\+4E2D"):
        resume_render_v2.render("pdf", cjk, CONTACT)
    assert ("Normal", "Languages: 中文") in paragraphs(resume_render_v2.render("docx", cjk, CONTACT))


# --- Review aids ---


def test_review_aids_read_facts_like_v5_and_offer_only_supported_skills() -> None:
    aids = review_aids(E)
    kinds = aids["fact_kinds"]
    assert (kinds["X2.2"], kinds["X2.9"], kinds["X2.1"], kinds["X1.1"]) == ("heading", "accomplishment", "accomplishment",
                                                                           "accomplishment")
    names = [o["name"] for o in aids["skill_options"]]
    assert names[:9] == ["Java", "Python", "Spring Boot", "React", "PostgreSQL", "AWS", "Jenkins", "Git", "Internal Fictional Tool"]
    assert {"Express", "Docker", "REST APIs"} <= set(names)  # shown in a record's facts
    assert not {"Node.js", "Swift", "Kafka", "Excel"} & set(names)  # only listed, or only in the job
    keys = [o["key"] for o in aids["skill_options"]]
    assert len(keys) == len(set(keys))
    assert {o["name"]: o["category"] for o in aids["skill_options"]}["Internal Fictional Tool"] is None


# --- Through the API: a v5 draft from review to stored documents ---


def v5_draft(client: TestClient, app_id: str, model: Any, monkeypatch: pytest.MonkeyPatch) -> dict:  # noqa: F811
    monkeypatch.setattr(service, "PROMPT_VERSION", "resume-draft-v5")  # explicit (also the default since Stage 2D.5G)
    model(reply(V5_PROFILE_OUTPUT))
    created = ok(post(client, app_id), 202)
    return ok(client.get(url(app_id, f"/{created['id']}")))


def test_v5_draft_review_estimate_approval_and_documents(client: TestClient, db_session: Session, app_id: str, model: Any,  # noqa: F811
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    draft = v5_draft(client, app_id, model, monkeypatch)
    assert draft["fact_kinds"] == {"X1.1": "accomplishment", "X2.1": "accomplishment"}
    assert [o["name"] for o in draft["skill_options"]] == ["Python"]
    documents_before = db_session.scalar(select(func.count()).select_from(Document))

    estimate = ok(client.get(url(app_id, f"/{draft['id']}/page-estimate")))
    assert estimate == {"pages": 1, "renderer_version": "resume-render-v2", "draft_version": 1}
    assert db_session.scalar(select(func.count()).select_from(Document)) == documents_before  # nothing stored

    approval = ok(client.post(url(app_id, f"/{draft['id']}/approve"), json={"version": 1}), 201)
    made = {}
    for fmt in ("pdf", "docx"):
        made[fmt] = ok(client.post(url(app_id, f"/{draft['id']}/approvals/{approval['id']}/documents"), json={"format": fmt}), 201)
        assert made[fmt]["renderer_version"] == "resume-render-v2" and made[fmt]["created"] is True
    again = ok(client.post(url(app_id, f"/{draft['id']}/approvals/{approval['id']}/documents"), json={"format": "pdf"}))
    assert (again["created"], again["version_id"]) == (False, made["pdf"]["version_id"])  # idempotent per renderer version
    rows = db_session.scalars(select(RenderedDocumentVersion).where(RenderedDocumentVersion.approval_id == uuid.UUID(approval["id"]))).all()
    assert {(r.format, r.renderer_version, r.prompt_version) for r in rows} == {
        ("pdf", "resume-render-v2", "resume-draft-v5"), ("docx", "resume-render-v2", "resume-draft-v5")}
    assert db_session.scalar(select(func.count()).select_from(ApplicationDocumentSelection)) == 0  # never selected
    pdf = client.get(f"/api/documents/versions/{made['pdf']['version_id']}/content")
    assert pdf.status_code == 200 and "Fictional Analytics Co." in pdf_text(pdf.content)
    assert re.search(r"PROFESSIONAL EXPERIENCE Fictional Analytics Co\. — Software Engineer", pdf_text(pdf.content))
    listed = ok(client.get(url(app_id, f"/{draft['id']}")))["approvals"][0]["documents"]
    assert {d["renderer_version"] for d in listed} == {"resume-render-v2"}


def test_v4_drafts_keep_renderer_v1_and_the_estimate_uses_it(client: TestClient, app_id: str, model: Any,  # noqa: F811
                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "PROMPT_VERSION", "resume-draft-v4")  # a v4 draft (the default until Stage 2D.5G)
    draft = generated(client, app_id, reply(), model=model)
    assert draft["fact_kinds"] is None and draft["skill_options"] is None
    assert ok(client.get(url(app_id, f"/{draft['id']}/page-estimate")))["renderer_version"] == "resume-render-v1"
    approval = ok(client.post(url(app_id, f"/{draft['id']}/approve"), json={"version": 1}), 201)
    made = ok(client.post(url(app_id, f"/{draft['id']}/approvals/{approval['id']}/documents"), json={"format": "pdf"}), 201)
    assert made["renderer_version"] == "resume-render-v1"


def test_page_estimate_of_an_unknown_draft_is_404(client: TestClient, app_id: str) -> None:
    assert client.get(url(app_id, f"/{uuid.uuid4()}/page-estimate")).status_code == 404
