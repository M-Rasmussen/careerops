"""Stage 2D.7A: Requirements to Verify (deterministic classification of a draft's gaps against its own evidence) and
adding a confirmed accomplishment to My Profile. Fictional data, scripted models, the test database only."""

import copy
import threading
import time
import uuid
from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.agent.requirements import classify, dated_months
from app.agent.resume_facts import build_evidence, evidence_from_json, evidence_to_json, split_facts
from app.models import ApplicantExperience, ApplicantProfile, DocumentDraft
from app.schemas import ApplicantSnapshot
from app.services import document_drafts as service
from app.services import profile_evidence as evidence
from app.services.applicant_profile import PROFILE_ID, PROFILE_LOCK
from tests.test_applicant_info import PROFILE, ok
from tests.test_document_drafts import GOOD, app_id, model, post, reply, url  # noqa: F401 (fixtures)

AS_OF = date(2026, 12, 1)
CONSULTING = ("- Debugged production code during incidents and mentored two new hires\nClient: Northwind\n"
              "- Built order status APIs in Java\n- Fixed batch report failures\nClient: Harbor\n- Built React intake forms")
SNAPSHOT = {
    "experience": [
        {"employer": "Example Consulting", "title": "Software Engineer", "start_year": 2021, "start_month": 3,
         "is_current": True, "description": CONSULTING, "technologies": ["Java", "React"]},
        {"employer": "Example Library", "title": "Library Assistant", "start_year": 2019, "start_month": 6,
         "end_year": 2021, "end_month": 8, "is_current": False, "description": "- Helped patrons find books"},
    ],
    "projects": [{"name": "Sample Tracker", "description": "- Built a REST API in Python with FastAPI",
                  "technologies": ["Python", "FastAPI"]}],
    "skills": [{"name": "Python", "category": "Languages"}],
}


def ev(snapshot: dict[str, Any] = SNAPSHOT) -> Any:
    return build_evidence(ApplicantSnapshot.model_validate(snapshot))


def status(requirement: str, snapshot: dict[str, Any] = SNAPSHOT) -> dict[str, Any]:
    return classify(requirement, ev(snapshot), AS_OF)


# --- Classification ---


def test_related_wording_without_an_accomplishment_is_not_documented() -> None:
    r = status("Experience performing code reviews")
    assert r["status"] == "not_documented" and "code" in r["explanation"] and r["evidence"] == []
    assert "lack" not in r["explanation"]


def test_a_technology_shown_only_in_a_personal_project_is_partially_supported() -> None:
    r = status("Experience developing and launching production APIs using Python")
    assert r["status"] == "partially_supported" and "only in personal projects" in r["explanation"]
    assert [(e["id"], e["record_name"]) for e in r["evidence"]] == [("P1.1", "Sample Tracker")]


def test_professional_evidence_is_named_as_such() -> None:
    r = status("Experience building Java services")
    assert r["status"] == "partially_supported" and "personal projects" not in r["explanation"]
    assert r["evidence"][0]["id"] == "X1.3"


def test_nothing_related_is_not_demonstrated_and_never_called_a_lack_of_skill() -> None:
    r = status("Experience building advertising optimization systems")
    assert r["status"] == "not_demonstrated" and "not proof you lack it" in r["explanation"]


def test_nothing_distinctive_is_uncertain() -> None:
    assert status("Experience with similar systems")["status"] == "uncertain"


def test_the_job_posting_is_never_evidence() -> None:
    # Only the evidence is searched: a requirement naming a technology no fact shows stays unsupported.
    assert status("Experience with Kubernetes")["status"] == "not_demonstrated"


# --- Durations ---


def test_role_duration_with_complete_dates() -> None:
    r = status("1.5+ years of experience as a software engineer")
    assert r["status"] == "supported_by_dates" and r["duration"]["months_at_least"] == 69  # Mar 2021 - Dec 2026
    assert r["duration"]["records"] == ["X1"] and "doesn't add years to your resume" in r["explanation"]


def test_incomplete_dates_count_as_a_lower_bound() -> None:
    snap = copy.deepcopy(SNAPSHOT)
    snap["experience"][0].update(start_year=2026, start_month=None)  # month unknown: counts from December
    r = classify("1+ years as a software engineer", ev(snap), date(2027, 3, 1))
    assert r["status"] == "partially_supported" and r["duration"]["months_at_least"] == 3
    assert "at least 3 months" in r["explanation"]


