"""Applicant Profile (Stage 2A). All values are fictional."""

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import ApplicantProfile, ApplicantSkill, Application, Job
from app.schemas import ApplicantProfileUpdate
from app.services import applicant_profile as service

P = "/api/applicant-profile"


def ok(r: Any, code: int = 200) -> Any:
    assert r.status_code == code, r.text
    return r.json() if r.content else None


def add(client: TestClient, section: str, code: int = 201, **body: Any) -> Any:
    return ok(client.post(f"{P}/{section}", json=body), code)


# --- profile and contact details ---


def test_empty_profile_is_returned_without_creating_anything(client: TestClient, db_session: Session) -> None:
    body = ok(client.get(P))
    assert body["first_name"] is None and body["email"] is None and body["updated_at"] is None
    assert body["links"] == body["education"] == body["experience"] == body["skills"] == []
    assert body["preferred_locations"] == []
    assert body["completeness"] == {"completed": 0, "total": 6, "sections": {
        "contact": False, "links": False, "education": False, "experience": False, "skills": False, "questions": False}}
    assert db_session.get(ApplicantProfile, 1) is None


def test_partial_updates_keep_other_fields_and_null_clears(client: TestClient) -> None:
    ok(client.patch(P, json={"first_name": "  Avery ", "city": "Springfield"}))
    body = ok(client.patch(P, json={"last_name": "Example"}))
    assert (body["first_name"], body["last_name"], body["city"]) == ("Avery", "Example", "Springfield")
    assert body["email"] is None and body["updated_at"] is not None
    body = ok(client.patch(P, json={"city": None, "region": "   "}))
    assert body["city"] is None and body["region"] is None and body["first_name"] == "Avery"


@pytest.mark.parametrize("phone", ["+44 20 7946 0958", "+91-98765-43210", "(555) 010-0199 ext. 12", "555.010.0199", "+81 3-1234-5678"])
def test_international_phone_formats_are_accepted(client: TestClient, phone: str) -> None:
    assert ok(client.patch(P, json={"phone": phone}))["phone"] == phone


@pytest.mark.parametrize("body", [
    {"email": "not-an-email"}, {"email": "a@b"}, {"email": "two@@example.com"}, {"phone": "12345"},
    {"phone": "call me maybe"}, {"phone": "+1 555 0100 0100 0100 0100"}, {"first_name": "x" * 101},
    {"preferred_workplace": "mars"}, {"work_authorized_us": "maybe"}, {"ssn": "000-00-0000"}, {"id": 2},
    {"preferred_locations": ["x" * 101]},
])
def test_invalid_contact_and_unknown_fields_are_rejected(client: TestClient, body: dict) -> None:
    r = client.patch(P, json=body)
    assert r.status_code == 422
    # Submitted values are never echoed back in error responses.
    assert all("input" not in e and "ctx" not in e and not e["msg"].startswith("Value error") for e in r.json()["detail"])
    for v in body.values():
        if isinstance(v, str) and len(v) > 3:
            assert v not in r.text


def test_common_questions_have_an_explicit_unanswered_state(client: TestClient) -> None:
    body = ok(client.get(P))
    assert body["work_authorized_us"] is None and body["requires_sponsorship"] is None and body["willing_to_relocate"] is None
    body = ok(client.patch(P, json={"requires_sponsorship": False, "preferred_locations": ["Remote (US)", "remote (us)", " ", "Denver, CO"],
                                     "earliest_start_date": "2027-01-04", "preferred_workplace": "flexible"}))
    assert body["requires_sponsorship"] is False  # an explicit "No" is stored, not treated as unanswered
    assert body["work_authorized_us"] is None
    assert body["preferred_locations"] == ["Remote (US)", "Denver, CO"]
    assert body["earliest_start_date"] == "2027-01-04"
    assert ok(client.patch(P, json={"requires_sponsorship": None}))["requires_sponsorship"] is None


# --- links ---


@pytest.mark.parametrize("url", ["javascript:alert(1)", "ftp://example.com/x", "example.com/profile", "data:text/html,x", ""])
def test_links_must_be_http_urls(client: TestClient, url: str) -> None:
    assert client.post(f"{P}/links", json={"kind": "website", "url": url}).status_code == 422


def test_links_add_edit_remove_and_uniqueness(client: TestClient) -> None:
    li = add(client, "links", kind="linkedin", url="https://www.linkedin.com/in/avery-example")
    add(client, "links", 409, kind="linkedin", url="https://www.linkedin.com/in/someone-else")  # one LinkedIn profile
    add(client, "links", 409, kind="other", url="https://www.linkedin.com/in/avery-example")  # same URL twice
    other = add(client, "links", kind="other", label="Conference talk", url="https://talks.example.org/avery")
    assert add(client, "links", kind="other", url="https://blog.example.org")["position"] > other["position"]
    edited = ok(client.patch(f"{P}/links/{other['id']}", json={"label": "Talks"}))
    assert (edited["label"], edited["url"], edited["kind"]) == ("Talks", other["url"], "other")
    assert client.patch(f"{P}/links/{other['id']}", json={"url": "javascript:x"}).status_code == 422
    ok(client.delete(f"{P}/links/{li['id']}"), 204)
    assert [link["kind"] for link in ok(client.get(f"{P}/links"))] == ["other", "other"]


