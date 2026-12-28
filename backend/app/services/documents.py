"""Document library operations (Stage 2C): create a library document, add versions, rename, choose the master of each
kind, delete documents and versions, list, read, download.

Lock order (avoids deadlocks): master advisory lock (master changes only) -> application row -> document row ->
versions -> stored files (-> quota advisory lock, uploads only). Changes to a document read its owner without a lock
first (ownership can only ever be cleared, never set or moved), lock the application, then the document. Deleting bytes
frees quota; it never takes the quota lock.
Callers validate the bytes first (document_validation.validate). Titles, filenames and bytes are never logged."""

import hashlib
import re
import unicodedata
import uuid
from pathlib import PurePosixPath

from sqlalchemy import delete, exists, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (ApplicantProfile, Application, ApplicationDocumentSelection, ApplicationStatus,
                        ApplicationSubmittedDocument, Document, DocumentFile,
                        DocumentVersion, Job)
from app.schemas import DocumentDetail, DocumentRead, DocumentVersionRead
from app.services import document_storage as storage
from app.services.document_validation import ValidatedDocument

EXTENSIONS = {"application/pdf": "pdf", "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx"}


class DocumentNotFoundError(Exception):
    pass


class DocumentConflictError(Exception):
    """A valid request that conflicts with the document's current state (HTTP 409)."""


class DocumentChoiceRequired(Exception):
    """An application that owns documents is being deleted without saying whether to delete or keep them."""

    def __init__(self, count: int) -> None:
        super().__init__(f"This application has {count} document{'s' if count != 1 else ''} of its own. Choose whether to "
                         "delete them with it (documents=delete) or keep them in the document library (documents=keep).")
        self.count = count


MASTER_LOCK = 0x43_4F_44_4F_43_4D  # pg advisory lock key ("CODOCM"): master changes run one at a time


def clean_title(title: str) -> str:
    text = re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f]", "", title)).strip()
    if not text:
        raise ValueError("Enter a title")
    return text


def clean_filename(name: str | None) -> str | None:
    """Display only (never used as a path): the last path part, without control characters, at most 255 characters."""
    if not name:
        return None
    base = PurePosixPath(name.replace("\\", "/")).name
    base = re.sub(r"[\x00-\x1f\x7f]", "", unicodedata.normalize("NFC", base)).strip()
    return base[:255] or None


def library_name(title: str, version_no: int, media_type: str) -> str:
    """Server-made, ASCII-only file name of a library document: "<title>-v<n>.<ext>"."""
    ascii_title = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^A-Za-z0-9_-]+", "-", ascii_title).strip("-_")[:80].strip("-_") or "document"
    return f"{slug}-v{version_no}.{EXTENSIONS[media_type]}"


KIND_LABELS = {"resume": "Resume", "cover_letter": "Cover_Letter"}


def _name_part(text: str | None) -> str:
    """ASCII letters, digits and hyphens joined by "_": no path separators, dots, quotes or control characters."""
    ascii_text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    ascii_text = re.sub(r"['.]", "", ascii_text)  # O'Brien -> OBrien, "Acme, Inc." -> Acme_Inc
    return re.sub(r"[^A-Za-z0-9-]+", "_", ascii_text).strip("_-")[:60].strip("_-")


def download_name(first_name: str | None, last_name: str | None, company: str | None, kind: str, media_type: str) -> str:
    """Application documents: server-made, ASCII-only "First_Last_Company_Resume.pdf"; missing parts are left out (at least "Resume.pdf").
    Never a version, revision, draft id or date."""
    parts = [_name_part(p) for p in (first_name, last_name, company)] + [KIND_LABELS.get(kind, "Document")]
    return "_".join(p for p in parts if p) + f".{EXTENSIONS[media_type]}"


_VERSION_COLUMNS = (DocumentVersion.id, DocumentVersion.document_id, DocumentVersion.version_no, DocumentVersion.original_filename,
                    DocumentFile.media_type, DocumentFile.size_bytes, DocumentVersion.page_count,
                    DocumentFile.sha256, DocumentVersion.source, DocumentVersion.copied_from_version_id, DocumentVersion.created_at)


