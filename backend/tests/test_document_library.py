"""Stage 2C.2: document library schema. Database rules only (no services yet). Fictional bytes only."""

import hashlib
import uuid
from datetime import datetime, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (
    Application, ApplicationDocumentSelection, Document, DocumentFile, DocumentVersion, Job,
)
from app.services import applications as app_service

PDF = "application/pdf"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def file(db: Session, data: bytes = b"%PDF-1.4 fictional resume", media: str = PDF, **override: Any) -> DocumentFile:
    row = DocumentFile(**{"sha256": hashlib.sha256(data).hexdigest(), "content": data, "size_bytes": len(data),
                          "media_type": media, **override})
    db.add(row)
    db.flush()
    return row


def doc(db: Session, kind: str = "resume", application_id: uuid.UUID | None = None, **kw: Any) -> Document:
    row = Document(id=uuid.uuid4(), kind=kind, title=kw.pop("title", "Fictional resume"), application_id=application_id, **kw)
    db.add(row)
    db.flush()
    return row


def version(db: Session, d: Document, f: DocumentFile, n: int = 1, **kw: Any) -> DocumentVersion:
    row = DocumentVersion(id=uuid.uuid4(), document_id=d.id, version_no=n, file_sha256=f.sha256, source=kw.pop("source", "upload"), **kw)
    db.add(row)
    db.flush()
    return row


def draft(db: Session, company: str = "Example Co") -> Application:
    job = Job(company=company, title="Engineer")
    db.add(job)
    db.flush()
    app = Application(job_id=job.id, status="preparing", preparation_started_at=datetime.now(timezone.utc))
    db.add(app)
    db.flush()
    return app


def select_version(db: Session, app: Application, v: DocumentVersion, kind: str | None = None) -> None:
    d = db.get(Document, v.document_id)
    db.add(ApplicationDocumentSelection(application_id=app.id, kind=kind or d.kind, document_id=v.document_id, version_id=v.id))
    db.flush()


def rejected(db: Session, fn: Any, rule: str | None = None) -> None:
    """The statement fails (because of `rule`, a constraint name or trigger message) and leaves nothing behind."""
    with pytest.raises(IntegrityError, match=rule):
        with db.begin_nested():
            fn()
            db.flush()
    db.expire_all()


def test_documents_and_versions_store_metadata_apart_from_bytes(db_session: Session) -> None:
    f1, f2 = file(db_session), file(db_session, b"PK\x03\x04 fictional docx", DOCX)
    d = doc(db_session, is_master=True, title="Master resume")
    v1, v2 = version(db_session, d, f1), version(db_session, d, f2, 2, original_filename="resume.docx", page_count=2)
    assert "content" not in Document.__table__.c and "content" not in DocumentVersion.__table__.c  # listing never loads bytes
    db_session.expire_all()
    rows = db_session.execute(select(DocumentVersion.version_no, DocumentFile.media_type, DocumentFile.size_bytes)
                              .join(DocumentFile).where(DocumentVersion.document_id == d.id).order_by(DocumentVersion.version_no)).all()
    assert rows == [(1, PDF, len(f1.content)), (2, DOCX, len(f2.content))]
    assert db_session.get(Document, d.id).created_at and v1.source == v2.source == "upload"
    cover = doc(db_session, "cover_letter", draft(db_session).id, title="Cover letter for Example Co")
    version(db_session, cover, f1, source="copied", copied_from_version_id=v1.id)  # same bytes, stored once
    assert db_session.scalar(select(func.count()).select_from(DocumentFile)) == 2


def test_versions_are_immutable(db_session: Session) -> None:
    f1, f2 = file(db_session), file(db_session, b"%PDF-1.4 another fictional file")
    d, other = doc(db_session), doc(db_session)
    v = version(db_session, d, f1)
    for change in ({"file_sha256": f2.sha256}, {"version_no": 2}, {"source": "generated"}, {"document_id": other.id},
                   {"created_at": datetime(2020, 1, 1, tzinfo=timezone.utc)}):
        rejected(db_session, lambda change=change: db_session.execute(
            update(DocumentVersion).where(DocumentVersion.id == v.id).values(**change)), "document versions are immutable")
    db_session.execute(update(DocumentVersion).where(DocumentVersion.id == v.id).values(notes="Sent to recruiters", original_filename="cv.pdf"))
    db_session.flush()


