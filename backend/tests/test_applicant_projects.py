"""Stage 2D.0: Projects in My Profile and in application snapshots (schema_version 2). Fictional data only."""

import json
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import ApplicantProject, ApplicationApplicantInfo
from tests.resume_fixtures import make_docx, para
from tests.test_applicant_info import PROFILE, fill_profile, info_url, new_draft, ok

PROJECTS = f"{PROFILE}/projects"
TODO = {"name": "Fictional Task Tracker", "role": "Personal project", "url": "https://github.com/jordan-sample-demo/todo",
        "start_year": 2024, "start_month": 2, "is_ongoing": True,
        "description": "- Built a REST API serving 1,200 fictional users\n- Wrote the CI pipeline",
        "technologies": ["Go", "SQLite", "go"]}


def test_project_add_edit_reorder_remove(client: TestClient) -> None:
    created = ok(client.post(PROJECTS, json=TODO), 201)
    assert (created["name"], created["position"], created["is_ongoing"], created["end_year"]) == ("Fictional Task Tracker", 1, True, None)
    assert created["technologies"] == ["Go", "SQLite"]  # de-duplicated case-insensitively, order kept
    minimal = ok(client.post(PROJECTS, json={"name": "Sample Capstone"}), 201)  # only the name is required
    assert {k: minimal[k] for k in ("role", "url", "start_year", "end_year", "description", "technologies")} == {
        "role": None, "url": None, "start_year": None, "end_year": None, "description": None, "technologies": []}

    edited = ok(client.patch(f"{PROJECTS}/{created['id']}", json={"is_ongoing": False, "end_year": 2025, "technologies": ["Go"]}))
    assert (edited["end_year"], edited["technologies"], edited["description"]) == (2025, ["Go"], TODO["description"])
    # A patch is re-validated as a whole record: an end before the start is refused and nothing changes.
    assert client.patch(f"{PROJECTS}/{created['id']}", json={"end_year": 2020}).status_code == 422
    assert ok(client.put(f"{PROJECTS}/order", json={"ids": [minimal["id"], created["id"]]}))[0]["id"] == minimal["id"]
    profile = ok(client.get(PROFILE))
    assert [p["name"] for p in profile["projects"]] == ["Sample Capstone", "Fictional Task Tracker"]
    assert profile["skills"] == []  # project technologies never become global skills
    ok(client.delete(f"{PROJECTS}/{minimal['id']}"), 204)
    assert [p["id"] for p in ok(client.get(PROJECTS))] == [created["id"]]
    assert client.delete(f"{PROJECTS}/{minimal['id']}").status_code == 404


@pytest.mark.parametrize("body", [
    {},
    {"name": "  "},
    {"name": "x" * 201},
    {"name": "P", "url": "javascript:alert(1)"},
    {"name": "P", "url": "example.com/project"},
    {"name": "P", "start_month": 3},  # a month needs a year
    {"name": "P", "start_year": 2024, "end_year": 2023},
    {"name": "P", "is_ongoing": True, "end_year": 2025},
    {"name": "P", "technologies": ["x" * 61]},
    {"name": "P", "employer": "Not a project field"},
])
def test_invalid_projects_are_rejected(client: TestClient, body: dict) -> None:
    r = client.post(PROJECTS, json=body)
    assert r.status_code == 422, r.text
    assert "alert" not in r.text  # submitted values are never echoed
    assert ok(client.get(PROJECTS)) == []


def test_ongoing_message_and_database_constraints(client: TestClient, db_session: Session) -> None:
    r = client.post(PROJECTS, json={"name": "P", "is_ongoing": True, "end_year": 2025})
    assert "An ongoing project has no end date" in r.text
    for values in ({"is_ongoing": True, "end_year": 2025}, {"start_month": 5}, {"start_year": 2024, "end_year": 2020}, {}):
        ok(client.patch(PROFILE, json={"city": "Springfield"}))  # the profile row exists
        with pytest.raises(IntegrityError):  # the database enforces the same rules ({}: no project without a name)
            db_session.add(ApplicantProject(id=uuid.uuid4(), profile_id=1, position=1,
                                            **({"name": "P", "is_ongoing": False, **values} if values else {"is_ongoing": False})))
            db_session.flush()
        db_session.rollback()


def test_projects_do_not_count_toward_completeness(client: TestClient) -> None:
    before = ok(client.get(PROFILE))["completeness"]
    ok(client.post(PROJECTS, json=TODO), 201)
    assert ok(client.get(PROFILE))["completeness"] == before


