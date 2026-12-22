"""Application persistence logic. A row is either a draft being prepared (status 'preparing', no applied_date) or
a user-confirmed submission. Drafts never count as submitted: listings and exports exclude them unless asked."""

import uuid
from datetime import date, datetime, timezone
from typing import Literal

from sqlalchemy import Select, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Application, ApplicationStatus, DiscoveredJob, Job
from app.schemas import ApplicationCreate, ApplicationPreparation, ApplicationUpdate
from app.services import submitted_documents
from app.services.applicant_info import ensure_snapshot
from app.services.discovery import ATS_PROVIDERS, job_detail
from app.services.documents import DocumentChoiceRequired, release_application_documents
from app.services.job_insights import required_experience

PREPARING = ApplicationStatus.PREPARING.value


class JobNotFoundError(Exception):
    pass


class DuplicateApplicationError(Exception):
    pass


class JobNotSavedError(Exception):
    pass


class AlreadySubmittedError(Exception):
    def __init__(self, application_id: uuid.UUID) -> None:
        super().__init__(application_id)
        self.application_id = application_id


class DraftNotEditableError(Exception):
    pass


def _check_dates(applied: date, follow_up: date | None) -> None:
    """Shared by create and update; the DB CHECK constraint is the final safeguard."""
    if follow_up is not None and follow_up < applied:
        raise ValueError("follow_up_date cannot be before applied_date")


def create_application(session: Session, data: ApplicationCreate) -> Application:
    _check_dates(data.applied_date, data.follow_up_date)
    if session.get(Job, data.job_id) is None:
        raise JobNotFoundError
    values = data.model_dump(exclude={"submission_confirmed", "documents"})
    # psycopg dumps Enum members by name, so store the plain value.
    values["status"] = data.status.value
    draft = session.scalar(
        select(Application).where(Application.job_id == data.job_id, Application.status == PREPARING).with_for_update(of=Application)
    )
    if draft is not None:
        # The user explicitly confirmed submitting (submission_confirmed): the draft becomes that submission, keeping
        # one record per job and its preparation_started_at.
        for field, value in values.items():
            setattr(draft, field, value)
        application = draft
    else:
        application = Application(**values)
        session.add(application)
    try:
        session.flush()
    except IntegrityError:
        # Only the unique job_id constraint can fail here; inputs are already validated.
        session.rollback()
        raise DuplicateApplicationError from None
    try:
        for kind, version_id in (data.documents or {}).items():  # what was sent, as confirmed: pinned versions
            submitted_documents.record(session, application.id, kind, version_id, "at_submission")
        session.commit()
    except Exception:
        session.rollback()  # nothing is submitted when a document can't be recorded
        raise
    session.refresh(application)
    return application


def get_application(session: Session, application_id: uuid.UUID) -> Application | None:
    return session.get(Application, application_id)


def update_application(
    session: Session, application: Application, data: ApplicationUpdate
) -> Application:
    if application.status == PREPARING:
        # Editing would let a draft gain a status/date without the explicit submission confirmation.
        raise DraftNotEditableError
    values = data.model_dump(exclude_unset=True)
    # Validate the merged result before touching the ORM object, so a rejected update leaves no dirty state.
    _check_dates(
        values.get("applied_date", application.applied_date),
        values.get("follow_up_date", application.follow_up_date),
    )
    if "status" in values:
        values["status"] = values["status"].value
    for field, value in values.items():
        setattr(application, field, value)
    session.commit()
    session.refresh(application)
    return application


DocumentChoice = Literal["delete", "keep"]


class SubmittedApplicationProtected(Exception):
    pass


def delete_application(session: Session, application: Application, documents: DocumentChoice | None = None) -> None:
    """Deletes a Preparing draft, and deletes or keeps (`documents`) the documents it owns, in one transaction.
    Submitted applications are never deleted (SubmittedApplicationProtected): the status is read under the row lock, so
    a concurrent submission either commits first (and is seen) or waits for the deletion. A draft that owns documents
    and gets no choice raises documents.DocumentChoiceRequired. Either refusal changes nothing."""
    try:
        status = session.scalar(select(Application.status).where(Application.id == application.id)
                                .with_for_update(of=Application))  # lock order: application first
        if status != PREPARING:
            raise SubmittedApplicationProtected
        release_application_documents(session, application.id, documents)
        session.delete(application)
        session.commit()
    except Exception:
        session.rollback()
        raise


