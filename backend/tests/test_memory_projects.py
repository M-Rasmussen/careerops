"""Conversational memory of projects, replaying the "Java Test Automation Framework" conversation: a new project is
created from the applicant's description and its details saved under it (one group, one undo); a repository link and
later details reach the same project by name; details with no clear project wait once for the applicant to choose;
the résumé generator sees the project at once. Fictional profile; the applicant's messages as written."""

import json
import uuid
from typing import Any, Callable

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ApplicantProject, ProfileStatement
from app.services import profile_evidence
from tests.test_ai_usage import CHEAP, factory  # noqa: F401 (fixture)
from tests.test_applicant_info import PROFILE, fill_profile, new_draft, ok
from tests.test_conversations import answer, send, url
from tests.test_document_drafts import model, reply  # noqa: F401 (fixture)
from tests.test_resume_assistant import V5, prep_url, questions, work

FIRST = ("In April and May 2026, I developed a personal Java Test Automation Framework using Selenium WebDriver, TestNG, "
         "Maven, Cucumber for BDD, REST Assured for API testing, and Allure for test reporting. I implemented parallel "
         "test execution and automated screenshot capture.")
LINK = "https://github.com/M-Rasmussen/SeleniumTestProject"
DETAILS = ("Yes, I implemented both parallel test execution and automated screenshot capture on test failures. The "
           "framework tested authentication functionality on The Internet demonstration web application, including "
           "successful login, invalid credentials, error-message validation and secure-area verification. I also "
           "implemented REST API tests against JSONPlaceholder, validating HTTP status codes and response data. "
           "The framework includes Java 17 and GitHub Actions for continuous integration.")


def project(**over: Any) -> dict:
    return {"key": "N1", "name": "Java Test Automation Framework", "ref": None, "role": None, "start_year": None,
            "start_month": None, "end_year": None, "end_month": None, "ongoing": False, "repository_url": None,
            "demo_url": None, "url": None, "technologies": [], **over}


def fact(text: str, about: str = "N1", technologies: list[str] | None = None) -> dict:
    return {"text": text, "about": about, "client_or_context": None, "nature": "project", "corrects": None,
            "technologies": technologies or []}


def learned(client: TestClient, app_id: str) -> list[dict]:
    return ok(client.get(url(app_id)))["learned"]


def framework(db: Session) -> ApplicantProject:
    db.expire_all()
    return db.scalars(select(ApplicantProject).where(ApplicantProject.name == "Java Test Automation Framework")).one()


def test_the_java_framework_conversation_builds_one_project(
        client: TestClient, db_session: Session, factory: Callable[[], Session], model: Any) -> None:  # noqa: F811
    fill_profile(client)
    app_id = new_draft(client, "Example Health")
    provider = model(
        answer("That's a strong project for this role.", projects=[project(
            start_year=2026, start_month=4, end_year=2026, end_month=5,
            technologies=["Selenium WebDriver", "TestNG", "Maven", "Cucumber", "REST Assured", "Allure", "Kotlin"])],
            remember=[fact("Developed a personal Java Test Automation Framework using Selenium WebDriver, TestNG and Maven",
                           technologies=["Selenium WebDriver", "TestNG", "Maven"]),
                      fact("Implemented parallel test execution", about="general"),  # the model named no project
                      fact("Implemented automated screenshot capture")]),
        answer("Thanks for the link.", projects=[project(repository_url=LINK)]),
        answer("Great detail.", remember=[
            fact("Tested authentication on The Internet demonstration web application, including successful login, "
                 "invalid credentials, error-message validation and secure-area verification", about="general"),
            fact("Implemented REST API tests against JSONPlaceholder, validating HTTP status codes and response data",
                 about="general")]),
        questions(), reply(V5))

    ok(send(client, app_id, FIRST))
    items = learned(client, app_id)
    assert [i["status"] for i in items] == ["accepted"] * 4 and len({i["message_id"] for i in items}) == 1
    p = framework(db_session)
    assert (p.start_year, p.start_month, p.end_year, p.end_month) == (2026, 4, 2026, 5)
    assert "Kotlin" not in p.technologies and "REST Assured" in p.technologies  # only what the applicant wrote
    texts = [s.text for s in p.statements if s.status == "active"]
    assert texts == ["Developed a personal Java Test Automation Framework using Selenium WebDriver, TestNG and Maven",
                     "Implemented parallel test execution", "Implemented automated screenshot capture"]
    assert all(s.source == "conversation" and s.source_detail["quote"] == FIRST for s in p.statements)
    assert p.statements[0].technologies == ["Selenium WebDriver", "TestNG", "Maven"]

    ok(send(client, app_id, LINK))  # recognized by name from the conversation: the same project gets the link
    assert framework(db_session).repository_url == LINK
    assert len(db_session.scalars(select(ApplicantProject)).all()) == 1  # no second project

    ok(send(client, app_id, DETAILS))  # "the framework": the project the applicant mentioned last gets the details
    p = framework(db_session)
    assert len([s for s in p.statements if s.status == "active"]) == 5
    assert all(i["status"] == "accepted" for i in learned(client, app_id))

    # The next résumé sees the project immediately.
    ok(client.post(prep_url(app_id), json={"model": CHEAP.id}), 202)
    work(factory, provider)
    generation = json.loads(provider.calls[-1][1]["content"])["applicant_evidence"]
    assert any(r["project"] == "Java Test Automation Framework" and len(r["facts"]) == 5 for r in generation["projects"])
    assert any(f.text.startswith("Implemented REST API tests") for f in profile_evidence.current_evidence(db_session).facts.values())


