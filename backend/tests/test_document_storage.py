"""Stage 2C.3: document storage service (bytes in PostgreSQL, addressed by SHA-256). Synthetic bytes only."""

import hashlib
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import Engine, delete, func, select, text
from sqlalchemy.orm import Session

from app.models import Application, Document, DocumentFile, DocumentVersion
from app.services import document_storage as storage
from tests.test_document_library import DOCX, PDF, doc, draft, version

RESUME = b"%PDF-1.4\n% synthetic resume for tests\n"
LETTER = b"PK\x03\x04 synthetic cover letter for tests"


def count(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(DocumentFile)) or 0


def test_store_then_read_returns_identical_bytes(db_session: Session) -> None:
    stored = storage.store(db_session, RESUME, PDF)
    assert stored == storage.StoredFile(hashlib.sha256(RESUME).hexdigest(), len(RESUME), PDF, created=True)
    assert storage.read(db_session, stored.sha256) == RESUME
    row = db_session.get(DocumentFile, stored.sha256)
    assert "content" not in row.__dict__  # metadata queries don't load the bytes


def test_identical_bytes_are_stored_once_and_shared(db_session: Session) -> None:
    first = storage.store(db_session, RESUME, PDF)
    again = storage.store(db_session, RESUME, PDF)
    other = storage.store(db_session, LETTER, DOCX)
    assert (again.sha256, again.created) == (first.sha256, False)
    assert other.sha256 != first.sha256 and count(db_session) == 2
    a, b = doc(db_session), doc(db_session, "cover_letter")  # different documents may use the same bytes
    version(db_session, a, db_session.get(DocumentFile, first.sha256))
    version(db_session, b, db_session.get(DocumentFile, first.sha256))
    with pytest.raises(storage.StoredFileConflictError):  # same bytes claimed as another type
        storage.store(db_session, RESUME, DOCX)
    with pytest.raises(ValueError):
        storage.store(db_session, b"", PDF)


def test_missing_and_corrupted_files_are_reported(db_session: Session) -> None:
    with pytest.raises(storage.StoredFileNotFoundError):
        storage.read(db_session, "0" * 64)
    stored = storage.store(db_session, RESUME, PDF)
    # Simulate damage the database check normally prevents (e.g. a bad restore). Rolled back with the test.
    db_session.execute(text("ALTER TABLE document_files DROP CONSTRAINT ck_document_files_sha256"))
    db_session.execute(text("UPDATE document_files SET content = :c WHERE sha256 = :h"),
                       {"c": RESUME.replace(b"resume", b"RESUME"), "h": stored.sha256})
    with pytest.raises(storage.StoredFileCorruptedError):
        storage.read(db_session, stored.sha256)


def test_cleanup_never_removes_bytes_in_use(db_session: Session) -> None:
    used = storage.store(db_session, RESUME, PDF)
    unused = storage.store(db_session, LETTER, DOCX)
    leftover = storage.store(db_session, b"%PDF-1.4 orphan", PDF)
    v = version(db_session, doc(db_session), db_session.get(DocumentFile, used.sha256))
    assert storage.delete_if_unreferenced(db_session, used.sha256) is False
    assert storage.read(db_session, used.sha256) == RESUME
    assert storage.delete_if_unreferenced(db_session, unused.sha256) is True
    assert storage.delete_if_unreferenced(db_session, unused.sha256) is False  # already gone
    assert storage.purge_unreferenced(db_session) == 1  # only the orphan
    assert {r for (r,) in db_session.execute(select(DocumentFile.sha256))} == {used.sha256}
    assert db_session.get(DocumentVersion, v.id) is not None and leftover.sha256 != used.sha256


def test_a_failed_operation_leaves_nothing_behind(db_session: Session) -> None:
    """Storing joins the caller's transaction: if the caller's later step fails, the bytes go too."""
    with pytest.raises(RuntimeError):
        with db_session.begin_nested():
            storage.store(db_session, RESUME, PDF)
            raise RuntimeError("version creation failed")
    assert count(db_session) == 0
    storage.store(db_session, LETTER, DOCX)
    assert storage.delete_if_unreferenced(db_session, "f" * 64) is False  # cleanup never ends the caller's transaction
    assert count(db_session) == 1


def test_existing_documents_and_applications_are_untouched(db_session: Session) -> None:
    app = draft(db_session)
    stored = storage.store(db_session, RESUME, PDF)
    d = doc(db_session, "resume", app.id)
    v = version(db_session, d, db_session.get(DocumentFile, stored.sha256), original_filename="cv.pdf")
    storage.store(db_session, RESUME, PDF)
    storage.purge_unreferenced(db_session)
    db_session.expire_all()
    assert (db_session.get(DocumentVersion, v.id).original_filename, db_session.get(Document, d.id).application_id) == ("cv.pdf", app.id)
    assert db_session.get(Application, app.id).status == "preparing"


def test_concurrent_identical_stores_keep_one_copy(engine: Engine) -> None:
    """Separate connections (as concurrent uploads have) storing the same new bytes. Commits, so it cleans up."""
    data = b"%PDF-1.4 concurrent synthetic " + hashlib.sha256(str(id(engine)).encode()).digest()
    workers = 6
    barrier = Barrier(workers)

    def run(_: int) -> storage.StoredFile:
        with Session(engine) as s:
            barrier.wait()
            stored = storage.store(s, data, PDF)
            s.commit()
            return stored

    digest = hashlib.sha256(data).hexdigest()
    try:
        with ThreadPoolExecutor(workers) as pool:
            results = list(pool.map(run, range(workers)))
        assert {r.sha256 for r in results} == {digest} and sum(r.created for r in results) == 1
        with Session(engine) as s:
            assert storage.read(s, digest) == data
            assert s.scalar(select(func.count()).select_from(DocumentFile).where(DocumentFile.sha256 == digest)) == 1
    finally:
        with Session(engine) as s:
            s.execute(delete(DocumentFile).where(DocumentFile.sha256 == digest))
            s.commit()