def test_file_bytes_are_identified_by_their_sha256(db_session: Session) -> None:
    data = b"%PDF-1.4 fictional"
    rejected(db_session, lambda: file(db_session, data, sha256="0" * 64), "ck_document_files_sha256")  # wrong hash
    rejected(db_session, lambda: file(db_session, data, size_bytes=1), "ck_document_files_size")  # wrong size
    rejected(db_session, lambda: file(db_session, b"", sha256=hashlib.sha256(b"").hexdigest()))  # empty
    f = file(db_session, data)
    rejected(db_session, lambda: db_session.execute(insert(DocumentFile).values(  # the same bytes are stored once
        sha256=f.sha256, content=data, size_bytes=len(data), media_type=PDF)), "document_files_pkey")
    rejected(db_session, lambda: db_session.execute(
        update(DocumentFile).where(DocumentFile.sha256 == f.sha256).values(content=b"tampered")), "ck_document_files_sha256")


def test_one_master_per_kind_and_masters_live_in_the_library(db_session: Session) -> None:
    first = doc(db_session, is_master=True)
    doc(db_session, "cover_letter", is_master=True)  # a master of the other kind is fine
    rejected(db_session, lambda: doc(db_session, is_master=True), "uq_documents_one_master_per_kind")
    rejected(db_session, lambda: doc(db_session, "cover_letter", draft(db_session).id, is_master=True), "ck_documents_master_in_library")
    first.is_master = False
    db_session.flush()
    doc(db_session, is_master=True)  # switching the master


def test_version_numbers_are_unique_and_positive(db_session: Session) -> None:
    f, d = file(db_session), doc(db_session)
    version(db_session, d, f)
    rejected(db_session, lambda: version(db_session, d, f), "uq_document_versions_number")
    rejected(db_session, lambda: version(db_session, d, f, 0), "ck_document_versions_number")
    version(db_session, doc(db_session), f)  # number 1 again, in another document


@pytest.mark.parametrize("bad", [
    lambda db: doc(db, "portfolio"),
    lambda db: doc(db, title="   "),
    lambda db: version(db, doc(db), file(db), source="scraped"),
    lambda db: version(db, doc(db), file(db), page_count=0),
    lambda db: file(db, b"<html>not a document</html>", "text/html"),
])
def test_invalid_kinds_sources_and_types_are_rejected(db_session: Session, bad: Any) -> None:
    rejected(db_session, lambda: bad(db_session))


def test_foreign_keys(db_session: Session) -> None:
    rejected(db_session, lambda: version(db_session, doc(db_session), DocumentFile(sha256="f" * 64)))  # no such file
    rejected(db_session, lambda: doc(db_session, application_id=uuid.uuid4()))  # no such application
    rejected(db_session, lambda: db_session.add(DocumentVersion(id=uuid.uuid4(), document_id=uuid.uuid4(), version_no=1,
                                                                file_sha256=file(db_session).sha256, source="upload")))


def test_selections_reference_an_exact_version_of_the_right_kind_and_owner(db_session: Session) -> None:
    a, b = draft(db_session), draft(db_session, "Other Co")
    f = file(db_session)
    master = version(db_session, doc(db_session, is_master=True), f)
    mine = version(db_session, doc(db_session, "cover_letter", a.id), f)
    theirs = version(db_session, doc(db_session, "cover_letter", b.id), f)
    select_version(db_session, a, master)  # library document: any application may select it
    select_version(db_session, a, mine)  # its own document
    rejected(db_session, lambda: select_version(db_session, b, mine), "belongs to another application")
    rejected(db_session, lambda: select_version(db_session, b, master, kind="cover_letter"), "fk_selection_document_kind")
    rejected(db_session, lambda: db_session.add(ApplicationDocumentSelection(  # the version must belong to the document
        application_id=b.id, kind="cover_letter", document_id=theirs.document_id, version_id=mine.id)), "fk_selection_version")
    rejected(db_session, lambda: select_version(db_session, a, version(db_session, doc(db_session), f)),
             "application_document_selections_pkey")  # one per kind
    newer = version(db_session, db_session.get(Document, master.document_id), file(db_session, b"%PDF-1.4 v2"), 2)
    db_session.execute(update(ApplicationDocumentSelection).where(ApplicationDocumentSelection.application_id == a.id,
                                                                  ApplicationDocumentSelection.kind == "resume").values(version_id=newer.id))
    db_session.flush()
    rejected(db_session, lambda: db_session.execute(update(ApplicationDocumentSelection).where(  # nor switch to another's
        ApplicationDocumentSelection.application_id == a.id, ApplicationDocumentSelection.kind == "cover_letter")
        .values(document_id=theirs.document_id, version_id=theirs.id)), "belongs to another application")


