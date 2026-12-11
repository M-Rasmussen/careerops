"""Stage 2D.4E: provenance of generated résumé documents keeps an approval-content fingerprint and copied approval
metadata, insert-only, surviving the approval's deletion. Fictional data, the test database (and, for the migration
test, a scratch database) only; no model calls."""

import hashlib
import json
import os
import uuid
from datetime import datetime, timezone
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete, func, select, text, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import ApplicationDocumentSelection, DocumentDraftApproval, DocumentVersion, RenderedDocumentVersion
from app.services import document_drafts as service
from app.services import documents, resume_documents
from tests.test_document_drafts import _parallel, generated, model, reply, url  # noqa: F401
from tests.test_document_drafts import app_id  # noqa: F401 (fixture)
from tests.test_draft_approvals import approve
from tests.test_resume_documents import LIMIT, _approved, _drop, counts, download, make
from tests.test_applicant_info import ok


@pytest.fixture(autouse=True)
def _v4_drafts(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests cover v4 drafts (the generation default until Stage 2D.5G) with v4-shaped scripted output."""
    monkeypatch.setattr(service, "PROMPT_VERSION", "resume-draft-v4")


ONE_JOB_GOOD = {
    "summary": [], "experience": [{"ref": "X1", "bullets": [{"text": "Maintained Python APIs", "facts": ["X1.1"]}]}],
    "projects": [], "skills": ["Python"], "education": ["E1"], "omitted": [], "gaps": [],
}  # the second job left out: a warning, acknowledged at approval


def spec_fingerprint(resume: dict, contact: dict) -> str:
    """The documented "approval-content-v1" rules, written out independently of the implementation."""
    body = {"contact": contact, "format": "approval-content-v1", "resume": resume}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def test_provenance_copies_the_fingerprint_and_metadata_of_the_frozen_approval(
        client: TestClient, db_session: Session, app_id: str, model: Any) -> None:  # noqa: F811
    draft = generated(client, app_id, reply(ONE_JOB_GOOD), model=model)
    approval = ok(approve(client, app_id, draft, ack=True), 201)
    provider = model()  # any model call from here on would show up here
    made = make(client, app_id, draft, approval)
    row = db_session.get(RenderedDocumentVersion, uuid.UUID(made["version_id"]))
    stored = db_session.get(DocumentDraftApproval, uuid.UUID(approval["id"]))
    assert row.approval_sha256 == spec_fingerprint(stored.resume, stored.contact)
    assert row.approval_sha256 == resume_documents.approval_fingerprint(stored.resume, stored.contact)
    assert row.fingerprint_version == "approval-content-v1"
    assert (row.model_id, row.prompt_version, row.approved_at, row.warnings_acknowledged) == (
        draft["model_id"], draft["prompt_version"], stored.approved_at, True)
    assert (str(row.approval_id), str(row.draft_id), row.draft_version, row.renderer_version) == (
        approval["id"], draft["id"], 1, "resume-render-v1")
    # The file checksum is the stored bytes' hash, a different thing from the approval-content fingerprint.
    data = download(client, made["version_id"])
    assert made["document"]["latest_version"]["sha256"] == hashlib.sha256(data).hexdigest() != row.approval_sha256
    assert provider.calls == [] and db_session.scalar(select(func.count()).select_from(ApplicationDocumentSelection)) == 0


def test_the_fingerprint_changes_with_any_approved_content_and_only_with_it() -> None:
    resume, contact = {"summary": [{"text": "Builds APIs", "facts": ["X1.1"]}]}, {"first_name": "Morgan", "links": []}
    base = resume_documents.approval_fingerprint(resume, contact)
    assert base == resume_documents.approval_fingerprint(json.loads(json.dumps(resume)), dict(reversed(contact.items())))
    assert base != resume_documents.approval_fingerprint({"summary": [{"text": "Builds APIs.", "facts": ["X1.1"]}]}, contact)
    assert base != resume_documents.approval_fingerprint(resume, {**contact, "first_name": "Morgen"})
    assert resume_documents.approval_fingerprint({"s": "Zürich “x” —"}, {}) == spec_fingerprint({"s": "Zürich “x” —"}, {})


def test_provenance_survives_the_approval_and_can_only_go_with_its_version(engine: Engine) -> None:
    f, draft_id, approval_id = _approved(engine)
    with Session(engine, expire_on_commit=False) as s:
        made = resume_documents.create_from_approval(s, f["app"], draft_id, approval_id, "pdf", LIMIT)
        before = s.get(RenderedDocumentVersion, made.version_id)
        frozen = (before.approval_sha256, before.model_id, before.prompt_version, before.approved_at,
                  before.warnings_acknowledged, before.fingerprint_version)
    with Session(engine) as s:
        for change in (update(RenderedDocumentVersion).values(model_id="other/model"),
                       delete(RenderedDocumentVersion)):
            with pytest.raises(DBAPIError, match="provenance is"):
                with s.begin_nested():
                    s.execute(change.where(RenderedDocumentVersion.version_id == made.version_id))
    with Session(engine) as s:
        documents.release_application_documents(s, f["app"], "keep")  # the supported "keep its documents" path
        s.commit()
    from tests.test_document_drafts import _cleanup
    _cleanup(engine, f)  # the application, its draft and approval are deleted
    with Session(engine) as s:
        try:
            assert s.get(DocumentDraftApproval, approval_id) is None
            row = s.get(RenderedDocumentVersion, made.version_id)
            assert (row.approval_sha256, row.model_id, row.prompt_version, row.approved_at, row.warnings_acknowledged,
                    row.fingerprint_version) == frozen
            assert row.approval_id == approval_id and row.application_id == f["app"]
        finally:
            documents.delete_document(s, made.document.id)  # deleting the document takes its provenance with it
    with Session(engine) as s:
        assert s.get(RenderedDocumentVersion, made.version_id) is None


def test_concurrent_requests_store_one_complete_provenance_row(engine: Engine) -> None:
    f, draft_id, approval_id = _approved(engine)

    def act(i: int) -> Any:
        with Session(engine, expire_on_commit=False) as s:
            return resume_documents.create_from_approval(s, f["app"], draft_id, approval_id, "docx", LIMIT)
    try:
        results = _parallel(4, act)
        assert sum(r.created for r in results) == 1 and len({r.version_id for r in results}) == 1
        with Session(engine) as s:
            rows = list(s.scalars(select(RenderedDocumentVersion).where(RenderedDocumentVersion.approval_id == approval_id)))
            approval = s.get(DocumentDraftApproval, approval_id)
            assert len(rows) == 1
            assert rows[0].approval_sha256 == resume_documents.approval_fingerprint(approval.resume, approval.contact)
    finally:
        _drop(engine, f)


def test_an_invalid_fingerprint_rolls_the_whole_document_back(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    f, draft_id, approval_id = _approved(engine)
    monkeypatch.setattr(resume_documents, "approval_fingerprint", lambda *_: "not-a-sha256")  # refused by the CHECK
    try:
        with Session(engine) as s:
            before = counts(s)
            with pytest.raises(DBAPIError):
                resume_documents.create_from_approval(s, f["app"], draft_id, approval_id, "pdf", LIMIT)
        with Session(engine) as s:
            assert counts(s) == before  # no file, document, version or provenance row; no quota used
    finally:
        _drop(engine, f)


# --- Migration 0023 on a scratch database: backfill from existing approvals only ---


def test_migration_backfills_only_from_approvals_that_still_exist() -> None:
    db = f"careerops_bench_pytest_mig_{os.getpid()}"
    admin = create_engine(get_settings().database_url("postgres"), isolation_level="AUTOCOMMIT")
    cfg = Config("alembic.ini")
    cfg.attributes["database_name"] = db
    try:
        with admin.connect() as conn:
            conn.execute(text(f'CREATE DATABASE "{db}"'))
        command.upgrade(cfg, "0022")
        scratch = create_engine(get_settings().database_url(db))
        ids = {k: uuid.uuid4() for k in ("job", "app", "draft", "approval", "doc", "v1", "v2", "gone")}
        resume, contact = {"summary": [{"text": "Fictional"}]}, {"first_name": "Morgan", "links": []}
        approved_at = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
        with scratch.begin() as conn:
            conn.execute(text("INSERT INTO jobs (id, company, title, created_at, updated_at) VALUES (:id, 'Fictional Co', 'Engineer', now(), now())"), {"id": ids["job"]})
            conn.execute(text("INSERT INTO applications (id, job_id, status, preparation_started_at, created_at, updated_at) VALUES (:id, :job, 'preparing', now(), now(), now())"),
                         {"id": ids["app"], "job": ids["job"]})
            conn.execute(text("INSERT INTO document_drafts (id, application_id, kind, status, version, model_id, prompt_version, idempotency_key, snapshot_version, job_description_sha256, evidence, error_type) "
                              "VALUES (:id, :app, 'resume', 'failed', 1, 'openrouter:anthropic/claude-haiku-5.5', 'resume-draft-v4', :key, 1, :sha, '{}', 'x')"),
                         {"id": ids["draft"], "app": ids["app"], "key": uuid.uuid4(), "sha": "0" * 64})
            conn.execute(text("INSERT INTO document_draft_approvals (id, application_id, draft_id, draft_version, model_id, prompt_version, snapshot_version, applicant_info_version, content, evidence, resume, contact, report, warnings_acknowledged, approved_at) "
                              "VALUES (:id, :app, :draft, 1, 'openrouter:anthropic/claude-haiku-5.5', 'resume-draft-v4', 1, 1, '{}', '{}', CAST(:resume AS jsonb), CAST(:contact AS jsonb), '{\"issues\": []}', true, :at)"),
                         {"id": ids["approval"], "app": ids["app"], "draft": ids["draft"], "resume": json.dumps(resume),
                          "contact": json.dumps(contact), "at": approved_at})
            data = b"fictional bytes"
            sha = hashlib.sha256(data).hexdigest()
            conn.execute(text("INSERT INTO document_files (sha256, content, size_bytes, media_type) VALUES (:sha, :data, :n, 'application/pdf')"),
                         {"sha": sha, "data": data, "n": len(data)})
            conn.execute(text("INSERT INTO documents (id, kind, title, is_master) VALUES (:id, 'resume', 'Generated resume', false)"), {"id": ids["doc"]})
            for v, no, approval in (("v1", 1, ids["approval"]), ("v2", 2, ids["gone"])):
                conn.execute(text("INSERT INTO document_versions (id, document_id, version_no, file_sha256, source) VALUES (:id, :doc, :no, :sha, 'generated')"),
                             {"id": ids[v], "doc": ids["doc"], "no": no, "sha": sha})
                conn.execute(text("INSERT INTO rendered_document_versions (version_id, approval_id, application_id, draft_id, draft_version, format, renderer_version) "
                                  "VALUES (:v, :approval, :app, :draft, 1, 'pdf', 'resume-render-v1')"),
                             {"v": ids[v], "approval": approval, "app": ids["app"], "draft": ids["draft"]})
        command.upgrade(cfg, "head")
        with Session(scratch) as s:
            kept = s.get(RenderedDocumentVersion, ids["v1"])
            assert kept.approval_sha256 == resume_documents.approval_fingerprint(resume, contact)
            assert (kept.fingerprint_version, kept.model_id, kept.prompt_version, kept.approved_at, kept.warnings_acknowledged) == (
                "approval-content-v1", "openrouter:anthropic/claude-haiku-5.5", "resume-draft-v4", approved_at, True)
            orphan = s.get(RenderedDocumentVersion, ids["v2"])  # its approval was already gone: nothing invented
            assert (orphan.approval_sha256, orphan.model_id, orphan.approved_at, orphan.warnings_acknowledged) == (None,) * 4
            assert orphan.approval_id == ids["gone"]
            with pytest.raises(DBAPIError, match="immutable"):  # the trigger is back on after the backfill
                s.execute(update(RenderedDocumentVersion).where(RenderedDocumentVersion.version_id == ids["v2"])
                          .values(model_id="x"))
        with pytest.raises(DBAPIError, match="ck_rendered_document_versions_provenance"):  # never partly filled
            with scratch.begin() as conn:
                conn.execute(text("INSERT INTO document_versions (id, document_id, version_no, file_sha256, source) VALUES (:id, :doc, 3, :sha, 'generated')"),
                             {"id": ids["job"], "doc": ids["doc"], "sha": sha})
                conn.execute(text("INSERT INTO rendered_document_versions (version_id, approval_id, application_id, draft_id, draft_version, format, renderer_version, approval_sha256) "
                                  "VALUES (:v, :a, :a, :a, 1, 'pdf', 'resume-render-v1', :sha)"), {"v": ids["job"], "a": uuid.uuid4(), "sha": "a" * 64})
        scratch.dispose()
    finally:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)'))
        admin.dispose()

