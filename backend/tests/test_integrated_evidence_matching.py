"""Stage 2D.8D: the whole loop on one fictional profile. A requirement lacks evidence -> the applicant adds detailed,
multi-paragraph experience -> My Profile has it -> the earlier draft is unchanged, a new draft and AI matching use it,
earlier assessments read as stale, preference fit is untouched, and nothing is approved, selected or submitted.
Scripted models only; the test database only."""

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Application, ApplicationDocumentSelection, DocumentDraftApproval, JobMatch
from tests.test_applicant_info import PROFILE, fill_profile, new_draft, ok
from tests.test_discovery_ux import lead
from tests.test_document_drafts import model, post, reply, url  # noqa: F401 (fixtures)
from app.services import match_queue as mq
from tests.test_match_queue import ENV, LOCAL, AnyJob, factory  # noqa: F401 (fixture)
from tests.test_matching import happy_script, use_ai  # noqa: F401 (fixture)
from tests.test_resume_v5 import V5_PROFILE_OUTPUT

CONSULTING = ("- Delivered client software projects\nClient: Northwind Telecom\n- Built order status APIs in Java\n"
              "Client: Harbor Retirement\n- Built React forms for beneficiary updates")
DETAIL = ("On the Harbor Retirement engagement I reviewed every pull request for the beneficiary service, checking "
          "error handling, tests and query plans before approving.\n\n"
          "I also paired with two junior developers on their first changes and wrote the team's review checklist.")
GAP = {"requirement": "Experience performing code reviews", "note": "No code review work is described."}


def count(session: Session, model_: type) -> int:
    return session.scalar(select(func.count()).select_from(model_)) or 0


def match_body(quote: str) -> dict[str, Any]:
    return {"classification": "good_match", "recommendation": "Fictional.", "strongest_evidence": [quote], "partial": [], "uncertainties": [],
            "supported": [{"requirement": "Code review", "category": "required_skill", "evidence": [quote], "note": ""}],
            "missing": [{"requirement": "Kubernetes", "category": "preferred_skill"}]}


