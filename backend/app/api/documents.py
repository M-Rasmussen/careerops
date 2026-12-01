"""Document library API (/api/documents), Stage 2C.5: upload a library document, add versions, rename, choose masters,
delete documents and versions, list, inspect, download.
Local only (no authentication; the API listens on 127.0.0.1, and app.main refuses non-localhost Host headers and
cross-site changes); the upload also requires a binary content type. File names and contents are never logged."""

import uuid
from collections.abc import Callable
from functools import partial
from typing import Any
from urllib.parse import unquote

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.uploads import read_body, require_upload_type
from app.config import get_document_settings
from app.db import get_db
from app.schemas import DocumentDetail, DocumentKind, DocumentRead, DocumentUpdate
from app.services import document_storage as storage
from app.services import documents as service
from app.services.document_validation import DocumentRejectedError, validate

router = APIRouter(prefix="/api/documents", tags=["documents"])
NOT_FOUND = HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")


def _header_text(request: Request, name: str, max_length: int) -> str | None:
    """A percent-encoded UTF-8 header value. Names travel in headers, not the URL, because the access log records URLs."""
    raw = request.headers.get(name)
    if raw is None:
        return None
    try:
        value = unquote(raw, errors="strict") if raw.isascii() else None
    except UnicodeDecodeError:
        value = None
    if value is None or len(value) > max_length:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"{name}: percent-encode the value (at most {max_length} characters)")
    return value


async def _upload(request: Request, store: Callable[..., DocumentDetail], **kwargs: Any) -> DocumentDetail:
    """Shared by both uploads: bounded read, validation and storing in worker threads, errors as HTTP responses."""
    filename = _header_text(request, "X-Document-Filename", 1000)
    settings = get_document_settings()
    data = await read_body(request, settings.max_bytes)
    try:
        validated = await run_in_threadpool(validate, data)
        return await run_in_threadpool(store, filename=filename, data=data, validated=validated,
                                       library_limit=settings.library_max_bytes, **kwargs)
    except DocumentRejectedError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    except storage.LibraryQuotaExceededError as exc:
        raise HTTPException(status.HTTP_507_INSUFFICIENT_STORAGE, str(exc)) from None
    except service.DocumentNotFoundError:
        raise NOT_FOUND from None
    except service.DocumentConflictError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    except ValueError as exc:  # e.g. a title that is only whitespace
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"title: {exc}") from None


@router.post("", response_model=DocumentDetail, status_code=status.HTTP_201_CREATED,
             dependencies=[Depends(require_upload_type)])
async def upload_document(request: Request, kind: DocumentKind, session: Session = Depends(get_db)) -> DocumentDetail:
    """Body: the raw PDF or DOCX bytes (Content-Type application/octet-stream; the type is detected from the content).
    Headers: X-Document-Title (required) and X-Document-Filename (optional, display only), percent-encoded UTF-8.
    Creates a library document with version 1. Not marked as master."""
    title = _header_text(request, "X-Document-Title", 200)
    if not title:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "X-Document-Title: Enter a title")
    return await _upload(request, partial(service.create_document, session), kind=kind, title=title)


@router.post("/{document_id}/versions", response_model=DocumentDetail, status_code=status.HTTP_201_CREATED,
             dependencies=[Depends(require_upload_type)])
async def upload_version(request: Request, document_id: uuid.UUID, session: Session = Depends(get_db)) -> DocumentDetail:
    """Adds the next version of a document: same body and X-Document-Filename header as the first upload. 409 if the
    file is identical to the current version. Earlier versions are unchanged and still downloadable."""
    return await _upload(request, partial(service.add_version, session, document_id))


@router.patch("/{document_id}", response_model=DocumentDetail)
def update_document(document_id: uuid.UUID, payload: DocumentUpdate, session: Session = Depends(get_db)) -> DocumentDetail:
    """JSON {"title"?, "is_master"?}. is_master true makes it the master of its kind (replacing the previous one);
    false clears it. Only library documents can be the master (409 otherwise)."""
    try:
        return service.update_document(session, document_id, **payload.model_dump(exclude_unset=True))
    except service.DocumentNotFoundError:
        raise NOT_FOUND from None
    except service.DocumentConflictError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"title: {exc}") from None


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_document(document_id: uuid.UUID, session: Session = Depends(get_db)) -> None:
    """Deletes a library document, all its versions and the stored bytes nothing else uses. 409 (nothing deleted) for
    the master, a document an application has selected, or an application's own document."""
    try:
        service.delete_document(session, document_id)
    except service.DocumentNotFoundError:
        raise NOT_FOUND from None
    except service.DocumentConflictError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None


@router.delete("/versions/{version_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_version(version_id: uuid.UUID, session: Session = Depends(get_db)) -> None:
    """Deletes an earlier version of a library document. 409 for the current version (upload a newer one first, or
    delete the document) and for a version an application has selected."""
    try:
        service.delete_version(session, version_id)
    except service.DocumentNotFoundError:
        raise NOT_FOUND from None
    except service.DocumentConflictError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None


@router.get("", response_model=list[DocumentRead])
def list_documents(kind: DocumentKind | None = None, session: Session = Depends(get_db)) -> list[DocumentRead]:
    """Library documents (not application-specific ones), newest first, with their latest version's metadata."""
    return service.list_library(session, kind)


@router.get("/{document_id}", response_model=DocumentDetail)
def get_document(document_id: uuid.UUID, session: Session = Depends(get_db)) -> DocumentDetail:
    try:
        return service.get_document(session, document_id)
    except service.DocumentNotFoundError:
        raise NOT_FOUND from None


@router.get("/versions/{version_id}/content", response_class=Response,
            responses={200: {"content": {"application/pdf": {}, "application/octet-stream": {}}}})
def download_version(version_id: uuid.UUID, session: Session = Depends(get_db)) -> Response:
    """The exact stored bytes of one version, checked against their SHA-256, as an attachment."""
    try:
        content, media_type, name = service.download(session, version_id)
    except (service.DocumentNotFoundError, storage.StoredFileNotFoundError):
        raise NOT_FOUND from None
    except storage.StoredFileCorruptedError:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR,
                            "This stored file failed its integrity check and can't be downloaded. Restore it from a backup.") from None
    return Response(content, media_type=media_type, headers={
        "Content-Disposition": f'attachment; filename="{name}"', "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store",
    })
