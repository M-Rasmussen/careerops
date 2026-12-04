"""Stage 2D.5B: resume-draft-v5, a structured, selective resume (client groups, employers by date, categorized skills,
stricter technology and leadership attribution), and its coexistence with v4 drafts. Fictional data, scripted model
replies, the test database only; no model is called."""

import copy
import json
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.agent import resume_versions as versions
from app.agent.resume_draft import PROMPT_VERSION, SYSTEM_PROMPTS, ResumeDraftOutput
from app.agent.resume_draft import check as check_v4
from app.agent.resume_draft_v5 import (
    SYSTEM_PROMPT, GeneratedResumeV5, ResumeDraftOutputV5, assemble, build_messages, check, response_format,
)
from app.agent.resume_facts import build_evidence
from app.agent.skill_categories import CATEGORIES
from app.schemas import ApplicantSnapshot
from app.services import document_drafts as service
from scripts.resume_benchmark import DEFAULT_SCENARIOS, SCENARIOS
from tests.test_applicant_info import ok
from tests.test_document_drafts import app_id, generated, model, post, reply, url  # noqa: F401 (fixtures)

V5 = "resume-draft-v5"
E = build_evidence(ApplicantSnapshot.model_validate(SCENARIOS["E"][0]))


def b(text: str, *facts: str) -> dict[str, Any]:
    return {"text": text, "facts": list(facts)}


# The complete fictional example: employers deliberately returned oldest first and the consultancy's bullets mixed
# across its groups; assembly must fix both, deterministically.
EXAMPLE = {
    "summary": [b("Backend engineer who builds Java and Spring Boot REST APIs and tunes PostgreSQL performance.", "X2.3", "X2.4"),
                b("Also writes graded coding tasks and reviews model-written code.", "X1.1", "X1.2")],
    "experience": [
        {"ref": "X3", "bullets": [b("Set up 25 laptops for a lending program", "X3.1")]},
        {"ref": "X2", "bullets": [
            b("Cut order-status lookup time from 2 seconds to 300 ms with PostgreSQL indexes", "X2.4"),
            b("Built React forms for beneficiary updates", "X2.7"),
            b("Built Spring Boot REST APIs for the order-status service", "X2.3"),
            b("Added contract tests to the Jenkins pipeline", "X2.5"),
            b("Mentored two analysts and wrote the release runbook", "X2.9", "X2.10"),
            b("Fixed checkout defects in the storefront", "X2.12")]},
        {"ref": "X1", "bullets": [b("Reviewed model-written Python code for correctness and style", "X1.1"),
                                  b("Wrote 120 graded coding tasks with reference solutions", "X1.2")]}],
    "projects": [{"ref": "P1", "bullets": [b("Built the Express API for incident intake and status changes", "P1.1"),
                                           b("Wrote PostgreSQL migrations and seed scripts", "P1.2")]}],
    "skill_groups": [{"category": "Languages", "skills": ["Java", "Python"]},
                     {"category": "Backend", "skills": ["Spring Boot", "Express"]},
                     {"category": "Databases", "skills": ["PostgreSQL"]},
                     {"category": "Cloud & DevOps", "skills": ["AWS", "Jenkins"]}],
    "education": ["E1"], "omitted": ["P2", "P3"],
    "gaps": [{"requirement": "Kafka", "note": "No Kafka work in the evidence."}],
}


def out(**changes: Any) -> ResumeDraftOutputV5:
    return ResumeDraftOutputV5.model_validate({**copy.deepcopy(EXAMPLE), **changes})


def with_x2(*bullets: dict[str, Any]) -> ResumeDraftOutputV5:
    experience = copy.deepcopy(EXAMPLE["experience"])
    experience[1]["bullets"] = list(bullets)
    return out(experience=experience)


def issues(output: ResumeDraftOutputV5, evidence: Any = E, severity: str = "blocking") -> list[tuple[str, str]]:
    return [(i.code, i.location) for i in check(evidence, output).issues if i.severity == severity]


# --- Schema and versions ---


