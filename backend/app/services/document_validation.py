"""Checks that bytes are a safe, supported document (PDF or DOCX) before they are stored. Reuses the resume importer's
file checks (resume/files.py): type from content, structure, encrypted/password-protected files, macro-enabled
documents and templates, unsafe or oversized DOCX archives, and parsing in an isolated, time/memory-limited process.
Files without extractable text (e.g. scans) are rejected; there is no OCR."""

from dataclasses import dataclass

from app.config import get_document_settings
from app.services.resume import files

MEDIA_TYPES = {"pdf": "application/pdf", "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}


class DocumentRejectedError(ValueError):
    """A user-facing reason the file can't be stored. Never includes document contents."""


@dataclass(frozen=True)
class ValidatedDocument:
    media_type: str
    page_count: int | None  # PDFs only


def validate(data: bytes) -> ValidatedDocument:
    """Raises DocumentRejectedError for anything that isn't a readable PDF or DOCX within the size limit."""
    limit = get_document_settings().max_bytes
    if len(data) > limit:  # checked first: oversized files are never parsed
        raise DocumentRejectedError(f"The file is larger than {limit / (1024 * 1024):.0f} MB.")
    try:
        doc = files.extract_isolated(data)
    except files.ResumeFileError as exc:
        raise DocumentRejectedError(str(exc)) from None
    return ValidatedDocument(MEDIA_TYPES[doc.kind], doc.pages)
