"""Stage 2D.5E: v5 technology evidence in any capitalization for ambiguous names (Celery, Express, Spring, ...), only with
technical context, without accepting ordinary words or inventory-only technologies. Fictional data; no model calls."""

from typing import Any

import pytest

from app.agent.resume_draft import ResumeDraftOutput
from app.agent.resume_draft import check as check_v4
from app.agent.resume_draft_v5 import ResumeDraftOutputV5, check, evidenced
from app.agent.resume_facts import build_evidence
from app.schemas import ApplicantSnapshot
from scripts.resume_benchmark import SCENARIOS


def b(text: str, *facts: str) -> dict[str, Any]:
    return {"text": text, "facts": list(facts)}


def blocking(ev: Any, *, experience: list | None = None, projects: list | None = None, skills: list | None = None) -> set[str]:
    out = ResumeDraftOutputV5.model_validate({
        "summary": [], "experience": experience or [], "projects": projects or [],
        "skill_groups": [{"category": "Backend", "skills": skills}] if skills else [], "education": [], "omitted": [],
        "gaps": []})
    return {(i.code) for i in check(ev, out).issues if i.severity == "blocking"}


def project(description: str, technologies: list[str], skills: list[str] = ()) -> Any:
    return build_evidence(ApplicantSnapshot.model_validate({
        "projects": [{"name": "Sample App", "description": description, "technologies": technologies}],
        "skills": [{"name": s, "category": "Technical"} for s in skills]}))


def one(ev: Any, text: str, fact: str = "P1.1") -> set[str]:
    return blocking(ev, projects=[{"ref": "P1", "bullets": [b(text, fact)]}])


# --- 1-2. Scenario D's Celery bullet ---

D = build_evidence(ApplicantSnapshot.model_validate(SCENARIOS["D"][0]))
CELERY = "Moved the nightly invoice export to Celery jobs, so the export that previously timed out now completes."


def test_scenario_d_lowercase_celery_supports_the_bullet() -> None:
    assert D.facts["X1.3"].text == "moved nightly invoice export to celery jobs. export used to time out, now finishes"
    assert blocking(D, experience=[{"ref": "X1", "bullets": [b(CELERY, "X1.3")]}]) == set()


def test_exact_case_celery_still_supports_it() -> None:
    ev = project("- Moved the nightly export to Celery jobs", ["Celery"])
    assert one(ev, "Moved the nightly export to Celery jobs") == set()


# --- 3-4. Express ---


@pytest.mark.parametrize("fact", ["- built the express.js api for incident intake", "- wrote express routes for the intake api",
                                  "- built the intake api with express"])
def test_lowercase_express_with_technical_context(fact: str) -> None:
    assert one(project(fact, ["Express", "PostgreSQL"]), "Built the Express API for incident intake") == set()


def test_a_projects_own_inventory_supports_its_bullets() -> None:
    ev = project("- Developed React frontend components", ["React", "Express", "PostgreSQL"])
    assert one(ev, "Built an Express backend") == set()  # the project lists it (a job's list alone still doesn't)


# --- 5. Ordinary words are not evidence, even when the inventory lists the technology ---


@pytest.mark.parametrize("name,fact,bullet", [
    ("Spring", "- Led the spring planning process for the team", "Built Spring services"),
    ("Express", "- Helped clients express concerns about the rollout", "Built Express services"),
    ("Rust", "- Wrote a rust prevention checklist for the warehouse", "Wrote Rust tooling"),
    ("Swift", "- Ensured swift turnaround on support tickets", "Built Swift apps"),
    ("Spark", "- Gave a talk that was the spark for a reading group", "Ran Spark jobs"),
    ("Flask", "- Labelled each flask in the chemistry lab", "Built Flask apps"),
    ("Celery", "- Chopped celery for the cafeteria salad bar", "Ran Celery workers"),
    ("Redux", "- Organized the redux of the annual charity run", "Managed state with Redux"),
])
def test_ordinary_language_is_not_technology_evidence(name: str, fact: str, bullet: str) -> None:
    ev = project(fact, [name])
    assert name.casefold() not in evidenced(ev.facts["P1.1"].text, ev.vocabulary, (name,))
    # (The word supports nothing; since 2026-12 a project's own technology list does support its bullets.)