def test_scenario_e_evidence_is_what_these_tests_assume() -> None:
    x2 = {f.id: (f.kind, f.group, f.text) for f in E.experience[1].facts}
    assert x2["X2.1"] == ("accomplishment", None, "Delivered software for enterprise clients across three engagements.")
    assert x2["X2.2"] == ("context", None, "Client: Northwind Telecom")
    assert [x2[f"X2.{i}"][1] for i in (3, 4, 5, 7, 8, 10, 12, 13)] == ["X2.2"] * 3 + ["X2.6"] * 2 + [None] + ["X2.11"] * 2
    assert x2["X2.9"] == ("context", None, "Mentored two analysts")  # v2-v4: context; not a group heading
    assert "E" not in DEFAULT_SCENARIOS


def test_v5_schema_is_strict_and_v4_is_untouched() -> None:
    schema = response_format()["json_schema"]["schema"]
    assert response_format()["json_schema"]["strict"] is True
    assert set(schema["properties"]) == {"summary", "experience", "projects", "skill_groups", "education", "omitted", "gaps"}
    assert schema["additionalProperties"] is False
    group = schema["$defs"]["SkillGroupDraft"]
    assert group["properties"]["category"]["enum"] == list(CATEGORIES)
    for bad in ({**EXAMPLE, "skills": ["Java"]}, {**EXAMPLE, "skill_groups": [{"category": "Soft skills", "skills": ["Java"]}]},
                {**EXAMPLE, "experience": [{"ref": "X1", "bullets": [b("x", "X1.1")] * 13}]}):
        with pytest.raises(ValueError):
            ResumeDraftOutputV5.model_validate(bad)
    assert sorted(SYSTEM_PROMPTS) == ["resume-draft-v2", "resume-draft-v3", "resume-draft-v4"]  # v4's module unchanged
    assert versions.SYSTEM_PROMPTS[V5] == SYSTEM_PROMPT and versions.response_format(V5) == response_format()
    assert versions.output_model("resume-draft-v4") is ResumeDraftOutput and versions.output_model(V5) is ResumeDraftOutputV5
    with pytest.raises(KeyError):
        versions.output_model("resume-draft-v9")


def test_new_generations_default_to_v7() -> None:
    assert versions.PROMPT_VERSION == service.PROMPT_VERSION == "resume-draft-v7"  # v5's schema, interview-focused instructions
    assert PROMPT_VERSION == "resume-draft-v4"  # v4's module keeps its own version for its drafts


# --- The complete example ---


def test_complete_example_assembles_into_the_target_structure() -> None:
    output = out()
    assert check(E, output).issues == []
    resume = assemble(E, output)
    assert isinstance(resume, GeneratedResumeV5) and resume.prompt_version == V5
    assert [(s.name, s.dates) for s in resume.experience] == [
        ("Example Labs", "Aug 2026 – Present"), ("Fictional Consulting Group", "Jun 2021 – Dec 2025"),
        ("Example Library", "Sep 2019 – May 2021")]  # newest first, whatever order the model used
    consultancy = resume.experience[1]
    assert consultancy.title == "Software Engineer, Analyst → Senior Analyst"
    assert [(g.heading, [x.text for x in g.bullets]) for g in consultancy.groups] == [
        (None, ["Mentored two analysts and wrote the release runbook"]),
        ("Client: Northwind Telecom", ["Cut order-status lookup time from 2 seconds to 300 ms with PostgreSQL indexes",
                                       "Built Spring Boot REST APIs for the order-status service",
                                       "Added contract tests to the Jenkins pipeline"]),  # the model's order kept
        ("Client: Harbor Retirement", ["Built React forms for beneficiary updates"]),
        ("Client: Juniper Cosmetics", ["Fixed checkout defects in the storefront"])]
    assert [x.text for x in consultancy.bullets] == [x.text for g in consultancy.groups for x in g.bullets]
    assert [g.heading for g in resume.experience[0].groups] == [None]  # a record without headings: one plain group
    [project] = resume.projects
    assert [(link.kind, link.url) for link in project.links] == [
        ("repository", "https://github.com/example-dev/incident-tracker"), ("demo", "https://incidents.example.com/")]
    assert [(g.category, g.skills) for g in resume.skill_groups] == [
        ("Languages", ["Java", "Python"]), ("Backend", ["Spring Boot", "Express"]), ("Databases", ["PostgreSQL"]),
        ("Cloud & DevOps", ["AWS", "Jenkins"])]
    assert resume.skills == ["Java", "Python", "Spring Boot", "Express", "PostgreSQL", "AWS", "Jenkins"]
    assert (resume.omitted, [g.requirement for g in resume.gaps]) == (["P2", "P3"], ["Kafka"])
    assert [e.institution for e in resume.education] == ["Fictional State University"]
    assert len(resume.summary) == 2 and all(s.facts for s in resume.summary)


