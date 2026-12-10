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
from sqlalchemy import delete, func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.agent.requirements import classify, dated_months
from app.agent.resume_facts import build_evidence, evidence_from_json, evidence_to_json
from app.models import ApplicantEvidenceEntry, ApplicantExperience, ApplicantProfile, DocumentDraft, ProfileStatement
from app.schemas import ApplicantSnapshot
from app.services import document_drafts as service
from app.services import profile_evidence as evidence
from app.services import profile_statements as ps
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


# --- Capturing detailed experience (long-form since 2D.8A) ---

EVID = f"{PROFILE}/evidence"
LONG = ("At Northwind I reviewed pull requests for the order-status service every week. I checked error handling, "
        "test coverage and query plans before approving changes.\n\n"
        "When the batch exports kept timing out, I traced the slow queries with EXPLAIN and rewrote two of them. "
        "The export then finished overnight again.\n" + "I also documented the review checklist for the team. " * 100)


@pytest.fixture
def job(client: TestClient) -> dict[str, Any]:
    ok(client.post(f"{PROFILE}/skills", json={"name": "Java", "category": "Languages"}), 201)
    return ok(client.post(f"{PROFILE}/experience", json={
        "employer": "Example Consulting", "title": "Software Engineer", "start_year": 2021, "start_month": 3,
        "is_current": True, "description": CONSULTING}), 201)


