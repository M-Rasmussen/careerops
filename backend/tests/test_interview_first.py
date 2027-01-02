"""Phase 4: interview-first résumé generation (resume-draft-v11 / resume-revise-v5). These tests prove prompt
construction, versioning, the schema, the deterministic specialty-years check and execution behaviour with scripted
models and fictional profiles. They do NOT show that a real model writes a more competitive résumé: that needs the
real-model comparison (docs/benchmarks/phase4-interview-first.md)."""

import dataclasses
import json
import re
import uuid
from typing import Any, Callable

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agent import resume_draft_v5 as v5, resume_versions as versions
from app.agent.resume_facts import build_evidence
from app.models import AgentRun, DocumentDraft
from app.schemas import ApplicantSnapshot
from app.services import resume_documents, resume_preparation
from tests.test_ai_usage import CHEAP, factory  # noqa: F401 (fixture)
from tests.test_applicant_info import fill_profile, new_draft, ok
from tests.test_document_drafts import model, reply  # noqa: F401 (fixture)
from tests.test_resume_assistant import SETTINGS, V5, prep_url, work

V11, R5 = v5.SYSTEM_PROMPT_V11, v5.SYSTEM_PROMPT_REVISE_V5


def flat(text: str) -> str:  # prompts are wrapped at 120 columns
    return " ".join(text.split())

# Fictional applicants reflecting the failures seen before: enterprise experience, with the target specialty shown
# only partly at work and mostly in personal projects.
FRONTEND = ApplicantSnapshot.model_validate({
    "experience": [{"employer": "Example Insurance", "title": "Software Engineer", "start_year": 2021, "start_month": 1,
                    "end_year": 2025, "end_month": 6,
                    "description": "- Built reusable Lightning Web Components for the claims console used by 300 agents\n"
                                   "- Automated browser regression tests with Selenium for 40 critical workflows\n"
                                   "- Migrated 50+ Process Builder automations to Apex triggers and Flows"}],
    "projects": [{"name": "Recipe Board", "description": "- Built a React single-page app with client-side filtering "
                                                         "and pagination", "technologies": ["React", "TypeScript"]}],
    "skills": [{"name": "JavaScript", "category": "Languages"}, {"name": "React", "category": "Frontend"}]})
BACKEND = ApplicantSnapshot.model_validate({
    "experience": [{"employer": "Example Utilities", "title": "Salesforce Developer", "start_year": 2021,
                    "start_month": 3, "end_year": 2025, "end_month": 3,
                    "description": "- Investigated data discrepancies across 2 million account records with SOQL\n"
                                   "- Hardened sharing rules and field-level security after a permissions audit\n"
                                   "- Resolved production incidents as the escalation point for billing automation"}],
    "projects": [{"name": "Job Queue", "description": "- Built a FastAPI service with PostgreSQL row locking and "
                                                      "retries with backoff", "technologies": ["Python", "FastAPI"]}],
    "skills": [{"name": "Apex", "category": "Languages"}, {"name": "Python", "category": "Languages"}]})


def summary(text: str) -> v5.ResumeDraftOutputV5:
    return v5.ResumeDraftOutputV5.model_validate({
        "summary": [{"text": text, "facts": ["X1.1"]}], "experience": [{"ref": "X1", "bullets": [
            {"text": "Built reusable components", "facts": ["X1.1"]}]}], "projects": [], "skill_groups": [],
        "education": [], "omitted": [], "gaps": []})


def specialty(evidence: Any, text: str) -> list[str]:
    return [i.message for i in v5.check(evidence, summary(text)).issues if i.code == "specialty_years"]


# --- Versions ---

def test_new_drafts_and_revisions_use_the_interview_first_prompts_with_render_v4() -> None:
    assert versions.PROMPT_VERSION == "resume-draft-v13" and versions.REVISE_PROMPT_VERSION == "resume-revise-v7"
    for version in v5.INTERVIEW_VERSIONS:
        assert version in v5.FAMILY and version in v5.V8_VERSIONS and version in v5.BASELINE_VERSIONS
        assert resume_documents.renderer_for(version).RENDERER_VERSION == "resume-render-v4"
    assert "resume-revise-v5" in v5.REVISING and "resume-draft-v11" not in v5.REVISING
    # Earlier versions keep their own prompts and schema exactly.
    assert versions.SYSTEM_PROMPTS["resume-draft-v10"] == v5.SYSTEM_PROMPT_V9
    assert versions.SYSTEM_PROMPTS["resume-revise-v4"] == v5.SYSTEM_PROMPT_REVISE_V3
    old = versions.response_format("resume-draft-v10")["json_schema"]["schema"]
    assert "hiring_analysis" not in old["properties"] and "HiringAnalysis" not in old["$defs"]
    new = versions.response_format("resume-draft-v11")["json_schema"]["schema"]
    assert "hiring_analysis" in new["required"] and new["$defs"]["HiringNeed"]["properties"]["match"]["enum"] == [
        "direct", "transferable", "project_only", "not_shown"]
    assert versions.response_format("resume-revise-v5") == versions.response_format("resume-draft-v11")


