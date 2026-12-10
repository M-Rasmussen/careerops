"""Advisory résumé checks against the applicant's whole context: technology aliases, a project's (or a client group's)
evidence for a bullet, project technology lists for skills; lines and skills the applicant wrote are theirs (no claim
checks) and can be remembered in My Profile. Fictional profile."""

import uuid
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.resume_facts import canonical, technologies_in
from app.models import ProfileStatement
from app.services.conversation_memory import unsure
from tests.test_applicant_info import PROFILE, new_draft, ok
from tests.test_document_drafts import model, post, reply, url  # noqa: F401 (fixture)

JOB = ("Client: Example Telecom\n- Converted 50+ legacy process automations to flows\n- Tracked the work in Jira and packaged services with Docker\n"
       "Client: Example Bank\n- Resolved failures across 152 daily automated tests")


def profile(client: TestClient) -> None:
    ok(client.patch(PROFILE, json={"first_name": "Sam", "last_name": "Example"}))
    ok(client.post(f"{PROFILE}/experience", json={"employer": "Example Consulting", "title": "Developer", "start_year": 2020,
                                                  "end_year": 2024, "description": JOB}), 201)
    ok(client.post(f"{PROFILE}/projects", json={
        "name": "Test Framework", "start_year": 2026,
        "technologies": ["Java 17", "Selenium WebDriver", "TestNG", "Cucumber BDD", "REST Assured", "Allure"],
        "description": "- Implemented parallel test execution with two threads\n"
                       "- Framework uses Java 17 and headless browser execution"}), 201)


def b(text: str, *facts: str) -> dict:
    return {"text": text, "facts": list(facts)}


OUTPUT = {
    "summary": [], "education": [], "omitted": [], "gaps": [],
    "experience": [{"ref": "X1", "bullets": [b("Converted 50+ legacy process automations to flows packaged with Docker", "X1.2"),
                                             b("Resolved failures across 152 daily automated tests using Docker", "X1.5")]}],
    "projects": [{"ref": "P1", "bullets": [b("Built a Java 17 framework with Selenium WebDriver, TestNG, Cucumber BDD and "
                                             "REST Assured using headless browser execution", "P1.2")]}],
    "skill_groups": [{"category": "Testing", "skills": ["Selenium", "TestNG", "Cucumber", "REST Assured", "Allure"]}],
}


def codes(draft: dict) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for i in draft["report"]["issues"]:
        out.setdefault(i["location"], []).append(i["code"])
    return out


def test_aliases_name_the_same_technology() -> None:
    assert canonical("Selenium WebDriver") == canonical("Selenium") == "selenium"
    assert canonical("Cucumber BDD") == "cucumber" and canonical("RestAssured") == canonical("REST Assured")
    assert canonical("Java 17") == "java"
    assert technologies_in("Selenium WebDriver and TestNG") == {"selenium", "testng"}


def test_the_whole_project_or_client_group_supports_a_bullet(client: TestClient, model: Any) -> None:  # noqa: F811
    profile(client)
    app_id = new_draft(client, "Example Health")
    model(reply(OUTPUT))
    draft = ok(client.get(url(app_id, f"/{ok(post(client, app_id), 202)['id']}")))
    found = codes(draft)
    assert "projects[0].bullets[0]" not in found  # the project's facts and technology list support it
    assert not any(loc.startswith("skill_groups") for loc in found)  # listed on the project
    assert "experience[0].bullets[0]" not in found  # Docker is in the same client group
    assert found["experience[0].bullets[1]"] == ["technology_not_in_cited_facts"]  # another client: still flagged


def test_the_applicants_own_edits_are_theirs_and_can_be_remembered(
        client: TestClient, db_session: Session, model: Any) -> None:  # noqa: F811
    profile(client)
    app_id = new_draft(client, "Example Health")
    generated = {**OUTPUT, "experience": [{"ref": "X1", "bullets": [b("Converted 50+ legacy process automations to flows", "X1.2")]}]}
    model(reply(generated))
    draft = ok(client.get(url(app_id, f"/{ok(post(client, app_id), 202)['id']}")))
    mine = "Wrote test plans and ran them on Kubernetes so testers knew how to verify each converted flow"
    content = {**draft["content"], "experience": [{"ref": "X1", "bullets": [
        draft["content"]["experience"][0]["bullets"][0], b(mine, "X1.2")]}],
        "skill_groups": [*draft["content"]["skill_groups"], {"category": "Cloud & DevOps", "skills": ["Kubernetes"]}]}
    edited = ok(client.patch(url(app_id, f"/{draft['id']}"), json={"version": draft["version"], "content": content}))
    assert "experience[0].bullets[1]" not in codes(edited) and not any(l.startswith("skill_groups[1]") for l in codes(edited))
    # A model-written line naming an unsupported technology is still flagged.
    ai = {**OUTPUT, "experience": [{"ref": "X1", "bullets": [b("Converted 50+ automations to flows on Kubernetes", "X1.2")]}]}
    model(reply(ai))
    other = ok(client.get(url(app_id, f"/{ok(post(client, app_id), 202)['id']}")))
    assert "unsupported_technology" in codes(other)["experience[0].bullets[0]"]

    remembered = client.post(url(app_id, f"/{draft['id']}/remember"), json={"ref": "X1", "text": mine, "facts": ["X1.2"]})
    assert remembered.status_code == 201, remembered.text
    s = db_session.scalar(select(ProfileStatement).where(ProfileStatement.text == mine))
    assert s.context is not None and s.context.name == "Client: Example Telecom"
    assert s.source == "profile" and s.source_detail["via"] == "resume_edit"
    again = client.post(url(app_id, f"/{draft['id']}/remember"), json={"ref": "X1", "text": mine, "facts": ["X1.2"]})
    assert again.status_code == 200 and again.json() == {"added": False}  # no duplicate
    assert client.post(url(app_id, f"/{draft['id']}/remember"), json={"ref": "E1", "text": mine}).status_code == 422
    assert client.post(url(app_id, f"/{uuid.uuid4()}/remember"), json={"ref": "X1", "text": mine}).status_code == 404


def test_uncertainty_is_judged_on_the_facts_own_sentence() -> None:
    message = ("I converted process builders to flows so I wrote about 50+ I am not sure how many exactly. "
               "I tracked the work in Jira and created the test plans so the testers knew how to test.")
    assert not unsure("Tracked the work in Jira and created test plans for testers", message)
    assert unsure("Wrote about 50+ flows", message)