# --- education ---


def test_multiple_education_records_with_partial_dates_and_reordering(client: TestClient) -> None:
    a = add(client, "education", institution="Example State University", degree="Bachelor's", field_of_study="Computer Science",
            end_year=2016)  # graduation year only
    b = add(client, "education", institution="Sample Community College", degree="Associate's", start_year=2010, start_month=9,
            end_year=2012, end_month=5, location="Springfield", notes="Transferred.")
    c = add(client, "education", institution="Online Institute", currently_attending=True, start_year=2025)
    assert [e["id"] for e in ok(client.get(P))["education"]] == [a["id"], b["id"], c["id"]]
    # Editing one record leaves its other fields and the other records unchanged.
    edited = ok(client.patch(f"{P}/education/{a['id']}", json={"field_of_study": "Software Engineering"}))
    assert (edited["degree"], edited["end_year"], edited["institution"]) == ("Bachelor's", 2016, "Example State University")
    assert ok(client.get(P))["education"][1] == b
    ordered = ok(client.put(f"{P}/education/order", json={"ids": [c["id"], a["id"], b["id"]]}))
    assert [e["id"] for e in ordered] == [c["id"], a["id"], b["id"]]
    assert client.put(f"{P}/education/order", json={"ids": [c["id"], a["id"]]}).status_code == 422
    assert client.put(f"{P}/education/order", json={"ids": [c["id"], c["id"], a["id"]]}).status_code == 422


@pytest.mark.parametrize("body", [
    {"institution": ""}, {"institution": "U", "start_month": 9}, {"institution": "U", "end_year": 1800},
    {"institution": "U", "end_year": 2020, "end_month": 13}, {"institution": "U", "start_year": 2020, "end_year": 2019},
    {"institution": "U", "start_year": 2020, "start_month": 9, "end_year": 2020, "end_month": 5}, {"institution": "U", "gpa": 4.0},
])
def test_invalid_education_is_rejected(client: TestClient, body: dict) -> None:
    assert client.post(f"{P}/education", json=body).status_code == 422


# --- employment ---


def test_employment_records_overlap_current_and_multiline(client: TestClient) -> None:
    description = "Built the billing API.\n- Led migration to PostgreSQL\n- Mentored two engineers"
    full_time = add(client, "experience", employer="Fictional Analytics", title="Software Engineer", start_year=2019, start_month=6,
                    is_current=True, workplace_type="hybrid", description=description, technologies=["Python", "python", "FastAPI"])
    contract = add(client, "experience", employer="Sample Consulting", title="Contract Developer", employment_type="Contract",
                   start_year=2021, end_year=2022, end_month=3)  # overlaps the job above
    # Every line is kept (as statements); the text reads back with each accomplishment as a "- " bullet.
    assert full_time["description"] == "- " + description and full_time["technologies"] == ["Python", "FastAPI"]
    assert full_time["is_current"] is True and full_time["end_year"] is None
    assert len(ok(client.get(P))["experience"]) == 2
    # A current position can't have an end date; ending it clears "current" in the same edit.
    assert client.patch(f"{P}/experience/{full_time['id']}", json={"end_year": 2024}).status_code == 422
    ended = ok(client.patch(f"{P}/experience/{full_time['id']}", json={"is_current": False, "end_year": 2024, "end_month": 8}))
    assert (ended["employer"], ended["start_year"], ended["end_year"]) == ("Fictional Analytics", 2019, 2024)
    assert client.patch(f"{P}/experience/{contract['id']}", json={"start_year": 2023}).status_code == 422  # after its end
    assert client.post(f"{P}/experience", json={"employer": "X", "title": "Y", "workplace_type": "moon"}).status_code == 422
    assert client.post(f"{P}/experience", json={"employer": "X"}).status_code == 422  # title required


# --- skills ---


def test_skills_are_deduplicated_case_insensitively_and_never_inferred(client: TestClient) -> None:
    py = add(client, "skills", name="Python", category="Programming Languages")
    assert py["proficiency"] is None and py["years_experience"] is None  # nothing is claimed unless the user says so
    add(client, "skills", 409, name="  python ", category="Other")
    sql = add(client, "skills", name="PostgreSQL", category="Databases", proficiency="advanced", years_experience=5)
    assert client.patch(f"{P}/skills/{sql['id']}", json={"name": "PYTHON"}).status_code == 409
    assert client.post(f"{P}/skills", json={"name": "Go", "category": "x", "proficiency": "guru"}).status_code == 422
    assert client.post(f"{P}/skills", json={"name": "Go", "category": "x", "years_experience": -1}).status_code == 422
    add(client, "skills", name="Custom Tool", category="My own category")
    assert [s["category"] for s in ok(client.get(f"{P}/skills"))] == ["Databases", "My own category", "Programming Languages"]