def test_overlapping_jobs_count_once() -> None:
    r = status("2+ years of professional experience")
    assert r["duration"]["months_at_least"] == 90  # Jun 2019 - Dec 2026, not 69 + 26
    assert r["status"] == "partially_supported" and "can't tell how much of it is relevant" in r["explanation"]


def test_jobs_with_another_title_dont_count_for_a_role() -> None:
    r = status("2+ years as a data analyst")
    assert r["status"] == "not_documented" and r["duration"]["months_at_least"] == 0
    assert "doesn't decide which roles count" in r["explanation"]


def test_undated_jobs_are_listed_not_guessed() -> None:
    snap = copy.deepcopy(SNAPSHOT)
    snap["experience"][1].update(start_year=None, start_month=None)
    months, counted, undated = dated_months(list(ev(snap).experience), AS_OF)
    assert (months, counted, undated) == (69, ("X1",), ("X2",))
    snap["experience"][0].update(start_year=None, start_month=None)
    assert status("2+ years of professional experience", snap)["status"] == "uncertain"


def test_a_technology_duration_isnt_read_from_job_dates() -> None:
    r = status("3+ years of Python")
    assert r["duration"] is None and r["status"] == "partially_supported" and "can't show how long" in r["explanation"]


def test_evidence_stored_before_dates_were_recorded_stays_unresolved() -> None:
    data = evidence_to_json(ev())
    for r in data["experience"]:
        del r["period"]
    r = classify("1.5+ years of experience as a software engineer", evidence_from_json(data), AS_OF)
    assert r["status"] == "uncertain"


def test_historical_v4_draft_findings_are_shown_unchanged(client: TestClient, app_id: str, model: Any,  # noqa: F811
                                                          monkeypatch: pytest.MonkeyPatch, db_session: Session) -> None:
    monkeypatch.setattr(service, "PROMPT_VERSION", "resume-draft-v4")
    gap = {"requirement": "Experience with Kubernetes", "note": "No container orchestration work is shown."}
    model(reply({**GOOD, "gaps": [gap]}))
    draft = ok(client.get(url(app_id, f"/{ok(post(client, app_id), 202)['id']}")))
    assert draft["prompt_version"] == "resume-draft-v4" and draft["content"]["gaps"] == [gap]
    assert draft["requirements_version"] == "requirements-v1"
    [req] = draft["requirements"]
    assert (req["requirement"], req["note"], req["status"]) == (gap["requirement"], gap["note"], "not_demonstrated")
    stored = db_session.get(DocumentDraft, uuid.UUID(draft["id"]))
    assert "requirements" not in stored.content and stored.report == draft["report"]  # nothing stored or reinterpreted


# --- Capturing an accomplishment ---

ACC = f"{PROFILE}/accomplishments"


@pytest.fixture
def job(client: TestClient) -> dict[str, Any]:
    ok(client.post(f"{PROFILE}/skills", json={"name": "Java", "category": "Languages"}), 201)
    return ok(client.post(f"{PROFILE}/experience", json={
        "employer": "Example Consulting", "title": "Software Engineer", "start_year": 2021, "start_month": 3,
        "is_current": True, "description": CONSULTING}), 201)


