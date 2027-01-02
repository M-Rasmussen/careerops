"""Phase 2: resume-render-v4 (new drafts: resume-draft-v10 / resume-revise-v4): structured employment headings, the
modern technical design in PDF and DOCX, links, hanging bullets, measurement, and heading requests checked against the rendered
heading. Fictional fixtures only; no model calls."""

import io
import json
import re
import uuid
import zipfile
from typing import Any, Callable

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader
from sqlalchemy.orm import Session

from app.agent import resume_draft_v5 as v5
from app.agent.resume_facts import evidence_from_json, evidence_to_json
from app.agent.revision_check import ChecklistItem, verify
from app.services import resume_documents, resume_preparation, resume_render_v3
from app.services import resume_render_v4 as r4
from tests.test_ai_usage import CHEAP, SETTINGS, factory  # noqa: F401 (fixture)
from tests.test_applicant_info import PROFILE, new_draft, ok
from tests.test_conversations import answer, send, url
from tests.test_document_drafts import model, reply  # noqa: F401 (fixture)
from tests.test_resume_assistant import prep_url, work
from tests.test_resume_evidence_review import JOB
from tests.test_resume_v8 import FIRST, b, change

CONTACT = {"first_name": "Sam", "last_name": "Example", "city": "Springfield", "region": "IL",
           "email": "sam.example@example.com", "phone": "(555) 010-0199",
           "links": [{"url": "https://www.linkedin.com/in/sam-example-0123456789abcdef/"},
                     {"url": "https://github.com/sam-example"}]}


