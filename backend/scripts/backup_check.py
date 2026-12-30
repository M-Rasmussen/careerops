"""Backup/restore verification helper (run by scripts/verify_backup.sh; synthetic data only). Also proves that Gmail
data stays out of backups: synthetic gmail_* rows are seeded, and the restored copy must have the tables, empty.

    python -m scripts.backup_check seed <db>     # migrate an EMPTY scratch database, fill it, print its manifest (JSON)
    python -m scripts.backup_check verify <db>   # compare <db> with the manifest on stdin, then use the documents

Only databases named careerops_backupcheck_* are accepted, so this can never touch development or test data.
The manifest holds metadata and SHA-256 hashes only (never file bytes)."""

import hashlib
import json
import sys
from collections.abc import Iterator
from typing import Any
from urllib.parse import quote

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.db import get_db, get_session_factory
from app.db_guard import require_scratch
from app.main import app
from tests.resume_fixtures import FICTIONAL_RESUME, make_docx, make_pdf, para, resume_docx

PREFIX = "careerops_backupcheck_"
HEADERS = {"X-CareerOps-Request": "1"}
RESUME_V1 = make_pdf([FICTIONAL_RESUME])
RESUME_V2 = resume_docx()
LETTER = make_docx(para("A fictional cover letter for a fictional employer, used only to verify backups."))


def _engine(db: str) -> Engine:
    if not db.startswith(PREFIX) or not db.replace("_", "").isalnum():
        sys.exit(f"Refusing database {db!r}: only {PREFIX}* scratch databases are allowed.")
    engine = create_engine(get_settings().database_url(db), connect_args={"options": "-c timezone=UTC"})
    with engine.connect() as conn:
        require_scratch(conn, db)
    return engine


def _client(engine: Engine) -> TestClient:
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    def db() -> Iterator[Session]:
        with factory() as session:
            yield session

    app.dependency_overrides[get_db] = db
    app.dependency_overrides[get_session_factory] = lambda: factory
    return TestClient(app, base_url="http://localhost", headers=HEADERS)


def _ok(response: Any, code: int = 200) -> Any:
    if response.status_code != code:
        sys.exit(f"Unexpected HTTP {response.status_code} (wanted {code}) for {response.request.method} {response.request.url.path}")
    return response.json() if response.content else None


def _upload(c: TestClient, data: bytes, kind: str, title: str, filename: str) -> dict[str, Any]:
    return _ok(c.post("/api/documents", params={"kind": kind}, content=data, headers={
        "Content-Type": "application/octet-stream", "X-Document-Title": quote(title), "X-Document-Filename": quote(filename)}), 201)


def _draft(c: TestClient, company: str) -> str:
    job = _ok(c.post("/api/jobs", json={"company": company, "title": "Backend Engineer"}), 201)
    return _ok(c.post(f"/api/jobs/{job['id']}/application-draft"), 201)["application"]["id"]


def seed(c: TestClient) -> None:
    _ok(c.patch("/api/applicant-profile", json={"first_name": "Jordan", "last_name": "Sample"}))
    master = _upload(c, RESUME_V1, "resume", "Master resume", "Resume.pdf")
    _ok(c.post(f"/api/documents/{master['id']}/versions", content=RESUME_V2, headers={
        "Content-Type": "application/octet-stream", "X-Document-Filename": "Resume.docx"}), 201)  # version 2 (DOCX)
    _ok(c.patch(f"/api/documents/{master['id']}", json={"is_master": True}))
    _upload(c, RESUME_V1, "resume", "Same bytes, another document", "Resume-copy.pdf")  # deduplicated with v1
    letter = _upload(c, LETTER, "cover_letter", "Cover letter", "Letter.docx")
    master = _ok(c.get(f"/api/documents/{master['id']}"))
    v2, v1 = master["versions"]

    preparing = _draft(c, "Fictional Preparing Co")
    own = _ok(c.post(f"/api/applications/{preparing}/documents", json={"source_version_id": v1["id"]}), 201)  # a copy
    _ok(c.put(f"/api/applications/{preparing}/documents/selection/resume", json={"version_id": own["versions"][0]["id"]}))
    _ok(c.put(f"/api/applications/{preparing}/documents/selection/cover_letter", json={"version_id": letter["latest_version"]["id"]}))

    submitted = _draft(c, "Fictional Submitted Co")
    _ok(c.put(f"/api/applications/{submitted}/documents/selection/resume", json={"version_id": v2["id"]}))
    job_id = _ok(c.get(f"/api/applications/{submitted}"))["job_id"]
    _ok(c.post("/api/applications", json={"job_id": job_id, "applied_date": "2026-11-20", "submission_confirmed": True}), 201)