def body(record: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {"source": "experience", "record_id": record["id"], "action": "Reviewed teammates' pull requests", **extra}


def saved(client: TestClient, payload: dict[str, Any], code: int = 201) -> dict[str, Any]:
    p = ok(client.post(f"{ACC}/preview", json=payload))
    return ok(client.post(ACC, json={**payload, "base_sha256": p["base_sha256"], "confirmed": True}), code)


def reading(description: str) -> list[tuple[str, str, str | None]]:
    facts = split_facts("X", description, grouped=True)
    by_id = {f.id: f.text for f in facts}
    return [(f.kind, f.text, by_id.get(f.group or "")) for f in facts]


def test_targets_list_records_and_their_client_groups(client: TestClient, job: dict[str, Any]) -> None:
    ok(client.post(f"{PROFILE}/projects", json={"name": "Sample Tracker"}), 201)
    found = ok(client.get(f"{ACC}/targets"))
    assert [(t["source"], t["name"], t["groups"]) for t in found] == [
        ("experience", "Example Consulting", ["Client: Northwind", "Client: Harbor"]), ("projects", "Sample Tracker", [])]


def test_an_accomplishment_lands_in_its_client_group_and_nothing_else_moves(client: TestClient, job: dict[str, Any]) -> None:
    payload = body(job, group="Client: Northwind", result="Caught two release blockers")
    preview = ok(client.post(f"{ACC}/preview", json=payload))
    assert preview["text"] == "Reviewed teammates' pull requests. Caught two release blockers."
    assert preview["issues"] == [] and not preview["blocked"]
    unchanged = ok(client.get(f"{PROFILE}/experience"))[0]["description"]
    assert unchanged == CONSULTING  # a preview (or a cancel) stores nothing
    out = ok(client.post(ACC, json={**payload, "base_sha256": preview["base_sha256"], "confirmed": True}), 201)
    description = out["record"]["description"]
    before, after = reading(CONSULTING), reading(description)
    assert after[:4] == before[:4] and after[5:] == before[4:]  # existing lines, kinds and groups unchanged
    assert after[4] == ("accomplishment", preview["text"], "Client: Northwind")


def test_without_a_group_it_goes_before_the_first_client(client: TestClient, job: dict[str, Any]) -> None:
    description = saved(client, body(job))["record"]["description"]
    assert reading(description)[1] == ("accomplishment", "Reviewed teammates' pull requests.", None)


def test_project_evidence_keeps_skills_separate(client: TestClient) -> None:
    project = ok(client.post(f"{PROFILE}/projects", json={"name": "Sample Tracker", "description": "* Built the intake form"}), 201)
    payload = {"source": "projects", "record_id": project["id"], "action": "Added an export job",
               "technologies": ["Celery", "Python"]}
    assert ok(client.post(f"{ACC}/preview", json=payload))["new_skills"] == ["Celery", "Python"]
    out = saved(client, payload)
    assert out["record"]["description"] == "* Built the intake form\n* Added an export job. Technologies: Celery, Python."
    assert out["record"]["technologies"] == [] and ok(client.get(f"{PROFILE}/skills")) == []  # nothing added automatically


def test_duplicates_contradictions_and_requirement_copies_are_found(client: TestClient, job: dict[str, Any]) -> None:
    def codes(**extra: Any) -> set[tuple[str, str]]:
        return {(i["severity"], i["code"]) for i in ok(client.post(f"{ACC}/preview", json=body(job, **extra)))["issues"]}

    assert codes(action="Built order status APIs in Java") == {("blocking", "duplicate")}
    assert codes(action="Built the order status APIs in Java") == {("warning", "near_duplicate")}
    assert codes(group="Client: Harbor", action="Reviewed Northwind release changes") == {("warning", "other_group")}
    assert codes(action="Reviewed pull requests", context="Around 2018") == {("warning", "outside_dates")}
    assert codes(action="Experience performing code reviews", requirement="Experience performing code reviews.") == {
        ("blocking", "copies_requirement")}
    assert codes(action="Performed code reviews", requirement="Experience performing code reviews") == {
        ("warning", "close_to_requirement")}
    assert codes(action="x" * 280, result="y" * 30) == {("blocking", "too_long")}


def test_a_repeated_save_changes_nothing(client: TestClient, job: dict[str, Any]) -> None:
    payload = body(job, group="Client: Harbor")
    preview = ok(client.post(f"{ACC}/preview", json=payload))
    request = {**payload, "base_sha256": preview["base_sha256"], "confirmed": True}
    first = ok(client.post(ACC, json=request), 201)
    again = ok(client.post(ACC, json=request), 200)
    assert again["saved"] is False and again["record"]["description"] == first["record"]["description"]
    assert first["record"]["description"].count("Reviewed teammates") == 1


def test_a_stale_preview_is_refused(client: TestClient, job: dict[str, Any]) -> None:
    preview = ok(client.post(f"{ACC}/preview", json=body(job)))
    ok(client.patch(f"{PROFILE}/experience/{job['id']}", json={"description": CONSULTING + "\n- Wrote runbooks"}))
    r = client.post(ACC, json={**body(job), "base_sha256": preview["base_sha256"], "confirmed": True})
    assert r.status_code == 409


def test_saving_needs_explicit_confirmation(client: TestClient, job: dict[str, Any]) -> None:
    preview = ok(client.post(f"{ACC}/preview", json=body(job)))
    r = client.post(ACC, json={**body(job), "base_sha256": preview["base_sha256"], "confirmed": False})
    assert r.status_code == 422


def test_a_missing_group_or_record_is_refused(client: TestClient, job: dict[str, Any]) -> None:
    assert client.post(f"{ACC}/preview", json=body(job, group="Client: Made Up")).status_code == 422
    assert client.post(f"{ACC}/preview", json={**body(job), "record_id": str(uuid.uuid4())}).status_code == 422


def test_a_blocked_accomplishment_is_never_saved(client: TestClient, job: dict[str, Any]) -> None:
    payload = body(job, action="Built order status APIs in Java")
    preview = ok(client.post(f"{ACC}/preview", json=payload))
    assert preview["blocked"]
    assert client.post(ACC, json={**payload, "base_sha256": preview["base_sha256"], "confirmed": True}).status_code == 422


def test_new_evidence_reaches_the_next_draft_only(client: TestClient, app_id: str, model: Any) -> None:  # noqa: F811
    model(reply({**GOOD, "gaps": []}), reply({**GOOD, "gaps": []}))
    first = ok(client.get(url(app_id, f"/{ok(post(client, app_id), 202)['id']}")))
    record = ok(client.get(PROFILE))["experience"][0]
    saved(client, {"source": "experience", "record_id": record["id"], "action": "Reviewed teammates' pull requests"})
    second = ok(client.get(url(app_id, f"/{ok(post(client, app_id), 202)['id']}")))
    texts = lambda d: [f["text"] for r in d["evidence"]["experience"] for f in r["facts"]]  # noqa: E731
    assert "Reviewed teammates' pull requests." in texts(second)
    assert "Reviewed teammates' pull requests." not in texts(first)
    assert ok(client.get(url(app_id, f"/{first['id']}")))["evidence"] == first["evidence"]  # the earlier draft is unchanged
    assert first["requirements"] == ok(client.get(url(app_id, f"/{first['id']}")))["requirements"]


def test_a_concurrent_profile_edit_makes_the_save_wait_then_refuses_it(engine: Engine) -> None:
    """The save takes the exclusive profile lock: it waits for an edit in progress, then sees it (409, review again)."""
    with Session(engine) as s:
        created = s.get(ApplicantProfile, PROFILE_ID) is None
        if created:
            s.add(ApplicantProfile(id=PROFILE_ID))
            s.flush()
        row = ApplicantExperience(id=uuid.uuid4(), profile_id=PROFILE_ID, position=99, employer="Example Concurrency Co", title="Engineer",
                                  is_current=False, description=CONSULTING, technologies=[])
        s.add(row)
        s.commit()
        record_id = row.id
    done: dict[str, Any] = {}
    data = evidence.AccomplishmentSave(source="experience", record_id=record_id, action="Reviewed pull requests",
                                       base_sha256=evidence.sha(CONSULTING), confirmed=True)

    def save() -> None:
        with Session(engine) as s:
            try:
                done["result"] = evidence.save(s, data)
            except evidence.StaleRecordError:
                done["result"] = "stale"

    try:
        with engine.connect() as writer:
            tx = writer.begin()
            writer.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": PROFILE_LOCK})
            writer.execute(ApplicantExperience.__table__.update().where(ApplicantExperience.id == record_id)
                           .values(description=CONSULTING + "\n- Wrote runbooks"))
            thread = threading.Thread(target=save)
            thread.start()
            time.sleep(0.5)
            assert "result" not in done  # waiting for the edit
            tx.commit()
        thread.join(10)
        assert done["result"] == "stale"
        with Session(engine) as s:
            assert s.get(ApplicantExperience, record_id).description == CONSULTING + "\n- Wrote runbooks"
    finally:
        with Session(engine) as s:
            s.execute(delete(ApplicantExperience).where(ApplicantExperience.id == record_id))
            if created:
                s.execute(delete(ApplicantProfile).where(ApplicantProfile.id == PROFILE_ID))
            s.commit()
