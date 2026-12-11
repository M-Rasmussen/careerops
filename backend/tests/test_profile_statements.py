"""Professional statements (Stage 1 of the career assistant): My Profile's descriptions are a view of statements with
stable ids; edits keep history; evidence is unchanged but gains stable sources."""

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.resume_facts import build_evidence, split_facts
from app.models import ApplicantExperience, ProfileContext, ProfileStatement
from app.services import profile_evidence, profile_statements as ps
from app.services.applicant_info import snapshot_from_profile
from app.services.applicant_profile import get_profile

JOB = {"employer": "Example Consulting", "title": "Software Engineer", "start_year": 2019, "end_year": 2023}
DESCRIPTION = """Consultant on client engagements.
Client: Example Bank:
• Migrated 30 services to Kubernetes, cutting deploy time 40%
• Built REST APIs in Java
Platform team
- Wrote Terraform modules for 12 environments
Mentored two interns"""


def job(client: TestClient, description: str | None = DESCRIPTION) -> dict[str, Any]:
    r = client.post("/api/applicant-profile/experience", json={**JOB, "description": description})
    assert r.status_code == 201, r.text
    return r.json()


def active(session: Session, record_id: uuid.UUID) -> list[ProfileStatement]:
    session.expire_all()
    return list(session.scalars(select(ProfileStatement).where(ProfileStatement.experience_id == record_id,
                                                               ProfileStatement.status == "active")
                                .order_by(ProfileStatement.position)))


def test_a_description_becomes_statements_and_groups_and_reads_back_the_same(client: TestClient, db_session: Session) -> None:
    created = job(client)
    rid = uuid.UUID(created["id"])
    statements = active(db_session, rid)
    contexts = db_session.scalars(select(ProfileContext).where(ProfileContext.experience_id == rid)).all()
    assert [c.name for c in contexts] == ["Client: Example Bank:", "Platform team"]
    assert [(s.kind, s.text) for s in statements] == [
        ("accomplishment", "Consultant on client engagements."),
        ("accomplishment", "Migrated 30 services to Kubernetes, cutting deploy time 40%"),
        ("accomplishment", "Built REST APIs in Java"),
        ("accomplishment", "Wrote Terraform modules for 12 environments"),
        ("accomplishment", "Mentored two interns")]
    bank, platform = contexts
    assert [s.context_id for s in statements] == [None, bank.id, bank.id, platform.id, platform.id]
    assert all(s.source == "profile" for s in statements)
    # The text shown in My Profile reads back as the same items (bullet markers normalized).
    assert ps.parse(created["description"], True) == ps.parse(DESCRIPTION, True)
    assert [(f.kind, f.text, f.group) for f in split_facts("X1", created["description"], grouped=True)] == \
        [(f.kind, f.text, f.group) for f in split_facts("X1", DESCRIPTION, grouped=True)]


def test_saving_the_same_text_changes_nothing_and_edits_keep_history(client: TestClient, db_session: Session) -> None:
    created = job(client)
    rid = uuid.UUID(created["id"])
    before = {s.text: s.id for s in active(db_session, rid)}
    assert client.patch(f"/api/applicant-profile/experience/{rid}", json={"title": "Senior Engineer"}).status_code == 200
    assert {s.text: s.id for s in active(db_session, rid)} == before  # unchanged lines keep their statements
    edited = DESCRIPTION.replace("cutting deploy time 40%", "cutting deploy time 45%").replace("Mentored two interns\n", "") \
        .replace("Mentored two interns", "") + "\n- Automated release notes"
    r = client.patch(f"/api/applicant-profile/experience/{rid}", json={"description": edited})
    assert r.status_code == 200
    now = active(db_session, rid)
    corrected = next(s for s in now if "45%" in s.text)
    assert corrected.supersedes_id == before["Migrated 30 services to Kubernetes, cutting deploy time 40%"]
    old = db_session.get(ProfileStatement, corrected.supersedes_id)
    assert old is not None and old.status == "superseded" and "40%" in old.text  # history kept
    assert db_session.get(ProfileStatement, before["Mentored two interns"]).status == "retracted"  # type: ignore[union-attr]
    assert now[-1].text == "Automated release notes" and now[-1].supersedes_id is None
    assert {s.id for s in now} >= {before["Built REST APIs in Java"], before["Consultant on client engagements."]}
    history = client.get("/api/applicant-profile/statements", params={"history": True}).json()
    assert {s["status"] for s in history} == {"active", "superseded", "retracted"}


