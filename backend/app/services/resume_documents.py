"""Résumé documents rendered from an approval (Stage 2D.4C), stored as application-owned documents in the existing
Document Library: same bytes storage (deduplicated by SHA-256), same quota, same immutable versions and downloads.

`create_from_approval` renders from the frozen approval only (resume_render), validates the bytes like an upload,
then in one transaction: locks the Preparing application (lock order: application, then stored files and the quota
lock), re-checks for an existing rendering, stores the bytes within the quota, and inserts the document, its version 1
(source "generated") and its provenance row. Any failure rolls all of it back. Never a master, never selected; no
model call. Rendering happens before any lock (it's pure), so a slow rendering never blocks other changes."""

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Document, DocumentVersion, RenderedDocumentVersion
from app.schemas import DocumentDetail
from app.services import document_drafts, document_storage as storage
from app.services.application_documents import _lock_preparing
from app.services.document_validation import MEDIA_TYPES, validate
from app.services.documents import get_document
from app.services.resume_render import FORMATS, RENDERER_VERSION, RenderError, render

FORMAT_NAMES = {"pdf": "PDF", "docx": "DOCX"}


@dataclass(frozen=True)
class Created:
    document: DocumentDetail
    version_id: uuid.UUID
    created: bool  # False: this approval was already rendered in this format (the existing document is returned)


def _existing(session: Session, approval_id: uuid.UUID, fmt: str) -> tuple[uuid.UUID, uuid.UUID] | None:
    row = session.execute(
        select(RenderedDocumentVersion.version_id, DocumentVersion.document_id)
        .join(DocumentVersion, DocumentVersion.id == RenderedDocumentVersion.version_id)
        .where(RenderedDocumentVersion.approval_id == approval_id, RenderedDocumentVersion.format == fmt,
               RenderedDocumentVersion.renderer_version == RENDERER_VERSION)).first()
    return (row.version_id, row.document_id) if row else None


def create_from_approval(session: Session, application_id: uuid.UUID, draft_id: uuid.UUID, approval_id: uuid.UUID,
                         fmt: str, library_limit: int) -> Created:
    """Raises document_drafts.DraftNotFoundError (no such approval for this application's draft),
    application_documents.ApplicationNotFoundError, documents.DocumentConflictError (submitted), RenderError,
    document_validation.DocumentRejectedError or storage.LibraryQuotaExceededError."""
    if fmt not in FORMATS:
        raise RenderError("Choose PDF or DOCX.")
    approval = document_drafts.get_approval(session, application_id, draft_id, approval_id)  # scoped to the application
    found = _existing(session, approval.id, fmt)
    if found:
        session.commit()
        return Created(get_document(session, found[1]), found[0], created=False)
    data = render(fmt, approval.resume, approval.contact)  # the frozen approval is the only input
    validated = validate(data)  # the same checks as an upload, in an isolated process
    if validated.media_type != MEDIA_TYPES[fmt]:
        raise RenderError("The rendered file didn't validate as the requested format.")
    draft_version, approval_ref = approval.draft_version, (approval.id, approval.draft_id)
    session.commit()  # ends the read; the write below starts with the application lock
    try:
        _lock_preparing(session, application_id)
        found = _existing(session, approval_ref[0], fmt)  # a concurrent request may have just stored it
        if found:
            session.commit()
            return Created(get_document(session, found[1]), found[0], created=False)
        stored = storage.store_within_quota(session, data, validated.media_type, library_limit)
        document = Document(id=uuid.uuid4(), kind="resume", application_id=application_id, is_master=False,
                            title=f"Generated resume, draft revision {draft_version} ({FORMAT_NAMES[fmt]})")
        session.add(document)
        session.flush()
        version = DocumentVersion(id=uuid.uuid4(), document_id=document.id, version_no=1, file_sha256=stored.sha256,
                                  original_filename=None, page_count=validated.page_count, source="generated")
        session.add(version)
        session.flush()
        session.add(RenderedDocumentVersion(version_id=version.id, approval_id=approval_ref[0], application_id=application_id,
                                            draft_id=approval_ref[1], draft_version=draft_version, format=fmt,
                                            renderer_version=RENDERER_VERSION))
        session.commit()
    except IntegrityError:
        session.rollback()  # backstop: the same rendering stored concurrently
        found = _existing(session, approval_ref[0], fmt)
        if found is None:
            raise
        return Created(get_document(session, found[1]), found[0], created=False)
    except Exception:
        session.rollback()
        raise
    return Created(get_document(session, document.id), version.id, created=True)

