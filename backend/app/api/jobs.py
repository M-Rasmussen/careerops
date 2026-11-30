import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.orm import Session

from app.db import get_db
from app.schemas import ApplicationDraftStart, ApplicationRead, JobCreate, JobRead
from app.services import applications as application_service
from app.services import jobs as job_service

router = APIRouter(prefix="/api/jobs", tags=["jobs"])


@router.post("", response_model=JobRead, status_code=status.HTTP_201_CREATED)
def create_job(payload: JobCreate, session: Session = Depends(get_db)) -> JobRead:
    return JobRead.model_validate(job_service.create_job(session, payload))


@router.get("", response_model=list[JobRead], description="Active saved jobs (unsaved jobs are excluded).")
def list_jobs(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    session: Session = Depends(get_db),
) -> list[JobRead]:
    return [JobRead.model_validate(j) for j in job_service.list_jobs(session, limit, offset)]


@router.get("/{job_id}", response_model=JobRead)
def get_job(job_id: uuid.UUID, session: Session = Depends(get_db)) -> JobRead:
    job = job_service.get_job(session, job_id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found")
    return JobRead.model_validate(job)


@router.post("/{job_id}/unsave", response_model=JobRead)
def unsave_job(job_id: uuid.UUID, session: Session = Depends(get_db)) -> JobRead:
    """Remove from Saved Jobs (not a delete). Idempotent. 409 if an application is recorded for the job."""
    try:
        return JobRead.model_validate(job_service.unsave_job(session, job_id))
    except job_service.JobNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found") from None
    except job_service.HasApplicationError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This job has a recorded application, so it stays in your tracker. Manage it on the Applications page.",
        ) from None


@router.post(
    "/{job_id}/application-draft",
    response_model=ApplicationDraftStart,
    responses={200: {"description": "Existing draft returned"}, 201: {"description": "Draft created"}},
)
def start_application_draft(job_id: uuid.UUID, response: Response, session: Session = Depends(get_db)) -> ApplicationDraftStart:
    """Start (or continue) preparing an application for a saved job. Creates a 'preparing' draft, never a
    submission; repeated or concurrent calls return the same draft. 409 if the job isn't saved or already has a
    submitted application (that record is returned untouched as `application_id`)."""
    try:
        draft, created = application_service.start_draft(session, job_id)
    except application_service.JobNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Job not found") from None
    except application_service.JobNotSavedError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This job isn't in Saved Jobs. Save it again to start or continue its application.",
        ) from None
    except application_service.AlreadySubmittedError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"message": "An application for this job is already recorded as submitted.",
                    "application_id": str(exc.application_id)},
        ) from None
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return ApplicationDraftStart(
        created=created, preparation_url=f"/applications/drafts/{draft.id}", application=ApplicationRead.model_validate(draft)
    )