def job(name: str, title: str | None, dates: str, bullets: list[str], groups: list[str] | None = None,
        employment_type: str | None = None, location: str | None = None) -> dict[str, Any]:
    heads = groups or [None]  # type: ignore[list-item]
    per = max(1, len(bullets) // len(heads))
    return {"ref": "X1", "record_id": str(uuid.uuid4()), "name": name, "title": title, "dates": dates, "location": location,
            "employment_type": employment_type, "links": [], "bullets": [{"text": t} for t in bullets],
            "groups": [{"heading": h, "bullets": [{"text": t} for t in bullets[i * per:(i + 1) * per or None]]}
                       for i, h in enumerate(heads)]}


def project(name: str, bullets: list[str], links: list[tuple[str, str]], dates: str = "") -> dict[str, Any]:
    return {"name": name, "title": "Personal Project — Developer", "dates": dates, "bullets": [{"text": t} for t in bullets],
            "groups": [{"heading": None, "bullets": [{"text": t} for t in bullets]}],
            "links": [{"kind": k, "url": u} for k, u in links]}


LONG = ("Designed and delivered a reusable component library adopted by four product teams, replacing duplicated "
        "form logic and cutting new-screen development time by roughly a third")


def resume(jobs: int = 2, bullets: int = 4, projects: int = 1) -> dict[str, Any]:
    experience = [job("Example Staffing", "AI Trainer / Generalist Expert", "Aug 2026 – Present",
                      [f"{LONG} ({i})" for i in range(bullets)], employment_type="Contract")]
    experience += [job(f"Example Consulting {n}", "Software Engineer, Analyst → Senior Analyst", "Jun 2016 – Dec 2025",
                       [f"{LONG} [{n}.{i}]" for i in range(bullets * 2)], groups=["Client: Example Bank", "Client: Example Telecom"],
                       employment_type="Full-time") for n in range(1, jobs)]
    return {"summary": [{"text": "Software engineer with enterprise application and test automation experience."}],
            "skill_groups": [{"category": "Languages", "skills": ["Java", "Python", "TypeScript"]},
                             {"category": "Databases", "skills": ["PostgreSQL"]},
                             {"category": "Testing", "skills": ["Selenium", "TestNG"]}],
            "skills": ["Java", "Python"], "experience": experience,
            "projects": [project(f"Example Monitoring System With A Deliberately Long Project Name {n}",
                                 [LONG], [("repository", "https://github.com/sam-example/monitoring"),
                                          ("demo", "https://monitoring.example.com/")]) for n in range(projects)],
            "education": [{"institution": "Example State University", "degree": "Bachelor of Science",
                           "field_of_study": "Computer Science", "dates": "Sep 2012 – May 2016"}]}


def text(pdf: bytes) -> str:
    return "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf)).pages)


def uris(pdf: bytes) -> set[str]:
    out = set()
    for page in PdfReader(io.BytesIO(pdf)).pages:
        for a in page.get("/Annots") or []:
            action = a.get_object().get("/A")
            if action and "/URI" in action:
                out.add(str(action["/URI"]))
    return out


# --- Structured headings ---

def test_headings_show_the_recorded_designation_and_promotions_as_text() -> None:
    assert r4.display_title("Software Engineer, Analyst → Senior Analyst") == "Software Engineer, Analyst to Senior Analyst"
    assert r4.display_title("Analyst -> Senior Analyst") == "Analyst to Senior Analyst"
    assert r4.designation("Contract", "AI Trainer / Generalist Expert") == "Contract"
    assert r4.designation("contractor", "Developer") == "Contract"
    assert r4.designation("Contract", "Contract Software Engineer") is None  # the title already says it
    assert r4.designation("Internship", "Software Engineering Intern") is None
    assert r4.designation("Full-time", "Developer") is None and r4.designation(None, "Developer") is None
    assert r4.designation("Volunteer-ish", "Developer") is None  # unknown types are never shown or guessed
    assert r4.job_heading({"name": "Example Staffing", "title": "AI Trainer / Generalist Expert",
                           "employment_type": "Contract"}) == ("Example Staffing", "AI Trainer / Generalist Expert (Contract)")
    assert r4.job_heading({"name": "Example Co", "title": None, "employment_type": "Contract"}) == ("Example Co", "(Contract)")
    assert r4.job_heading({"name": "Example Co", "title": "Developer"}) == ("Example Co", "Developer")  # older résumés


def test_employment_type_is_frozen_with_the_draft_evidence(client: TestClient, db_session: Session) -> None:
    from app.services import profile_evidence
    ok(client.patch(PROFILE, json={"first_name": "Sam", "last_name": "Example"}))
    ok(client.post(f"{PROFILE}/experience", json={"employer": "Example Staffing", "title": "AI Trainer",
                                                  "employment_type": "Contract", "start_year": 2026, "description": JOB}), 201)
    evidence = profile_evidence.current_evidence(db_session)
    assert evidence.experience[0].employment_type == "Contract"
    stored = json.loads(json.dumps(evidence_to_json(evidence)))
    assert stored["experience"][0]["employment_type"] == "Contract"
    assert evidence_from_json(stored).experience[0].employment_type == "Contract"
    del stored["experience"][0]["employment_type"]  # evidence stored before Phase 2: unknown, never inferred
    assert evidence_from_json(stored).experience[0].employment_type is None
    out = v5.ResumeDraftOutputV5.model_validate({**FIRST, "projects": [], "experience": [
        {"ref": "X1", "bullets": [b("Converted 50+ legacy process automations to flows", "X1.2")]}]})
    section = v5.assemble(evidence, out, None, "resume-draft-v9").experience[0]
    assert section.employment_type == "Contract"


# --- Rendering ---

def test_renders_a_searchable_linked_one_page_pdf() -> None:
    pdf = r4.render("pdf", resume(), CONTACT)
    reader = PdfReader(io.BytesIO(pdf))
    assert len(reader.pages) == 1 and [float(x) for x in reader.pages[0].mediabox[2:]] == [612, 792]  # US Letter
    body = re.sub(r"\s+", " ", text(pdf))
    assert "Example Staffing — AI Trainer / Generalist Expert (Contract)" in body
    assert "Software Engineer, Analyst to Senior Analyst" in body and "→" not in body
    assert "Full-time" not in body  # not worth stating
    assert {"mailto:sam.example@example.com", "https://github.com/sam-example",
            "https://www.linkedin.com/in/sam-example-0123456789abcdef/", "https://github.com/sam-example/monitoring",
            "https://monitoring.example.com/"} <= uris(pdf)
    assert "github.com/sam-example/monitoring · Live demo" in body  # the repository address is visible
    assert "Personal Project" not in body  # no generic project role
    assert r4.render("pdf", resume(), CONTACT) == pdf  # deterministic
    fonts = {str(f.get_object()["/BaseFont"]) for f in reader.pages[0]["/Resources"]["/Font"].values()}
    # Embedded subsets of Carlito (ReportLab also lists an unused standard Helvetica for its initial state).
    assert "+Carlito-Regular" in " ".join(fonts) and "+Carlito-Bold" in " ".join(fonts)


def _lines(pdf: bytes) -> list[tuple[float, float, str]]:
    """(y, x, text) of each text run on page 1, top to bottom."""
    runs: list[tuple[float, float, str]] = []
    PdfReader(io.BytesIO(pdf)).pages[0].extract_text(
        visitor_text=lambda t, cm, tm, fd, fs: runs.append((round(tm[5] + cm[5], 1), round(tm[4] + cm[4], 2), t))
        if t.strip() else None)
    return sorted(runs, key=lambda r: (-r[0], r[1]))


def test_project_links_share_the_heading_line_only_when_they_fit() -> None:
    repo, demo = ("repository", "https://github.com/sam-example/monitoring"), ("demo", "https://monitoring.example.com/")
    short = project("Monitor", ["Built it."], [repo, demo], dates="Jul 2026 – Jul 2026")
    long = project("Example Monitoring System With A Deliberately Long Project Name For Wrapping",
                   ["Built it."], [repo, demo], dates="Nov 2026 – Ongoing")
    lay = r4.layout({"projects": [short, long]}, {})
    assert [e.right for e in lay.projects] == ["Jul 2026", "Nov 2026 – Ongoing"]  # one month reads once
    assert [r4.links_inline(e) for e in lay.projects] == [True, False]
    pdf = r4.render("pdf", {"projects": [short, long]}, {"first_name": "A"})
    rows: dict[float, list[str]] = {}
    for y, _, t in _lines(pdf):
        rows.setdefault(y, []).append(t)
    joined = [re.sub(r"\s+", " ", "".join(v)).strip() for _, v in sorted(rows.items(), reverse=True)]
    assert any(r.startswith("Monitor | github.com/sam-example/monitoring · Live demo") and r.endswith("Jul 2026")
               for r in joined), joined
    i = next(i for i, r in enumerate(joined) if r.startswith("Example Monitoring System"))
    assert joined[i].endswith("Nov 2026 – Ongoing") and "github" not in joined[i]
    assert joined[i + 1] == "github.com/sam-example/monitoring · Live demo"  # its own line, before the bullets
    docx = re.sub(r"<[^>]+>", "", re.sub(r"<w:tab/>", "\t", zipfile.ZipFile(io.BytesIO(r4.render("docx", {"projects": [short, long]}, {}))).read(
        "word/document.xml").decode()))
    assert "Monitor  |  github.com/sam-example/monitoring · Live demo\tJul 2026" in docx


def test_wrapped_bullet_lines_align_with_the_first_line() -> None:
    one = {"summary": [], "skill_groups": [], "projects": [], "education": [],
           "experience": [job("Example Co", "Engineer", "2020 – 2021", ["Mmmm " + "word " * 40 + "end"])]}
    xs = [x for _, x, t in _lines(r4.render("pdf", one, {"first_name": "A"})) if t.strip() != "•"]
    lines = sorted(x for x in xs if x < 200)[-2:]  # the bullet's first and wrapped lines (the dates sit far right)
    expected = r4.DESIGN.margins[0] * 72 + 6 + r4.bullet_indent()  # margin + frame padding + the hanging indent
    assert lines == [pytest.approx(expected, abs=0.01)] * 2, lines


def test_contact_line_shortens_only_the_links_it_must() -> None:
    lay = r4.layout(resume(), CONTACT)
    shown = [s for s, _ in r4.contact_line(lay)]
    assert "sam.example@example.com" in shown and "(555) 010-0199" in shown  # never shortened
    assert all(u for s, u in r4.contact_line(lay) if s in ("LinkedIn", "GitHub"))  # destinations kept
    short = {**CONTACT, "links": [{"url": "https://github.com/sam"}]}
    assert [s for s, _ in r4.contact_line(r4.layout(resume(), short))][-1] == "github.com/sam"


def test_fixtures_short_normal_dense_and_missing_fields() -> None:
    short = {"summary": [], "skill_groups": [], "projects": [], "education": [],
             "experience": [job("Example Co", None, "", ["Kept the build green."])]}
    sparse_contact = {"first_name": "Sam"}  # no last name, email, phone, place or links
    m = r4.measure(short, sparse_contact)
    assert m.pages == 1 and not m.overflow and m.remaining > 500
    assert "Example Co" in text(r4.render("pdf", short, sparse_contact))
    normal = r4.measure(resume(), CONTACT)
    assert normal.pages == 1 and 0 < normal.remaining < normal.content_height
    assert abs(normal.last_page_used + normal.remaining - normal.content_height) < 0.2
    fixture = resume(jobs=4, bullets=6, projects=3)
    dense = r4.render("pdf", fixture, CONTACT)
    m = r4.measure(fixture, CONTACT)
    assert m.overflow and m.pages == len(PdfReader(io.BytesIO(dense)).pages)
    every = [b for e in (*fixture["experience"], *fixture["projects"]) for g in e["groups"] for b in g["bullets"]]
    assert re.sub(r"\s+", "", text(dense)).count("Designedanddelivered") == len(every)  # nothing dropped or shrunk


def test_docx_matches_the_pdf_content_with_real_hanging_bullets() -> None:
    data = r4.render("docx", resume(), CONTACT)
    assert r4.render("docx", resume(), CONTACT) == data  # deterministic
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        xml = z.read("word/document.xml").decode()
        rels = z.read("word/_rels/document.xml.rels").decode()
        styles = z.read("word/styles.xml").decode()
    plain = re.sub(r"<[^>]+>", "", xml)
    assert "AI Trainer / Generalist Expert (Contract)" in plain and "Analyst to Senior Analyst" in plain
    assert "→" not in plain and "Calibri" in styles and "github.com/sam-example/monitoring" in plain
    assert "mailto:sam.example@example.com" in rels and "https://github.com/sam-example/monitoring" in rels
    indent = round(r4.bullet_indent() * 20)  # twips
    assert f'w:left="{indent}"' in xml and f'w:hanging="{indent - 20}"' in xml


def test_new_drafts_render_with_v4_and_earlier_drafts_keep_their_renderer() -> None:
    from app.agent import resume_versions
    from app.services import resume_render, resume_render_v2
    assert resume_versions.PROMPT_VERSION == "resume-draft-v13"  # Phase 5 (v11 + measured length), still render-v4
    assert resume_versions.REVISE_PROMPT_VERSION == "resume-revise-v7"  # what revisions record
    for version in ("resume-draft-v10", "resume-revise-v4", "resume-draft-v11", "resume-revise-v5", "resume-draft-v12", "resume-revise-v6",
                    "resume-draft-v13", "resume-revise-v7"):
        assert resume_documents.renderer_for(version) is r4
    for version in ("resume-draft-v9", "resume-revise-v3", "resume-draft-v8", "resume-draft-v7"):
        assert resume_documents.renderer_for(version) is resume_render_v3
    assert resume_documents.renderer_for("resume-draft-v5") is resume_render_v2
    assert resume_documents.renderer_for("resume-draft-v4") is resume_render
    # v10 / revise-v4 are v9 / revise-v3 exactly: only the renderer differs.
    assert resume_versions.SYSTEM_PROMPTS["resume-draft-v10"] == resume_versions.SYSTEM_PROMPTS["resume-draft-v9"]
    assert resume_versions.SYSTEM_PROMPTS["resume-revise-v4"] == resume_versions.SYSTEM_PROMPTS["resume-revise-v3"]
    # Older renderers ignore the new field: the same input renders the same bytes with or without it.
    with_type = resume()
    without = json.loads(json.dumps(with_type))
    for j in without["experience"]:
        del j["employment_type"]
    assert resume_render_v3.render("pdf", with_type, CONTACT) == resume_render_v3.render("pdf", without, CONTACT)


# --- Heading requests, checked against the rendered heading ---

def _profile(client: TestClient) -> None:
    ok(client.patch(PROFILE, json={"first_name": "Sam", "last_name": "Example"}))
    ok(client.post(f"{PROFILE}/experience", json={"employer": "Example Consulting", "title": "Developer",
                                                  "employment_type": "Contract", "start_year": 2020, "end_year": 2024,
                                                  "description": JOB}), 201)
    ok(client.post(f"{PROFILE}/projects", json={"name": "Test Framework", "start_year": 2026,
                                                "description": "- Implemented parallel test execution with two threads"}), 201)


def _ready(client: TestClient, factory: Callable[[], Session], model: Any, *script: Any) -> tuple[str, Any]:  # noqa: F811
    _profile(client)
    app_id = new_draft(client, "Example Health")
    provider = model(reply(FIRST), *script)
    ok(client.post(prep_url(app_id), json={"model": CHEAP.id}), 202)
    work(factory, provider)
    return app_id, provider


CONTRACT = {"action": "heading", "where": "Example Consulting", "old": "", "new": "contract work", "optional": False}


def test_heading_requests_are_applied_only_when_the_rendered_heading_shows_them(
        client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    app_id, _ = _ready(client, factory, model)
    draft_id = ok(client.get(prep_url(app_id)))["draft_id"]
    resume_v5 = resume_preparation._load(factory, uuid.UUID(draft_id))
    section = resume_v5.experience[0].model_dump(mode="json")  # type: ignore[union-attr]
    items = [ChecklistItem.model_validate(CONTRACT),
             ChecklistItem(action="heading", where="Example Consulting", old="", new="Senior Developer")]
    v4_heading = {"X1": r4.heading_text(section)}
    assert "Developer (Contract)" in v4_heading["X1"]
    assert [x["status"] for x in verify(resume_v5, items, v4_heading)] == ["applied", "unsupported"]  # type: ignore[arg-type]
    v3_heading = resume_preparation.headings_of(resume_v5, "resume-draft-v9")  # type: ignore[arg-type]
    assert "Contract" not in v3_heading["X1"]
    assert [x["status"] for x in verify(resume_v5, items, v3_heading)] == ["unsupported", "unsupported"]  # type: ignore[arg-type]
    assert [x["status"] for x in verify(resume_v5, items)] == ["unsupported", "unsupported"]  # type: ignore[arg-type]


def test_a_heading_request_the_heading_already_shows_costs_no_writer_call(
        client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    app_id, provider = _ready(client, factory, model)
    draft = ok(client.get(prep_url(app_id)))["draft_id"]
    calls = len(provider.calls)
    # The draft renders with resume-render-v4, which shows the confirmed record's designation: the request is answered
    # from the rendered heading, nothing is queued and no writer is called.
    provider._replies.append(answer("Understood.", resume_change={"instruction": "Show Example Consulting as contract work",
                                                                  "checklist": [CONTRACT]}))
    ok(send(client, app_id, "Show Example Consulting as contract work, please."))
    shown = ok(client.get(url(app_id)))["messages"][-1]["content"]
    assert "The résumé's heading already shows this: Example Consulting — Developer (Contract)" in shown

    # A heading change the template can't show (a different title) is still reported honestly, and not recorded.
    title = {**CONTRACT, "new": "Senior Developer"}
    provider._replies.append(answer("Understood.", resume_change={"instruction": "Call me Senior Developer there",
                                                                  "checklist": [title]}))
    ok(send(client, app_id, "Can you make my Example Consulting title Senior Developer?"))
    refused = ok(client.get(url(app_id)))["messages"][-1]["content"]
    assert f"{resume_preparation.UNSUPPORTED}. This wasn't added to Pending changes." in refused
    prep = ok(client.get(prep_url(app_id)))
    assert prep["pending_requests"] == 0 and prep["draft_id"] == draft and prep["status"] == "ready"
    assert len(provider.calls) == calls + 2 and not work(factory, provider)  # the two chat calls only


def test_a_revision_verifies_heading_items_against_its_own_rendered_heading(
        client: TestClient, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    no_jira = {**FIRST, "experience": [{"ref": "X1", "bullets": [*FIRST["experience"][0]["bullets"][:2],
                                                                 b("Packaged services with Docker", "X1.3")]}]}
    app_id, provider = _ready(client, factory, model, reply(no_jira))
    with factory() as session:
        resume_preparation.request(session, SETTINGS, uuid.UUID(app_id), task="revise", model_id=CHEAP.id, change=change(
            "Remove Jira from Telecom and show Example Consulting as contract work.",
            {"action": "remove", "where": "Example Telecom", "old": "Jira", "new": ""}, CONTRACT))
    calls = len(provider.calls)
    work(factory, provider)
    assert len(provider.calls) == calls + 1  # one writer call; the heading needed none
    prep = ok(client.get(prep_url(app_id)))
    with factory() as session:
        from app.models import DocumentDraft
        statuses = [r["status"] for r in session.get(DocumentDraft, uuid.UUID(prep["draft_id"])).verification["requests"]]
    assert statuses == ["applied", "applied"]
    note = ok(client.get(url(app_id)))["messages"][-1]["content"]
    assert "Confirmed in the résumé:\n- remove Jira (Example Telecom)\n- heading contract work (Example Consulting)" in note