def test_one_undo_removes_a_new_project_and_its_details(client: TestClient, db_session: Session, model: Any) -> None:  # noqa: F811
    fill_profile(client)
    app_id = new_draft(client, "Example Health")
    model(answer("Nice.", projects=[project()], remember=[fact("Implemented parallel test execution")]))
    ok(send(client, app_id, FIRST))
    message_id = learned(client, app_id)[0]["message_id"]
    after = ok(client.post(url(app_id, f"/learned/messages/{message_id}"), json={"action": "undo"}))
    assert {i["status"] for i in after["learned"]} == {"undone"}
    assert db_session.scalars(select(ApplicantProject)).all() == []
    assert db_session.scalar(select(ProfileStatement).where(ProfileStatement.source == "conversation")) is None


def test_details_without_a_clear_project_wait_once_for_a_choice(client: TestClient, db_session: Session, model: Any) -> None:  # noqa: F811
    fill_profile(client)
    for name in ("Incident Monitor", "Recipe Planner"):
        ok(client.post(f"{PROFILE}/projects", json={"name": name}), 201)
    app_id = new_draft(client, "Example Health")
    model(answer("Which project was this?", remember=[fact("Implemented parallel test execution", about="general"),
                                                      fact("Implemented automated screenshot capture", about="general")]),
          answer("Which one?", remember=[fact("Configured GitHub Actions for continuous integration", about="general")]),
          answer("Which one?", remember=[fact("Added Allure test reports", about="general")]))
    ok(send(client, app_id, "I implemented parallel test execution and automated screenshot capture."))
    pending = learned(client, app_id)
    assert [i["status"] for i in pending] == ["pending", "pending"]
    assert all(i["payload"]["needs_record"] == "projects" for i in pending)
    message_id = pending[0]["message_id"]
    assert client.post(url(app_id, f"/learned/{pending[0]['id']}/confirm")).status_code == 422  # choose a project first
    assert client.post(url(app_id, f"/learned/messages/{message_id}"), json={"action": "confirm"}).status_code == 422
    target = ok(client.get(url(app_id)))["projects"][1]
    assert target["name"] == "Recipe Planner"
    done = ok(client.post(url(app_id, f"/learned/messages/{message_id}"),
                          json={"action": "confirm", "project_id": target["id"]}))
    assert {i["status"] for i in done["learned"]} == {"accepted"}
    planner = db_session.get(ApplicantProject, uuid.UUID(target["id"]))
    db_session.refresh(planner)
    assert [s.text for s in planner.statements] == ["Implemented parallel test execution",
                                                    "Implemented automated screenshot capture"]
    # Or a new project, named once for the whole message.
    ok(send(client, app_id, "I configured GitHub Actions for continuous integration."))
    second = learned(client, app_id)[-1]["message_id"]
    ok(client.post(url(app_id, f"/learned/messages/{second}"),
                   json={"action": "confirm", "new_project": "Java Test Automation Framework"}))
    assert [s.text for s in framework(db_session).statements] == ["Configured GitHub Actions for continuous integration"]
    ok(send(client, app_id, "I added Allure test reports."))  # the same project name typed again
    third = learned(client, app_id)[-1]["message_id"]
    ok(client.post(url(app_id, f"/learned/messages/{third}"),
                   json={"action": "confirm", "new_project": "java test automation framework"}))
    assert len(db_session.scalars(select(ApplicantProject)).all()) == 3  # reused, not a second framework
    assert [s.text for s in framework(db_session).statements][-1] == "Added Allure test reports"


def test_a_project_name_the_applicant_never_used_is_not_created(client: TestClient, db_session: Session, model: Any) -> None:  # noqa: F811
    fill_profile(client)
    app_id = new_draft(client, "Example Health")
    model(answer("OK.", projects=[project(name="Enterprise Quality Platform")],
                 remember=[fact("Implemented parallel test execution")]))
    ok(send(client, app_id, "I implemented parallel test execution."))
    assert db_session.scalars(select(ApplicantProject)).all() == []
    [item] = learned(client, app_id)
    assert item["status"] == "pending" and item["payload"]["needs_record"] == "projects"


def test_details_recorded_before_projects_were_recognized_also_get_the_choice(
        client: TestClient, db_session: Session, model: Any) -> None:  # noqa: F811
    from app.models import ProfileProposal
    fill_profile(client)
    app_id = new_draft(client, "Example Health")
    model(answer("Noted."))
    ok(send(client, app_id, "I implemented parallel test execution."))
    message = ok(client.get(url(app_id)))["messages"][0]
    from app.models import Conversation
    conversation = db_session.scalars(select(Conversation)).one()
    db_session.add(ProfileProposal(id=uuid.uuid4(), conversation_id=conversation.id, message_id=uuid.UUID(message["id"]),
                                   action="add", status="pending", auto=False, reason="It isn't clear which job or project "
                                   "this belongs to.", created_at=conversation.created_at,
                                   payload={"text": "Implemented parallel test execution", "kind": "learning",
                                            "nature": "project", "context": None, "owner": None}))
    db_session.flush()
    [item] = learned(client, app_id)
    assert item["payload"]["needs_record"] == "projects"
    ok(client.post(url(app_id, f"/learned/messages/{message['id']}"),
                   json={"action": "confirm", "new_project": "Java Test Automation Framework"}))
    s = framework(db_session).statements[0]
    assert s.kind == "accomplishment" and s.text == "Implemented parallel test execution"
