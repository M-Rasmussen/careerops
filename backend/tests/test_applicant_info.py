"""Stage 2B: each application gets its own copy of the Applicant Profile. Fictional data only."""

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Application, ApplicationApplicantInfo
from app.services import applicant_info

PROFILE = "/api/applicant-profile"


def info_url(app_id: str, suffix: str = "") -> str:
    return f"/api/applications/{app_id}/applicant-info{suffix}"


def ok(r: Any, code: int = 200) -> Any:
    assert r.status_code == code, r.text
    return r.json() if r.content else None


def fill_profile(client: TestClient) -> dict[str, Any]:
    ok(client.patch(PROFILE, json={
        "first_name": "Jordan", "last_name": "Sample", "email": "jordan.sample@example.com", "phone": "+1 555 010 0199",
        "city": "Springfield", "region": "OR", "work_authorized_us": True, "requires_sponsorship": False,
        "preferred_workplace": "remote", "earliest_start_date": "2027-01-04", "desired_compensation": "Negotiable",
        "preferred_locations": ["Remote (US)", "Portland, OR"]}))
    ok(client.post(f"{PROFILE}/links", json={"kind": "github", "url": "https://github.com/jordan-sample-demo"}), 201)
    ok(client.post(f"{PROFILE}/education", json={"institution": "Example State University", "degree": "Bachelor's", "end_year": 2018}), 201)
    for employer, title, start in (("Fictional Analytics Co.", "Software Engineer", 2021), ("Sample Web Studio", "Developer", 2018)):
        ok(client.post(f"{PROFILE}/experience", json={"employer": employer, "title": title, "start_year": start,
                                                      "description": "- Maintained APIs", "technologies": ["Python"]}), 201)
    ok(client.post(f"{PROFILE}/skills", json={"name": "Python", "category": "Programming Languages", "proficiency": "advanced"}), 201)
    return ok(client.get(PROFILE))


def new_draft(client: TestClient, company: str = "Example Co") -> str:
    job = ok(client.post("/api/jobs", json={"company": company, "title": "Backend Engineer"}), 201)
    return ok(client.post(f"/api/jobs/{job['id']}/application-draft"), 201)["application"]["id"]


def test_start_application_copies_everything_in_my_profile(client: TestClient) -> None:
    master = fill_profile(client)
    info = ok(client.get(info_url(new_draft(client))))
    snap = info["snapshot"]
    assert info["version"] == 1 and info["editable"] is True and snap["schema_version"] == 2
    assert {k: v for k, v in snap["profile"].items() if v not in (None, [])} == {
        "first_name": "Jordan", "last_name": "Sample", "email": "jordan.sample@example.com", "phone": "+1 555 010 0199",
        "city": "Springfield", "region": "OR", "work_authorized_us": True, "requires_sponsorship": False,
        "preferred_workplace": "remote", "earliest_start_date": "2027-01-04", "desired_compensation": "Negotiable",
        "preferred_locations": ["Remote (US)", "Portland, OR"]}
    assert snap["profile"]["willing_to_relocate"] is None  # unanswered stays unanswered
    for c in ("links", "education", "experience", "skills", "projects"):
        assert [r["source_id"] for r in snap[c]] == [r["id"] for r in master[c]]  # same records, same order
        assert all(r["id"] not in (m["id"] for m in master[c]) for r in snap[c])  # the copies have their own ids
    exp = snap["experience"][0]
    assert (exp["employer"], exp["description"], exp["technologies"]) == ("Fictional Analytics Co.", "- Maintained APIs", ["Python"])
    assert snap["skills"][0]["proficiency"] == "advanced"
    assert info["completeness"] == master["completeness"]


def test_any_valid_profile_can_be_copied(client: TestClient) -> None:
    for url in ("https://example.com/Portfolio", "https://example.com/portfolio", "https://example.com/portfolio/"):
        ok(client.post(f"{PROFILE}/links", json={"kind": "other", "url": url}), 201)  # My Profile allows all three
    links = ok(client.get(info_url(new_draft(client))))["snapshot"]["links"]
    assert [link["url"] for link in links] == [l["url"] for l in client.get(PROFILE).json()["links"]]


def test_incomplete_profile_still_starts_an_application(client: TestClient) -> None:
    info = ok(client.get(info_url(new_draft(client))))
    assert info["snapshot"]["links"] == [] and info["snapshot"]["profile"]["first_name"] is None
    assert info["completeness"]["completed"] == 0 and info["copied_from_profile_at"] is None
    assert client.get(PROFILE).json()["updated_at"] is None  # starting never creates a master profile


