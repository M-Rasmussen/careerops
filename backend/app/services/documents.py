"""Document library operations (Stage 2C): create a library document from validated bytes, list, read, download.
Callers validate the bytes first (document_validation.validate). Titles, filenames and bytes are never logged."""

import re
import unicodedata
import uuid
from pathlib import PurePosixPath

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Document, DocumentFile, DocumentVersion
from app.schemas import DocumentDetail, DocumentRead, DocumentVersionRead
from app.services import document_storage as storage
from app.services.document_validation import ValidatedDocument

EXTENSIONS = {"application/pdf": "pdf", "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx"}


class DocumentNotFoundError(Exception):
    pass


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


def download_name(title: str, version_no: int, media_type: str) -> str:
    """Server-made, ASCII-only file name: "<title>-v<n>.<ext>"."""
    ascii_title = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^A-Za-z0-9_-]+", "-", ascii_title).strip("-_")[:80].strip("-_") or "document"
    return f"{slug}-v{version_no}.{EXTENSIONS[media_type]}"


_VERSION_COLUMNS = (DocumentVersion.id, DocumentVersion.document_id, DocumentVersion.version_no, DocumentVersion.original_filename,
                    DocumentFile.media_type, DocumentFile.size_bytes, DocumentVersion.page_count,
                    DocumentFile.sha256, DocumentVersion.source, DocumentVersion.created_at)


def _versions(session: Session, document_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[DocumentVersionRead]]:
    """Version metadata (never the bytes), newest first, per document."""
    out: dict[uuid.UUID, list[DocumentVersionRead]] = {i: [] for i in document_ids}
    rows = session.execute(select(*_VERSION_COLUMNS).join(DocumentFile, DocumentFile.sha256 == DocumentVersion.file_sha256)
                           .where(DocumentVersion.document_id.in_(document_ids)).order_by(DocumentVersion.version_no.desc()))
    for r in rows:
        out[r.document_id].append(DocumentVersionRead(
            id=r.id, version_no=r.version_no, original_filename=r.original_filename, media_type=r.media_type,
            size_bytes=r.size_bytes, page_count=r.page_count, sha256=r.sha256, source=r.source, created_at=r.created_at))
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
    """(bytes verified against their hash, media type, download file name)."""
    row = session.execute(select(DocumentVersion.file_sha256, DocumentVersion.version_no, Document.title, DocumentFile.media_type)
                          .join(Document, Document.id == DocumentVersion.document_id)
                          .join(DocumentFile, DocumentFile.sha256 == DocumentVersion.file_sha256)
                          .where(DocumentVersion.id == version_id)).first()
    if row is None:
        raise DocumentNotFoundError
    return storage.read(session, row.file_sha256), row.media_type, download_name(row.title, row.version_no, row.media_type)