def body(record: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {"source": "experience", "record_id": record["id"], "body": "Reviewed teammates' pull requests", **extra}


def saved(client: TestClient, payload: dict[str, Any], code: int = 201, key: str | None = None) -> dict[str, Any]:
    p = ok(client.post(f"{EVID}/preview", json=payload))
    return ok(client.post(EVID, json={**payload, "base_sha256": p["base_sha256"], "confirmed": True,
                                      "idempotency_key": key or str(uuid.uuid4())}), code)


def test_targets_list_records_and_their_client_groups(client: TestClient, job: dict[str, Any]) -> None:
    ok(client.post(f"{PROFILE}/projects", json={"name": "Sample Tracker"}), 201)
    found = ok(client.get(f"{EVID}/targets"))
    assert [(t["source"], t["name"], t["groups"]) for t in found] == [
        ("experience", "Example Consulting", ["Client: Northwind", "Client: Harbor"]), ("projects", "Sample Tracker", [])]


def test_a_long_multi_paragraph_description_is_kept_whole(client: TestClient, job: dict[str, Any]) -> None:
    assert len(LONG) > 5000
    payload = body(job, group="Client: Northwind", body=LONG, technologies=["PostgreSQL"], result="Exports finish overnight",
                   context="Mostly 2022-2023.\nPart-time on this client.", requirement="Experience performing code reviews")
    preview = ok(client.post(f"{EVID}/preview", json=payload))
    assert preview["statements"][:3] == ["At Northwind I reviewed pull requests for the order-status service every week.",
                                         "I checked error handling, test coverage and query plans before approving changes.",
                                         "When the batch exports kept timing out, I traced the slow queries with EXPLAIN and "
                                         "rewrote two of them."]
    assert preview["statements"][-3:] == ["Exports finish overnight", "Mostly 2022-2023.", "Part-time on this client."]
    assert "".join(preview["statements"]).replace(" ", "") == (LONG + "Exports finish overnight" + "Mostly 2022-2023."
                                                               "Part-time on this client.").replace(" ", "").replace("\n", "")
    assert preview["issues"] == [] and preview["new_skills"] == ["PostgreSQL"]
    assert ok(client.get(EVID)) == [] and ok(client.get(f"{PROFILE}/experience"))[0]["description"] == CONSULTING  # preview/cancel: nothing
    entry = saved(client, payload)["entry"]
    assert (entry["body"], entry["group"], entry["result"], entry["provenance"]) == (
        LONG.rstrip(), "Client: Northwind", "Exports finish overnight", "user_provided")
    assert entry["context"] == "Mostly 2022-2023.\nPart-time on this client." and entry["technologies"] == ["PostgreSQL"]
    assert entry["requirement"] == "Experience performing code reviews"
    # The statements join the record (end of the Northwind group); every original line is kept, in order.
    desc = ok(client.get(f"{PROFILE}/experience"))[0]["description"]
    added = set(preview["statements"])
    assert [p.text for p in ps.parse(desc, True) if p.text not in added] == [p.text for p in ps.parse(CONSULTING, True)]
    assert desc.index("- Fixed batch report failures") < desc.index(f"- {preview['statements'][0]}") < desc.index("Client: Harbor")
    assert ok(client.get(f"{PROFILE}/skills"))[0]["name"] == "Java" and len(ok(client.get(f"{PROFILE}/skills"))) == 1


def test_entries_become_attributable_statements_under_their_client(client: TestClient, job: dict[str, Any],
                                                                   db_session: Session) -> None:
    saved(client, body(job, group="Client: Harbor", body="Built the intake API.\nIt used Celery jobs.",
                       technologies=["Celery"]))
    saved(client, body(job, body="Mentored two new hires on the deployment checklist."))
    ev = evidence.current_evidence(db_session)
    [x] = ev.experience
    new = ("Built the intake API.", "It used Celery jobs.", "Mentored two new hires on the deployment checklist.")
    added = [f for f in x.facts if f.text in new]
    # Grouped: the end of their group; ungrouped: before the first group, so the description reads it as ungrouped.
    assert [(f.id, f.text, f.group) for f in added] == [
        ("X1.2", "Mentored two new hires on the deployment checklist.", None),
        ("X1.8", "Built the intake API.", "X1.6"), ("X1.9", "It used Celery jobs.", "X1.6")]
    assert x.facts[5].text == "Client: Harbor" and [f.id for f in x.facts] == [f"X1.{n}" for n in range(1, 10)]
    assert all(f.source and f.source.startswith("statement:") for f in added) and "Celery" in x.technologies
    assert evidence_from_json(evidence_to_json(ev)) == ev  # stored with the draft as-is


def test_a_renamed_heading_keeps_its_statements_and_never_moves_them_to_another_client(
        client: TestClient, job: dict[str, Any], db_session: Session) -> None:
    saved(client, body(job, group="Client: Harbor", body="Built the intake API."))
    desc = ok(client.get(f"{PROFILE}/experience"))[0]["description"]
    ok(client.patch(f"{PROFILE}/experience/{job['id']}", json={"description": desc.replace("Client: Harbor", "Client: Harbour")}))
    [x] = evidence.current_evidence(db_session).experience
    [fact] = [f for f in x.facts if f.text == "Built the intake API."]
    assert next(f.text for f in x.facts if f.id == fact.group) == "Client: Harbour"
    assert [f.text for f in x.facts if f.group == fact.group] == ["Built React intake forms", "Built the intake API."]


def test_project_evidence_keeps_skills_separate(client: TestClient) -> None:
    project = ok(client.post(f"{PROFILE}/projects", json={"name": "Sample Tracker", "description": "* Built the intake form"}), 201)
    payload = {"source": "projects", "record_id": project["id"], "body": "Added an export job", "technologies": ["Celery", "Python"]}
    assert ok(client.post(f"{EVID}/preview", json=payload))["new_skills"] == ["Celery", "Python"]
    entry = saved(client, payload)["entry"]
    assert entry["source"] == "projects" and entry["record_id"] == project["id"]
    assert ok(client.get(f"{PROFILE}/skills")) == [] and ok(client.get(f"{PROFILE}/projects"))[0]["technologies"] == []


def test_duplicates_contradictions_and_requirement_copies_are_found(client: TestClient, job: dict[str, Any]) -> None:
    def codes(**extra: Any) -> set[tuple[str, str]]:
        return {(i["severity"], i["code"]) for i in ok(client.post(f"{EVID}/preview", json=body(job, **extra)))["issues"]}

    saved(client, body(job, body="Reviewed pull requests for the order-status service and checked the query plans"))
    assert codes(body="Built order status APIs in Java") == {("blocking", "duplicate")}  # a line of the description
    assert codes(body="reviewed pull requests for the order status service, and checked the query plans!") == {
        ("blocking", "duplicate")}
    assert codes(body="Reviewed the pull requests for the order-status service and checked query plans") == {
        ("warning", "near_duplicate")}
    assert codes(group="Client: Harbor", body="Reviewed Northwind release changes") == {("warning", "other_group")}
    assert codes(body="Reviewed pull requests", context="Around 2018") == {("warning", "outside_dates")}
    assert codes(body="Experience performing code reviews", requirement="Experience performing code reviews.") == {
        ("blocking", "copies_requirement")}
    assert codes(body="Performed code reviews weekly", requirement="Experience performing code reviews") == {
        ("warning", "close_to_requirement")}
    assert client.post(f"{EVID}/preview", json=body(job, body="x" * 20_001)).status_code == 422


def test_a_repeated_save_changes_nothing(client: TestClient, job: dict[str, Any]) -> None:
    key = str(uuid.uuid4())
    first = saved(client, body(job, group="Client: Harbor"), key=key)
    again = saved(client, body(job, group="Client: Harbor"), code=200, key=key)
    assert again["saved"] is False and again["entry"]["id"] == first["entry"]["id"] and len(ok(client.get(EVID))) == 1


def test_a_stale_preview_is_refused(client: TestClient, job: dict[str, Any]) -> None:
    preview = ok(client.post(f"{EVID}/preview", json=body(job)))
    ok(client.patch(f"{PROFILE}/experience/{job['id']}", json={"description": CONSULTING + "\n- Wrote runbooks"}))
    r = client.post(EVID, json={**body(job), "base_sha256": preview["base_sha256"], "confirmed": True,
                                "idempotency_key": str(uuid.uuid4())})
    assert r.status_code == 409


def test_another_entry_saved_meanwhile_makes_the_preview_stale(client: TestClient, job: dict[str, Any]) -> None:
    preview = ok(client.post(f"{EVID}/preview", json=body(job)))
    saved(client, body(job, body="Wrote the deployment runbook for the intake service"))
    r = client.post(EVID, json={**body(job), "base_sha256": preview["base_sha256"], "confirmed": True,
                                "idempotency_key": str(uuid.uuid4())})
    assert r.status_code == 409


def test_saving_needs_explicit_confirmation(client: TestClient, job: dict[str, Any]) -> None:
    preview = ok(client.post(f"{EVID}/preview", json=body(job)))
    r = client.post(EVID, json={**body(job), "base_sha256": preview["base_sha256"], "confirmed": False,
                                "idempotency_key": str(uuid.uuid4())})
    assert r.status_code == 422


def test_a_missing_group_or_record_is_refused(client: TestClient, job: dict[str, Any]) -> None:
    assert client.post(f"{EVID}/preview", json=body(job, group="Client: Made Up")).status_code == 422
    assert client.post(f"{EVID}/preview", json={**body(job), "record_id": str(uuid.uuid4())}).status_code == 422


def test_a_blocked_entry_is_never_saved(client: TestClient, job: dict[str, Any]) -> None:
    payload = body(job, body="Built order status APIs in Java")
    preview = ok(client.post(f"{EVID}/preview", json=payload))
    assert preview["blocked"]
    assert client.post(EVID, json={**payload, "base_sha256": preview["base_sha256"], "confirmed": True,
                                   "idempotency_key": str(uuid.uuid4())}).status_code == 422


def test_new_evidence_reaches_the_next_draft_only(client: TestClient, app_id: str, model: Any) -> None:  # noqa: F811
    model(reply({**GOOD, "gaps": []}), reply({**GOOD, "gaps": []}))
    first = ok(client.get(url(app_id, f"/{ok(post(client, app_id), 202)['id']}")))
    record = ok(client.get(PROFILE))["experience"][0]
    saved(client, {"source": "experience", "record_id": record["id"], "body": "Reviewed teammates' pull requests.\n\nWrote the checklist."})
    second = ok(client.get(url(app_id, f"/{ok(post(client, app_id), 202)['id']}")))

    def texts(d: dict[str, Any]) -> list[str]:
        return [f["text"] for r in d["evidence"]["experience"] for f in r["facts"]]

    assert {"Reviewed teammates' pull requests.", "Wrote the checklist."} <= set(texts(second))
    assert "Wrote the checklist." not in texts(first)
    assert ok(client.get(url(app_id, f"/{first['id']}")))["evidence"] == first["evidence"]  # the earlier draft is unchanged
    assert first["requirements"] == ok(client.get(url(app_id, f"/{first['id']}")))["requirements"]


def test_a_concurrent_profile_edit_makes_the_save_wait_then_refuses_it(engine: Engine) -> None:
    """The save takes the exclusive profile lock: it waits for an edit in progress, then sees it (409, review again)."""
    with Session(engine) as s:
        created = s.get(ApplicantProfile, PROFILE_ID) is None
        if created:
            s.add(ApplicantProfile(id=PROFILE_ID))
            s.flush()
        row = ApplicantExperience(id=uuid.uuid4(), profile_id=PROFILE_ID, position=99, employer="Example Concurrency Co",
                                  title="Engineer", is_current=False, description=CONSULTING, technologies=[])
        s.add(row)
        s.commit()
        record_id = row.id
        base = evidence.preview(s, evidence.EntryInput(source="experience", record_id=record_id, body="x")).base_sha256
    done: dict[str, Any] = {}
    data = evidence.EntrySave(source="experience", record_id=record_id, body="Reviewed pull requests", base_sha256=base,
                              idempotency_key=uuid.uuid4(), confirmed=True)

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
            writer.execute(ProfileStatement.__table__.insert().values(  # an edit adding a line to the record
                id=uuid.uuid4(), profile_id=PROFILE_ID, experience_id=record_id, kind="accomplishment",
                text="Wrote runbooks", position=100, status="active", source="profile"))
            thread = threading.Thread(target=save)
            thread.start()
            time.sleep(0.5)
            assert "result" not in done  # waiting for the edit
            tx.commit()
        thread.join(10)
        assert done["result"] == "stale"
        with Session(engine) as s:
            assert s.scalar(select(func.count()).select_from(ApplicantEvidenceEntry)) == 0
    finally:
        with Session(engine) as s:
            s.execute(delete(ApplicantExperience).where(ApplicantExperience.id == record_id))
            if created:
                s.execute(delete(ApplicantProfile).where(ApplicantProfile.id == PROFILE_ID))
            s.commit()


def test_v5_checks_hold_for_entry_statements() -> None:
    from app.agent.resume_draft_v5 import ResumeDraftOutputV5, build_messages, check
    from app.agent.resume_facts import Entry

    snap = ApplicantSnapshot.model_validate({"experience": [{**SNAPSHOT["experience"][0], "source_id": str(uuid.uuid4())}]})
    record_id = snap.experience[0].source_id
    entries = (Entry(uuid.uuid4(), record_id, "Client: Harbor", "Built the intake API.\nIt ran Celery jobs for exports."),)
    e = build_evidence(snap, entries)

    def blocking(*bullets: dict[str, Any]) -> set[str]:
        out = ResumeDraftOutputV5.model_validate({"summary": [], "experience": [{"ref": "X1", "bullets": list(bullets)}],
                                                 "projects": [], "skill_groups": [], "education": [], "omitted": [], "gaps": []})
        return {i.code for i in check(e, out).issues if i.severity == "blocking"}

    assert blocking({"text": "Built the intake API with Celery jobs", "facts": ["X1.7", "X1.8"]}) == set()
    assert blocking({"text": "Built the intake API and Java order APIs", "facts": ["X1.7", "X1.3"]}) == {"mixed_groups"}
    assert blocking({"text": "Built the intake API with Java", "facts": ["X1.7"]}) == {"technology_not_in_cited_facts"}
    assert blocking({"text": "Built the intake API for 40 clients", "facts": ["X1.7"]}) == {"unsupported_number"}
    assert "It ran Celery jobs for exports." in build_messages(e, "Example Co", "Engineer", None)[1]["content"]