def test_reopening_reuses_the_draft_and_its_edited_copy(client: TestClient, db_session: Session) -> None:
    fill_profile(client)
    job = ok(client.post("/api/jobs", json={"company": "Example Co", "title": "Engineer"}), 201)
    app_id = ok(client.post(f"/api/jobs/{job['id']}/application-draft"), 201)["application"]["id"]
    ok(client.patch(info_url(app_id), json={"version": 1, "profile": {"city": "Lakeside"}}))
    again = ok(client.post(f"/api/jobs/{job['id']}/application-draft"))
    assert again["created"] is False and again["application"]["id"] == app_id
    info = ok(client.get(info_url(app_id)))
    assert info["version"] == 2 and info["snapshot"]["profile"]["city"] == "Lakeside"
    assert db_session.scalar(select(func.count()).select_from(ApplicationApplicantInfo)) == 1


def test_draft_and_copy_are_created_together_or_not_at_all(client: TestClient, db_session: Session,
                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(_: Any) -> Any:
        raise RuntimeError("simulated failure while copying")

    monkeypatch.setattr(applicant_info, "snapshot_from_profile", broken)
    job = ok(client.post("/api/jobs", json={"company": "Example Co", "title": "Engineer"}), 201)
    with pytest.raises(RuntimeError):
        client.post(f"/api/jobs/{job['id']}/application-draft")
    db_session.expire_all()
    assert db_session.scalar(select(func.count()).select_from(Application)) == 0


def test_edits_change_only_this_application(client: TestClient) -> None:
    master = fill_profile(client)
    brex, other = new_draft(client, "Brex Example"), new_draft(client, "Other Example")
    snap = ok(client.get(info_url(brex)))["snapshot"]
    exp = snap["experience"]
    exp[0]["description"] = "- Built backend services in Python and PostgreSQL\n- Led API design reviews"
    exp.append({"employer": "Volunteer Example", "title": "Mentor", "is_current": True})
    skills = [s for s in snap["skills"] if s["name"] != "Python"] + [{"name": "Go", "category": "Programming Languages"}]
    info = ok(client.patch(info_url(brex), json={"version": 1, "profile": {"phone": "+1 555 010 0100", "willing_to_relocate": False},
                                                 "experience": exp, "skills": skills}))
    assert info["version"] == 2
    saved = ok(client.get(info_url(brex)))["snapshot"]  # persisted
    assert saved["experience"][0]["description"].startswith("- Built backend") and saved["experience"][0]["id"] == exp[0]["id"]
    assert saved["experience"][2]["source_id"] is None and saved["experience"][2]["employer"] == "Volunteer Example"
    assert [s["name"] for s in saved["skills"]] == ["Go"]
    assert (saved["profile"]["phone"], saved["profile"]["first_name"], saved["profile"]["willing_to_relocate"]) == ("+1 555 010 0100", "Jordan", False)
    assert client.get(PROFILE).json() == master  # My Profile untouched
    untouched = ok(client.get(info_url(other)))
    assert untouched["version"] == 1 and untouched["snapshot"]["experience"][0]["description"] == "- Maintained APIs"

    ok(client.patch(PROFILE, json={"city": "Riverton"}))  # and later profile edits don't reach the application
    assert ok(client.get(info_url(brex)))["snapshot"]["profile"]["city"] == "Springfield"


@pytest.mark.parametrize("body", [
    {"profile": {"email": "not-an-email"}},
    {"profile": {"favourite_colour": "blue"}},
    {"skills": [{"name": "Python", "category": "x"}, {"name": "python", "category": "y"}]},
    {"experience": [{"employer": "Example Co", "title": "Engineer", "start_year": 2022, "end_year": 2020}]},
    {"links": [{"kind": "other", "url": "javascript:alert(1)"}]},
    {"experience": [{"employer": "", "title": "Engineer"}]},
    {"status": "applied"},
])
def test_invalid_updates_are_rejected_without_changes(client: TestClient, body: dict) -> None:
    fill_profile(client)
    app_id = new_draft(client)
    before = ok(client.get(info_url(app_id)))
    r = client.patch(info_url(app_id), json={"version": 1, **body})
    assert r.status_code == 422, r.text
    assert "not-an-email" not in r.text and "alert" not in r.text  # submitted values are never echoed
    assert ok(client.get(info_url(app_id))) == before


def test_stale_version_is_refused(client: TestClient) -> None:
    app_id = new_draft(client)
    ok(client.patch(info_url(app_id), json={"version": 1, "profile": {"city": "Lakeside"}}))
    r = client.patch(info_url(app_id), json={"version": 1, "profile": {"city": "Elsewhere"}})  # e.g. another tab
    assert r.status_code == 409 and "changed elsewhere" in r.json()["detail"]
    assert ok(client.get(info_url(app_id)))["snapshot"]["profile"]["city"] == "Lakeside"


def test_compare_and_selective_refresh_keep_application_edits(client: TestClient) -> None:
    master = fill_profile(client)
    app_id = new_draft(client)
    snap = ok(client.get(info_url(app_id)))["snapshot"]
    custom = "- Tailored for this employer"
    snap["experience"][0]["description"] = custom
    ok(client.patch(info_url(app_id), json={"version": 1, "experience": snap["experience"]}))
    # My Profile moves on: two fields, a changed and a deleted record, a new link and a new skill.
    ok(client.patch(PROFILE, json={"city": "Riverton", "notice_period": "Two weeks"}))
    ok(client.patch(f"{PROFILE}/experience/{master['experience'][1]['id']}", json={"title": "Web Developer"}))
    ok(client.delete(f"{PROFILE}/education/{master['education'][0]['id']}"), 204)
    linkedin = ok(client.post(f"{PROFILE}/links", json={"kind": "linkedin", "url": "https://linkedin.com/in/jordan-sample-demo"}), 201)
    ok(client.post(f"{PROFILE}/skills", json={"name": "Docker", "category": "DevOps"}), 201)

    diff = ok(client.get(info_url(app_id, "/compare")))
    assert diff["version"] == 2
    assert {(f["field"], f["application"], f["profile"]) for f in diff["fields"]} == {("city", "Springfield", "Riverton"), ("notice_period", None, "Two weeks")}
    exp = {d["source_id"]: d for d in diff["experience"]}
    assert exp[master["experience"][0]["id"]]["change"] == "changed"  # the tailored description differs from My Profile
    assert exp[master["experience"][1]["id"]]["profile"]["title"] == "Web Developer"
    assert [(d["change"], d["source_id"]) for d in diff["education"]] == [("not_in_profile", master["education"][0]["id"])]
    assert [(d["change"], d["source_id"]) for d in diff["links"]] == [("new", linkedin["id"])]
    assert [d["change"] for d in diff["skills"]] == ["new"]

    info = ok(client.post(info_url(app_id, "/refresh"), json={
        "version": 2, "fields": ["city"], "experience": [master["experience"][1]["id"]], "links": [linkedin["id"]]}))
    snap = info["snapshot"]
    assert info["version"] == 3
    assert (snap["profile"]["city"], snap["profile"]["notice_period"]) == ("Riverton", None)  # only the selected field
    assert snap["experience"][0]["description"] == custom  # job-specific edit kept
    assert snap["experience"][1]["title"] == "Web Developer"
    assert [link["kind"] for link in snap["links"]] == ["github", "linkedin"]
    assert len(snap["education"]) == 1 and [s["name"] for s in snap["skills"]] == ["Python"]  # nothing removed or added unasked

    # Restoring a customised record to the My Profile version is the same refresh, chosen explicitly.
    snap = ok(client.post(info_url(app_id, "/refresh"), json={"version": 3, "experience": [master["experience"][0]["id"]]}))["snapshot"]
    assert snap["experience"][0]["description"] == "- Maintained APIs"


def test_refresh_is_all_or_nothing(client: TestClient) -> None:
    master = fill_profile(client)
    app_id = new_draft(client)
    ok(client.patch(PROFILE, json={"city": "Riverton"}))
    gone = master["education"][0]["id"]
    ok(client.delete(f"{PROFILE}/education/{gone}"), 204)
    before = ok(client.get(info_url(app_id)))
    r = client.post(info_url(app_id, "/refresh"), json={"version": 1, "fields": ["city"], "education": [gone]})
    assert r.status_code == 409
    assert ok(client.get(info_url(app_id))) == before  # the selected field wasn't applied either
    assert client.post(info_url(app_id, "/refresh"), json={"version": 1, "fields": ["password"]}).status_code == 422


def test_submitted_applications_are_read_only_and_never_submitted_here(client: TestClient, db_session: Session) -> None:
    job = ok(client.post("/api/jobs", json={"company": "Example Co", "title": "Engineer"}), 201)
    app_id = ok(client.post(f"/api/jobs/{job['id']}/application-draft"), 201)["application"]["id"]
    ok(client.patch(info_url(app_id), json={"version": 1, "profile": {"city": "Lakeside"}}))
    assert db_session.get(Application, uuid.UUID(app_id)).status == "preparing"  # saving never submits
    ok(client.post("/api/applications", json={"job_id": job["id"], "applied_date": "2026-11-30", "submission_confirmed": True}), 201)
    info = ok(client.get(info_url(app_id)))
    assert info["editable"] is False and info["snapshot"]["profile"]["city"] == "Lakeside"  # kept as submitted
    assert client.patch(info_url(app_id), json={"version": 2, "profile": {"city": "X"}}).status_code == 409
    assert client.post(info_url(app_id, "/refresh"), json={"version": 2}).status_code == 409
    submitted = ok(client.post("/api/applications", json={"job_id": ok(client.post("/api/jobs", json={
        "company": "Other Co", "title": "Engineer"}), 201)["id"], "applied_date": "2026-11-30", "submission_confirmed": True}), 201)
    assert client.get(info_url(submitted["id"])).status_code == 404  # recorded directly: no copy is made
    assert client.get(info_url(str(uuid.uuid4()))).status_code == 404
