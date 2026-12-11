"""Stage 2D.5A: structured résumé evidence (client/context groups, structured dates, labelled project links) and the
skill-category foundation. Fictional data only; no model calls. Prompts v2-v4 must see exactly what they saw before."""

import hashlib
import json
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.agent import skill_categories as sc
from app.agent.resume_draft import SYSTEM_PROMPTS, build_messages, response_format
from app.agent.resume_facts import (
    Period, RecordEvidence, SkillEvidence, build_evidence, chronological, evidence_from_json, evidence_to_json,
    is_group_heading, split_facts,
)
from app.models import ApplicationApplicantInfo
from app.schemas import ApplicantProjectCreate, ApplicantSnapshot
from scripts.resume_benchmark import SCENARIOS
from tests.test_applicant_info import PROFILE, info_url, new_draft, ok

CONSULTANT = """Delivered client engagements as a fictional consultant.
Client: Northwind Mutual
- Built a claims intake API in FastAPI
- Cut report generation time by 40%
Harbor Freight Lines
- Migrated batch jobs to Airflow
- Mentored two analysts
Client: Juniper Cosmetics
- Rebuilt the storefront search"""


def groups(description: str) -> list[tuple[str, str, str | None]]:
    return [(f.id, f.kind, f.group) for f in split_facts("X1", description, grouped=True)]


# --- Groups ---


def test_accomplishments_belong_to_the_nearest_heading_above_them_in_their_own_record() -> None:
    assert groups(CONSULTANT) == [
        ("X1.1", "accomplishment", None),  # before the first heading: ungrouped
        ("X1.2", "context", None), ("X1.3", "accomplishment", "X1.2"), ("X1.4", "accomplishment", "X1.2"),
        ("X1.5", "context", None), ("X1.6", "accomplishment", "X1.5"), ("X1.7", "accomplishment", "X1.5"),
        ("X1.8", "context", None), ("X1.9", "accomplishment", "X1.8"),
    ]
    facts = {f.id: f.text for f in split_facts("X1", CONSULTANT, grouped=True)}
    assert (facts["X1.2"], facts["X1.5"]) == ("Client: Northwind Mutual", "Harbor Freight Lines")  # exactly as written


def test_grouping_never_changes_fact_ids_kinds_or_text() -> None:
    for description in (CONSULTANT, "- One\n- Two", "Platform team:\n- Built it\nShort line\n- Did more", ""):
        plain = [(f.id, f.kind, f.text) for f in split_facts("X1", description)]
        assert [(f.id, f.kind, f.text) for f in split_facts("X1", description, grouped=True)] == plain
        assert all(f.group is None for f in split_facts("X1", description))  # ungrouped unless asked


def test_records_without_headings_have_no_groups() -> None:
    assert {g for *_, g in groups("- Built the API\n- Wrote the tests\nOwned the release process.")} == {None}
    assert groups("") == []


def test_one_heading_groups_everything_after_it() -> None:
    assert groups("Payments squad:\n- Built the ledger\n- Added retries") == [
        ("X1.1", "context", None), ("X1.2", "accomplishment", "X1.1"), ("X1.3", "accomplishment", "X1.1")]


@pytest.mark.parametrize("line", ["Led platform team", "Mentored junior engineers", "Built CI pipelines", "Owned releases"])
def test_short_accomplishment_lines_are_not_group_headings(line: str) -> None:
    """These are `context` for v2-v4 (unchanged), but never head a group, and they end the group above them, so the
    bullets after them are never credited to the previous client."""
    assert not is_group_heading(line)
    facts = groups(f"Client: Northwind Mutual\n- Built the claims API\n{line}\n- Wrote the runbook")
    assert facts == [("X1.1", "context", None), ("X1.2", "accomplishment", "X1.1"), ("X1.3", "context", None),
                     ("X1.4", "accomplishment", None)]


@pytest.mark.parametrize("line", ["Client: AT&T", "TIAA", "Shiseido", "Key projects:", "Reduced costs:"])
def test_headings_as_people_write_them(line: str) -> None:
    assert is_group_heading(line)  # a trailing colon always reads as a heading


def test_only_employment_records_are_grouped_and_nothing_comes_from_technologies_or_the_job() -> None:
    snap = ApplicantSnapshot.model_validate({
        "experience": [{"employer": "Fictional Consulting LLP", "title": "Consultant", "description": CONSULTANT,
                        "technologies": ["Kafka"]}],
        "projects": [{"name": "Sample tool", "description": "Features:\n- Exports CSV"}]})
    ev = build_evidence(snap)
    assert [f.group for f in ev.experience[0].facts] == [None, None, "X1.2", "X1.2", None, "X1.5", "X1.5", None, "X1.8"]
    assert [f.group for f in ev.projects[0].facts] == [None, None]


