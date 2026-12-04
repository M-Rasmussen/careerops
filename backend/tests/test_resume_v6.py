"""resume-draft-v6: v5's schema, checks and layout with one-page, tailoring instructions; the OpenShift false positive;
the deterministic years-of-experience figure. Fictional evidence; no model call."""

import copy
import json
from datetime import date

from app.agent import resume_draft_v5 as v5
from app.agent import resume_versions as versions
from app.agent.resume_facts import build_evidence
from app.schemas import ApplicantSnapshot
from app.services.job_insights import technologies
from tests.test_resume_v5 import E, EXAMPLE

PLATFORM_JOB = {
    "experience": [{"employer": "Example Insurance", "title": "Software Engineer", "start_year": 2019, "start_month": 6,
                    "end_year": 2025, "end_month": 12,
                    "description": "- Deployed Spring Boot services to OpenShift with Jenkins pipelines\n"
                                   "- Monitored production with Grafanix dashboards"}],
    "skills": [{"name": "Java", "category": "Languages"}],
}


def output(skills: list[str], summary: str = "Engineer who deploys services.") -> v5.ResumeDraftOutputV5:
    return v5.ResumeDraftOutputV5.model_validate({
        "summary": [{"text": summary, "facts": ["X1.1"]}],
        "skill_groups": [{"category": "Cloud & DevOps", "skills": skills}],
        "experience": [{"ref": "X1", "bullets": [{"text": "Deployed Spring Boot services to OpenShift", "facts": ["X1.1"]}]}],
        "projects": [], "education": [], "omitted": [], "gaps": []})


def codes(report: v5.ValidationReport) -> list[tuple[str, str]]:
    return [(i.code, i.location) for i in report.issues if i.severity == "blocking"]


def test_openshift_written_in_experience_is_evidence() -> None:
    ev = build_evidence(ApplicantSnapshot.model_validate(PLATFORM_JOB))
    assert codes(v5.check(ev, output(["OpenShift"]))) == []  # was "isn't one of the applicant's skills"
    assert technologies("Experience with Red Hat OpenShift and Kubernetes") == ["Kubernetes", "OpenShift"]
    # A name the shared vocabulary doesn't know still counts when it's written in the applicant's own facts...
    assert codes(v5.check(ev, output(["Grafanix"]))) == []
    # ...but a skill nowhere in the evidence is still reported (advisory).
    assert codes(v5.check(ev, output(["Terraform"]))) == [("unsupported_skill", "skill_groups[0].skills[0]")]


def test_years_figure_is_deterministic_and_accepted_in_the_summary() -> None:
    ev = build_evidence(ApplicantSnapshot.model_validate(PLATFORM_JOB))
    assert v5.professional_years(ev, date(2026, 12, 4)) == 6  # Jun 2019 - Dec 2025, counted conservatively
    assert codes(v5.check(ev, output(["Java"], "Software engineer with 6+ years building and deploying services."))) == []
    assert codes(v5.check(ev, output(["Java"], "Software engineer with 9+ years building services."))) == [
        ("unsupported_number", "summary[0]")]


def test_v6_messages_and_instructions() -> None:
    system, user = versions.build_messages(E, "Example Freight", "Backend Engineer", "Python APIs", "resume-draft-v6")
    assert system["content"] == v5.SYSTEM_PROMPT_V6
    prompt = v5.SYSTEM_PROMPT_V6
    assert "One page (about 380-430 words" in prompt and "at most 2, with 2-3 bullets each" in prompt
    assert "keep important relevant evidence even if the resume runs" not in prompt  # v5's "longer than one page" is gone
    assert "Keep a fact that already reads well as it is" in prompt and "never list keywords" in prompt
    assert "results-driven" in prompt and "professional_experience_years_at_least" in prompt
    # Every v5 hard limit is still there, word for word.
    hard = v5.SYSTEM_PROMPT.split("Hard limits")[1].split("Other fields")[0]
    for line in hard.splitlines():
        if line.startswith("- Do not compute"):
            continue  # extended (the years figure), not removed
        assert line in prompt, line
    payload = json.loads(user["content"])["applicant_evidence"]
    assert payload["professional_experience_years_at_least"] == v5.professional_years(E)
    # v5 drafts keep their own instructions and messages (no years field).
    system5, user5 = versions.build_messages(E, "Example Freight", "Backend Engineer", "Python APIs", "resume-draft-v5")
    assert system5["content"] == v5.SYSTEM_PROMPT and "professional_experience_years_at_least" not in user5["content"]


def test_v6_drafts_use_v5_schema_checks_and_assembly() -> None:
    content = copy.deepcopy(EXAMPLE)
    parsed = versions.parse("resume-draft-v6", content)
    assert isinstance(parsed, v5.ResumeDraftOutputV5)
    assert versions.check(E, parsed).model_dump() == v5.check(E, parsed).model_dump()
    assert versions.assemble(E, parsed, None, "resume-draft-v6").prompt_version == "resume-draft-v6"
    assert versions.response_format("resume-draft-v6") == v5.response_format()
