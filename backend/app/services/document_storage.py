"""Immutable document bytes in PostgreSQL (`document_files`), addressed by their SHA-256.

Callers must pass bytes that have already been validated as a PDF or DOCX (type detected from the content, size within
limits); this layer stores and returns bytes and knows nothing about file formats or quotas.

No function here commits: the caller owns the transaction, so storing bytes and creating the version that uses them
happen together or not at all. Bytes are never logged. The database also checks each stored file against its hash
(migration 0017); the check on read catches damage that bypassed it (for example a bad restore).
"""

import hashlib
from dataclasses import dataclass

from sqlalchemy import delete, exists, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import DocumentFile, DocumentVersion


class StoredFileNotFoundError(Exception):
    pass


class StoredFileCorruptedError(Exception):
    """The stored bytes no longer match their hash or size."""


class StoredFileConflictError(Exception):
    """The same bytes are already stored with a different media type."""


@dataclass(frozen=True)
class StoredFile:
    sha256: str
    size_bytes: int
    media_type: str
    created: bool  # False: identical bytes were already stored


def store(session: Session, data: bytes, media_type: str) -> StoredFile:
    """Stores the bytes once and returns their identity. Identical bytes (also from concurrent transactions) resolve to
    the same row: the insert does nothing on a conflicting hash and waits for a concurrent insert of it to finish."""
    if not data:
        raise ValueError("A document can't be empty")
    digest = hashlib.sha256(data).hexdigest()
    for _ in range(2):  # the second pass only runs if a cleanup removed the row between the two statements
        created = session.execute(
            insert(DocumentFile).values(sha256=digest, content=data, size_bytes=len(data), media_type=media_type)
            .on_conflict_do_nothing(index_elements=["sha256"]).returning(DocumentFile.sha256)
        ).scalar() is not None
        # KEY SHARE lock: the row can't be deleted (by a cleanup) before the caller's transaction ends.
        stored = session.scalar(select(DocumentFile.media_type).where(DocumentFile.sha256 == digest).with_for_update(key_share=True))
        if stored is not None:
            break
    if stored != media_type:
        raise StoredFileConflictError
    return StoredFile(digest, len(data), media_type, created)


def read(session: Session, sha256: str) -> bytes:
    """The stored bytes, verified against their hash and size."""
    row = session.execute(select(DocumentFile.content, DocumentFile.size_bytes).where(DocumentFile.sha256 == sha256)).first()
    if row is None:
        raise StoredFileNotFoundError
    content = bytes(row.content)
    if len(content) != row.size_bytes or hashlib.sha256(content).hexdigest() != sha256:
        raise StoredFileCorruptedError
    return content


def _unreferenced(sha256_column: object) -> object:
    return ~exists().where(DocumentVersion.file_sha256 == sha256_column)


def delete_if_unreferenced(session: Session, sha256: str) -> bool:
    """Deletes the stored bytes if no document version uses them. True if deleted; False if still in use or absent.
    A version created concurrently is caught by the foreign key; the savepoint keeps the caller's transaction usable."""
    try:
        with session.begin_nested():
            deleted = session.execute(
                delete(DocumentFile).where(DocumentFile.sha256 == sha256, _unreferenced(DocumentFile.sha256))
                .returning(DocumentFile.sha256)
            ).scalar()
    except IntegrityError:
        return False
    return deleted is not None


def purge_unreferenced(session: Session) -> int:
    """Deletes every stored file no version uses; returns how many. Safe to run at any time."""
    try:
        with session.begin_nested():
            return len(session.execute(
                delete(DocumentFile).where(_unreferenced(DocumentFile.sha256)).returning(DocumentFile.sha256)
            ).all())
    except IntegrityError:  # a version was created at the same moment: nothing deleted, try again later
        return 0


# --- Library quota: total size of unique stored files (identical bytes count once) ---

QUOTA_LOCK = 0x43_4F_44_4F_43_51  # pg advisory lock key ("CODOCQ"), held until the caller's transaction ends


class LibraryQuotaExceededError(Exception):
    pass


def usage(session: Session) -> int:
    """Bytes used by stored files that a document version uses (each unique file once). Unused rows don't count:
    they never stop an upload, and purge_unreferenced removes them."""
    return session.scalar(select(func.coalesce(func.sum(DocumentFile.size_bytes), 0))
                          .where(~_unreferenced(DocumentFile.sha256))) or 0


def store_within_quota(session: Session, data: bytes, media_type: str, limit: int) -> StoredFile:
    """`store`, for bytes the caller will reference from a version in the same transaction, refusing new bytes that
    would take the library past `limit`. Bytes some version already uses cost nothing. Concurrent uploads queue on a
    transaction-level advisory lock, so two can't both pass the check and overshoot. Doesn't commit; the lock is
    released when the caller's transaction ends."""
    session.execute(select(func.pg_advisory_xact_lock(QUOTA_LOCK)))
    digest = hashlib.sha256(data).hexdigest()
    in_use = session.scalar(select(exists().where(DocumentVersion.file_sha256 == digest)))
    if not in_use and usage(session) + len(data) > limit:
        raise LibraryQuotaExceededError(
            f"The document library is full ({limit / (1024 * 1024):.0f} MB). Delete documents you no longer need first.")
    return store(session, data, media_type)
