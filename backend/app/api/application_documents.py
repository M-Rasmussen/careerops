"""An application's documents (/api/applications/{id}/documents): copy a library version into the application
(2C.6B.2), delete such a copy (2C.9B.2) and choose which exact resume and cover-letter versions it intends to use (2C.6B.1). Metadata only; bytes
download from /api/documents; further versions of a copy upload through /api/documents/{id}/versions."""

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.db import get_db
from app.schemas import (ApplicationDocuments, DocumentCopyRequest, DocumentDetail, DocumentKind, DocumentSelectionUpdate,
                         SubmittedDocuments, SubmittedDocumentUpdate)
from app.services import application_documents as service
from app.services import submitted_documents
from app.services.documents import DocumentConflictError, DocumentNotFoundError

router = APIRouter(prefix="/api/applications/{application_id}/documents", tags=["applications"])


def _call(fn: Any) -> Any:
    try:
        return fn()
    except service.ApplicationNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Application not found") from None
    except DocumentNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc) or "Document not found") from None
    except service.KindMismatchError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    except DocumentConflictError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None


@router.get("", response_model=ApplicationDocuments)
def get_documents(application_id: uuid.UUID, session: Session = Depends(get_db)) -> ApplicationDocuments:
    """The selected versions (per kind) and the application's own documents. No file bytes."""
    return _call(lambda: service.get_documents(session, application_id))


@router.post("", response_model=DocumentDetail, status_code=status.HTTP_201_CREATED)
def copy_document(application_id: uuid.UUID, payload: DocumentCopyRequest, session: Session = Depends(get_db)) -> DocumentDetail:
    """Copies an exact library version into a new document owned by this Preparing application (version 1, same stored
    bytes, provenance recorded). It isn't selected automatically, and the library document is unchanged. 409 for a
    submitted application or a source that isn't a library document."""
    return _call(lambda: service.copy_version(session, application_id, payload.source_version_id))


@router.get("/submitted", response_model=SubmittedDocuments)
def get_submitted(application_id: uuid.UUID, session: Session = Depends(get_db)) -> SubmittedDocuments:
    """What was sent, per kind: the confirmed version (or confirmed none), else the latest available one, unconfirmed;
    and the versions that can be chosen. Also answers for a Preparing application (what Mark as applied proposes)."""
    return _call(lambda: submitted_documents.read(session, application_id))


@router.put("/submitted/{kind}", response_model=SubmittedDocuments)
def confirm_submitted(application_id: uuid.UUID, kind: DocumentKind, payload: SubmittedDocumentUpdate,
                      session: Session = Depends(get_db)) -> SubmittedDocuments:
    """Confirms or corrects which exact version was sent (null = none of this kind). Submitted applications only (409
    while preparing); the status never changes, and later versions or revisions never replace it."""
    return _call(lambda: submitted_documents.confirm(session, application_id, kind, payload.version_id))


@router.put("/selection/{kind}", response_model=ApplicationDocuments)
def select_version(application_id: uuid.UUID, kind: DocumentKind, payload: DocumentSelectionUpdate,
                   session: Session = Depends(get_db)) -> ApplicationDocuments:
    """Selects an exact version of a library document or of this application's own document (Preparing only; 409 once
    submitted). Replaces this application's earlier selection of that kind; nothing else changes."""
    return _call(lambda: service.select_version(session, application_id, kind, payload.version_id))


@router.delete("/selection/{kind}", status_code=status.HTTP_204_NO_CONTENT)
def clear_selection(application_id: uuid.UUID, kind: DocumentKind, session: Session = Depends(get_db)) -> None:
    """Clears the selection of that kind (Preparing only). The document itself is never deleted."""
    _call(lambda: service.clear_selection(session, application_id, kind))


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_owned_document(application_id: uuid.UUID, document_id: uuid.UUID, session: Session = Depends(get_db)) -> None:
    """Deletes one of this Preparing application's own copies with all its versions. 409 for a library document, a
    submitted application, or a selected copy (clear or change the selection first); 404 if it isn't this application's."""
    _call(lambda: service.delete_owned(session, application_id, document_id))