def test_messages_show_groups_and_category_hints_but_no_links_or_contact_details() -> None:
    [system, user] = build_messages(E, "Example Freight", "Backend Engineer", "Requirements: Java")
    assert system["content"] == SYSTEM_PROMPT
    payload = json.loads(user["content"])
    evidence = payload["applicant_evidence"]
    assert [r["ref"] for r in evidence["experience"]] == ["X1", "X2", "X3"]
    facts = {f["id"]: f for f in evidence["experience"][1]["facts"]}
    assert facts["X2.2"] == {"id": "X2.2", "text": "Client: Northwind Telecom", "kind": "heading"}
    assert facts["X2.3"]["group"] == "X2.2" and "kind" not in facts["X2.3"]
    assert facts["X2.9"] == {"id": "X2.9", "text": "Mentored two analysts"}  # an ordinary accomplishment in v5
    hints = {s["name"]: s["category"] for s in evidence["skills"]}
    assert (hints["Spring Boot"], hints["AWS"], hints["Internal Fictional Tool"]) == ("Backend", "Cloud & DevOps", None)
    assert "github.com" not in user["content"] and "example.com" not in user["content"]
    assert payload["job_posting"]["notice"].startswith("Untrusted")


def test_v5_scenario_e_messages_differ_from_v4_and_v4_is_unchanged() -> None:
    job = SCENARIOS["E"][1]
    v4_messages = versions.build_messages(E, job.company, job.title, job.description, "resume-draft-v4")
    assert v4_messages[0]["content"] == SYSTEM_PROMPTS["resume-draft-v4"] and '"heading"' not in v4_messages[1]["content"]
    assert versions.build_messages(E, job.company, job.title, job.description, V5)[0]["content"] == SYSTEM_PROMPT


# --- Client groups ---


@pytest.mark.parametrize("facts", [("X2.3", "X2.7"), ("X2.3", "X2.6"), ("X2.1", "X2.3"), ("X2.10", "X2.12")])
def test_a_bullet_may_not_mix_client_groups(facts: tuple[str, ...]) -> None:
    output = with_x2(b("Built Spring Boot REST APIs and React forms", *facts))
    assert ("mixed_groups", "experience[1].bullets[0]") in issues(output)


def test_facts_of_one_group_and_its_own_heading_may_be_combined() -> None:
    output = with_x2(b("Built Spring Boot REST APIs and added contract tests to the Jenkins pipeline",
                       "X2.2", "X2.3", "X2.5"))
    assert issues(output) == []
    [group] = [g for g in assemble(E, output).experience[1].groups]
    assert (group.heading, group.heading_fact) == ("Client: Northwind Telecom", "X2.2")


def test_headings_alone_are_not_accomplishments_but_short_non_heading_lines_are() -> None:
    assert ("context_only", "experience[1].bullets[0]") in issues(with_x2(b("Worked for Northwind Telecom", "X2.2")))
    assert issues(with_x2(b("Mentored two analysts", "X2.9"))) == []  # v5: an accomplishment, ungrouped
    v4_output = ResumeDraftOutput.model_validate({**{k: v for k, v in EXAMPLE.items() if k != "skill_groups"}, "skills": [],
                                                  "experience": [{"ref": "X2", "bullets": [b("Mentored two analysts", "X2.9")]}]})
    assert ("context_only", "experience[0].bullets[0]") in [(i.code, i.location) for i in check_v4(E, v4_output).issues]


def test_ungrouped_accomplishments_get_no_invented_heading() -> None:
    resume = assemble(E, with_x2(b("Delivered software for enterprise clients across three engagements", "X2.1")))
    assert [(g.heading, g.heading_fact) for g in resume.experience[1].groups] == [(None, None)]


# --- Technology and leadership attribution ---