# --- Dates ---


def record(ref: str, start: tuple[int, int | None] | None, end: tuple[int, int | None] | None = None,
           current: bool = False, period: bool = True) -> RecordEvidence:
    return RecordEvidence(ref, uuid.uuid4(), ref, None, "", None, (), (), Period(start, end, current) if period else None)


def test_reverse_chronological_order() -> None:
    records = (
        record("old", (2015, 1), (2017, 6)),
        record("undated", None),
        record("current-older", (2020, 3), current=True),
        record("recent", (2021, 6), (2025, 12)),
        record("current-newer", (2026, 8), current=True),
        record("no-period", None, period=False),  # evidence stored before 2D.5A
        record("year-only-end", (2018, None), (2025, None)),
    )
    assert [r.ref for r in chronological(records)] == [
        "current-newer", "current-older", "recent", "year-only-end", "old", "undated", "no-period"]


def test_incomplete_dates_and_ties_are_stable() -> None:
    records = (record("a", (2019, 5)), record("b", (2019, 5)), record("start-only", (2022, None)), record("c", (2019, None)))
    # No end date: the start date stands in (nothing is computed); a missing month counts as earlier; ties keep order.
    assert [r.ref for r in chronological(records)] == ["start-only", "a", "b", "c"]
    assert chronological(()) == []


def test_build_evidence_records_dates_as_entered() -> None:
    ev = build_evidence(ApplicantSnapshot.model_validate({
        "experience": [{"employer": "A", "title": "T", "start_year": 2021, "start_month": 6, "end_year": 2025, "end_month": 12},
                       {"employer": "B", "title": "T", "start_year": 2026, "is_current": True},
                       {"employer": "C", "title": "T"}],
        "projects": [{"name": "P", "start_year": 2026, "start_month": 7, "is_ongoing": True}]}))
    assert [r.period for r in ev.experience] == [Period((2021, 6), (2025, 12), False), Period((2026, None), None, True),
                                                 Period(None, None, False)]
    assert ev.projects[0].period == Period((2026, 7), None, True)
    assert [r.name for r in chronological(ev.experience)] == ["B", "A", "C"]
    assert [r.ref for r in ev.experience] == ["X1", "X2", "X3"]  # refs keep the applicant's order


# --- Stored evidence and historical compatibility ---


def snapshot_with_everything() -> ApplicantSnapshot:
    return ApplicantSnapshot.model_validate({
        "experience": [{"employer": "Fictional Consulting LLP", "title": "Consultant", "description": CONSULTANT,
                        "start_year": 2021, "start_month": 6, "end_year": 2025, "end_month": 12}],
        "projects": [{"name": "Sample tool", "url": "https://example.com/about",
                      "repository_url": "https://github.com/sample-owner/sample-tool", "demo_url": "https://demo.example.com/",
                      "description": "- Exports CSV"}],
        "skills": [{"name": "Python", "category": "Programming Languages"}]})


def test_evidence_round_trips_with_the_new_fields() -> None:
    ev = build_evidence(snapshot_with_everything())
    assert ev.projects[0].links == (("link", "https://example.com/about"),
                                    ("repository", "https://github.com/sample-owner/sample-tool"),
                                    ("demo", "https://demo.example.com/"))
    assert evidence_from_json(json.loads(json.dumps(evidence_to_json(ev)))) == ev


def test_evidence_stored_before_2d5a_still_reads_and_is_not_regrouped() -> None:
    stored = evidence_to_json(build_evidence(snapshot_with_everything()))
    for r in (*stored["experience"], *stored["projects"]):  # exactly the pre-2D.5A shape
        r.pop("period", None)
        r.pop("links", None)
        for f in r["facts"]:
            f.pop("group", None)
    assert set(stored["experience"][0]) == {"ref", "record_id", "name", "title", "dates", "location", "technologies", "facts"}
    old = evidence_from_json(stored)
    assert old.experience[0].period is None and old.projects[0].links == ()
    assert all(f.group is None for f in old.experience[0].facts)  # frozen evidence is read as stored, never re-derived
    assert [(f.id, f.kind, f.text) for f in old.experience[0].facts] == \
        [(f.id, f.kind, f.text) for f in build_evidence(snapshot_with_everything()).experience[0].facts]