def _versions(session: Session, document_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[DocumentVersionRead]]:
    """Version metadata (never the bytes), newest first, per document."""
    out: dict[uuid.UUID, list[DocumentVersionRead]] = {i: [] for i in document_ids}
    rows = session.execute(select(*_VERSION_COLUMNS).join(DocumentFile, DocumentFile.sha256 == DocumentVersion.file_sha256)
                           .where(DocumentVersion.document_id.in_(document_ids)).order_by(DocumentVersion.version_no.desc()))
    for r in rows:
        out[r.document_id].append(DocumentVersionRead(
            id=r.id, version_no=r.version_no, original_filename=r.original_filename, media_type=r.media_type,
            size_bytes=r.size_bytes, page_count=r.page_count, sha256=r.sha256, source=r.source,
            copied_from_version_id=r.copied_from_version_id, created_at=r.created_at))
    return out


def _read(d: Document, versions: list[DocumentVersionRead]) -> dict[str, object]:
    return {"id": d.id, "kind": d.kind, "title": d.title, "application_id": d.application_id, "is_master": d.is_master,
            "created_at": d.created_at, "updated_at": d.updated_at, "latest_version": versions[0]}


def create_document(session: Session, *, kind: str, title: str, filename: str | None, data: bytes,
                    validated: ValidatedDocument, library_limit: int) -> DocumentDetail:
    """A new library document with version 1, in one transaction: stored bytes (within the quota), document, version.
    Any failure rolls all of it back. Never marked as master."""
    try:
        stored = storage.store_within_quota(session, data, validated.media_type, library_limit)
        document = Document(id=uuid.uuid4(), kind=kind, title=clean_title(title), application_id=None, is_master=False)
        session.add(document)
        session.flush()
        session.add(DocumentVersion(id=uuid.uuid4(), document_id=document.id, version_no=1, file_sha256=stored.sha256,
                                    original_filename=clean_filename(filename), page_count=validated.page_count,
                                    source="upload"))
        session.commit()
    except Exception:
        session.rollback()
        raise
    return get_document(session, document.id)


def _lock(session: Session, document_id: uuid.UUID) -> Document:
    document = session.scalar(select(Document).where(Document.id == document_id).with_for_update())
    if document is None:
        raise DocumentNotFoundError
    return document


def _lock_for_change(session: Session, document_id: uuid.UUID) -> Document:
    """Locks the document for a change, its application first (lock order). A submitted application's documents never
    change: the application is share-locked, so it can't be submitted or deleted meanwhile."""
    owner = session.scalar(select(Document.application_id).where(Document.id == document_id))
    status = None
    if owner is not None:
        status = session.scalar(select(Application.status).where(Application.id == owner).with_for_update(read=True))
    document = _lock(session, document_id)
    # Ownership can only have been cleared meanwhile (detached when its application was deleted): then it's a library one.
    if document.application_id is not None and status != ApplicationStatus.PREPARING:
        raise DocumentConflictError("This document belongs to a submitted application and can't be changed.")
    return document


def _check_deletable(document: Document) -> None:
    if document.application_id is not None:  # their lifecycle comes with application documents (Stage 2C.6)
        raise DocumentConflictError("This document belongs to an application and can't be deleted here.")


def _selected(session: Session, condition: object) -> bool:
    return bool(session.scalar(select(exists().where(condition))))


IN_USE = "An application has selected {}. Nothing was deleted."
SENT = "A submitted application records {} as sent. Nothing was deleted."


