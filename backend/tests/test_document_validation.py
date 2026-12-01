"""Stage 2C.4: document validation (reusing the resume importer's file checks) and the library quota. Synthetic files only.
File-format edge cases (zip bombs, entity tricks, scans, page limits) are covered in test_resume_import.py; these tests
check that documents go through the same checks."""

import hashlib
import threading

import pytest
from sqlalchemy import Engine, delete, func, select
from sqlalchemy.orm import Session

from app.models import Document, DocumentFile, DocumentVersion
from app.services import document_storage as storage
from app.services.document_validation import MEDIA_TYPES, DocumentRejectedError, ValidatedDocument, validate
from tests.resume_fixtures import FICTIONAL_RESUME, make_docx, make_pdf, para, resume_docx
from tests.test_document_library import doc, version
from tests.test_resume_import import _encrypted

PDF, DOCX = MEDIA_TYPES["pdf"], MEDIA_TYPES["docx"]
TEXT = para("A fictional cover letter with enough text to be read as a document.")


def test_valid_pdf_and_docx() -> None:
    pdf = validate(make_pdf([FICTIONAL_RESUME[:12], FICTIONAL_RESUME[12:]]))
    assert (pdf.media_type, pdf.page_count) == (PDF, 2)
    assert validate(resume_docx()) == ValidatedDocument(DOCX, None)


@pytest.mark.parametrize(("data", "reason"), [
    (b"plain text pretending to be a resume", "Unsupported file"),
    (b"%PDF-1.4\nnot really a pdf", "damaged"),
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 100, "legacy .doc"),
    (make_docx(TEXT, extra={"../escape.xml": b"x"}), "unsafe file paths"),
    (make_docx(TEXT, content_type="application/vnd.ms-word.document.macroEnabled.main+xml"), "Macro-enabled"),
    (make_pdf([[], []]), "scanned image"),
])
def test_unsupported_unsafe_and_unreadable_files_are_rejected(data: bytes, reason: str) -> None:
    with pytest.raises(DocumentRejectedError, match=reason):
        validate(data)


def test_password_protected_pdf_is_rejected() -> None:
    with pytest.raises(DocumentRejectedError, match="password-protected"):
        validate(_encrypted("open-sesame"))


def test_size_limit_is_configurable_and_checked_before_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    data = make_pdf([FICTIONAL_RESUME])
    monkeypatch.setenv("DOCUMENT_MAX_BYTES", str(len(data) - 1))
    with pytest.raises(DocumentRejectedError, match="larger than"):
        validate(data)
    monkeypatch.setenv("DOCUMENT_MAX_BYTES", str(len(data)))
    assert validate(data).media_type == PDF


def test_resume_import_limit_is_separate(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.config import get_document_settings, get_resume_max_bytes
    monkeypatch.setenv("DOCUMENT_MAX_BYTES", "1000")
    assert get_resume_max_bytes() == 5 * 1024 * 1024 and get_document_settings().max_bytes == 1000
    monkeypatch.delenv("DOCUMENT_MAX_BYTES")
    assert get_document_settings().library_max_bytes == 250 * 1024 * 1024


def test_quota_counts_unique_bytes_and_refuses_new_ones_past_the_limit(db_session: Session) -> None:
    a, b = b"%PDF-1.4 synthetic A" * 10, b"%PDF-1.4 synthetic B" * 10
    limit = storage.usage(db_session) + len(a) + 10
    stored = storage.store_within_quota(db_session, a, PDF, limit)
    version(db_session, doc(db_session), db_session.get(DocumentFile, stored.sha256))  # as an upload does
    assert storage.store_within_quota(db_session, a, PDF, limit).created is False  # bytes in use cost nothing more
    with pytest.raises(storage.LibraryQuotaExceededError, match="library is full"):
        storage.store_within_quota(db_session, b, PDF, limit)
    assert db_session.get(DocumentFile, hashlib.sha256(b).hexdigest()) is None  # nothing stored, nothing deleted
    assert db_session.get(DocumentFile, hashlib.sha256(a).hexdigest()) is not None


def test_unused_stored_bytes_do_not_consume_quota(db_session: Session) -> None:
    """A stored file no version uses (only a failed path could leave one) neither blocks uploads nor rides free."""
    orphan, other = b"%PDF-1.4 orphan " * 8, b"%PDF-1.4 other " * 8
    storage.store(db_session, orphan, PDF)
    limit = storage.usage(db_session) + len(other)
    assert storage.usage(db_session) == limit - len(other)  # the orphan isn't counted
    stored = storage.store_within_quota(db_session, other, PDF, limit)  # fits despite the orphan
    version(db_session, doc(db_session), db_session.get(DocumentFile, stored.sha256))
    with pytest.raises(storage.LibraryQuotaExceededError):  # re-using the orphan's bytes is charged like new bytes
        storage.store_within_quota(db_session, orphan, PDF, limit)


def test_a_failed_upload_releases_its_quota(db_session: Session) -> None:
    before = storage.usage(db_session)
    with pytest.raises(RuntimeError):
        with db_session.begin_nested():
            storage.store_within_quota(db_session, b"%PDF-1.4 rolled back", PDF, before + 100)
            raise RuntimeError("version creation failed")
    assert storage.usage(db_session) == before


def test_concurrent_uploads_cannot_overshoot_the_quota(engine: Engine) -> None:
    """Two uploads with room for one. The second waits for the first's transaction, then sees its file and is refused.
    Without the lock it would pass the check at the same time and overshoot. Separate connections; commits, so it
    cleans up."""
    first, second = (f"%PDF-1.4 concurrent quota file {i} ".encode() * 4 for i in range(2))
    digests = [hashlib.sha256(f).hexdigest() for f in (first, second)]
    with Session(engine) as s:
        limit = storage.usage(s) + len(first)
    result: list[object] = []

    def upload_second() -> None:
        with Session(engine) as s:
            try:
                storage.store_within_quota(s, second, PDF, limit)
                s.commit()
                result.append("stored")
            except storage.LibraryQuotaExceededError as exc:
                result.append(exc)

    try:
        with Session(engine) as a:
            stored = storage.store_within_quota(a, first, PDF, limit)  # holds the quota lock until commit
            version(a, doc(a), a.get(DocumentFile, stored.sha256))
            other = threading.Thread(target=upload_second)
            other.start()
            other.join(timeout=1.0)
            assert other.is_alive() and result == []  # waiting for the first upload's transaction
            a.commit()
        other.join(timeout=10)
        assert len(result) == 1 and isinstance(result[0], storage.LibraryQuotaExceededError)
        with Session(engine) as s:
            assert s.scalar(select(func.count()).select_from(DocumentFile).where(DocumentFile.sha256.in_(digests))) == 1
    finally:
        with Session(engine) as s:
            s.execute(delete(Document).where(Document.id.in_(select(DocumentVersion.document_id).where(DocumentVersion.file_sha256.in_(digests)))))
            s.execute(delete(DocumentFile).where(DocumentFile.sha256.in_(digests)))
            s.commit()
