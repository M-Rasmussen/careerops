"""Resume import: extraction, parsing, review comparison and confirmed import. Fictional resumes only."""

import io
import socket
import uuid
import zipfile
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader, PdfWriter
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.models import Application, ApplicantExperience, ApplicantProfileImport, ApplicantSkill, Job
from app.services.resume import files, importer
from app.services.resume.files import Line, ResumeFileError, extract
from app.services.resume.parser import RuleBasedParser, Section, find_dates, normalize_url, parse_experience
from tests.resume_fixtures import FICTIONAL_RESUME, make_docx, make_pdf, para, resume_docx, table

PREVIEW = "/api/applicant-profile/resume/preview"
IMPORT = "/api/applicant-profile/resume/import"


def parse(lines: list[str]) -> Any:
    return RuleBasedParser().parse(extract(make_pdf([lines])))


def contact(parsed: Any) -> dict[str, Any]:
    return {s.field: s for s in parsed.contact}


def section(*lines: str) -> Section:
    return Section("experience", "Experience", [Line(t) for t in lines])


# --- Files ---

def test_pdf_text_and_links_are_extracted() -> None:
    doc = extract(make_pdf([FICTIONAL_RESUME[:10], FICTIONAL_RESUME[10:]], links=("https://jordan-sample.example.com",)))
    assert doc.kind == "pdf" and doc.pages == 2
    assert doc.lines[0].text == "Jordan Q. Sample"
    assert "Software Engineer   Mar 2021 – Present" in doc.text and "GPA: 3.7" in doc.text  # both pages, in order
    assert doc.links == ["https://jordan-sample.example.com"]


def test_docx_paragraphs_tables_headings_bullets_and_header_in_order() -> None:
    body = para("Experience", style="Heading1") + table([["Software Engineer", "2021 – Present"]]) + \
        para("Kept the lights on", bullet=True) + table([["Left column\tdetail", "Right"], ["", "More"]])
    doc = extract(make_docx(body, header=para("Jordan Sample | jordan.sample@example.com"),
                            hyperlinks=("https://github.com/jordan-sample-demo",)))
    assert [(x.text, x.heading, x.bullet) for x in doc.lines] == [
        ("Jordan Sample | jordan.sample@example.com", False, False),
        ("Experience", True, False),
        ("Software Engineer | 2021 – Present", False, False),
        ("Kept the lights on", False, True),
        ("Left column   detail | Right", False, False),
        ("More", False, False),
    ]
    assert doc.links == ["https://github.com/jordan-sample-demo"]


@pytest.mark.parametrize(("data", "message"), [
    (b"", "empty"),
    (b"hello, this is plain text", "Unsupported file"),
    (b"\x89PNG\r\n\x1a\nxxxx", "Unsupported file"),
    (b"%PDF-1.4\nthis is not really a pdf", "damaged"),
    (b"PK\x03\x04garbage", "valid DOCX"),
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 100, "legacy .doc"),
])
def test_malformed_and_unsupported_files_are_rejected(data: bytes, message: str) -> None:
    with pytest.raises(ResumeFileError, match=message):
        extract(data)


def _encrypted(user_password: str) -> bytes:
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(make_pdf([FICTIONAL_RESUME]))))
    writer.encrypt(user_password, owner_password="owner-secret", algorithm="RC4-128")
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_password_protected_pdf_is_rejected_but_owner_only_restrictions_open() -> None:
    with pytest.raises(ResumeFileError, match="password-protected"):
        extract(_encrypted("open-sesame"))
    assert "Jordan Q. Sample" in extract(_encrypted("")).text


def test_scanned_pdf_without_text_and_too_many_pages() -> None:
    with pytest.raises(ResumeFileError, match="scanned image"):
        extract(make_pdf([[], []]))
    with pytest.raises(ResumeFileError, match="11 pages"):
        extract(make_pdf([["page text that is long enough"]] * 11))
    doc = extract(make_pdf([FICTIONAL_RESUME, []]))
    assert any("no selectable text" in w for w in doc.warnings)


