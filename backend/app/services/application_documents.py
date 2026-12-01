"""An application's documents: its own copies of library documents (Stage 2C.6B.2) and which versions it intends to
use (Stage 2C.6B.1): at most one resume and one cover
letter, each an exact, immutable version of a library document or of a document the application owns. Selections are
pinned to that version: later master changes or newer versions never move them. Once the application is submitted its
selections stay as they are (they record what was intended, not what an employer received).

Lock order (as in documents.py): application row (FOR UPDATE: serializes these changes and submission of this
application) -> the source/selected version's document row (FOR SHARE: the version can't be deleted meanwhile). One
transaction per change; any failure rolls everything back."""

import uuid

from sqlalchemy import delete, exists, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Application, ApplicationDocumentSelection, ApplicationStatus, Document, DocumentVersion
from app.schemas import ApplicationDocuments, ApplicationDocumentSelectionRead, DocumentDetail, DocumentRead
from app.services import document_storage as storage
from app.services.documents import DocumentConflictError, DocumentNotFoundError, _read, _versions, get_document


class ApplicationNotFoundError(Exception):
    pass


class KindMismatchError(ValueError):
    pass


def _lock_preparing(session: Session, application_id: uuid.UUID) -> None:
    status = session.scalar(select(Application.status).where(Application.id == application_id).with_for_update(of=Application))
    if status is None:
        raise ApplicationNotFoundError
    if status != ApplicationStatus.PREPARING:
        raise DocumentConflictError("This application is recorded as submitted, so its document selection can't change.")


def get_documents(session: Session, application_id: uuid.UUID) -> ApplicationDocuments:
    """Selections and the application's own documents, metadata only (never file bytes)."""
    status = session.scalar(select(Application.status).where(Application.id == application_id))
    if status is None:
        raise ApplicationNotFoundError
    selections = list(session.scalars(select(ApplicationDocumentSelection)
                                      .where(ApplicationDocumentSelection.application_id == application_id)
                                      .order_by(ApplicationDocumentSelection.kind)))
    own = list(session.scalars(select(Document).where(Document.application_id == application_id)
                               .order_by(Document.created_at, Document.id)))
    documents = {d.id: d for d in own}
    documents |= {d.id: d for d in session.scalars(select(Document).where(Document.id.in_({s.document_id for s in selections})))}
    versions = _versions(session, list(documents))
    reads = {i: DocumentRead.model_validate(_read(d, versions[i])) for i, d in documents.items()}
    return ApplicationDocuments(
        application_id=application_id,
        editable=status == ApplicationStatus.PREPARING,
        selections=[ApplicationDocumentSelectionRead(
            kind=s.kind, selected_at=s.selected_at, document=reads[s.document_id],
            version=next(v for v in versions[s.document_id] if v.id == s.version_id)) for s in selections],
        own_documents=[reads[d.id] for d in own],
    )


def _share_lock_version(session: Session, version_id: uuid.UUID) -> tuple[Document, DocumentVersion]:
    """The version and its document, share-locked so neither can be deleted until the transaction ends."""
    document_id = session.scalar(select(DocumentVersion.document_id).where(DocumentVersion.id == version_id))
    document = None if document_id is None else session.scalar(
        select(Document).where(Document.id == document_id).with_for_update(read=True))
    # Re-checked under the document lock: a deletion that got there first has removed the version.
    version = None if document is None else session.get(DocumentVersion, version_id, populate_existing=True)
    if document is None or version is None:
        raise DocumentNotFoundError("Document version not found")
    return document, version