def add_version(session: Session, document_id: uuid.UUID, *, filename: str | None, data: bytes,
                validated: ValidatedDocument, library_limit: int) -> DocumentDetail:
    """Adds the next version (bytes within the quota + the version row) in one transaction; earlier versions are never
    changed. The document row lock makes concurrent uploads to one document take numbers one after another (the unique
    (document_id, version_no) constraint is the backstop). Bytes identical to the current version are refused; bytes
    of an older version (or another document) are fine and stored once."""
    try:
        document = _lock_for_change(session, document_id)
        latest_no, latest_sha = session.execute(
            select(DocumentVersion.version_no, DocumentVersion.file_sha256).where(DocumentVersion.document_id == document_id)
            .order_by(DocumentVersion.version_no.desc()).limit(1)).one()
        if hashlib.sha256(data).hexdigest() == latest_sha:
            raise DocumentConflictError("This file is identical to the current version.")
        stored = storage.store_within_quota(session, data, validated.media_type, library_limit)
        session.add(DocumentVersion(id=uuid.uuid4(), document_id=document.id, version_no=latest_no + 1,
                                    file_sha256=stored.sha256, original_filename=clean_filename(filename),
                                    page_count=validated.page_count, source="upload"))
        document.updated_at = func.now()
        session.commit()
    except Exception:
        session.rollback()
        raise
    return get_document(session, document_id)


def update_document(session: Session, document_id: uuid.UUID, *, title: str | None = None,
                    is_master: bool | None = None) -> DocumentDetail:
    """Renames and/or sets or clears the master flag, in one transaction. Making a document the master replaces the
    previous master of its kind (which keeps all its versions). Master changes are serialized by an advisory lock taken
    before any row lock, so two of them can't both pass and trip the one-master-per-kind index (still the backstop)."""
    try:
        if is_master is not None:
            session.execute(select(func.pg_advisory_xact_lock(MASTER_LOCK)))
        document = _lock_for_change(session, document_id)
        if title is not None:
            document.title = clean_title(title)
        if is_master and not document.is_master:
            if document.application_id is not None:
                raise DocumentConflictError("Only library documents can be the master; this one belongs to an application.")
            session.execute(update(Document).where(Document.kind == document.kind, Document.is_master, Document.id != document.id)
                            .values(is_master=False))
            document.is_master = True
        elif is_master is False:
            document.is_master = False
        session.commit()
    except IntegrityError:
        session.rollback()
        raise DocumentConflictError("The master changed at the same time. Try again.") from None
    except Exception:
        session.rollback()
        raise
    return get_document(session, document_id)


def delete_document(session: Session, document_id: uuid.UUID) -> None:
    """Deletes a library document with all its versions, and the stored bytes no other version uses, in one transaction.
    Refused (409, nothing changed) for the master (clear it first), a document an application has selected, or an
    application's own document. Other unused stored files are left alone (purge_unreferenced is a separate job)."""
    try:
        document = _lock(session, document_id)
        _check_deletable(document)
        if document.is_master:
            raise DocumentConflictError("This is the master document. Clear it as master first.")
        if _selected(session, ApplicationDocumentSelection.document_id == document_id):
            raise DocumentConflictError(IN_USE.format("this document"))
        if _selected(session, ApplicationSubmittedDocument.document_id == document_id):
            raise DocumentConflictError(SENT.format("this document"))
        hashes = set(session.scalars(select(DocumentVersion.file_sha256).where(DocumentVersion.document_id == document_id)))
        session.execute(delete(Document).where(Document.id == document_id))  # versions cascade
        for sha256 in hashes:
            storage.delete_if_unreferenced(session, sha256)  # kept if another version shares them
        session.commit()
    except IntegrityError:  # a selection created at the same moment (foreign key): nothing deleted
        session.rollback()
        raise DocumentConflictError(IN_USE.format("this document")) from None
    except Exception:
        session.rollback()
        raise


def delete_version(session: Session, version_id: uuid.UUID) -> None:
    """Deletes one earlier version of a library document, and its bytes if nothing else uses them.
    Policy: the current (highest-numbered) version can't be deleted: upload a newer one first, or delete the document.
    So a document always keeps a version, and version numbers never go down, so they're never reused."""
    try:
        document_id = session.scalar(select(DocumentVersion.document_id).where(DocumentVersion.id == version_id))
        if document_id is None:
            raise DocumentNotFoundError
        document = _lock(session, document_id)  # document first, as uploads do
        _check_deletable(document)
        row = session.execute(select(DocumentVersion.version_no, DocumentVersion.file_sha256)
                              .where(DocumentVersion.id == version_id)).first()
        if row is None:  # deleted while waiting for the lock
            raise DocumentNotFoundError
        latest = session.scalar(select(func.max(DocumentVersion.version_no)).where(DocumentVersion.document_id == document_id))
        if row.version_no == latest:
            raise DocumentConflictError("The current version can't be deleted. Upload a newer version first, or delete the document.")
        if _selected(session, ApplicationDocumentSelection.version_id == version_id):
            raise DocumentConflictError(IN_USE.format("this version"))
        if _selected(session, ApplicationSubmittedDocument.version_id == version_id):
            raise DocumentConflictError(SENT.format("this version"))
        session.execute(delete(DocumentVersion).where(DocumentVersion.id == version_id))
        storage.delete_if_unreferenced(session, row.file_sha256)
        document.updated_at = func.now()
        session.commit()
    except IntegrityError:
        session.rollback()
        raise DocumentConflictError(IN_USE.format("this version")) from None
    except Exception:
        session.rollback()
        raise


