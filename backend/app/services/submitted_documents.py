"""What was actually sent with a submitted application (Phase 5): the exact résumé and cover-letter versions the
applicant confirms, at Mark as applied or later on the application page. Confirmed rows are pinned to an immutable
version: newer versions, a new master, résumé revisions or new downloads never replace them; only the applicant's own
correction does. Without a confirmation the page proposes the latest available version, marked unconfirmed:
the application's selection, else the newest version of its own documents of that kind (downloads, copies), else the
master. Selections (intent while preparing) are untouched.

Lock order as elsewhere: application row FOR UPDATE -> the version's document FOR SHARE."""

import uuid

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (Application, ApplicationDocumentSelection, ApplicationStatus, ApplicationSubmittedDocument, Document,
                        DocumentVersion)
from app.schemas import DocumentRead, SubmittedDocumentChoice, SubmittedDocumentRead, SubmittedDocuments
from app.services.application_documents import ApplicationNotFoundError, KindMismatchError, _share_lock_version
from app.services.documents import DocumentConflictError, _read, _versions

KINDS = ("resume", "cover_letter")


def record(session: Session, application_id: uuid.UUID, kind: str, version_id: uuid.UUID | None, recorded: str) -> None:
    """Records the applicant's confirmation for `kind` (None = none was sent) in the caller's transaction (no commit). The
    caller holds the application's row lock. Refused: another application's document, a version of another kind."""
    document_id = None
    if version_id is not None:
        document, _ = _share_lock_version(session, version_id)
        if document.kind != kind:
            raise KindMismatchError(f"This version belongs to a {document.kind.replace('_', ' ')}, not a {kind.replace('_', ' ')}.")
        if document.application_id not in (None, application_id):
            raise DocumentConflictError("This document belongs to another application.")
        document_id = document.id
    values = {"document_id": document_id, "version_id": version_id, "recorded": recorded}
    try:
        with session.begin_nested():
            session.execute(insert(ApplicationSubmittedDocument)
                            .values(application_id=application_id, kind=kind, **values)
                            .on_conflict_do_update(index_elements=["application_id", "kind"],
                                                   set_={**values, "confirmed_at": func.now()}))
    except IntegrityError:  # the database's ownership/kind rules: only if the checks above were bypassed
        raise DocumentConflictError("This version can't be recorded for this application.") from None


def confirm(session: Session, application_id: uuid.UUID, kind: str, version_id: uuid.UUID | None) -> SubmittedDocuments:
    """The applicant confirms or corrects what was sent with a submitted application. 409 while it's still being
    prepared (Mark as applied records it then). Never changes the application's status."""
    try:
        status = session.scalar(select(Application.status).where(Application.id == application_id)
                                .with_for_update(of=Application))
        if status is None:
            raise ApplicationNotFoundError
        if status == ApplicationStatus.PREPARING:
            raise DocumentConflictError("This application isn't submitted yet. Choose the documents when you mark it as applied.")
        record(session, application_id, kind, version_id, "later")
        session.commit()
    except Exception:
        session.rollback()
        raise
    return read(session, application_id)


def read(session: Session, application_id: uuid.UUID) -> SubmittedDocuments:
    """Per kind: the confirmed version (or confirmed none), else the proposed latest available one (unconfirmed); and
    every version that can be chosen (the application's own documents and the library), newest first."""
    status = session.scalar(select(Application.status).where(Application.id == application_id))
    if status is None:
        raise ApplicationNotFoundError
    confirmed = {r.kind: r for r in session.scalars(select(ApplicationSubmittedDocument).where(
        ApplicationSubmittedDocument.application_id == application_id))}
    selected = {r.kind: r.version_id for r in session.scalars(select(ApplicationDocumentSelection).where(
        ApplicationDocumentSelection.application_id == application_id))}
    documents = {d.id: d for d in session.scalars(select(Document).where(
        (Document.application_id == application_id) | Document.application_id.is_(None)))}
    versions = _versions(session, list(documents))
    reads = {i: DocumentRead.model_validate(_read(d, versions[i])) for i, d in documents.items() if versions[i]}
    by_version = {v.id: (reads[i], v) for i, vs in versions.items() if i in reads for v in vs}

    items, choices = [], {}
    for kind in KINDS:
        own = sorted(((reads[i], v) for i, vs in versions.items() if i in reads and reads[i].kind == kind
                      and reads[i].application_id == application_id for v in vs), key=lambda p: p[1].created_at, reverse=True)
        library = [(reads[i], v) for i, vs in versions.items() if i in reads and reads[i].kind == kind
                   and reads[i].application_id is None for v in vs]
        library.sort(key=lambda p: (not p[0].is_master, -p[1].created_at.timestamp()))
        choices[kind] = [SubmittedDocumentChoice(document=d, version=v) for d, v in own + library]
        row = confirmed.get(kind)
        if row is not None:
            document, version = by_version.get(row.version_id, (None, None)) if row.version_id else (None, None)
            items.append(SubmittedDocumentRead(kind=kind, state="confirmed", basis=None, recorded=row.recorded,
                                               confirmed_at=row.confirmed_at, document=document, version=version))
            continue
        basis, pick = None, None
        if selected.get(kind) in by_version:
            basis, pick = "selected", by_version[selected[kind]]
        elif own:
            basis, pick = "application_document", own[0]
        elif (master := next(((d, v) for d, v in library if d.is_master), None)) is not None:
            basis, pick = "master", (master[0], versions[master[0].id][0])  # the master's latest version
        items.append(SubmittedDocumentRead(kind=kind, state="unconfirmed", basis=basis, recorded=None, confirmed_at=None,
                                           document=pick[0] if pick else None, version=pick[1] if pick else None))
    return SubmittedDocuments(application_id=application_id, submitted=status != ApplicationStatus.PREPARING,
                              items=items, choices=choices)
