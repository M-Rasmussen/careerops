"""Application-specific applicant information (/api/applications/{id}/applicant-info). Created by Start Application
(POST /api/jobs/{job_id}/application-draft); there is no separate initialization endpoint. Edits change only this
application. Single local user: no authentication (the API listens on 127.0.0.1)."""

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.db import get_db
from app.schemas import ApplicantInfoComparison, ApplicantInfoRead, ApplicantInfoRefresh, ApplicantInfoUpdate
from app.services import applicant_info as service

router = APIRouter(prefix="/api/applications/{application_id}/applicant-info", tags=["applications"])


def _call(fn: Any) -> Any:
    try:
        return fn()
    except service.InfoNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No applicant information for this application") from None
    except service.NotEditableError:
        raise HTTPException(status.HTTP_409_CONFLICT, "This application is recorded as submitted, so its applicant "
                                                      "information can't be changed.") from None
    except service.VersionConflictError:
        raise HTTPException(status.HTTP_409_CONFLICT, "This applicant information was changed elsewhere (for example "
                                                      "in another tab). Reload to get the latest version.") from None
    except service.SourceGoneError:
        raise HTTPException(status.HTTP_409_CONFLICT, "A selected record is no longer in My Profile. Compare again.") from None
    except ValidationError as exc:  # the merged result breaks a rule (e.g. a duplicate skill); values never echoed
        detail = [{"loc": ["body", *e["loc"]], "msg": e["msg"].removeprefix("Value error, "), "type": e["type"]}
                  for e in exc.errors(include_input=False)]
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail) from None
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None


@router.get("", response_model=ApplicantInfoRead)
def get_info(application_id: uuid.UUID, session: Session = Depends(get_db)) -> Any:
    """The application's copy of the applicant profile, its version and completeness."""
    return _call(lambda: service.get_info(session, application_id))


@router.patch("", response_model=ApplicantInfoRead)
def update_info(application_id: uuid.UUID, payload: ApplicantInfoUpdate, session: Session = Depends(get_db)) -> Any:
    """Saves sections of this application's copy only (never My Profile). 409 if `version` is stale or the application
    is submitted."""
    return _call(lambda: service.update_info(session, application_id, payload))


@router.get("/compare", response_model=ApplicantInfoComparison)
def compare(application_id: uuid.UUID, session: Session = Depends(get_db)) -> Any:
    """Differences between this copy and My Profile now (read-only)."""
    return _call(lambda: service.compare(session, application_id))


@router.post("/refresh", response_model=ApplicantInfoRead)
def refresh(application_id: uuid.UUID, payload: ApplicantInfoRefresh, session: Session = Depends(get_db)) -> Any:
    """Copies only the selected My Profile fields and records into this application."""
    return _call(lambda: service.refresh(session, application_id, payload))