def copy_version(session: Session, application_id: uuid.UUID, source_version_id: uuid.UUID) -> DocumentDetail:
    """A new document owned by this Preparing application whose version 1 is an exact copy of a library document's
    version: same stored bytes (no new storage, no quota), source "copied", provenance in copied_from_version_id.
    Never a master, never selected automatically; the source is untouched. Copies of copies aren't allowed."""
    try:
        _lock_preparing(session, application_id)
        source, version = _share_lock_version(session, source_version_id)
        if source.application_id is not None:
            raise DocumentConflictError("Only library documents can be copied into an application.")
        copy = Document(id=uuid.uuid4(), kind=source.kind, title=source.title, application_id=application_id, is_master=False)
        session.add(copy)
        session.flush()
        session.add(DocumentVersion(id=uuid.uuid4(), document_id=copy.id, version_no=1, file_sha256=version.file_sha256,
                                    original_filename=version.original_filename, page_count=version.page_count,
                                    source="copied", copied_from_version_id=version.id))
        session.commit()
    except IntegrityError:  # the database's ownership rules: only if the checks above were bypassed
        session.rollback()
        raise DocumentConflictError("This version can't be copied into this application.") from None
    except Exception:
        session.rollback()
        raise
    return get_document(session, copy.id)


def select_version(session: Session, application_id: uuid.UUID, kind: str, version_id: uuid.UUID) -> ApplicationDocuments:
    """Selects this exact version for `kind`, replacing only this application's selection of that kind."""
    try:
        _lock_preparing(session, application_id)
        document, _ = _share_lock_version(session, version_id)
        if document.kind != kind:
            raise KindMismatchError(f"This version belongs to a {document.kind.replace('_', ' ')}, not a {kind.replace('_', ' ')}.")
        if document.application_id not in (None, application_id):
            raise DocumentConflictError("This document belongs to another application.")
        session.execute(insert(ApplicationDocumentSelection)
                        .values(application_id=application_id, kind=kind, document_id=document.id, version_id=version_id)
                        .on_conflict_do_update(index_elements=["application_id", "kind"],
                                               set_={"document_id": document.id, "version_id": version_id,
                                                     "selected_at": func.now()}))
        session.commit()
    except IntegrityError:  # the database's ownership/kind/version rules: only if the checks above were bypassed
        session.rollback()
        raise DocumentConflictError("This version can't be selected for this application.") from None
    except Exception:
        session.rollback()
        raise
    return get_documents(session, application_id)


def clear_selection(session: Session, application_id: uuid.UUID, kind: str) -> None:
    """Removes this application's selection of `kind` (if any). The document and its bytes are untouched."""
    try:
        _lock_preparing(session, application_id)
        session.execute(delete(ApplicationDocumentSelection).where(
            ApplicationDocumentSelection.application_id == application_id, ApplicationDocumentSelection.kind == kind))
        session.commit()
    except Exception:
        session.rollback()
        raise


def delete_owned(session: Session, application_id: uuid.UUID, document_id: uuid.UUID) -> None:
    """Deletes one of this Preparing application's own documents (a copy) with all its versions, and the stored bytes no
    other version uses, in one transaction. Refused: library documents (409; they're managed on the Documents page),
    another application's document (404), a submitted application (409), or a copy whose version is selected (409:
    clear or change the selection first; it's never cleared automatically).
    Locks: application FOR UPDATE (blocks submission, selection and copy changes of this application), then the
    document FOR UPDATE (version uploads hold the application share-locked first, so they finish before or after)."""
    try:
        _lock_preparing(session, application_id)
        document = session.scalar(select(Document).where(Document.id == document_id).with_for_update())
        if document is not None and document.application_id is None:
            raise DocumentConflictError("This is a library document; delete it on the Documents page.")
        if document is None or document.application_id != application_id:
            raise DocumentNotFoundError("Document not found")
        if session.scalar(select(exists().where(ApplicationDocumentSelection.document_id == document_id))):
            raise DocumentConflictError("This copy is selected for this application. Clear or change the selection first.")
        hashes = set(session.scalars(select(DocumentVersion.file_sha256).where(DocumentVersion.document_id == document_id)))
        session.execute(delete(Document).where(Document.id == document_id))  # versions cascade
        for sha256 in sorted(hashes):
            storage.delete_if_unreferenced(session, sha256)  # kept while the library source (or anything else) uses them
        session.commit()
    except IntegrityError:  # a reference created by a path that bypassed the locks: nothing deleted
        session.rollback()
        raise DocumentConflictError("This copy is in use. Nothing was deleted.") from None
    except Exception:
        session.rollback()
        raise