def test_docx_archive_safety() -> None:
    body = para("Jordan Sample, a fictional person with enough text to be read")
    with pytest.raises(ResumeFileError, match="zip bomb"):
        extract(make_docx(body, extra={"word/media/filler.bin": b"\0" * (30 * 1024 * 1024)}))
    with pytest.raises(ResumeFileError, match="unsafe file paths"):
        extract(make_docx(body, extra={"../outside.xml": b"x"}))
    with pytest.raises(ResumeFileError, match="Macro-enabled"):
        extract(make_docx(body, content_type="application/vnd.ms-word.document.macroEnabled.main+xml"))
    with pytest.raises(ResumeFileError, match="too many parts"):
        extract(make_docx(body, extra={f"word/x{i}.xml": b"" for i in range(files.DOCX_MAX_MEMBERS)}))
    entity = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><x>&a;</x>'
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(make_docx(body))) as src, zipfile.ZipFile(out, "w") as dst:
        for item in src.infolist():
            dst.writestr(item, entity if item.filename == "word/document.xml" else src.read(item))
    with pytest.raises(ResumeFileError, match="unsupported XML"):
        extract(out.getvalue())


def test_isolated_extraction_matches_and_times_out() -> None:
    assert files.extract_isolated(resume_docx()).text == extract(resume_docx()).text
    with pytest.raises(ResumeFileError, match="took too long"):
        files.extract_isolated(resume_docx(), timeout=0.001)


def test_no_network_access_while_extracting_and_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_: Any, **__: Any) -> None:
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    parsed = RuleBasedParser().parse(extract(make_pdf([FICTIONAL_RESUME], links=("https://jordan-sample.example.com",))))
    assert parsed.links  # links are read as text and never fetched


# --- Parsing ---

def test_contact_details() -> None:
    c = contact(parse(FICTIONAL_RESUME))
    assert {k: v.value for k, v in c.items()} == {
        "first_name": "Jordan", "middle_name": "Q.", "last_name": "Sample", "email": "jordan.sample@example.com",
        "phone": "(555) 010-0199", "city": "Springfield", "region": "OR"}
    assert all(s.status == "found" for s in c.values())
    assert "country" not in c  # never inferred from a US state
    assert c["email"].evidence == FICTIONAL_RESUME[1] and c["email"].section == "Top of resume"


def test_name_splitting_is_conservative() -> None:
    c = contact(parse(["ALEX RIVER STONE", "alex@example.com", "+44 20 7946 0000", "Leeds, United Kingdom", "x" * 60]))
    assert (c["first_name"].value, c["middle_name"].value, c["last_name"].value) == ("Alex", "River", "Stone")
    assert c["first_name"].status == "needs_review"
    assert c["phone"].value == "+44 20 7946 0000" and c["country"].value == "United Kingdom"
    c = contact(parse(["Maria de la Cruz", "Software Engineer", "maria@example.com" + " " * 3 + "x" * 40]))
    assert (c["first_name"].value, c["last_name"].value) == ("Maria", "de la Cruz") and "middle_name" not in c
    c = contact(parse(["Senior Software Engineer", "Curriculum Vitae", "someone@example.com " + "x" * 40]))
    assert "first_name" not in c  # a job title is never taken as a name


def test_professional_links_are_normalized_and_unsafe_ones_rejected() -> None:
    parsed = parse(["Jordan Sample", "linkedin.com/in/jordan-sample-demo | https://GitHub.com/jordan-sample-demo/",
                    "jordan-sample.dev | jordan.sample@example.com",
                    "PROJECTS", "Demo app: https://github.com/jordan-sample-demo/demo-app.", "x" * 40])
    links = {s.value["url"]: s for s in parsed.links}
    assert set(links) == {"https://linkedin.com/in/jordan-sample-demo", "https://github.com/jordan-sample-demo/",
                          "https://jordan-sample.dev", "https://github.com/jordan-sample-demo/demo-app"}
    assert links["https://linkedin.com/in/jordan-sample-demo"].value["kind"] == "linkedin"
    assert links["https://github.com/jordan-sample-demo/"].value["kind"] == "github"
    repo = links["https://github.com/jordan-sample-demo/demo-app"]
    assert (repo.value["kind"], repo.status, repo.section) == ("other", "needs_review", "Projects")
    assert links["https://jordan-sample.dev"].status == "needs_review"  # website or portfolio: the user decides
    for unsafe in ("javascript:alert(1)", "https://user:pw@example.com", "ftp://example.com/x", "https://exa mple.com",
                   "https://example.com/<script>", "data:text/html,hi", "https://-bad.example.com"):
        assert normalize_url(unsafe) is None, unsafe