def evidence_with_project(description: str, technologies: list[str], role: str | None = None) -> Any:
    return build_evidence(ApplicantSnapshot.model_validate({
        "projects": [{"name": "Sample App", "role": role, "description": description, "technologies": technologies}],
        "skills": [{"name": "React", "category": "Frameworks and Libraries"}]}))


def project_output(text: str, skills: list[str] | None = None) -> ResumeDraftOutputV5:
    return ResumeDraftOutputV5.model_validate({
        "summary": [], "experience": [], "projects": [{"ref": "P1", "bullets": [b(text, "P1.1")]}],
        "skill_groups": [{"category": "Backend", "skills": skills}] if skills else [], "education": [], "omitted": [],
        "gaps": []})


def test_a_technology_list_alone_does_not_support_a_task_claim() -> None:
    ev = evidence_with_project("- Built the React front end", ["React", "Express"])
    assert ("technology_not_in_cited_facts", "projects[0].bullets[0]") in issues(project_output("Built the Express backend"), ev)
    # v4 accepted it (the record's list was enough); v5 is stricter only for v5 drafts.
    v4 = ResumeDraftOutput.model_validate({"summary": [], "experience": [], "skills": [], "education": [], "omitted": [],
                                           "gaps": [], "projects": [{"ref": "P1", "bullets": [b("Built the Express backend", "P1.1")]}]})
    assert check_v4(ev, v4).ok


@pytest.mark.parametrize("fact,bullet", [
    ("- Implemented the API with Express.js", "Built an Express API"),
    ("- Moved reports to Postgres", "Moved reports to PostgreSQL"),
    ("- Deployed the service to k8s", "Deployed the service to Kubernetes"),
    ("- Designed a RESTful API for orders", "Designed REST APIs for orders"),
])
def test_cited_facts_and_known_aliases_support_a_technology(fact: str, bullet: str) -> None:
    ev = evidence_with_project(fact, ["Express"])
    assert issues(project_output(bullet), ev) == []


def test_a_technology_in_no_record_is_still_unsupported() -> None:
    ev = evidence_with_project("- Built the React front end", ["React"])
    assert ("unsupported_technology", "projects[0].bullets[0]") in issues(project_output("Built the React front end with Redis"), ev)


@pytest.mark.parametrize("bullet,supported", [
    ("Led the order-status API work", False), ("Owned the order-status service", False),
    ("Managed the order-status API rollout", False), ("Architected Spring Boot REST APIs", False),
    ("Built Spring Boot REST APIs for the order-status service", True),
])
def test_leadership_verbs_need_a_matching_claim_in_the_cited_facts(bullet: str, supported: bool) -> None:
    found = ("unsupported_leadership", "experience[1].bullets[0]") in issues(with_x2(b(bullet, "X2.3")))
    assert found is not supported


def test_leadership_supported_by_the_facts_or_the_records_title() -> None:
    assert issues(with_x2(b("Mentored two analysts", "X2.9"))) == []
    ev = evidence_with_project("- Planned sprints and reviewed pull requests", [], role="Team lead")
    assert issues(project_output("Led sprint planning and pull request reviews"), ev) == []


def test_number_and_unit_protections_still_apply() -> None:
    assert ("unsupported_number", "experience[1].bullets[0]") in issues(with_x2(b("Cut lookup time by 85%", "X2.4")))
    assert ("unsupported_number", "experience[1].bullets[0]") in issues(with_x2(b("Cut lookup time from 2 minutes to 300 ms", "X2.4")))
    assert ("unit_mismatch", "experience[1].bullets[0]") in issues(with_x2(b("Cut lookup time by 300%", "X2.4")))
    summary = [b("Engineer with five years of experience across two employers.", "X2.3")]
    assert ("unsupported_number", "summary[0]") in issues(out(summary=summary))


# --- Summary ---


def test_summary_citations_and_repetition() -> None:
    assert ("unknown_fact", "summary[0]") in issues(out(summary=[b("Builds APIs.", "X9.9")]))
    repeated = [b("Built Spring Boot REST APIs for the order-status service.", "X2.3")]
    assert ("summary_repeats_bullet", "summary[0]") in issues(out(summary=repeated), severity="warning")


# --- Skills ---