def test_selected_versions_documents_and_used_bytes_cannot_be_deleted(db_session: Session) -> None:
    app = draft(db_session)
    f = file(db_session)
    d = doc(db_session, is_master=True)
    v = version(db_session, d, f)
    select_version(db_session, app, v)
    rejected(db_session, lambda: db_session.execute(delete(DocumentVersion).where(DocumentVersion.id == v.id)), "fk_selection_version")
    rejected(db_session, lambda: db_session.execute(delete(Document).where(Document.id == d.id)), "fk_selection")
    unselected = doc(db_session)
    version(db_session, unselected, f)
    rejected(db_session, lambda: db_session.execute(delete(DocumentFile).where(DocumentFile.sha256 == f.sha256)), "document_versions_file_sha256_fkey")
    db_session.execute(delete(Document).where(Document.id == unselected.id))  # an unselected document goes with its versions
    db_session.flush()
    assert db_session.scalar(select(func.count()).select_from(DocumentVersion)) == 1


def test_deleting_an_application_never_removes_documents_silently(db_session: Session) -> None:
    app, other = draft(db_session), draft(db_session, "Other Co")
    f = file(db_session)
    master = version(db_session, doc(db_session, is_master=True), f)
    own = doc(db_session, "cover_letter", app.id)
    copy = version(db_session, own, f, source="copied", copied_from_version_id=master.id)
    select_version(db_session, app, master)
    select_version(db_session, app, copy)

    rejected(db_session, lambda: db_session.execute(delete(Application).where(Application.id == app.id)), "documents_application_id_fkey")
    rejected(db_session, lambda: db_session.execute(update(Document).where(Document.id == own.id).values(application_id=other.id)),
             "only be detached")
    # The future deletion service decides: here it detaches the document to the library, then deletes the application.
    db_session.execute(delete(ApplicationDocumentSelection).where(ApplicationDocumentSelection.kind == "cover_letter"))
    db_session.execute(update(Document).where(Document.id == own.id).values(application_id=None))
    db_session.execute(delete(Application).where(Application.id == app.id))
    db_session.flush()
    db_session.expire_all()
    assert db_session.scalar(select(func.count()).select_from(ApplicationDocumentSelection)) == 0  # its selections went with it
    assert db_session.get(DocumentVersion, master.id) is not None and db_session.get(Document, own.id).application_id is None


def test_copied_from_is_cleared_when_the_source_version_is_deleted(db_session: Session) -> None:
    f = file(db_session)
    source = version(db_session, doc(db_session), f)
    copy = version(db_session, doc(db_session, "resume", draft(db_session).id), f, source="copied", copied_from_version_id=source.id)
    db_session.execute(delete(Document).where(Document.id == source.document_id))
    db_session.flush()
    db_session.expire_all()
    assert db_session.get(DocumentVersion, copy.id).copied_from_version_id is None


def test_existing_drafts_and_profiles_work_alongside_documents(client: TestClient, db_session: Session) -> None:
    client.patch("/api/applicant-profile", json={"first_name": "Jordan"})
    job = client.post("/api/jobs", json={"company": "Example Co", "title": "Engineer"}).json()
    app_id = client.post(f"/api/jobs/{job['id']}/application-draft").json()["application"]["id"]
    assert client.get(f"/api/applications/{app_id}/applicant-info").json()["snapshot"]["profile"]["first_name"] == "Jordan"
    owned = doc(db_session, "resume", uuid.UUID(app_id))
    db_session.commit()
    # A draft that owns documents isn't deleted by the maintenance path without an explicit choice (Stage 2C.6A).
    with pytest.raises(app_service.DraftDeletionRefused):
        app_service.delete_drafts(db_session, [uuid.UUID(app_id)], apply=True)
    assert db_session.get(Application, uuid.UUID(app_id)) is not None and db_session.get(Document, owned.id) is not None