def test_education_records() -> None:
    parsed = parse(["Jordan Sample", "EDUCATION",
                    "Example State University, Springfield, OR",
                    "Bachelor of Science in Computer Science, May 2018",
                    "GPA: 3.7",
                    "Sample Community College",
                    "A.S., Mathematics   2014",
                    "Fictional Institute of Technology",
                    "Master of Science in Data Science (expected Dec 2027)",
                    "Northwind Coding School"])
    e = [s.value for s in parsed.education]
    assert [(r["institution"], r["degree"], r["field_of_study"], r["end_year"], r["end_month"]) for r in e] == [
        ("Example State University", "Bachelor of Science", "Computer Science", 2018, 5),
        ("Sample Community College", "A.S.", "Mathematics", 2014, None),
        ("Fictional Institute of Technology", "Master of Science", "Data Science", 2027, 12),
        ("Northwind Coding School", None, None, None, None),
    ]
    assert e[0]["location"] == "Springfield, OR" and e[0]["notes"] == "GPA: 3.7" and e[0]["start_year"] is None
    assert any("expected" in n for n in parsed.education[2].notes)
    assert parsed.education[3].status == "needs_review"  # no degree: not silently treated as complete


@pytest.mark.parametrize(("text", "start", "end", "current"), [
    ("Jan 2020 - Present", (2020, 1), None, True),
    ("January 2020 – Current", (2020, 1), None, True),
    ("01/2019 – 12/2020", (2019, 1), (2020, 12), False),
    ("2017 to 2019", (2017, None), (2019, None), False),
    ("2018-2021", (2018, None), (2021, None), False),
    ("Sept. 2015 — Aug 2016", (2015, 9), (2016, 8), False),
    ("2019-03 - 2020-11", (2019, 3), (2020, 11), False),
])
def test_employment_date_formats(text: str, start: tuple, end: tuple | None, current: bool) -> None:
    d = find_dates(f"Engineer, Example Co. | {text}")
    assert d is not None and (d.start, d.end, d.current) == (start, end, current)


def test_numbers_are_not_mistaken_for_dates() -> None:
    assert find_dates("Cut costs by $2000 and served 2000+ users, 20% faster") is None


def test_employment_blocks_responsibilities_and_technologies() -> None:
    parsed = parse(FICTIONAL_RESUME)
    first, second = (s.value for s in parsed.experience)
    assert (first["title"], first["employer"], first["location"]) == ("Software Engineer", "Fictional Analytics Co.", "Portland, OR")
    assert (first["start_year"], first["start_month"], first["is_current"], first["end_year"]) == (2021, 3, True, None)
    assert first["description"] == ("- Moved nightly batch jobs to a task queue, cutting runtime by 40%\n"
                                    "- Added integration tests for billing exports")  # metrics kept exactly
    assert first["technologies"] == ["Python", "FastAPI", "PostgreSQL"]
    assert (second["title"], second["employer"], second["end_year"], second["end_month"]) == ("Junior Developer", "Sample Web Studio", 2021, 2)
    assert all(s.status == "found" for s in parsed.experience)


def test_wrapped_bullets_and_multiple_roles_at_one_employer() -> None:
    found, _ = parse_experience(section(
        "Fictional Analytics Co.",
        "Senior Engineer, Remote   2022 – Present",
        "• Led a migration that reduced",
        "monthly hosting costs by 30%",
        "Engineer   2020 – 2022",
        "• Wrote the first test suite",
    ))
    senior, engineer = found
    assert senior.value["description"] == "- Led a migration that reduced monthly hosting costs by 30%"
    assert senior.value["workplace_type"] == "remote" and senior.value["employer"] == "Fictional Analytics Co."
    assert engineer.value["employer"] == "Fictional Analytics Co." and engineer.status == "needs_review"


def test_ambiguous_employment_is_flagged_or_kept_as_text() -> None:
    found, leftovers = parse_experience(section("Worked on many interesting things over the years.", "• Did stuff"))
    assert found == [] and "Worked on many" in leftovers[0]
    found, _ = parse_experience(section("Blue Harbor   Night Owl   2019 – 2020", "• Did stuff"))
    assert found[0].status == "needs_review" and any("swapped" in n for n in found[0].notes)