def test_v9_sources_output_format_and_hard_limits_are_kept_verbatim() -> None:
    for part in (v5._SOURCES, v5._OUTPUT, v5._LIMITS):
        assert part in V11 and part in R5
    assert R5.startswith(V11)


# --- Content density: no rigid quotas, no push to cut valuable evidence ---

@pytest.mark.parametrize("prompt", [V11, R5])
def test_no_word_or_bullet_quotas_and_no_instruction_to_cut_valuable_evidence(prompt: str) -> None:
    # The only figure is the measured page capacity, given as capacity rather than a target.
    assert re.findall(r"\d+\s*-\s*\d+ (?:words|technical skills|bullets)", prompt) == ["400-450 words"]
    assert "400-450 words" in v5.PAGE_CAPACITY_V11
    prompt = flat(prompt)
    assert not re.search(r"about \d+-\d+", prompt) and "330" not in prompt and "12-20" not in prompt
    assert "leaves facts out" not in prompt and "never tries to include everything" not in prompt
    assert "There is no fixed number of bullets per job" in prompt
    assert "capacity, not a target" in prompt and "rendered page is measured" in prompt
    assert "Never replace a substantive or quantified accomplishment with a generic responsibility" in prompt
    assert "50+ legacy automations" in prompt  # value beyond keyword overlap


def test_the_writer_analyses_positions_and_reviews_within_one_answer() -> None:
    for words in ("recruiter", "skeptical", "required versus preferred", "company's stack", "transferable",
                  "positioning", "Why might each pass", "hiring_analysis.risks", "all within this one answer",
                  "never a decision not to apply", "estimate the chance of an interview"):
        assert words in flat(V11), words


# --- Scenarios (prompt construction + deterministic checks) ---

def test_frontend_position_prompt_and_unsupported_specialty_years() -> None:
    ev = build_evidence(FRONTEND)
    messages = v5.build_messages(ev, "Example Shop", "Frontend Engineer", "React, TypeScript; 4+ years of frontend",
                                 prompt_version="resume-draft-v11")
    payload = json.loads(messages[1]["content"])
    assert messages[0]["content"] == V11
    assert payload["applicant_evidence"]["professional_experience_years_at_least"] == 4
    assert [p["project"] for p in payload["applicant_evidence"]["projects"]] == ["Recipe Board"]  # projects stay apart
    assert "not a React developer with four years of professional React" in flat(V11)
    # The misleading summaries are flagged; the truthful positioning isn't.
    assert specialty(ev, "Frontend engineer with 4+ years of building component-based UIs.")
    assert specialty(ev, "Engineer with 4+ years of professional React development.")
    assert not specialty(ev, "Software engineer with 4+ years of enterprise application development, including "
                             "component-based UI work, and hands-on React project experience.")


def test_backend_position_prompt_and_unsupported_specialty_years() -> None:
    ev = build_evidence(BACKEND)
    assert "never disguised as something else" in flat(V11) and "Salesforce work is" in flat(V11)
    assert specialty(ev, "Developer with 4+ years of Python microservices development.")
    assert specialty(ev, "Backend engineer with 4 years of experience.")
    assert not specialty(ev, "Salesforce developer with 4+ years of enterprise application development, "
                             "complemented by personal FastAPI projects.")
    # A technology every dated job shows may carry the years figure.
    assert not specialty(ev, "Developer with 4+ years of SOQL data investigation.")


def test_withdrawn_project_functionality_is_never_current_evidence() -> None:
    withdrawn = "Built a React single-page app with client-side filtering and pagination"
    ev = dataclasses.replace(build_evidence(FRONTEND), withdrawn=(withdrawn,))
    payload = json.loads(v5.build_messages(ev, "Example Shop", "Engineer", "", prompt_version="resume-draft-v11")[1]["content"])
    assert payload["withdrawn_statements"] == [withdrawn]
    assert "withdrawn_statements" in V11 and "never\n  state them" in V11


def test_revision_prompt_preserves_unrelated_accomplishments_and_requests() -> None:
    for words in ("never removes unrelated strong accomplishments", "never rewrite unrelated parts",
                  "Never bring back content an earlier request removed", "never overrides an explicit request",
                  "consolidate overlapping bullets and tighten"):
        assert words in flat(R5), words
    assert R5.count("fit_to_page") == 1 + V11.count("fit_to_page")