def filtered_applications(
    status: ApplicationStatus | None = None,
    company: str | None = None,
    applied_from: date | None = None,
    applied_to: date | None = None,
) -> Select[tuple[Application]]:
    """Newest-applied-first query with optional filters; shared by list and export. Drafts ('preparing') are
    excluded unless that status is requested explicitly."""
    stmt = select(Application).order_by(
        Application.applied_date.desc(), Application.created_at.desc(), Application.id.desc()
    )
    if status is not None:
        stmt = stmt.where(Application.status == status.value)
    else:
        stmt = stmt.where(Application.status != PREPARING)
    if company:
        stmt = stmt.where(Application.job.has(Job.company.icontains(company, autoescape=True)))
    if applied_from is not None:
        stmt = stmt.where(Application.applied_date >= applied_from)
    if applied_to is not None:
        stmt = stmt.where(Application.applied_date <= applied_to)
    return stmt


def list_applications(
    session: Session, stmt: Select[tuple[Application]], limit: int | None = None, offset: int = 0
) -> list[Application]:
    return list(session.scalars(stmt.limit(limit).offset(offset)))


def start_draft(session: Session, job_id: uuid.UUID) -> tuple[Application, bool]:
    """Returns the job's draft, creating it (with its copy of My Profile) if needed: (draft, created). Never creates a
    submission and never touches an existing submitted application. Idempotent and safe under concurrent requests: the job row lock
    serializes starts (and unsaves) for one job, and the unique job_id index is the final guard."""
    job = session.scalar(select(Job).where(Job.id == job_id).with_for_update())
    if job is None:
        raise JobNotFoundError
    if job.unsaved_at is not None:
        raise JobNotSavedError
    inserted = session.scalar(
        insert(Application)
        .values(id=uuid.uuid4(), job_id=job_id, status=PREPARING, preparation_started_at=datetime.now(timezone.utc))
        .on_conflict_do_nothing(index_elements=[Application.job_id])
        .returning(Application.id)
    )
    application = session.scalar(
        select(Application).where(Application.job_id == job_id).execution_options(populate_existing=True)
    )
    assert application is not None
    if application.status != PREPARING:
        session.rollback()
        raise AlreadySubmittedError(application.id)
    try:
        ensure_snapshot(session, application)  # the draft's own copy of My Profile, committed together with it
        session.commit()
    except Exception:
        session.rollback()  # no draft without its copy
        raise
    return application, inserted is not None


def get_preparation(session: Session, application_id: uuid.UUID) -> ApplicationPreparation | None:
    """The application with its saved job and the discovered posting it was saved from (employer ATS first)."""
    application = session.get(Application, application_id)
    if application is None:
        return None
    lead_id = session.scalar(
        select(DiscoveredJob.id)
        .where(DiscoveredJob.saved_job_id == application.job_id)
        .order_by(DiscoveredJob.provider.in_(ATS_PROVIDERS).desc(), DiscoveredJob.last_seen_at.desc())
        .limit(1)
    )
    posting = job_detail(session, lead_id) if lead_id else None
    return ApplicationPreparation.model_validate(application).model_copy(update={
        "posting": posting,
        "experience_required": posting.experience_required if posting else required_experience(application.job.description),
    })


class DraftDeletionRefused(Exception):
    """Nothing was deleted: an id isn't an existing Preparing draft."""


def delete_drafts(session: Session, ids: list[uuid.UUID], apply: bool,
                  documents: DocumentChoice | None = None) -> list[dict[str, str]]:
    """Maintenance: deletes exactly the given Preparing drafts in one transaction, or nothing at all if any id is
    missing or not a draft (submitted applications can never be removed this way). Jobs stay saved; a draft's applicant
    information and document selections go with it, and its own documents are deleted or kept per `documents` (required
    if any draft owns documents). Dry run unless `apply`."""
    rows = {a.id: a for a in session.scalars(select(Application).where(Application.id.in_(ids))
                                             .order_by(Application.id).with_for_update(of=Application))}
    missing = [str(i) for i in ids if i not in rows]
    submitted = [str(i) for i, a in rows.items() if a.status != PREPARING]
    if missing or submitted:
        session.rollback()
        raise DraftDeletionRefused(f"Refused; nothing deleted. Not found: {missing or 'none'}. Not drafts: {submitted or 'none'}.")
    report = [{"id": str(a.id), "status": a.status, "job_id": str(a.job_id), "company": a.job.company, "title": a.job.title}
              for a in rows.values()]
    try:
        for a, line in zip(rows.values(), report):
            line["documents"] = str(release_application_documents(session, a.id, documents))
            session.delete(a)
    except DocumentChoiceRequired:
        session.rollback()
        raise DraftDeletionRefused("Refused; nothing deleted. A draft owns documents: pass --documents delete or "
                                   "--documents keep.") from None
    except Exception:
        session.rollback()
        raise
    if apply:
        session.commit()
    else:
        session.rollback()
    return report