def test_skills_whole_words_and_explicit_levels_only() -> None:
    parsed = parse(["Jordan Sample", "SKILLS",
                    "Languages: Java, JavaScript, Go, C++, C#, SQL",
                    "Databases: PostgreSQL, MySQL",
                    "Python (Expert), Docker (3 years), React Native, Quuxworks",
                    "Expert: Terraform",
                    "Familiar: Rust",
                    "Messaging: Kafka",
                    "EXPERIENCE", "Engineer, Example Co.   2020 – 2021", "• Used Kubernetes and go-to-market data in Excel"])
    skills = {s.value["name"]: s for s in parsed.skills}
    assert {"Java", "JavaScript", "Go", "C++", "C#", "SQL", "PostgreSQL", "MySQL", "Python", "Docker", "React Native",
            "Quuxworks", "Terraform", "Rust", "Kafka", "Kubernetes"} == set(skills)
    assert "React" not in skills and "Excel" not in skills  # no substring or plain-word matches
    assert skills["Python"].value["proficiency"] == "expert" and skills["Docker"].value["years_experience"] == 3
    assert skills["Terraform"].value["proficiency"] == "expert" and skills["Terraform"].status == "found"
    rust = skills["Rust"]  # "Familiar" isn't one of the profile's levels: mapped, and flagged for review
    assert rust.value["proficiency"] == "beginner" and rust.status == "needs_review" and "Familiar" in rust.notes[0]
    assert all(skills[n].value["proficiency"] is None and skills[n].value["years_experience"] is None
               for n in ("Java", "SQL", "PostgreSQL", "React Native"))
    assert skills["Quuxworks"].status == "needs_review" and skills["Kubernetes"].status == "needs_review"
    assert skills["Kafka"].status == "found" and skills["Kafka"].value["category"] == "Data and Analytics"  # shared vocabulary
    assert skills["Java"].value["category"] == "Programming Languages" and skills["MySQL"].value["category"] == "Databases"


def test_unrecognized_text_and_missing_sections_are_reported() -> None:
    parsed = parse(["Jordan Sample", "jordan.sample@example.com", "A paragraph about me that is fairly long.",
                    "AWARDS", "Fictional Hackathon winner"])
    assert ("Awards", "Fictional Hackathon winner") in parsed.unrecognized
    assert any("A paragraph about me" in text for _, text in parsed.unrecognized)
    assert any("No Experience, Education or Skills" in w for w in parsed.warnings)


# --- API: preview ---

def upload(client: TestClient, data: bytes) -> Any:
    return client.post(PREVIEW, content=data, headers={"Content-Type": "application/octet-stream"})


def profile_rows(db_session: Session) -> int:
    return sum(db_session.scalar(select(func.count()).select_from(text(t))) or 0 for t in
               ("applicant_profiles", "applicant_links", "applicant_education", "applicant_experience", "applicant_skills"))


def test_preview_returns_suggestions_and_changes_nothing(client: TestClient, db_session: Session) -> None:
    before = profile_rows(db_session)
    r = upload(client, resume_docx())
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["parser"] == "rules-v1" and p["file"]["kind"] == "docx" and p["file"]["size_bytes"] > 0
    assert "Fictional Analytics Co." in p["text"]
    first = {c["field"]: c for c in p["contact"]}["first_name"]
    assert first == {"field": "first_name", "value": "Jordan", "evidence": "Jordan Q. Sample", "section": "Top of resume",
                     "status": "found", "notes": [], "existing": None, "same": False}
    exp = p["experience"][0]
    assert exp["key"] == "experience-0" and exp["match"] is None and exp["evidence"].startswith("Software Engineer")
    assert profile_rows(db_session) == before == 0
    assert client.get("/api/applicant-profile").json()["updated_at"] is None