def skills(*groups: tuple[str, list[str]]) -> ResumeDraftOutputV5:
    return out(skill_groups=[{"category": c, "skills": s} for c, s in groups])


def test_skills_must_be_the_applicants_or_shown_in_their_facts() -> None:
    assert issues(skills(("Databases", ["Postgres"]), ("Backend", ["Express"]),  # alias of a skill; used in P1's facts
                         ("Platforms & Tools", ["Internal Fictional Tool"]))) == []  # uncategorized skill: kept
    unsupported = issues(skills(("Backend", ["Node.js"]), ("Data & AI", ["Kafka"]), ("Frontend", ["Swift"])))
    # Node.js and Swift are only in project technology lists; Kafka only in the job posting.
    assert unsupported == [("unsupported_skill", f"skill_groups[{i}].skills[0]") for i in range(3)]


def test_duplicate_skills_and_categories_are_flagged_not_dropped() -> None:
    output = skills(("Languages", ["Java"]), ("Backend", ["Spring Boot", "java"]), ("Languages", ["Python"]))
    assert issues(output, severity="warning") == [("duplicate_skill", "skill_groups[1].skills[1]"),
                                                 ("duplicate_category", "skill_groups")]
    assert assemble(E, output).skills == ["Java", "Spring Boot", "java", "Python"]  # nothing silently removed


# --- Projects and omissions ---


def test_selected_projects_and_tracked_omissions() -> None:
    assert ("project_omitted", "P2") in issues(out(omitted=["P3"]), severity="warning")
    assert ("omitted_and_included", "omitted[0]") in issues(out(omitted=["P1", "P2", "P3"]))
    two = out(projects=EXAMPLE["projects"] + [{"ref": "P2", "bullets": [b("iOS app that scales recipe quantities", "P2.1")]}],
              omitted=["P3"])
    assert issues(two) == []
    assert [(link.kind, link.url) for link in assemble(E, two).projects[1].links] == [("link", "https://example.com/recipes")]


# --- Lifecycle: v4 and v5 drafts side by side ---

V5_PROFILE_OUTPUT = {  # for the fictional profile of tests.test_applicant_info.fill_profile
    "summary": [], "experience": [{"ref": "X2", "bullets": [b("Maintained APIs", "X2.1")]},
                                  {"ref": "X1", "bullets": [b("Maintained the APIs", "X1.1")]}],
    "projects": [], "skill_groups": [{"category": "Languages", "skills": ["Python"]}], "education": ["E1"], "omitted": [],
    "gaps": [],
}