def test_new_evidence_keeps_every_existing_key_unchanged() -> None:
    new = evidence_to_json(build_evidence(snapshot_with_everything()))
    for r in new["experience"] + new["projects"]:
        for f in r["facts"]:
            assert set(f) <= {"id", "kind", "text", "group"}


# sha256 of the v2, v3 and v4 messages for every benchmark scenario, and of the v4 response schema, recorded before
# 2D.5A: the added evidence must not reach any existing prompt.
MESSAGES_SHA = "a7d0758a1d670f5cc0bb11722c106eb596b5b92eac10ed76d53461c5a5069862"
SCHEMA_SHA = "6e2237c60ef4e626fdc111f21f52a3f994b34e91abfe3e6c9b195864e5a43b3c"


def test_existing_prompt_inputs_and_schema_are_byte_identical() -> None:
    h = hashlib.sha256()
    for name in ("A", "B", "C", "D"):  # the scenarios that existed when the hash was recorded
        snap, job = SCENARIOS[name][0], SCENARIOS[name][1]
        ev = build_evidence(ApplicantSnapshot.model_validate(snap))
        for version in sorted(SYSTEM_PROMPTS):
            h.update(json.dumps(build_messages(ev, job.company, job.title, job.description, version), sort_keys=True).encode())
    assert h.hexdigest() == MESSAGES_SHA
    assert hashlib.sha256(json.dumps(response_format(), sort_keys=True).encode()).hexdigest() == SCHEMA_SHA
    assert sorted(SYSTEM_PROMPTS) == ["resume-draft-v2", "resume-draft-v3", "resume-draft-v4"]


def test_project_links_never_reach_the_v4_prompt() -> None:
    ev = build_evidence(snapshot_with_everything())
    sent = json.dumps(build_messages(ev, "Example Co", "Engineer", "Build things", "resume-draft-v4"))
    assert "github.com/sample-owner" not in sent and "demo.example.com" not in sent and '"group"' not in sent


# --- Project links (API, snapshots) ---

PROJECTS = f"{PROFILE}/projects"


@pytest.mark.parametrize("repository", ["https://gitlab.com/owner/repo", "https://github.com/owner",
                                        "https://github.com.example.com/owner/repo", "javascript:alert(1)"])
def test_repository_link_must_be_a_github_repository(client: TestClient, repository: str) -> None:
    r = client.post(PROJECTS, json={"name": "P", "repository_url": repository})
    assert r.status_code == 422 and "alert" not in r.text


def test_both_labelled_links_and_the_existing_link(client: TestClient) -> None:
    body = {"name": "Sample tool", "repository_url": "https://github.com/sample-owner/sample-tool",
            "demo_url": "https://demo.example.com/", "url": "https://example.com/about"}
    created = ok(client.post(PROJECTS, json=body), 201)
    assert {k: created[k] for k in body} == body
    assert client.post(PROJECTS, json={"name": "Q", "demo_url": "ftp://demo.example.com"}).status_code == 422
    single = ok(client.post(PROJECTS, json={"name": "Old style", "url": "https://github.com/sample-owner/old"}), 201)
    # An existing single link is kept as it is and never assumed to be the repository.
    assert (single["url"], single["repository_url"], single["demo_url"]) == ("https://github.com/sample-owner/old", None, None)
    cleared = ok(client.patch(f"{PROJECTS}/{created['id']}", json={"demo_url": None}))
    assert (cleared["demo_url"], cleared["repository_url"]) == (None, body["repository_url"])


def test_links_are_copied_to_new_snapshots_and_compared(client: TestClient) -> None:
    project = ok(client.post(PROJECTS, json={"name": "Sample tool"}), 201)
    app_id = new_draft(client)
    [copy] = ok(client.get(info_url(app_id)))["snapshot"]["projects"]
    assert (copy["repository_url"], copy["demo_url"]) == (None, None)
    ok(client.patch(f"{PROJECTS}/{project['id']}", json={"repository_url": "https://github.com/sample-owner/sample-tool"}))
    diff = ok(client.get(info_url(app_id, "/compare")))
    assert [(d["source_id"], d["change"]) for d in diff["projects"]] == [(project["id"], "changed")]
    assert ok(client.get(info_url(app_id)))["snapshot"]["projects"][0]["repository_url"] is None  # never silently refreshed