def test_new_application_copies_projects_into_a_version_2_snapshot(client: TestClient) -> None:
    master = fill_profile(client)
    project = ok(client.post(PROJECTS, json=TODO), 201)
    info = ok(client.get(info_url(new_draft(client))))
    snap = info["snapshot"]
    assert snap["schema_version"] == 2 and info["version"] == 1
    [copy] = snap["projects"]
    assert copy["source_id"] == project["id"] and copy["id"] != project["id"]
    assert {k: copy[k] for k in TODO} == {**TODO, "technologies": ["Go", "SQLite"]}
    assert snap["experience"][0]["technologies"] == master["experience"][0]["technologies"]  # attribution kept per record


def test_project_edits_stay_in_their_own_application(client: TestClient) -> None:
    project = ok(client.post(PROJECTS, json=TODO), 201)
    app_id, other = new_draft(client, "Brex Example"), new_draft(client, "Other Example")
    snap = ok(client.get(info_url(app_id)))["snapshot"]
    snap["projects"][0]["technologies"] = ["Go"]
    snap["projects"].append({"name": "Application-only project", "technologies": ["Rust"]})
    info = ok(client.patch(info_url(app_id), json={"version": 1, "projects": snap["projects"]}))
    assert info["version"] == 2
    saved = info["snapshot"]["projects"]
    assert saved[0]["technologies"] == ["Go"] and saved[0]["id"] == snap["projects"][0]["id"]
    assert saved[1]["source_id"] is None and saved[1]["name"] == "Application-only project"
    assert ok(client.get(PROJECTS)) == [project]  # My Profile untouched
    assert ok(client.get(info_url(other)))["snapshot"]["projects"][0]["technologies"] == ["Go", "SQLite"]

    ok(client.patch(f"{PROJECTS}/{project['id']}", json={"name": "Renamed in My Profile"}))
    assert ok(client.get(info_url(app_id)))["snapshot"]["projects"][0]["name"] == "Fictional Task Tracker"  # never silent


def test_invalid_snapshot_projects_are_rejected_without_changes(client: TestClient) -> None:
    app_id = new_draft(client)
    before = ok(client.get(info_url(app_id)))
    for projects in ([{"name": ""}], [{"name": "P", "url": "javascript:alert(1)"}],
                     [{"name": "P", "id": (dup := str(uuid.uuid4()))}, {"name": "Q", "id": dup}]):
        r = client.patch(info_url(app_id), json={"version": 1, "projects": projects})
        assert r.status_code == 422 and "alert" not in r.text
    assert ok(client.get(info_url(app_id))) == before


def test_compare_and_selective_refresh_of_projects(client: TestClient) -> None:
    kept = ok(client.post(PROJECTS, json=TODO), 201)
    gone = ok(client.post(PROJECTS, json={"name": "Retired project"}), 201)
    app_id = new_draft(client)
    snap = ok(client.get(info_url(app_id)))["snapshot"]
    snap["projects"][0]["description"] = "- Tailored for this employer"
    ok(client.patch(info_url(app_id), json={"version": 1, "projects": snap["projects"]}))
    ok(client.delete(f"{PROJECTS}/{gone['id']}"), 204)
    first = ok(client.post(PROJECTS, json={"name": "New project A", "technologies": ["Elixir"]}), 201)
    second = ok(client.post(PROJECTS, json={"name": "New project B"}), 201)

    diff = ok(client.get(info_url(app_id, "/compare")))
    changes = {d["source_id"]: d["change"] for d in diff["projects"]}
    assert changes == {kept["id"]: "changed", gone["id"]: "not_in_profile", first["id"]: "new", second["id"]: "new"}

    info = ok(client.post(info_url(app_id, "/refresh"), json={"version": 2, "projects": [first["id"]]}))
    projects = info["snapshot"]["projects"]
    assert info["version"] == 3 and info["snapshot"]["schema_version"] == 2
    assert [p["name"] for p in projects] == ["Fictional Task Tracker", "Retired project", "New project A"]  # nothing removed
    assert projects[0]["description"] == "- Tailored for this employer"  # unselected edit kept
    assert projects[2]["source_id"] == first["id"] and projects[2]["technologies"] == ["Elixir"]
    # A project removed from My Profile can't be refreshed; nothing is applied.
    assert client.post(info_url(app_id, "/refresh"), json={"version": 3, "projects": [gone["id"]]}).status_code == 409
    assert ok(client.get(info_url(app_id)))["version"] == 3