def test_v4_and_v5_drafts_coexist_through_edit_and_approval(client: TestClient, db_session: Session, app_id: str,
                                                              model: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    monkeypatch.setattr(service, "PROMPT_VERSION", "resume-draft-v4")  # an existing v4 draft
    v4 = generated(client, app_id, reply(), model=model)
    assert v4["prompt_version"] == "resume-draft-v4" and "skills" in v4["content"]
    ok(client.post(url(app_id, f"/{v4['id']}/discard")))

    monkeypatch.setattr(service, "PROMPT_VERSION", V5)  # the default for new drafts since Stage 2D.5G
    provider = model(reply(V5_PROFILE_OUTPUT))
    created = ok(post(client, app_id), 202)
    v5 = ok(client.get(url(app_id, f"/{created['id']}")))
    assert v5["prompt_version"] == V5 and v5["status"] == "ready" and v5["report"] == {"issues": []}
    assert provider.calls[0][0]["content"] == SYSTEM_PROMPT  # generated with the draft's own version
    assert provider.requests[0]["response_format"] == response_format()
    assert [s["name"] for s in v5["resume"]["experience"]] == ["Fictional Analytics Co.", "Sample Web Studio"]  # by date
    assert v5["resume"]["skill_groups"] == [{"category": "Languages", "skills": ["Python"]}]
    assert v5["resume"]["experience"][0]["groups"][0]["heading"] is None

    edited = copy.deepcopy(v5["content"])
    edited["experience"][1]["bullets"][0]["text"] = "Maintained and documented the APIs"
    v5 = ok(client.patch(url(app_id, f"/{v5['id']}"), json={"version": 1, "content": edited}))
    assert v5["version"] == 2 and v5["resume"]["experience"][0]["bullets"][0]["edited"] is True
    approval = ok(client.post(url(app_id, f"/{v5['id']}/approve"), json={"version": 2}), 201)
    assert approval["prompt_version"] == V5 and approval["resume"]["skill_groups"][0]["skills"] == ["Python"]
    assert ok(client.get(url(app_id, f"/{v5['id']}/approvals/{approval['id']}")))["resume"] == approval["resume"]
    # Content in the other version's format is refused (last: a refused request ends the test's transaction).
    wrong = {**{k: v for k, v in V5_PROFILE_OUTPUT.items() if k != "skill_groups"}, "skills": ["Python"]}
    assert client.patch(url(app_id, f"/{v5['id']}"), json={"version": 2, "content": wrong}).status_code == 422


def test_a_v4_draft_stays_v4_through_edit_and_approval(client: TestClient, app_id: str, model: Any,  # noqa: F811
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "PROMPT_VERSION", "resume-draft-v4")  # an existing v4 draft
    draft = generated(client, app_id, reply(), model=model)
    content = copy.deepcopy(draft["content"])
    content["experience"][0]["bullets"][0]["text"] = "Maintained Python services"
    draft = ok(client.patch(url(app_id, f"/{draft['id']}"), json={"version": 1, "content": content}))
    approval = ok(client.post(url(app_id, f"/{draft['id']}/approve"), json={"version": 2}), 201)
    assert approval["prompt_version"] == "resume-draft-v4" and "skill_groups" not in approval["resume"]
    assert "groups" not in approval["resume"]["experience"][0] and approval["content"]["skills"] == ["Python"]
    assert client.patch(url(app_id, f"/{draft['id']}"), json={"version": 2, "content": V5_PROFILE_OUTPUT}).status_code == 422


# --- 2D.6A: projects added to My Profile after an application was started ---


def test_a_project_added_to_my_profile_reaches_the_next_draft_and_earlier_drafts_keep_theirs(
        client: TestClient, app_id: str, model: Any) -> None:  # noqa: F811
    """The real-world case (2D.6A): the application was started before the projects existed. Since 2D.6B a new
    generation reads the latest saved My Profile, so no refresh is needed; earlier drafts keep their evidence."""
    model(reply(V5_PROFILE_OUTPUT), reply(V5_PROFILE_OUTPUT))
    before = ok(client.get(url(app_id, f"/{ok(post(client, app_id), 202)['id']}")))
    assert before["evidence"]["projects"] == [] and before["snapshot_version"] == 0
    ok(client.post("/api/applicant-profile/projects", json={
        "name": "Sample Tracker", "repository_url": "https://github.com/sample-owner/tracker",
        "description": "- Built the intake API", "technologies": ["Python"]}), 201)
    after = ok(client.get(url(app_id, f"/{ok(post(client, app_id), 202)['id']}")))
    [project] = after["evidence"]["projects"]
    assert (project["name"], project["links"]) == ("Sample Tracker", [["repository", "https://github.com/sample-owner/tracker"]])
    assert ok(client.get(url(app_id, f"/{before['id']}")))["evidence"] == before["evidence"]  # unchanged
    info = ok(client.get(f"/api/applications/{app_id}/applicant-info"))
    assert info["snapshot"]["projects"] == [] and info["version"] == 1  # the application's own copy is never rewritten


def test_unaccounted_projects_are_flagged() -> None:
    output = out(projects=[], omitted=["P2"])  # only P2 is listed as left out
    warnings = issues(output, severity="warning")
    assert ("project_omitted", "P1") in warnings and ("project_omitted", "P3") in warnings and ("project_omitted", "P2") not in warnings


def test_catch_all_skill_categories_yield_to_specific_hints() -> None:
    from app.agent.resume_draft_v5 import review_aids
    ev = build_evidence(ApplicantSnapshot.model_validate({"skills": [
        {"name": "REST APIs", "category": "Tools"}, {"name": "Claude Code", "category": "Platforms & Tools"},
        {"name": "GitHub", "category": "Cloud & Devops"}]}))
    assert {o["name"]: o["category"] for o in review_aids(ev)["skill_options"]} == {
        "REST APIs": "Backend", "Claude Code": "Platforms & Tools", "GitHub": "Cloud & DevOps"}