def test_preview_rejects_large_and_bad_files(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RESUME_MAX_BYTES", "1000")
    r = upload(client, b"%PDF-" + b"0" * 2000)
    assert r.status_code == 413 and "larger than" in r.json()["detail"]
    monkeypatch.delenv("RESUME_MAX_BYTES")
    r = upload(client, b"Jordan Sample's plain text resume")
    assert r.status_code == 422 and r.json()["detail"] == "Unsupported file. Upload a PDF or DOCX resume."


def test_preview_compares_with_the_saved_profile(client: TestClient) -> None:
    client.patch("/api/applicant-profile", json={"first_name": "Jordan", "email": "old.address@example.com", "phone": "555-010-0199"})
    saved = client.post("/api/applicant-profile/experience", json={
        "employer": "Fictional Analytics, Inc", "title": "software engineer", "start_year": 2021, "start_month": 3,
        "is_current": True}).json()
    client.post("/api/applicant-profile/experience", json={"employer": "Sample Web Studio", "title": "Designer", "start_year": 2015})
    client.post("/api/applicant-profile/skills", json={"name": "python", "category": "Programming Languages"})
    p = upload(client, make_pdf([FICTIONAL_RESUME])).json()
    c = {x["field"]: x for x in p["contact"]}
    assert (c["first_name"]["existing"], c["first_name"]["same"]) == ("Jordan", True)
    assert (c["email"]["existing"], c["email"]["same"]) == ("old.address@example.com", False)
    assert c["phone"]["same"] is True  # same digits, different formatting
    first, second = p["experience"]
    assert first["match"]["id"] == saved["id"] and first["match"]["identical"] is False  # resume adds location, bullets
    assert second["match"] is None  # same employer name alone is not a match
    python = next(s for s in p["skills"] if s["record"]["name"] == "Python")
    assert python["match"]["identical"] is True


# --- API: confirmed import ---

def body(**kw: Any) -> dict[str, Any]:
    return {"idempotency_key": str(uuid.uuid4()), **kw}


def add(record: dict[str, Any]) -> dict[str, Any]:
    return {"action": "add", "record": record}


EXPERIENCE = {"employer": "Fictional Analytics Co.", "title": "Software Engineer", "start_year": 2021, "start_month": 3,
              "is_current": True, "description": "- Shipped things", "technologies": ["Python"]}


def test_confirmed_import_applies_only_the_selection(client: TestClient) -> None:
    client.patch("/api/applicant-profile", json={"email": "keep.me@example.com", "work_authorized_us": True})
    r = client.post(IMPORT, json=body(
        contact={"first_name": "Jordan", "last_name": "Sample", "city": "Springfield"},
        links=[add({"kind": "github", "url": "https://github.com/jordan-sample-demo"})],
        education=[add({"institution": "Example State University", "degree": "Bachelor of Science", "end_year": 2018})],
        experience=[add(EXPERIENCE)],
        skills=[add({"name": "Python", "category": "Programming Languages"}), add({"name": "Docker", "category": "DevOps"})],
    ))
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["contact_fields"] == ["city", "first_name", "last_name"] and res["replayed"] is False
    assert res["added"] == {"links": 1, "education": 1, "experience": 1, "skills": 2}
    prof = client.get("/api/applicant-profile").json()
    assert (prof["first_name"], prof["email"], prof["work_authorized_us"]) == ("Jordan", "keep.me@example.com", True)
    assert prof["requires_sponsorship"] is None and prof["phone"] is None
    assert prof["experience"][0]["description"] == "- Shipped things"
    assert res["profile"]["completeness"]["completed"] == prof["completeness"]["completed"] == 5


@pytest.mark.parametrize("extra", [
    {"contact": {"work_authorized_us": "yes"}},
    {"contact": {"desired_compensation": "lots"}},
    {"links": [{"action": "update", "record": {"kind": "github", "url": "https://github.com/x"}}]},
    {"links": [add({"kind": "github", "url": "javascript:alert(1)"})]},
    {"experience": [add({**EXPERIENCE, "end_year": 2020})]},
    {"experience": [{"action": "add", "record": EXPERIENCE, "profile_id": 2}]},
])
def test_invalid_imports_are_rejected_without_changes(client: TestClient, db_session: Session, extra: dict) -> None:
    r = client.post(IMPORT, json=body(**{"contact": {"first_name": "Jordan"}, "skills": [add({"name": "Go", "category": "x"})],
                                         **extra}))
    assert r.status_code == 422, r.text
    assert "alert" not in r.text and "lots" not in r.text  # submitted values are never echoed
    assert profile_rows(db_session) == 0


def test_empty_contact_value_never_clears_a_saved_field(client: TestClient) -> None:
    client.patch("/api/applicant-profile", json={"phone": "555-010-0199"})
    r = client.post(IMPORT, json=body(contact={"phone": "  ", "city": "Springfield"}))
    assert r.status_code == 200 and r.json()["contact_fields"] == ["city"]
    assert client.get("/api/applicant-profile").json()["phone"] == "555-010-0199"


def test_failed_import_rolls_back_everything(client: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"n": 0}
    real = importer.duplicate_key

    def fail_on_skills(collection: str, r: Any) -> Any:
        if collection == "skills" and isinstance(r, dict):
            calls["n"] += 1
            raise RuntimeError("simulated failure")
        return real(collection, r)

    monkeypatch.setattr(importer, "duplicate_key", fail_on_skills)
    payload = body(contact={"first_name": "Jordan"}, experience=[add(EXPERIENCE)],
                   skills=[add({"name": "Python", "category": "Programming Languages"})])
    with pytest.raises(RuntimeError):
        client.post(IMPORT, json=payload)
    assert calls["n"] == 1 and profile_rows(db_session) == 0
    assert db_session.get(ApplicantProfileImport, uuid.UUID(payload["idempotency_key"])) is None
    monkeypatch.setattr(importer, "duplicate_key", real)
    assert client.post(IMPORT, json=payload).json()["added"]["skills"] == 1  # the same key works once it succeeds


def test_duplicates_are_skipped_or_refused(client: TestClient, db_session: Session) -> None:
    client.post("/api/applicant-profile/skills", json={"name": "Python", "category": "Languages"})
    client.post("/api/applicant-profile/links", json={"kind": "linkedin", "url": "https://www.linkedin.com/in/jordan-sample-demo/"})
    r = client.post(IMPORT, json=body(
        experience=[add(EXPERIENCE), add({**EXPERIENCE, "employer": "fictional analytics co", "description": "other"})],
        skills=[add({"name": "PYTHON", "category": "Programming Languages"})],
        links=[add({"kind": "linkedin", "url": "https://linkedin.com/in/jordan-sample-demo"})],
    )).json()
    assert r["added"] == {"links": 0, "education": 0, "experience": 1, "skills": 0}
    assert r["skipped_duplicates"] == {"links": 1, "education": 0, "experience": 1, "skills": 1}
    r = client.post(IMPORT, json=body(contact={"first_name": "Jordan"},
                                      links=[add({"kind": "linkedin", "url": "https://linkedin.com/in/someone-else"})]))
    assert r.status_code == 409 and "Update existing" in r.json()["detail"]
    assert client.get("/api/applicant-profile").json()["first_name"] is None  # nothing from the refused import


def test_update_existing_merges_and_never_deletes(client: TestClient, db_session: Session) -> None:
    saved = client.post("/api/applicant-profile/experience", json={
        "employer": "Fictional Analytics Co.", "title": "Engineer", "start_year": 2019, "end_year": 2020,
        "location": "Portland, OR", "description": "Hand-written notes"}).json()
    other = client.post("/api/applicant-profile/education", json={"institution": "Example State University"}).json()
    r = client.post(IMPORT, json=body(experience=[{"action": "update", "target_id": saved["id"], "record": {
        "employer": "Fictional Analytics Co.", "title": "Software Engineer", "start_year": 2021, "is_current": True}}]))
    assert r.status_code == 200 and r.json()["updated"]["experience"] == 1
    row = client.get("/api/applicant-profile").json()["experience"][0]
    assert (row["title"], row["location"], row["description"]) == ("Software Engineer", "Portland, OR", "- Hand-written notes")
    assert (row["start_year"], row["end_year"], row["is_current"]) == (2021, None, True)  # dates move as a unit
    assert len(client.get("/api/applicant-profile").json()["education"]) == 1
    r = client.post(IMPORT, json=body(experience=[{"action": "update", "target_id": other["id"], "record": EXPERIENCE}]))
    assert r.status_code == 409  # an id from another collection (or anything not in the profile) is refused


def test_retries_with_the_same_key_are_idempotent(client: TestClient, db_session: Session) -> None:
    payload = body(contact={"first_name": "Jordan"}, experience=[add(EXPERIENCE)])
    first = client.post(IMPORT, json=payload).json()
    second = client.post(IMPORT, json=payload).json()
    assert second["replayed"] is True and second["added"] == first["added"] == {"links": 0, "education": 0, "experience": 1, "skills": 0}
    assert db_session.scalar(select(func.count()).select_from(ApplicantExperience)) == 1
    changed = {**payload, "contact": {"first_name": "Someone"}}
    assert client.post(IMPORT, json=changed).status_code == 409


def test_import_never_touches_jobs_or_applications(client: TestClient, db_session: Session) -> None:
    job = client.post("/api/jobs", json={"company": "Example Co", "title": "Engineer"}).json()
    client.post("/api/applications", json={"job_id": job["id"], "status": "applied", "applied_date": "2026-11-01"})
    before = [(a.id, a.status, a.updated_at) for a in db_session.scalars(select(Application))]
    jobs_before = db_session.scalar(select(func.count()).select_from(Job))
    client.post(IMPORT, json=body(experience=[add(EXPERIENCE)], skills=[add({"name": "Python", "category": "x"})]))
    db_session.expire_all()
    assert [(a.id, a.status, a.updated_at) for a in db_session.scalars(select(Application))] == before
    assert db_session.scalar(select(func.count()).select_from(Job)) == jobs_before
    assert db_session.scalar(select(func.count()).select_from(ApplicantSkill)) == 1