@pytest.mark.parametrize("name,fact,bullet", [
    ("Spring", "- built spring services for order status", "Built Spring services for order status"),
    ("Rust", "- rewrote the parser cli in rust", "Rewrote the parser CLI in Rust"),
    ("Swift", "- built the ios app in swift", "Built the iOS app in Swift"),
    ("Spark", "- tuned SPARK jobs on the analytics cluster", "Tuned Spark jobs on the analytics cluster"),
    ("Flask", "- wrote the flask app for the kiosk", "Wrote the Flask app for the kiosk"),
    ("Redux", "- moved cart state into a redux store", "Moved cart state into a Redux store"),
])
def test_the_same_words_in_technical_context_are_evidence(name: str, fact: str, bullet: str) -> None:
    assert one(project(fact, [name]), bullet) == set()


# --- 6-7. Aliases, capitalization, whole words ---


def test_mixed_aliases_and_capitalization() -> None:
    ev = project("- moved reports to postgres and ran celery workers beside django", ["Celery", "Django"])
    assert evidenced(ev.facts["P1.1"].text, ev.vocabulary, ("Celery", "Django")) >= {"postgresql", "celery", "django"}
    assert one(ev, "Moved reports to PostgreSQL and ran Celery workers beside Django") == set()


@pytest.mark.parametrize("fact", ["- built the springboard api", "- kept celeryd-style workers", "- cleaned flasks for the api lab",
                                  "- tuned the sparkline service"])
def test_only_whole_words_count(fact: str) -> None:
    ev = project(fact, ["Spring", "Celery", "Flask", "Spark"])
    assert not {"spring", "celery", "flask", "spark"} & evidenced(ev.facts["P1.1"].text, ev.vocabulary,
                                                                 ("Spring", "Celery", "Flask", "Spark"))


def test_short_names_still_need_their_exact_spelling() -> None:
    ev = project("- let the build go faster with an api cache", ["Go"])
    assert "go" not in evidenced(ev.facts["P1.1"].text, ev.vocabulary, ("Go",))


def test_a_name_the_applicant_never_lists_is_not_read_from_lowercase_text() -> None:
    ev = project("- ran celery jobs for exports", ["Python"])  # Celery isn't in this record's inventory or the skills
    assert "celery" not in evidenced(ev.facts["P1.1"].text, ev.vocabulary, ("Python",))


# --- 8-9. Skills ---


def test_skills_backed_by_lowercase_evidence_are_accepted() -> None:
    ev = project("- ran celery jobs for the nightly export", ["Celery"])
    assert blocking(ev, projects=[{"ref": "P1", "bullets": [b("Ran Celery jobs for the nightly export", "P1.1")]}],
                    skills=["Celery"]) == set()


def test_skills_from_an_inventory_or_ordinary_words_are_not() -> None:
    ev = project("- labelled each flask in the lab", ["Flask", "Express"])
    found = blocking(ev, projects=[{"ref": "P1", "bullets": [b("Labelled each flask in the lab", "P1.1")]}],
                     skills=["Flask", "Express"])
    assert found == set()  # both are on the project's own technology list


# --- 10. Attribution boundaries ---


def test_evidence_in_another_project_or_client_does_not_count() -> None:
    ev = build_evidence(ApplicantSnapshot.model_validate({"projects": [
        {"name": "Alpha", "description": "- Built the intake form"},
        {"name": "Beta", "description": "- ran celery jobs for exports", "technologies": ["Celery"]}]}))
    assert "unsupported_technology" in blocking(ev, projects=[{"ref": "P1", "bullets": [b("Built the intake form with Celery jobs", "P1.1")]}])
    e = build_evidence(ApplicantSnapshot.model_validate(SCENARIOS["E"][0]))
    # AWS is in the consultancy's inventory and in a Harbor Retirement fact, not in this Northwind fact.
    found = blocking(e, experience=[{"ref": "X2", "bullets": [b("Built Spring Boot REST APIs on AWS", "X2.3")]}])
    assert "technology_not_in_cited_facts" in found