def test_corrections_and_retractions_can_be_undone(client: TestClient, db_session: Session) -> None:
    rid = uuid.UUID(job(client)["id"])
    first = active(db_session, rid)[1]
    fixed = ps.supersede(db_session, first.id, "Migrated 32 services to Kubernetes", source="profile")
    again = ps.supersede(db_session, fixed.id, "Migrated 32 services to Kubernetes on EKS", source="profile")
    db_session.commit()
    assert [s.text for s in active(db_session, rid)][1] == "Migrated 32 services to Kubernetes on EKS"
    assert again.context_id == first.context_id and again.supersedes_id == fixed.id
    ps.restore(db_session, first.id)  # undo both corrections: the original is back in its place
    db_session.commit()
    texts = [s.text for s in active(db_session, rid)]
    assert texts[1] == "Migrated 30 services to Kubernetes, cutting deploy time 40%" and len(texts) == 5
    ps.retract(db_session, first.id)
    db_session.commit()
    assert "Migrated 30 services" not in get_profile(db_session).experience[0].description  # type: ignore[operator]
    ps.restore(db_session, first.id)
    db_session.commit()
    assert [s.text for s in active(db_session, rid)] == texts
    with pytest.raises(ps.StatementError):
        ps.retract(db_session, fixed.id)  # not active


def test_evidence_is_the_same_facts_with_stable_sources(client: TestClient, db_session: Session) -> None:
    rid = uuid.UUID(job(client)["id"])
    client.post("/api/applicant-profile/projects", json={"name": "CareerOps", "description": "Key features:\n- Job tracker"})
    snapshot = snapshot_from_profile(get_profile(db_session))
    from_text = build_evidence(snapshot)  # the description text, as before statements
    from_statements = profile_evidence.current_evidence(db_session)
    strip = lambda ev: [(f.id, f.kind, f.text, f.group) for r in (*ev.experience, *ev.projects) for f in r.facts]  # noqa: E731
    assert strip(from_statements) == strip(from_text)
    ids = {s.id for s in active(db_session, rid)}
    sources = [f.source for f in from_statements.experience[0].facts]
    assert all(src and src.split(":")[0] in ("statement", "context") for src in sources)
    assert {uuid.UUID(src.split(":")[1]) for src in sources if src.startswith("statement:")} == ids  # type: ignore[union-attr]
    assert from_statements.projects[0].facts[0].kind == "context"  # a project's heading line stays a context line