def test_requirement_to_profile_to_resume_and_matching(client: TestClient, db_session: Session, model: Any,  # noqa: F811
                                                         use_ai: Any, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
                                                         factory: Any) -> None:  # noqa: F811
    monkeypatch.setattr("app.services.matching.configured_model", lambda settings=None: ("fake", "scripted"))
    fill_profile(client)
    consulting = ok(client.post(f"{PROFILE}/experience", json={
        "employer": "Fictional Consulting Group", "title": "Software Engineer", "start_year": 2015, "end_year": 2018,
        "description": CONSULTING, "technologies": ["Java", "React"]}), 201)
    ok(client.post(f"{PROFILE}/projects", json={"name": "Sample Tracker", "description": "- Built a Flask dashboard"}), 201)
    app_id = new_draft(client, "Example Freight")

    # 1. A requirement lacks documented evidence.
    model(reply({**V5_PROFILE_OUTPUT, "gaps": [GAP]}), reply({**V5_PROFILE_OUTPUT, "gaps": []}))
    first = ok(client.get(url(app_id, f"/{ok(post(client, app_id), 202)['id']}")))
    [req] = first["requirements"]
    assert req["requirement"] == GAP["requirement"] and req["status"] in ("not_documented", "not_demonstrated")

    # AI matching before the new evidence (a saved job from discovery, explicitly assessed).
    discovered = lead(db_session, description="Example Freight builds shipment tracking software for regional carriers. "
                      "You will maintain Java services, review pull requests and improve test coverage with a small team. "
                      "Required: code reviews, Java. Preferred: Kubernetes.", filter_result="match")
    saved = ok(client.post(f"/api/discovery/jobs/{discovered.id}/save"))
    job_id = saved["saved_job_id"]
    before_listing = count(db_session, JobMatch)
    ok(client.get("/api/discovery/jobs"))
    assert count(db_session, JobMatch) == before_listing == 0  # listing never assesses
    use_ai(happy_script(job_id, match_body("Built order status APIs in Java")))
    old = ok(client.post("/api/matches", json={"job_id": job_id, "job_description": discovered.description}), 201)
    assert old["freshness"] == "current"
    # The same posting, assessed automatically by the matching queue (as Run discovery would).
    mq.enqueue(db_session, "discovery", ENV, settings=LOCAL)
    db_session.commit()
    assert mq.run_next(factory, AnyJob(assessment=match_body("Built order status APIs in Java")), LOCAL, ENV)["result"] == "assessed"
    assert ok(client.get(f"/api/discovery/jobs/{discovered.id}"))["experience_match"]["status"] == "current"

    # 2-5. Add my experience: detailed, multi-paragraph, previewed, confirmed, saved under its client.
    payload = {"source": "experience", "record_id": consulting["id"], "group": "Client: Harbor Retirement", "body": DETAIL,
               "technologies": ["GitHub"], "requirement": GAP["requirement"]}
    preview = ok(client.post(f"{PROFILE}/evidence/preview", json=payload))
    assert len(preview["statements"]) == 2 and not preview["blocked"]
    saved_entry = ok(client.post(f"{PROFILE}/evidence", json={**payload, "base_sha256": preview["base_sha256"],
                                                              "idempotency_key": str(uuid.uuid4()), "confirmed": True}), 201)
    assert saved_entry["entry"]["body"] == DETAIL and saved_entry["entry"]["provenance"] == "user_provided"
    assert [s["name"] for s in ok(client.get(f"{PROFILE}/skills"))] == ["Python"]  # not added automatically

    # 6. The original draft is unchanged.
    again = ok(client.get(url(app_id, f"/{first['id']}")))
    assert (again["evidence"], again["content"], again["requirements"]) == (first["evidence"], first["content"], first["requirements"])

    # 7. A new generation has the new evidence, under the right client.
    second = ok(client.get(url(app_id, f"/{ok(post(client, app_id), 202)['id']}")))
    [x3] = [r for r in second["evidence"]["experience"] if r["name"] == "Fictional Consulting Group"]
    heading = next(f["id"] for f in x3["facts"] if f["text"] == "Client: Harbor Retirement")
    [before] = [r for r in first["evidence"]["experience"] if r["name"] == "Fictional Consulting Group"]
    added = [f for f in x3["facts"] if f["text"] not in {b["text"] for b in before["facts"]}]
    assert [f["group"] for f in added] == [heading] * 2 and added[0]["text"].startswith("On the Harbor Retirement engagement")

    # 10. The earlier assessment is kept and labelled stale; 9. discovery shows the same.
    stale = ok(client.get(f"/api/matches/{old['id']}"))
    assert stale["freshness"] == "stale" and stale["assessment"] == old["assessment"]
    assert stale["stale_reasons"] == ["My Profile changed since this assessment."]
    fit = ok(client.get(f"/api/discovery/jobs/{discovered.id}"))
    assert fit["experience_match"]["status"] == "stale"
    assert fit["filter_result"] == "match" and fit["filter_reasons"] == ["ok"]  # 11. preference fit untouched

    # 8. AI matching uses the updated profile: the new statement can be quoted, with its client.
    provider = use_ai(happy_script(job_id, match_body("I reviewed every pull request for the beneficiary service")))
    new = ok(client.post("/api/matches", json={"job_id": job_id, "job_description": discovered.description}), 201)
    assert len(provider.calls) == 3 and new["freshness"] == "current"
    assert new["evidence_sources"][0]["client_or_context"] == "Client: Harbor Retirement"
    assert new["evidence_sources"][0]["kind"] == "professional"
    assert mq.enqueue(db_session, "reassess", ENV, settings=LOCAL)["queued"] == 1  # Reassess with My Profile
    db_session.commit()
    quote = "I reviewed every pull request for the beneficiary service"
    assert mq.run_next(factory, AnyJob(assessment=match_body(quote)), LOCAL, ENV)["result"] == "assessed"
    assert ok(client.get(f"/api/discovery/jobs/{discovered.id}"))["experience_match"]["status"] == "current"

    # 12. Nothing approved, selected or submitted automatically.
    assert count(db_session, DocumentDraftApproval) == 0 and count(db_session, ApplicationDocumentSelection) == 0
    assert db_session.get(Application, uuid.UUID(app_id)).status == "preparing"
    assert ok(client.get(f"/api/discovery/jobs/{discovered.id}"))["review_status"] == "saved"