# --- 11. Other protections unchanged ---


def test_leadership_and_metric_checks_still_apply() -> None:
    assert "unsupported_leadership" in blocking(D, experience=[{"ref": "X1", "bullets": [b("Led the move of the invoice export to Celery jobs", "X1.3")]}])
    assert "unsupported_number" in blocking(D, experience=[{"ref": "X1", "bullets": [b("Moved the invoice export to Celery jobs, 80% faster", "X1.3")]}])


# --- 12. v4 unchanged ---


def test_v4_results_are_unchanged() -> None:
    v4 = ResumeDraftOutput.model_validate({"summary": [], "experience": [{"ref": "X1", "bullets": [b(CELERY, "X1.3")]}],
                                           "projects": [], "skills": [], "education": [], "omitted": [], "gaps": []})
    assert [(i.severity, i.code) for i in check_v4(D, v4).issues if i.location.startswith("experience")] == []
    ev = project("- Developed React frontend components", ["React", "Express"])
    v4 = ResumeDraftOutput.model_validate({"summary": [], "experience": [], "skills": [], "education": [], "omitted": [], "gaps": [],
                                           "projects": [{"ref": "P1", "bullets": [b("Built an Express backend", "P1.1")]}]})
    assert check_v4(ev, v4).ok  # v4 trusted the inventory (its own, unchanged rule)


# --- Stage 2D.5F: explicit derivatives ("dockerized" -> Docker) ---


@pytest.mark.parametrize("fact", ["- dockerized it, runs on a raspberry pi at home", "- Dockerized the bot",
                                  "- DOCKERIZED the bot", "- dockerizing the service for the pi", "- dockerizes each release",
                                  "- dockerised the bot"])
def test_docker_derivatives_in_the_cited_fact_support_docker(fact: str) -> None:
    ev = project(fact, ["Docker"])
    assert "docker" in evidenced(ev.facts["P1.1"].text, ev.vocabulary, ("Docker",))
    assert one(ev, "Containerized the bot with Docker") == set()


def test_scenario_d_docker_bullet_from_the_final_benchmark() -> None:
    assert D.facts["P1.3"].text == "dockerized it, runs on a raspberry pi at home"
    bullet = b("Containerized the bot with Docker and run it on a Raspberry Pi at home", "P1.3")
    assert blocking(D, projects=[{"ref": "P1", "bullets": [bullet]}]) == set()


def test_containerized_alone_is_not_docker() -> None:
    ev = project("- containerized the service for the pi", ["Docker"])
    assert "docker" not in evidenced(ev.facts["P1.1"].text, ev.vocabulary, ("Docker",))
    assert one(project("- containerized the service for the pi", []), "Containerized the service with Docker")


def test_docker_on_the_projects_own_list_is_evidence_for_it() -> None:
    assert one(project("- Built the intake form", ["Docker"]), "Built the intake form with Docker") == set()


def test_dockerized_in_another_project_does_not_support_this_one() -> None:
    ev = build_evidence(ApplicantSnapshot.model_validate({"projects": [
        {"name": "Alpha", "description": "- Built the intake form"},
        {"name": "Beta", "description": "- dockerized the exporter", "technologies": ["Docker"]}]}))
    assert "unsupported_technology" in blocking(ev, projects=[{"ref": "P1", "bullets": [b("Built the intake form with Docker", "P1.1")]}])


@pytest.mark.parametrize("fact", ["- docked the boat at the dockyard", "- updated the dockerfile-free scripts", "- a dockers-only meetup"])
def test_unlisted_forms_and_ordinary_words_are_not_docker(fact: str) -> None:
    ev = project(fact, ["Docker"])
    assert "docker" not in evidenced(ev.facts["P1.1"].text, ev.vocabulary, ("Docker",))