GMAIL_TABLES = ("gmail_sync_state", "gmail_threads", "gmail_messages", "gmail_skipped", "gmail_thread_links")


def seed_gmail(engine: Engine) -> None:
    """Synthetic Gmail rows (opaque bytes, no real content): they must not survive a backup."""
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO gmail_sync_state (id, enabled, history_id) VALUES (1, true, '12345')"))
        thread = conn.execute(text("INSERT INTO gmail_threads (id, gmail_thread_id, first_message_at, last_message_at, "
                                   "message_count) VALUES (gen_random_uuid(), 't-synthetic', now(), now(), 1) "
                                   "RETURNING id")).scalar()
        conn.execute(text("INSERT INTO gmail_messages (id, gmail_id, thread_id, internal_date, direction, relevance, "
                          "content) VALUES (gen_random_uuid(), 'm-synthetic', :t, now(), 'incoming', 'content', "
                          "'\\x00'::bytea)"), {"t": thread})
        conn.execute(text("INSERT INTO gmail_skipped (gmail_id, reason) VALUES ('s-synthetic', 'unrelated')"))
        conn.execute(text("INSERT INTO gmail_thread_links (id, thread_id, job_id, status, source) SELECT gen_random_uuid(), "
                          ":t, id, 'linked', 'manual' FROM jobs LIMIT 1"), {"t": thread})


def gmail_rows(engine: Engine) -> list[list[Any]]:
    with engine.connect() as conn:
        return [[t, conn.execute(text(f"SELECT count(*) FROM {t}")).scalar()] for t in GMAIL_TABLES]


def manifest(engine: Engine, c: TestClient) -> dict[str, Any]:
    def rows(sql: str) -> list[list[Any]]:
        with engine.connect() as conn:
            return [[v if isinstance(v, (int, bool, type(None))) else str(v) for v in r] for r in conn.execute(text(sql))]

    out = {
        "alembic": rows("SELECT version_num FROM alembic_version"),
        # The bytes' hash is recomputed from the stored content, not just read from the sha256 column.
        "files": rows("SELECT sha256, encode(sha256(content), 'hex'), size_bytes, octet_length(content), media_type, created_at "
                      "FROM document_files ORDER BY sha256"),
        "documents": rows("SELECT id, kind, title, application_id, is_master, created_at, updated_at FROM documents ORDER BY id"),
        "versions": rows("SELECT id, document_id, version_no, file_sha256, original_filename, page_count, source, "
                         "copied_from_version_id, notes, created_at FROM document_versions ORDER BY id"),
        "selections": rows("SELECT application_id, kind, document_id, version_id, selected_at "
                           "FROM application_document_selections ORDER BY application_id, kind"),
        "applications": rows("SELECT id, job_id, status, applied_date FROM applications ORDER BY id"),
        # Full definitions for keys and foreign keys (incl. ON DELETE). CHECK expressions are re-printed differently by
        # PostgreSQL after a restore (same meaning), so those compare by name here and are exercised in use_restored.
        "constraints": rows("SELECT conrelid::regclass::text AS t, conname, contype, "
                            "CASE WHEN contype = 'c' THEN '' ELSE pg_get_constraintdef(oid) END FROM pg_constraint "
                            "WHERE conrelid::regclass::text IN ('documents', 'document_versions', 'document_files', "
                            "'application_document_selections') ORDER BY t, conname"),
        "triggers": rows("SELECT tgrelid::regclass::text AS t, tgname, tgenabled FROM pg_trigger WHERE NOT tgisinternal "
                         "ORDER BY t, tgname"),
    }
    # What a user downloads: every version through the API, hashed.
    out["downloads"] = sorted([v[0], hashlib.sha256(c.get(f"/api/documents/versions/{v[0]}/content").content).hexdigest()]
                              for v in out["versions"])
    return out