def test_analysis_is_kept_separately_clipped_and_absent_from_earlier_versions() -> None:
    long = "x" * 900
    out = v5.ResumeDraftOutputV5.model_validate({**V5, "hiring_analysis": {
        "priorities": [{"need": "React", "kind": "required", "match": "project_only", "facts": ["P1.1"]}] * 12,
        "positioning": long, "decisions": [long] * 9, "risks": [long] * 9}})
    analysis = out.hiring_analysis
    assert analysis is not None and len(analysis.priorities) == 8 and len(analysis.positioning) == 500
    assert len(analysis.decisions) == 6 and len(analysis.risks) == 4 and len(analysis.risks[0]) == 250
    assert "hiring_analysis" not in v5.ResumeDraftOutputV5.model_validate(V5).model_dump(mode="json")


# --- Execution: one writer call, gaps never block, analysis stored, nothing rendered from it ---

ANALYSIS = {"priorities": [{"need": "Kubernetes operations", "kind": "required", "match": "not_shown", "facts": []}],
            "positioning": "Enterprise API maintainer with Python depth.", "decisions": [], "risks": ["No Kubernetes."]}


def test_a_qualification_gap_never_blocks_and_the_first_resume_is_one_writer_call(
        client: TestClient, db_session: Session, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    fill_profile(client)
    app_id = new_draft(client, "Example Robotics")
    gaps = [{"requirement": "Kubernetes", "note": "Not shown in the profile."}]
    provider = model(reply({**V5, "gaps": gaps, "hiring_analysis": ANALYSIS}))
    ok(client.post(prep_url(app_id), json={"model": CHEAP.id}), 202)
    assert work(factory, provider) and not work(factory, provider)
    assert len(provider.calls) == 1 and provider.review_calls == []  # one writer call: a gap triggers nothing
    assert db_session.scalar(select(func.count()).select_from(AgentRun)) == 1
    assert provider.requests[0]["response_format"] == versions.response_format("resume-draft-v13")
    assert provider.calls[0][0]["content"] == v5.SYSTEM_PROMPT_V13  # the current default (v12 with other examples)
    draft = db_session.scalars(select(DocumentDraft)).one()
    assert draft.status == "ready" and draft.prompt_version == "resume-draft-v13"
    assert draft.generated["hiring_analysis"] == ANALYSIS and draft.generated["gaps"] == gaps
    assert ok(client.get(prep_url(app_id)))["status"] == "ready"
    view = ok(client.get(f"/api/applications/{app_id}/document-drafts/{draft.id}"))
    assert "hiring_analysis" not in json.dumps(view["resume"])  # never part of the rendered résumé
    # An edit through the API keeps the analysis with the content.
    content = view["content"]
    content["experience"][0]["bullets"][0]["text"] = "Maintained Python APIs for billing"
    saved = ok(client.patch(f"/api/applications/{app_id}/document-drafts/{draft.id}",
                            json={"version": view["version"], "content": content}))
    assert saved["content"]["hiring_analysis"] == ANALYSIS


def test_a_revision_records_the_revision_prompt_without_extra_calls(
        client: TestClient, db_session: Session, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    fill_profile(client)
    app_id = new_draft(client, "Example Robotics")
    provider = model(reply({**V5, "hiring_analysis": ANALYSIS}), reply({**V5, "hiring_analysis": ANALYSIS}))
    ok(client.post(prep_url(app_id), json={"model": CHEAP.id}), 202)
    assert work(factory, provider)
    with factory() as s:
        resume_preparation.request(s, SETTINGS, uuid.UUID(app_id), task="revise", model_id=CHEAP.id,
                                   change={"verbatim": "Make the project description more technical",
                                           "instruction": "Make the project description more technical",
                                           "checklist": [], "message_id": None, "at": "2026-12-17T00:00:00Z"})
        s.commit()
    assert work(factory, provider)
    assert len(provider.calls) == 2
    sent = json.loads(provider.calls[1][1]["content"])
    assert provider.calls[1][0]["content"] == v5.SYSTEM_PROMPT_REVISE_V7 and "current_resume" in sent
    assert "hiring_analysis" not in json.dumps(sent["current_resume"])  # an earlier draft's analysis is never input
    first, revised = sorted(db_session.scalars(select(DocumentDraft)), key=lambda d: d.revision_of is not None)
    assert first.prompt_version == "resume-draft-v13" and revised.prompt_version == "resume-revise-v7"
    assert revised.revision_of == first.id


def test_only_the_broad_years_figure_is_sent() -> None:
    ev = build_evidence(BACKEND)
    payload = json.loads(v5.build_messages(ev, "Co", "Backend Engineer", "", prompt_version="resume-draft-v11")[1]["content"])
    assert [k for k in payload["applicant_evidence"] if "years" in k] == ["professional_experience_years_at_least"]