def test_stored_snapshot_projects_without_link_keys_still_read(client: TestClient, db_session: Session) -> None:
    project = ok(client.post(PROJECTS, json={"name": "Sample tool", "url": "https://example.com/x"}), 201)
    app_id = new_draft(client)
    row = db_session.get(ApplicationApplicantInfo, uuid.UUID(app_id))
    legacy = json.loads(json.dumps(row.snapshot))
    for p in legacy["projects"]:  # exactly as a 2D.0 snapshot stored it
        p.pop("repository_url", None)
        p.pop("demo_url", None)
    db_session.execute(text("UPDATE application_applicant_info SET snapshot = CAST(:s AS jsonb) WHERE application_id = :a"),
                       {"s": json.dumps(legacy), "a": app_id})
    db_session.commit()
    info = ok(client.get(info_url(app_id)))
    [p] = info["snapshot"]["projects"]
    assert (p["url"], p["repository_url"], p["demo_url"], p["source_id"]) == ("https://example.com/x", None, None, project["id"])
    assert ok(client.get(info_url(app_id, "/compare")))["projects"] == []  # missing keys = no link, not a difference
    db_session.expire_all()
    assert "repository_url" not in db_session.get(ApplicationApplicantInfo, uuid.UUID(app_id)).snapshot["projects"][0]  # read only
    assert build_evidence(ApplicantSnapshot.model_validate(legacy)).projects[0].links == (("link", "https://example.com/x"),)


def test_github_repository_validation_is_strict_about_the_host() -> None:
    assert str(ApplicantProjectCreate(name="P", repository_url="https://www.github.com/a/b/tree/main").repository_url)
    with pytest.raises(ValueError):
        ApplicantProjectCreate(name="P", repository_url="https://github.com/")


# --- Skill categories ---


@pytest.mark.parametrize("original,expected", [
    ("Programming Languages", "Languages"), ("Databases", "Databases"), ("DevOps", "Cloud & DevOps"),
    ("Cloud & Devops", "Cloud & DevOps"), ("Cloud and Infrastructure", "Cloud & DevOps"), ("Tools", "Platforms & Tools"),
    ("Platforms & Tools", "Platforms & Tools"), ("Testing", "Testing"), ("Data and Analytics", "Data & AI"),
    ("Machine Learning", "Data & AI"), ("Back-end", "Backend"), ("Frontend", "Frontend"),
    ("Frameworks and Libraries", None), ("Other", None), ("DevOps Tools", None),  # don't decide on their own
])
def test_the_applicants_own_category_decides_when_it_is_unambiguous(original: str, expected: str | None) -> None:
    assert sc.from_original(original) == expected


def test_vocabulary_decides_when_the_category_does_not() -> None:
    cases = {"FastAPI": "Backend", "React": "Frontend", "next.js": "Frontend", "PostgreSQL": "Databases",
             "Postgres": "Databases", "Kubernetes": "Cloud & DevOps", "pytest": "Testing", "pandas": "Data & AI",
             "Python": "Languages", "Postman": "Platforms & Tools", "REST APIs": "Backend", "Ollama": None}
    assert {n: sc.category(n, "Frameworks and Libraries") for n in cases} == cases
    assert sc.category("Docker", "Containers") == "Cloud & DevOps"  # the applicant's own specific choice comes first
    assert sc.category("Docker", "Databases") == "Databases"  # even when the vocabulary would say otherwise
    # A bare catch-all bucket yields to a specific vocabulary category (2D.6A); an explicit "Platforms & Tools" doesn't.
    assert (sc.category("REST APIs", "Tools"), sc.category("Docker", "Misc"), sc.category("REST APIs", "Platforms & Tools")) == (
        "Backend", "Cloud & DevOps", "Platforms & Tools")
    assert (sc.category("Claude Code", "Tools"), sc.category("Claude Code", "Platforms & Tools")) == ("Platforms & Tools",) * 2
    assert set(sc.CATEGORIES) >= {c for c in cases.values() if c}


def test_categorize_keeps_every_skill_and_marks_duplicates() -> None:
    skills = [SkillEvidence("Python", "Programming Languages"), SkillEvidence("Postgres", "Databases"),
              SkillEvidence("PostgreSQL", "Data stores"), SkillEvidence("Internal Fictional Tool", "Misc"),
              SkillEvidence("python", "Scripting")]
    out = sc.categorize(skills)
    assert [(s.name, s.original_category, s.category, s.duplicate_of) for s in out] == [
        ("Python", "Programming Languages", "Languages", None),
        ("Postgres", "Databases", "Databases", None),
        ("PostgreSQL", "Data stores", "Databases", "Postgres"),
        ("Internal Fictional Tool", "Misc", None, None),  # uncategorized, never dropped or guessed
        ("python", "Scripting", "Languages", "Python"),
    ]
