"""Backend support for the frontend simplification: legacy AI matching is off by default, Discovery's default view
(explicit preferences: match + unknown) uses a repeatable preference filter, the Company Directory can list useful
sources first, My Profile corrects/retracts/restores statements with their history kept, and learned details waiting
for a decision are listed across applications. Fictional data; no network, no model call beyond scripted replies."""

import uuid
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.config import get_matching_queue_env
from app.models import ApplicantExperience, Company, DiscoveredJob, ProfileStatement
from tests.test_applicant_info import PROFILE, new_draft, ok
from tests.test_conversations import answer, send
from tests.test_discovery_inbox import URL, sync
from tests.test_document_drafts import model  # noqa: F401 (fixture)
from tests.test_experience_attribution import fact, profile
from tests.test_role_eligibility import posting


def test_legacy_matching_worker_is_off_unless_enabled(monkeypatch: Any) -> None:
    monkeypatch.delenv("MATCHING_WORKER_ENABLED", raising=False)
    assert get_matching_queue_env().worker_enabled is False
    monkeypatch.setenv("MATCHING_WORKER_ENABLED", "true")
    assert get_matching_queue_env().worker_enabled is True


def test_preference_filter_is_repeatable_and_single_values_still_work(client: TestClient, db_session: Session) -> None:
    sync(db_session, *[posting(i, f"Backend Engineer {i}", canonical_url=URL.format(i)) for i in ("m", "u", "r")])
    for pid, result in (("m", "match"), ("u", "unknown"), ("r", "rejected")):
        db_session.execute(update(DiscoveredJob).where(DiscoveredJob.source_posting_id == pid).values(filter_result=result))
    db_session.commit()

    def titles(**params: Any) -> list[str]:
        r = client.get("/api/discovery/jobs", params=params)
        assert r.status_code == 200, r.text
        return sorted(j["title"] for j in r.json())

    assert titles(filter_result=["match", "unknown"]) == ["Backend Engineer m", "Backend Engineer u"]
    assert titles(filter_result="match") == ["Backend Engineer m"]  # an existing single-value link
    assert titles() == ["Backend Engineer m", "Backend Engineer r", "Backend Engineer u"]  # no filter = any
    summary = client.get("/api/discovery/jobs/summary", params={"filter_result": ["match", "unknown"]}).json()
    assert summary["matching"] == 2 and summary["by_result"] == {"match": 1, "unknown": 1, "rejected": 1}
    assert client.get("/api/discovery/jobs", params={"filter_result": "maybe"}).status_code == 422


def test_useful_company_sort_lists_watched_verified_and_active_sources_first(client: TestClient, db_session: Session) -> None:
    for name, watch in (("Aardvark Empty", False), ("Zeta Watched", True)):
        db_session.add(Company(id=uuid.uuid4(), name=name, origin="manual", watchlist=watch, verification_status="unresolved"))
    db_session.commit()
    names = [c["name"] for c in client.get("/api/companies", params={"sort": "useful", "limit": 200}).json()]
    assert names.index("Zeta Watched") < names.index("Aardvark Empty")
    by_name = [c["name"] for c in client.get("/api/companies", params={"limit": 200}).json()]  # the API default stays name
    assert by_name == sorted(by_name, key=str.lower)
    assert client.get("/api/companies", params={"sort": "nonsense"}).status_code == 422


def _statements(client: TestClient, history: bool = True) -> list[dict[str, Any]]:
    return ok(client.get(f"{PROFILE}/statements", params={"history": history}))


def test_statements_are_corrected_retracted_and_restored_with_history_kept(client: TestClient, db_session: Session) -> None:
    ok(client.post(f"{PROFILE}/experience", json={
        "employer": "Example Consulting", "title": "Software Engineer", "start_year": 2021,
        "description": "Client: Example Bank\n- Built REST APIs in Java\n- Wrote test plans"}), 201)
    first = next(s for s in _statements(client) if s["text"] == "Built REST APIs in Java")

    after = ok(client.post(f"{PROFILE}/statements/{first['id']}/correct", json={"text": "Built REST APIs in Java and Kotlin"}))
    old = next(s for s in after if s["id"] == first["id"])
    new = next(s for s in after if s["supersedes_id"] == first["id"])
    assert (old["status"], new["status"], new["text"]) == ("superseded", "active", "Built REST APIs in Java and Kotlin")
    assert new["context"]["name"] == old["context"]["name"] == "Client: Example Bank"  # same group and place
    assert new["source"] == "profile" and new["source_detail"] == {"via": "my_profile"}
    job = db_session.scalars(select(ApplicantExperience)).one()
    db_session.refresh(job)
    assert "Built REST APIs in Java and Kotlin" in job.description and "Built REST APIs in Java\n" not in job.description

    # A superseded statement can't be corrected again; the active one can be taken out, never deleted.
    assert client.post(f"{PROFILE}/statements/{first['id']}/correct", json={"text": "x"}).status_code == 409
    ok(client.post(f"{PROFILE}/statements/{new['id']}/retract"))
    assert "Kotlin" not in " ".join(s["text"] for s in _statements(client, history=False))
    assert db_session.get(ProfileStatement, uuid.UUID(new["id"])) is not None
    ok(client.post(f"{PROFILE}/statements/{new['id']}/restore"))
    assert "Built REST APIs in Java and Kotlin" in [s["text"] for s in _statements(client, history=False)]

    # Restoring the original undoes the correction (the correction is kept as retracted).
    restored = ok(client.post(f"{PROFILE}/statements/{first['id']}/restore"))
    status = {s["id"]: s["status"] for s in restored}
    assert (status[first["id"]], status[new["id"]]) == ("active", "retracted")
    assert client.post(f"{PROFILE}/statements/{uuid.uuid4()}/retract").status_code == 404
    assert client.post(f"{PROFILE}/statements/{first['id']}/correct", json={"text": ""}).status_code == 422


def test_pending_knowledge_lists_waiting_details_across_applications(client: TestClient, db_session: Session,
                                                                     model: Any) -> None:  # noqa: F811
    profile(client)
    app_id = new_draft(client, "Example Bank")
    assert ok(client.get("/api/learned/pending"))["groups"] == []
    model(answer("Which project was it?", remember=[fact("Used Vite for frontend builds in personal projects", "general",
                                                         technologies=["Vite"])]))
    ok(send(client, app_id, "I used Vite for frontend builds in personal projects."))

    pending = ok(client.get("/api/learned/pending"))
    [group] = pending["groups"]
    assert (group["application_id"], group["company"], group["application_status"]) == (app_id, "Example Bank", "preparing")
    assert group["message"].startswith("I used Vite") and group["learned"][0]["status"] == "pending"
    assert group["learned"][0]["payload"]["needs_record"] == "projects"
    assert {p["name"] for p in pending["projects"]} == {"CareerOps", "Incident Monitor"} and pending["jobs"]

    # Resolved through the existing per-application action: it leaves the list.
    careerops = next(p["id"] for p in pending["projects"] if p["name"] == "CareerOps")
    ok(client.post(f"/api/applications/{app_id}/conversation/learned/messages/{group['message_id']}",
                   json={"action": "confirm", "project_id": careerops}))
    assert ok(client.get("/api/learned/pending"))["groups"] == []
