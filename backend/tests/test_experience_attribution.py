"""Experience attribution from the résumé conversation (scripted model replies through the real API): each detail goes
to its own job, client group or project; denials are never saved; a detail without a clear owner can always be saved
to a job or a project the applicant picks; a denial that corrects a saved statement takes it back (undo restores it)."""

import uuid
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ApplicantExperience, ApplicantProject, ProfileStatement
from tests.test_applicant_info import PROFILE, new_draft, ok
from tests.test_conversations import answer, send, url
from tests.test_document_drafts import model, reply  # noqa: F401 (fixture)

SCENARIO_A = ("I primarily worked with Apex at Example Consulting on the AT&T engagement. I also developed a custom LWC component "
              "using JavaScript and tested it in Chrome and Edge. I used React and Vite on my CareerOps personal project. "
              "I do not have confirmed experience with GraphQL or Webpack.")


def profile(client: TestClient) -> None:
    ok(client.patch(PROFILE, json={"first_name": "Jordan", "last_name": "Sample"}))
    ok(client.post(f"{PROFILE}/experience", json={
        "employer": "Example Consulting", "title": "Software Engineer", "start_year": 2021,
        "description": "Client: AT&T\n- Maintained Apex triggers\nClient: TIAA\n- Worked with SQL"}), 201)
    for name in ("CareerOps", "Incident Monitor"):
        ok(client.post(f"{PROFILE}/projects", json={"name": name, "description": "- Built a FastAPI backend"}), 201)
    ok(client.post(f"{PROFILE}/skills", json={"name": "Python", "category": "Languages", "proficiency": "advanced"}), 201)


def fact(text: str, about: str, nature: str = "experience", context: str | None = None,
         technologies: list[str] | None = None, corrects: str | None = None) -> dict:
    return {"text": text, "about": about, "client_or_context": context, "nature": nature, "corrects": corrects,
            "technologies": technologies or []}


def texts(db: Session, **owner: Any) -> list[tuple[str, str | None]]:
    db.expire_all()
    rows = db.scalars(select(ProfileStatement).filter_by(status="active", **owner).order_by(ProfileStatement.position))
    return [(s.text, s.context.name if s.context else None) for s in rows]


def ids(db: Session) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    job = db.scalars(select(ApplicantExperience)).one()
    p = {r.name: r.id for r in db.scalars(select(ApplicantProject))}
    return job.id, p["CareerOps"], p["Incident Monitor"]


def test_scenario_a_mixed_job_and_project_experience(client: TestClient, db_session: Session, model: Any) -> None:  # noqa: F811
    profile(client)
    app_id = new_draft(client, "Example Bank")
    model(answer("Thanks: that fills in the AT&T frontend work.", remember=[
        fact("Primarily worked with Apex on the AT&T engagement", "X1", context="Client: AT&T", technologies=["Apex"]),
        fact("Developed a custom LWC component using JavaScript", "X1", context="Client: AT&T",
             technologies=["Lightning Web Components", "JavaScript"]),
        fact("Tested the component in Chrome and Edge", "X1", context="Client: AT&T"),
        fact("Used React and Vite on the CareerOps personal project", "P1", nature="project", technologies=["React", "Vite"]),
        fact("Do not have confirmed experience with GraphQL or Webpack", "general", nature="familiarity",
             technologies=["GraphQL", "Webpack"]),
        fact("Maintained Apex triggers", "X1", context="Client: AT&T"),  # already in My Profile
    ]))
    convo = ok(send(client, app_id, SCENARIO_A))
    job, careerops, monitor = ids(db_session)
    # 1, 4: AT&T details under the job's AT&T group, saved without asking; 2: React/Vite on CareerOps only.
    assert texts(db_session, experience_id=job) == [
        ("Maintained Apex triggers", "Client: AT&T"), ("Primarily worked with Apex on the AT&T engagement", "Client: AT&T"),
        ("Developed a custom LWC component using JavaScript", "Client: AT&T"),
        ("Tested the component in Chrome and Edge", "Client: AT&T"), ("Worked with SQL", "Client: TIAA")]
    assert texts(db_session, project_id=careerops) == [
        ("Built a FastAPI backend", None), ("Used React and Vite on the CareerOps personal project", None)]
    assert texts(db_session, project_id=monitor) == [("Built a FastAPI backend", None)]
    # 3: the denial is nowhere; 5: the existing statement isn't proposed again.
    everything = " ".join(t for t, _ in texts(db_session))
    assert "GraphQL" not in everything and "Webpack" not in everything
    assert [i["payload"]["text"] for i in convo["learned"]].count("Maintained Apex triggers") == 0
    assert all(i["status"] == "accepted" for i in convo["learned"])
    # The applicant sees where each detail went (never one record's label for the whole message).
    where = {i["payload"]["text"]: i["payload"]["where"] for i in convo["learned"]}
    assert where["Tested the component in Chrome and Edge"] == "Example Consulting — Software Engineer · Client: AT&T"
    assert where["Used React and Vite on the CareerOps personal project"] == "CareerOps"
    assert [j["name"] for j in convo["jobs"]] == ["Example Consulting — Software Engineer"]