def use_restored(engine: Engine, c: TestClient, m: dict[str, Any]) -> list[str]:
    """The restored library still works and its protections still hold. Returns failures (empty = all good)."""
    failures: list[str] = []

    def expect(label: str, response: Any, code: int) -> None:
        if response.status_code != code:
            failures.append(f"{label}: HTTP {response.status_code}, expected {code}")

    master = next(d for d in m["documents"] if d[4] is True)
    submitted_app = next(a[0] for a in m["applications"] if a[2] == "applied")
    preparing_app = next(a[0] for a in m["applications"] if a[2] == "preparing")
    submitted_version = next(s[3] for s in m["selections"] if s[0] == submitted_app)
    own_doc = next(d[0] for d in m["documents"] if d[3] == preparing_app)

    expect("list library", c.get("/api/documents"), 200)
    expect("add a version to the master", c.post(f"/api/documents/{master[0]}/versions", content=make_pdf([[*FICTIONAL_RESUME, "Restored v3"]]),
                                                  headers={"Content-Type": "application/octet-stream"}), 201)
    expect("rename the application's copy", c.patch(f"/api/documents/{own_doc}", json={"title": "Tailored"}), 200)
    expect("delete the selected version", c.delete(f"/api/documents/versions/{submitted_version}"), 409)
    expect("delete the master", c.delete(f"/api/documents/{master[0]}"), 409)
    expect("change a submitted selection", c.delete(f"/api/applications/{submitted_app}/documents/selection/resume"), 409)
    expect("delete the submitted application", c.delete(f"/api/applications/{submitted_app}?documents=delete"), 409)
    # The database rules themselves (restored constraints and triggers), each attempt rolled back.
    attempts = {
        "ownership trigger (selecting another application's document)":
            ("UPDATE application_document_selections SET document_id = :d, version_id = (SELECT id FROM document_versions "
             "WHERE document_id = :d LIMIT 1) WHERE application_id = :a AND kind = 'resume'", {"d": own_doc, "a": submitted_app}),
        "version immutability trigger": ("UPDATE document_versions SET version_no = 99 WHERE id = :v", {"v": submitted_version}),
        "kind CHECK": ("UPDATE documents SET kind = 'photo' WHERE id = :d", {"d": own_doc}),
        "master-in-library CHECK": ("UPDATE documents SET is_master = true WHERE id = :d", {"d": own_doc}),
        "file hash CHECK": ("UPDATE document_files SET content = 'x'::bytea, size_bytes = 1 WHERE sha256 = "
                            "(SELECT file_sha256 FROM document_versions WHERE id = :v)", {"v": submitted_version}),
        "selected-version foreign key": ("DELETE FROM document_versions WHERE id = :v", {"v": submitted_version}),
    }
    with Session(engine) as session:
        for label, (sql, params) in attempts.items():
            try:
                with session.begin_nested():
                    session.execute(text(sql), params)
                failures.append(f"{label}: the change was accepted")
            except Exception:  # noqa: BLE001 - refused by the database, as it should be
                pass
        session.rollback()
    return failures


def main() -> None:
    mode, db = sys.argv[1], sys.argv[2]
    engine = _engine(db)
    c = _client(engine)
    if mode == "seed":
        with engine.connect() as conn:
            if conn.execute(text("SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")).scalar():
                sys.exit(f"Refusing to seed {db}: it isn't empty.")
        cfg = Config("alembic.ini")
        cfg.attributes["database_name"] = db
        command.upgrade(cfg, "head")
        seed(c)
        seed_gmail(engine)
        if any(n == 0 for _, n in gmail_rows(engine)):
            sys.exit("Seeding Gmail rows failed.")
        print(json.dumps({**manifest(engine, c), "gmail": [[t, 0] for t in GMAIL_TABLES]}))  # expected after restore
    elif mode == "verify":
        expected = json.load(sys.stdin)
        actual = {**manifest(engine, c), "gmail": gmail_rows(engine)}  # tables present (else this fails), rows absent
        differences = [k for k in expected if expected[k] != actual.get(k)]
        if differences:  # synthetic data only, so the differing rows can be shown
            for k in differences:
                before, after = {json.dumps(r) for r in expected[k]}, {json.dumps(r) for r in actual.get(k, [])}
                print(f"{k}: only before restore {sorted(before - after)[:5]}; only after {sorted(after - before)[:5]}",
                      file=sys.stderr)
            sys.exit(f"RESTORE MISMATCH in: {', '.join(differences)}")
        print(f"Restored data identical: {len(actual['documents'])} documents, {len(actual['versions'])} versions, "
              f"{len(actual['files'])} unique files (bytes re-hashed), {len(actual['selections'])} selections, "
              f"{len(actual['downloads'])} downloads byte-identical, {len(actual['constraints'])} constraints, "
              f"{len(actual['triggers'])} triggers. Gmail tables restored empty (data excluded from backups).")
        failures = use_restored(engine, c, actual)
        if failures:
            sys.exit("RESTORED DATABASE MISBEHAVES: " + "; ".join(failures))
        print("Restored library works: new version and rename succeed; protections hold (selected version, master, "
              "submitted application and its selection) and the database still refuses ownership, immutability, CHECK "
              "and foreign-key violations.")
    else:
        sys.exit(__doc__)
    engine.dispose()


if __name__ == "__main__":
    main()