def test_detailed_experience_becomes_statements_in_its_group(client: TestClient, db_session: Session) -> None:
    rid = job(client)["id"]
    body = {"source": "experience", "record_id": rid, "group": "Client: Example Bank:",
            "body": "Designed the payments reconciliation service. It processed 2M events a day.",
            "technologies": ["Kafka"], "requirement": "Event streaming"}
    preview = client.post("/api/applicant-profile/evidence/preview", json=body).json()
    saved = client.post("/api/applicant-profile/evidence", json={**body, "base_sha256": preview["base_sha256"],
                                                                 "idempotency_key": str(uuid.uuid4()), "confirmed": True})
    assert saved.status_code == 201, saved.text
    statements = active(db_session, uuid.UUID(rid))
    texts = [s.text for s in statements]
    # End of the Example Bank group, before the next group's statements.
    assert texts[3:5] == ["Designed the payments reconciliation service.", "It processed 2M events a day."]
    new = statements[3]
    assert new.source == "detailed_experience" and new.technologies == ["Kafka"]
    assert new.source_detail["entry_id"] == saved.json()["entry"]["id"] and new.source_detail["requirement"] == "Event streaming"
    assert new.context_id == statements[1].context_id
    ev = profile_evidence.current_evidence(db_session)
    fact = next(f for f in ev.experience[0].facts if f.text == "It processed 2M events a day.")
    assert fact.group is not None and ev.facts[fact.group].text == "Client: Example Bank:"
    assert "Kafka" in ev.experience[0].technologies
    # It's part of My Profile now: shown in the description, and a duplicate is refused.
    assert "- It processed 2M events a day." in client.get("/api/applicant-profile").json()["experience"][0]["description"]
    again = client.post("/api/applicant-profile/evidence/preview", json={**body, "body": "Built REST APIs in Java"}).json()
    assert any(i["code"] == "duplicate" for i in again["issues"])


def test_adding_an_ungrouped_statement_keeps_it_ungrouped(client: TestClient, db_session: Session) -> None:
    rid = uuid.UUID(job(client)["id"])
    ps.add(db_session, text="Ran the on-call rotation", source="profile", owner=("experience", rid))
    db_session.commit()
    profile = get_profile(db_session)
    facts = split_facts("X1", profile.experience[0].description, grouped=True)
    added = next(f for f in facts if f.text == "Ran the on-call rotation")
    assert added.group is None and facts.index(added) == 1  # before the first group
    with pytest.raises(ps.StatementError):
        ps.add(db_session, text="x", source="profile", owner=("experience", rid), context="No such client")


def test_learning_statements_are_stored_but_never_resume_evidence(client: TestClient, db_session: Session) -> None:
    job(client)
    client.post("/api/applicant-profile/skills", json={"name": "Rust", "category": "Languages"})
    edu = client.post("/api/applicant-profile/education", json={"institution": "Example University"}).json()
    ps.add(db_session, text="Learning Rust through Rustlings exercises", source="profile", kind="learning",
           technologies=["Rust"])
    ps.add(db_session, text="Thesis on distributed consensus", source="profile", owner=("education", uuid.UUID(edu["id"])))
    db_session.commit()
    listed = client.get("/api/applicant-profile/statements").json()
    learning = next(s for s in listed if s["kind"] == "learning")
    assert learning["owner"] == {"source": "general", "record_id": None, "name": None} and learning["skills"] == ["Rust"]
    thesis = next(s for s in listed if s["text"].startswith("Thesis"))
    assert thesis["owner"]["source"] == "education" and thesis["owner"]["name"] == "Example University"
    k8s = next(s for s in listed if "Kubernetes" in s["text"])
    assert k8s["context"]["name"] == "Client: Example Bank:" and "Kubernetes" in k8s["skills"]
    texts = [f.text for f in profile_evidence.current_evidence(db_session).facts.values()]
    assert not any("Rustlings" in t or "Thesis" in t for t in texts)


def test_deleting_a_record_deletes_its_statements_and_groups(client: TestClient, db_session: Session) -> None:
    rid = job(client)["id"]
    assert client.delete(f"/api/applicant-profile/experience/{rid}").status_code == 204
    db_session.expire_all()
    assert db_session.scalars(select(ProfileStatement)).all() == []
    assert db_session.scalars(select(ProfileContext)).all() == []


def test_a_record_built_in_code_gets_statements_at_flush(db_session: Session) -> None:
    from app.services.applicant_profile import _ensure_profile
    _ensure_profile(db_session)
    row = ApplicantExperience(id=uuid.uuid4(), profile_id=1, employer="Example Co", title="Engineer",
                              description="- Built the billing service")
    db_session.add(row)
    db_session.commit()
    assert [s.text for s in active(db_session, row.id)] == ["Built the billing service"]
    assert row.description == "- Built the billing service"
