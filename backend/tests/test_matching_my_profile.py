"""Stage 2D.8C: AI matching (and discovery's experience fit) read My Profile: records, projects, detailed entries,
skills and education; assessments know when they're stale. Fictional data, scripted providers, no network."""

import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.agent.matching_profile import matching_profile, sources
from app.agent.resume_facts import build_evidence
from app.models import AgentRun, Job
from app.schemas import ApplicantSnapshot
from tests.test_matching import JD, SETTINGS, call, fill_my_profile, happy_script, reply, use_ai  # noqa: F401 (fixture)

PROFILE = "/api/applicant-profile"
CONSULTING = "- Fixed batch report failures\nClient: Northwind\n- Built order status APIs in Java\nClient: Harbor\n- Built React intake forms"


def assessment(*supported: tuple[str, str], partial: list[tuple[str, str]] = (), missing: list[str] = ()) -> dict[str, Any]:
    q = lambda req, quote: {"requirement": req, "category": "required_skill", "evidence": [quote], "note": ""}  # noqa: E731
    return {"classification": "good_match", "recommendation": "Fictional.", "strongest_evidence": [s[1] for s in supported[:1]],
            "supported": [q(*s) for s in supported],
            "partial": [q(*p) for p in partial], "uncertainties": [],
            "missing": [{"requirement": m, "category": "required_skill"} for m in missing]}


def setup(client: TestClient) -> dict[str, str]:
    fill_my_profile(client)
    consulting = client.post(f"{PROFILE}/experience", json={"employer": "Example Consulting", "title": "Software Engineer",
                                                            "start_year": 2017, "end_year": 2019, "description": CONSULTING}).json()
    client.post(f"{PROFILE}/projects", json={"name": "Sample Tracker", "description": "- Built a Flask dashboard"})
    client.post(f"{PROFILE}/skills", json={"name": "Kubernetes", "category": "Tools"})
    preview = client.post(f"{PROFILE}/evidence/preview", json={
        "source": "experience", "record_id": consulting["id"], "group": "Client: Harbor",
        "body": "I reviewed pull requests for the intake team every week.\n\nI tuned the slow PostgreSQL queries."}).json()
    assert client.post(f"{PROFILE}/evidence", json={
        "source": "experience", "record_id": consulting["id"], "group": "Client: Harbor", "base_sha256": preview["base_sha256"],
        "body": "I reviewed pull requests for the intake team every week.\n\nI tuned the slow PostgreSQL queries.",
        "idempotency_key": str(uuid.uuid4()), "confirmed": True}).status_code == 201
    job = client.post("/api/jobs", json={"company": "Example Freight", "title": "Backend Engineer"}).json()
    return {"job": job["id"], "consulting": consulting["id"]}


def run(client: TestClient, use_ai: Any, job_id: str, body: dict[str, Any], **extra: Any) -> Any:  # noqa: F811
    provider = use_ai(happy_script(job_id, body))
    return provider, client.post("/api/matches", json={"job_id": job_id, "job_description": JD, **extra})


def test_matching_reads_my_profile_with_its_distinctions(client: TestClient, use_ai: Any) -> None:  # noqa: F811
    ids = setup(client)
    body = assessment(("Code review", "reviewed pull requests for the intake team"), ("Python", "5 years of Python and FastAPI"),
                      partial=[("Flask", "Built a Flask dashboard"), ("Kubernetes", "Kubernetes")], missing=["Go"])
    provider, r = run(client, use_ai, ids["job"], body)
    assert r.status_code == 201, r.text
    tool = [m for m in provider.calls[-1] if m["role"] == "tool"][1]
    profile = json.loads(tool["content"])["profile"]
    assert [x["employer"] for x in profile["professional_experience"]] == ["Example Logistics", "Example Consulting"]
    consulting = profile["professional_experience"][1]
    assert {"id": "X2.6", "text": "I reviewed pull requests for the intake team every week.", "client_or_context": "Client: Harbor"} \
        in consulting["statements"]  # detailed experience, under its client; headings aren't statements
    assert all(s["text"] not in ("Client: Harbor", "Client: Northwind") for s in consulting["statements"])
    assert profile["projects"][0]["project"] == "Sample Tracker" and profile["listed_skills"] == [{"name": "Kubernetes", "category": "Tools"}]
    assert "sam.example@example.com" not in tool["content"]
    kinds = {s["quote"]: (s["kind"], s["record_name"], s["client_or_context"]) for s in r.json()["evidence_sources"]}
    assert kinds == {
        "reviewed pull requests for the intake team": ("professional", "Example Consulting", "Client: Harbor"),
        "5 years of Python and FastAPI": ("professional", "Example Logistics", None),
        "Built a Flask dashboard": ("project", "Sample Tracker", None),
        "Kubernetes": ("listed_skill", None, None)}


def test_a_quote_not_in_my_profile_is_refused(client: TestClient, use_ai: Any) -> None:  # noqa: F811
    ids = setup(client)
    _, r = run(client, use_ai, ids["job"], assessment(("Go", "Built Go services at Northwind")))
    assert r.status_code == 502  # the tool refused it; the scripted model had no other answer