def test_scenario_b_unclear_owner_can_be_saved_to_a_job_or_project(
        client: TestClient, db_session: Session, model: Any) -> None:  # noqa: F811
    profile(client)
    app_id = new_draft(client, "Example Bank")
    model(answer("Which job or project was this?", remember=[
        # The model labelled it a job's experience, but its own words say personal projects: a project is asked for.
        fact("Used Vite for frontend builds in personal projects", "general", technologies=["Vite"])]),
          answer("Got it.", remember=[fact("Wrote browser test plans", "general")]))
    ok(send(client, app_id, "I used Vite for frontend builds in personal projects."))
    item = ok(client.get(url(app_id)))["learned"][-1]
    assert (item["status"], item["payload"]["needs_record"], item["payload"]["nature"]) == ("pending", "projects", "project")
    job, careerops, _ = ids(db_session)
    group = url(app_id, f"/learned/messages/{item['message_id']}")
    assert client.post(group, json={"action": "confirm"}).status_code == 422  # a choice is needed, and offered
    assert client.post(group, json={"action": "confirm", "experience_id": str(job),
                                    "project_id": str(careerops)}).status_code == 422  # one choice
    assert client.post(group, json={"action": "confirm", "experience_id": str(uuid.uuid4())}).status_code == 404
    ok(client.post(group, json={"action": "confirm", "project_id": str(careerops)}))
    assert texts(db_session, project_id=careerops)[-1] == ("Used Vite for frontend builds in personal projects", None)
    # A detail that needs a job can be given one (the selector offers jobs too; before, only projects could be chosen).
    ok(send(client, app_id, "I wrote browser test plans."))
    second = ok(client.get(url(app_id)))["learned"][-1]
    assert second["payload"]["needs_record"] == "experience"
    done = ok(client.post(url(app_id, f"/learned/messages/{second['message_id']}"),
                          json={"action": "confirm", "experience_id": str(job)}))
    assert done["learned"][-1]["payload"]["where"] == "Example Consulting — Software Engineer"
    assert ("Wrote browser test plans", None) in texts(db_session, experience_id=job)


def test_scenario_f_a_denial_that_corrects_takes_the_statement_back(
        client: TestClient, db_session: Session, model: Any) -> None:  # noqa: F811
    profile(client)
    app_id = new_draft(client, "Example Bank")
    sql = "S2"  # My Profile's order: "Maintained Apex triggers" = S1, "Worked with SQL" = S2
    model(answer("Understood, I'll leave SQL off TIAA.",
                 remember=[fact("Did not use SQL at TIAA", "X1", context="Client: TIAA", corrects=sql)]))
    ok(send(client, app_id, "Actually I did not use SQL at TIAA."))
    item = ok(client.get(url(app_id)))["learned"][-1]
    assert (item["action"], item["status"], item["payload"]["retract"]) == ("correct", "pending", True)
    assert item["reason"] == "This removes “Worked with SQL”."
    ok(client.post(url(app_id, f"/learned/messages/{item['message_id']}"), json={"action": "confirm"}))
    job, _, _ = ids(db_session)
    assert texts(db_session, experience_id=job) == [("Maintained Apex triggers", "Client: AT&T")]  # nothing like "Did not"
    ok(client.post(url(app_id, f"/learned/messages/{item['message_id']}"), json={"action": "undo"}))
    assert ("Worked with SQL", "Client: TIAA") in texts(db_session, experience_id=job)


def test_a_detail_for_this_resume_only_reaches_its_drafts_not_my_profile(
        client: TestClient, db_session: Session, model: Any) -> None:  # noqa: F811
    from tests.test_document_drafts import post
    from tests.test_document_drafts import url as drafts_url
    profile(client)
    app_id, other = new_draft(client, "Example Bank"), new_draft(client, "Other Co")
    model(answer("Noted.", remember=[fact("Created test plans for the QA team", "X1", context="Client: AT&T"),
                                     fact("Probably reviewed a few designs", "X1", context="Client: AT&T")]),
          reply(), reply(), reply())
    ok(send(client, app_id, "I created test plans for the QA team at AT&T. I probably reviewed a few designs."))
    items = ok(client.get(url(app_id)))["learned"]
    assert {i["payload"]["text"]: i["status"] for i in items} == {
        "Created test plans for the QA team": "accepted", "Probably reviewed a few designs": "pending"}
    job, _, _ = ids(db_session)
    before = texts(db_session, experience_id=job)
    pending = [i for i in ok(client.get(url(app_id)))["learned"] if i["status"] == "pending"]
    assert pending  # the unsure detail waits
    ok(client.post(url(app_id, f"/learned/messages/{pending[0]['message_id']}"),
                   json={"action": "confirm", "scope": "application"}))
    assert texts(db_session, experience_id=job) == before  # My Profile unchanged
    shown = {i["payload"]["text"]: i for i in ok(client.get(url(app_id)))["learned"]}
    assert shown["Probably reviewed a few designs"]["payload"]["application_only"] is True
    # This application's next draft cites it as a fact of the AT&T group; another application's draft doesn't have it.
    draft = ok(client.get(drafts_url(app_id, f"/{ok(post(client, app_id), 202)['id']}")))
    facts = {f["text"]: f for r in draft["evidence"]["experience"] for f in r["facts"]}
    assert facts["Probably reviewed a few designs"]["source"].startswith("conversation:")
    assert facts["Probably reviewed a few designs"]["group"] == facts["Client: AT&T"]["id"]
    elsewhere = ok(client.get(drafts_url(other, f"/{ok(post(client, other), 202)['id']}")))
    assert "Probably reviewed a few designs" not in str(elsewhere["evidence"])
    # Stop using it: the next draft no longer has it.
    ok(client.post(url(app_id, f"/learned/messages/{pending[0]['message_id']}"), json={"action": "undo"}))
    again = ok(client.get(drafts_url(app_id, f"/{ok(post(client, app_id), 202)['id']}")))
    assert "Probably reviewed a few designs" not in str(again["evidence"])