def _store_version_1(db_session: Session, app_id: str) -> dict[str, Any]:
    """Rewrites a snapshot exactly as Stage 2B stored it: schema_version 1, no `projects` key."""
    row = db_session.get(ApplicationApplicantInfo, uuid.UUID(app_id))
    legacy = {k: v for k, v in row.snapshot.items() if k != "projects"} | {"schema_version": 1}
    db_session.execute(text("UPDATE application_applicant_info SET snapshot = CAST(:s AS jsonb) WHERE application_id = :a"),
                       {"s": json.dumps(legacy), "a": app_id})
    db_session.commit()
    return legacy


def test_stored_version_1_snapshots_stay_readable_and_upgrade_on_save(client: TestClient, db_session: Session) -> None:
    fill_profile(client)
    app_id = new_draft(client)
    legacy = _store_version_1(db_session, app_id)
    project = ok(client.post(PROJECTS, json=TODO), 201)

    info = ok(client.get(info_url(app_id)))
    assert info["snapshot"]["schema_version"] == 1 and info["snapshot"]["projects"] == [] and info["version"] == 1
    assert info["snapshot"]["experience"] == legacy["experience"]
    assert [(d["change"], d["source_id"]) for d in ok(client.get(info_url(app_id, "/compare")))["projects"]] == [("new", project["id"])]
    db_session.expire_all()
    assert "projects" not in db_session.get(ApplicationApplicantInfo, uuid.UUID(app_id)).snapshot  # reading never writes

    info = ok(client.post(info_url(app_id, "/refresh"), json={"version": 1, "projects": [project["id"]]}))
    assert info["version"] == 2 and info["snapshot"]["schema_version"] == 2
    assert [p["source_id"] for p in info["snapshot"]["projects"]] == [project["id"]]
    assert info["snapshot"]["experience"] == legacy["experience"]  # everything else carried over unchanged
    db_session.expire_all()
    stored = db_session.get(ApplicationApplicantInfo, uuid.UUID(app_id)).snapshot
    assert stored["schema_version"] == 2 and len(stored["projects"]) == 1


def test_submitted_applications_keep_their_projects_read_only(client: TestClient, db_session: Session) -> None:
    project = ok(client.post(PROJECTS, json=TODO), 201)
    job = ok(client.post("/api/jobs", json={"company": "Example Co", "title": "Engineer"}), 201)
    app_id = ok(client.post(f"/api/jobs/{job['id']}/application-draft"), 201)["application"]["id"]
    legacy = _store_version_1(db_session, app_id)  # a submitted record from before projects existed
    ok(client.post("/api/applications", json={"job_id": job["id"], "applied_date": "2026-11-30", "submission_confirmed": True}), 201)
    info = ok(client.get(info_url(app_id)))
    assert info["editable"] is False and info["snapshot"]["schema_version"] == 1
    assert client.patch(info_url(app_id), json={"version": 1, "projects": [{"name": "X"}]}).status_code == 409
    assert client.post(info_url(app_id, "/refresh"), json={"version": 1, "projects": [project["id"]]}).status_code == 409
    db_session.expire_all()
    assert db_session.get(ApplicationApplicantInfo, uuid.UUID(app_id)).snapshot == legacy  # byte-for-byte as stored


PROJECT_RESUME = [("Jordan Sample", None), ("Experience", "Heading1"), ("Software Engineer, Fictional Analytics Co., 2021 – Present", None),
                  ("Projects", "Heading1"), ("Fictional Task Tracker — a Go REST API", None), ("Skills", "Heading1"),
                  ("Languages: Python, Go", None)]


def test_resume_import_ignores_projects_and_keeps_them_as_reference_text(client: TestClient, db_session: Session) -> None:
    project = ok(client.post(PROJECTS, json=TODO), 201)
    data = make_docx("".join(para(t, style=s) for t, s in PROJECT_RESUME))
    preview = client.post(f"{PROFILE}/resume/preview", content=data, headers={"Content-Type": "application/octet-stream"})
    assert preview.status_code == 200, preview.text
    p = preview.json()
    assert "projects" not in p  # no extraction yet
    assert any(u["section"] == "Projects" and "Fictional Task Tracker" in u["text"] for u in p["unrecognized"])
    r = client.post(f"{PROFILE}/resume/import", json={"idempotency_key": str(uuid.uuid4()), "projects": []})
    assert r.status_code == 422  # the import contract is unchanged
    res = ok(client.post(f"{PROFILE}/resume/import", json={
        "idempotency_key": str(uuid.uuid4()), "skills": [{"action": "add", "record": {"name": "Go", "category": "Languages"}}]}))
    assert set(res["added"]) == {"links", "education", "experience", "skills"}
    assert res["profile"]["projects"] == [project]  # an import never touches projects
    assert db_session.scalars(select(ApplicantProject.id)).all() == [uuid.UUID(project["id"])]