# --- ids, integrity, completeness ---


def test_missing_and_malformed_record_ids(client: TestClient) -> None:
    skill = add(client, "skills", name="Docker", category="DevOps")
    for name in ("links", "education", "experience", "skills"):
        assert client.patch(f"{P}/{name}/{uuid.uuid4()}", json={}).status_code == 404
        assert client.delete(f"{P}/{name}/{uuid.uuid4()}").status_code == 404
        assert client.delete(f"{P}/{name}/not-a-uuid").status_code == 422
    assert client.delete(f"{P}/education/{skill['id']}").status_code == 404  # an id from another collection
    assert client.post(f"{P}/hobbies", json={}).status_code in (404, 405)


def test_database_integrity(db_session: Session) -> None:
    with pytest.raises(IntegrityError):
        db_session.add(ApplicantProfile(id=2))  # one profile only
        db_session.flush()
    db_session.rollback()
    with pytest.raises(IntegrityError):
        db_session.add(ApplicantSkill(profile_id=1, name="Python", category="x"))  # no profile row: FK
        db_session.flush()
    db_session.rollback()


def test_records_are_removed_with_the_profile(db_session: Session, client: TestClient) -> None:
    add(client, "skills", name="Rust", category="Programming Languages")
    add(client, "education", institution="U")
    db_session.execute(delete(ApplicantProfile))
    db_session.commit()
    assert db_session.scalar(select(func.count()).select_from(ApplicantSkill)) == 0


def test_completeness_counts_only_core_information(client: TestClient) -> None:
    sections = lambda: ok(client.get(P))["completeness"]  # noqa: E731
    ok(client.patch(P, json={"first_name": "Avery", "last_name": "Example"}))
    assert sections()["sections"]["contact"] is False  # email missing
    ok(client.patch(P, json={"email": "avery@example.com", "work_authorized_us": True}))
    assert sections()["sections"]["contact"] is True and sections()["sections"]["questions"] is False
    ok(client.patch(P, json={"requires_sponsorship": False}))  # an explicit "No" is an answer
    add(client, "links", kind="github", url="https://github.com/avery-example")
    add(client, "skills", name="Python", category="Programming Languages")
    assert sections()["completed"] == 4
    add(client, "education", institution="U")
    add(client, "experience", employer="E", title="T")
    assert sections() == {"completed": 6, "total": 6, "sections": dict.fromkeys(
        ("contact", "links", "education", "experience", "skills", "questions"), True)}


def test_profile_changes_never_touch_jobs_or_applications(client: TestClient, db_session: Session) -> None:
    job = ok(client.post("/api/jobs", json={"company": "C", "title": "T"}), 201)
    other = ok(client.post("/api/jobs", json={"company": "D", "title": "U"}), 201)
    draft = ok(client.post(f"/api/jobs/{job['id']}/application-draft"), 201)["application"]
    sub = ok(client.post("/api/applications", json={"job_id": other["id"], "submission_confirmed": True, "applied_date": "2026-11-01"}), 201)
    before = [ok(client.get(f"/api/applications/{i}")) for i in (draft["id"], sub["id"])]
    ok(client.patch(P, json={"first_name": "Avery", "work_authorized_us": True}))
    add(client, "experience", employer="E", title="T")
    assert [ok(client.get(f"/api/applications/{i}")) for i in (draft["id"], sub["id"])] == before
    assert db_session.scalar(select(func.count()).select_from(Application)) == 2
    assert db_session.scalar(select(func.count()).select_from(Job).where(Job.unsaved_at.is_(None))) >= 2


def test_profile_persists_across_connections(engine: Engine) -> None:
    """Committed through one connection, read back through a new one (as after restarting CareerOps). Cleans up."""
    with Session(engine) as s:
        if s.get(ApplicantProfile, 1) is not None:
            pytest.skip("test database already has a profile")
        service.update_profile(s, ApplicantProfileUpdate(first_name="Avery", willing_to_relocate=False))
        service.create_record(s, "skills", service.COLLECTIONS["skills"].create(name="Python", category="Programming Languages"))
    try:
        with Session(engine) as s:
            profile = service.get_profile(s)
            assert profile.first_name == "Avery" and profile.willing_to_relocate is False
            assert [k.name for k in profile.skills] == ["Python"]
    finally:
        with Session(engine) as s:
            s.execute(delete(ApplicantProfile))
            s.commit()
            assert s.scalar(text("SELECT count(*) FROM applicant_skills")) == 0