def release_application_documents(session: Session, application_id: uuid.UUID, documents: str | None) -> int:
    """For deleting an application (the caller holds its row lock and deletes it in the same transaction, which also
    removes its selections): what happens to the documents it owns. Returns how many it owned.
    - "delete": its selections, then its documents with their versions, then their bytes nothing else uses.
    - "keep": detached into the library as ordinary documents (never masters), versions and bytes unchanged.
    Owning documents and no choice raises DocumentChoiceRequired. Never touches other documents: other applications
    can only select library documents or their own (database trigger)."""
    owned = list(session.scalars(select(Document.id).where(Document.application_id == application_id)
                                 .order_by(Document.id).with_for_update()))
    if not owned:
        return 0
    if documents == "keep":
        session.execute(update(Document).where(Document.id.in_(owned)).values(application_id=None, is_master=False))
    elif documents == "delete":
        hashes = set(session.scalars(select(DocumentVersion.file_sha256).where(DocumentVersion.document_id.in_(owned))))
        session.execute(delete(ApplicationDocumentSelection).where(ApplicationDocumentSelection.application_id == application_id))
        session.execute(delete(Document).where(Document.id.in_(owned)))  # versions cascade
        for sha256 in sorted(hashes):
            storage.delete_if_unreferenced(session, sha256)  # kept if another version shares them
    else:
        raise DocumentChoiceRequired(len(owned))
    return len(owned)


def list_library(session: Session, kind: str | None = None) -> list[DocumentRead]:
    query = select(Document).where(Document.application_id.is_(None)).order_by(Document.updated_at.desc(), Document.id)
    if kind:
        query = query.where(Document.kind == kind)
    documents = list(session.scalars(query))
    versions = _versions(session, [d.id for d in documents])
    return [DocumentRead.model_validate(_read(d, versions[d.id])) for d in documents if versions[d.id]]


def get_document(session: Session, document_id: uuid.UUID) -> DocumentDetail:
    document = session.get(Document, document_id)
    if document is None:
        raise DocumentNotFoundError
    versions = _versions(session, [document.id])[document.id]
    return DocumentDetail.model_validate({**_read(document, versions), "versions": versions})


def download(session: Session, version_id: uuid.UUID) -> tuple[bytes, str, str]:
    """(bytes verified against their hash, media type, download file name: an application's document = My Profile's
    name + its company, read now; a library document = its title and version number)."""
    row = session.execute(select(DocumentVersion.file_sha256, DocumentVersion.version_no, Document.title, Document.kind,
                                 Document.application_id, DocumentFile.media_type, Job.company)
                          .join(Document, Document.id == DocumentVersion.document_id)
                          .join(DocumentFile, DocumentFile.sha256 == DocumentVersion.file_sha256)
                          .outerjoin(Application, Application.id == Document.application_id)
                          .outerjoin(Job, Job.id == Application.job_id)
                          .where(DocumentVersion.id == version_id)).first()
    if row is None:
        raise DocumentNotFoundError
    if row.application_id is None:
        name = library_name(row.title, row.version_no, row.media_type)
    else:
        profile = session.get(ApplicantProfile, 1)
        first, last = (profile.first_name, profile.last_name) if profile else (None, None)
        name = download_name(first, last, row.company, row.kind, row.media_type)
    return storage.read(session, row.file_sha256), row.media_type, name