def test_profile_job_and_model_changes_make_an_assessment_stale(client: TestClient, use_ai: Any, db_session: Session) -> None:  # noqa: F811
    ids = setup(client)
    body = assessment(("Python", "5 years of Python and FastAPI"))
    _, first = run(client, use_ai, ids["job"], body)
    match = first.json()["id"]
    get = lambda: client.get(f"/api/matches/{match}").json()  # noqa: E731
    assert (get()["freshness"], get()["stale_reasons"]) == ("current", [])
    _, again = run(client, use_ai, ids["job"], body)
    assert again.status_code == 200 and again.json()["reused"] is True  # unchanged inputs: reused, no model call

    job = db_session.get(Job, uuid.UUID(ids["job"]))
    job.location = "Remote"
    db_session.commit()
    assert get()["stale_reasons"] == ["The saved job changed since this assessment."]
    preview = client.post(f"{PROFILE}/evidence/preview", json={"source": "experience", "record_id": ids["consulting"],
                                                                "body": "Wrote the on-call runbook."}).json()
    client.post(f"{PROFILE}/evidence", json={"source": "experience", "record_id": ids["consulting"], "body": "Wrote the on-call runbook.",
                                             "base_sha256": preview["base_sha256"], "idempotency_key": str(uuid.uuid4()), "confirmed": True})
    assert get()["freshness"] == "stale" and get()["stale_reasons"][0] == "My Profile changed since this assessment."
    assert get()["assessment"] == first.json()["assessment"]  # recorded result unchanged
    provider, new = run(client, use_ai, ids["job"], body)
    assert new.status_code == 201 and len(provider.calls) == 3  # the new evidence means a new run
    assert "Wrote the on-call runbook." in [m for m in provider.calls[-1] if m["role"] == "tool"][1]["content"]
    assert client.get(f"/api/matches/{new.json()['id']}").json()["freshness"] == "current"


def test_a_different_model_marks_it_stale() -> None:
    from app.services.matching import freshness

    class Run:
        provider, model = "openai", "model-a"

    class Match:
        profile_source, profile_fingerprint, prompt_version = "my_profile", "fp", "job-match-v4"
        run = Run()
        job = Job(id=uuid.uuid4(), company="Example Co", title="Dev")
        job_description = "d"
        job_fingerprint = ""

    from app.agent.tools import job_snapshot
    from app.services.matching import job_fingerprint
    Match.job_fingerprint = job_fingerprint(job_snapshot(Match.job), "d")
    assert freshness(Match(), "fp", ("openai", "model-a")) == ("current", [])  # type: ignore[arg-type]
    assert freshness(Match(), "fp", ("openai", "model-b")) == ("stale", ["A different matching model is configured now."])  # type: ignore[arg-type]
    assert freshness(Match(), "fp", None)[0] == "current"  # type: ignore[arg-type]


def test_one_assessment_per_job_at_a_time(client: TestClient, use_ai: Any, db_session: Session) -> None:  # noqa: F811
    ids = setup(client)
    stuck = AgentRun(kind="job_match", job_id=uuid.UUID(ids["job"]), status="running", provider="fake", model="scripted",
                     steps=0, tool_calls=[], started_at=datetime.now(timezone.utc) - timedelta(days=1))
    db_session.add(stuck)  # a crash leftover: far older than any real run can take, so it doesn't block
    db_session.commit()
    _, r = run(client, use_ai, ids["job"], assessment(("Python", "5 years of Python and FastAPI")))
    assert r.status_code == 201
    db_session.add(AgentRun(kind="job_match", job_id=uuid.UUID(ids["job"]), status="running", provider="fake",
                            model="scripted", steps=0, tool_calls=[]))
    db_session.commit()
    provider, busy = run(client, use_ai, ids["job"], assessment(("Python", "5 years of Python and FastAPI")), force=True)
    assert busy.status_code == 409 and provider.calls == []


def test_summary_of_what_matching_reads(client: TestClient) -> None:
    empty = client.get("/api/ai/matching-profile").json()
    assert empty["empty"] is True
    setup(client)
    assert client.get("/api/ai/matching-profile").json() == {"experience": 2, "projects": 1, "statements": 8, "skills": 1,
                                                             "education": 1, "detailed_entries": 1, "empty": False}


def test_sources_prefer_statements_over_lists() -> None:
    profile = matching_profile(build_evidence(ApplicantSnapshot.model_validate({
        "experience": [{"employer": "Example Co", "title": "Engineer", "description": "- Built Python services"}],
        "skills": [{"name": "Python", "category": "Languages"}]})))
    assert [s.kind for s in sources(profile)] == ["professional", "record", "listed_skill"]


def test_assessments_before_v4_keep_their_own_result(client: TestClient, use_ai: Any, db_session: Session) -> None:  # noqa: F811
    """Stage 2D.9E: a job-match-v3 result (overall_match) is never converted to a v4 classification; it reads as stale."""
    from app.models import JobMatch

    ids = setup(client)
    _, r = run(client, use_ai, ids["job"], assessment(("Python", "5 years of Python and FastAPI")))
    match = db_session.get_one(JobMatch, uuid.UUID(r.json()["id"]))
    assert (match.classification, match.overall_match) == ("good_match", None)
    old = {**match.assessment, "overall_match": "moderate"}
    del old["classification"], old["strongest_evidence"]
    match.classification, match.overall_match, match.prompt_version, match.assessment = None, "moderate", "job-match-v3", old
    db_session.commit()
    read = client.get(f"/api/matches/{match.id}").json()
    assert (read["overall_match"], read["classification"], read["freshness"]) == ("moderate", None, "stale")
    assert read["stale_reasons"] == ["The matching instructions changed since this assessment."]
    assert read["assessment"]["overall_match"] == "moderate"
