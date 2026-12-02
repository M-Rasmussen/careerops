"""Applicant profile API (/api/applicant-profile; /api/profile is the AI-matching résumé). Single local user: there is
no authentication in CareerOps, so anyone who can reach the API can read this profile (it listens on 127.0.0.1)."""

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from app.db import get_db
from app.schemas import (
    ApplicantEducationUpdate, ApplicantExperienceUpdate, ApplicantLinkUpdate, ApplicantProfileRead,
    ApplicantProfileUpdate, ApplicantProjectUpdate, ApplicantSkillUpdate, RecordOrder,
)
from app.services import applicant_profile as service

router = APIRouter(prefix="/api/applicant-profile", tags=["applicant profile"])


@router.get("", response_model=ApplicantProfileRead)
def get_profile(session: Session = Depends(get_db)) -> ApplicantProfileRead:
    """The whole profile with its records and completeness. Empty (never 404) until something is saved."""
    return service.get_profile(session)


@router.patch("", response_model=ApplicantProfileRead)
def update_profile(payload: ApplicantProfileUpdate, session: Session = Depends(get_db)) -> ApplicantProfileRead:
    """Contact details and common answers. Omitted fields are unchanged; null clears a field."""
    return service.update_profile(session, payload)


def _call(fn: Any) -> Any:
    try:
        return fn()
    except service.RecordNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Record not found") from None
    except service.DuplicateRecordError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from None
    except ValidationError as exc:  # a PATCH whose merged record is invalid
        detail = [{"loc": ["body", *e["loc"]], "msg": e["msg"].removeprefix("Value error, "), "type": e["type"]}
                  for e in exc.errors(include_input=False)]
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=detail) from None
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from None


def _register(name: str, update: type[BaseModel]) -> None:
    c = service.COLLECTIONS[name]
    create, read = c.create, c.read

    @router.get(f"/{name}", response_model=list[read], name=f"list_{name}")
    def list_records(session: Session = Depends(get_db)) -> Any:
        return service.list_records(session, name)

    @router.post(f"/{name}", response_model=read, status_code=status.HTTP_201_CREATED, name=f"create_{name}")
    def create_record(payload: create, session: Session = Depends(get_db)) -> Any:  # type: ignore[valid-type]
        return _call(lambda: service.create_record(session, name, payload))

    if c.ordered:
        @router.put(f"/{name}/order", response_model=list[read], name=f"reorder_{name}")
        def reorder(payload: RecordOrder, session: Session = Depends(get_db)) -> Any:
            """Every record id exactly once, in the new order."""
            return _call(lambda: service.reorder(session, name, payload.ids))

    @router.patch(f"/{name}/{{record_id}}", response_model=read, name=f"update_{name}")
    def update_record(record_id: uuid.UUID, payload: update, session: Session = Depends(get_db)) -> Any:  # type: ignore[valid-type]
        return _call(lambda: service.update_record(session, name, record_id, payload))

    @router.delete(f"/{name}/{{record_id}}", status_code=status.HTTP_204_NO_CONTENT, name=f"delete_{name}")
    def delete_record(record_id: uuid.UUID, session: Session = Depends(get_db)) -> None:
        _call(lambda: service.delete_record(session, name, record_id))


for _name, _update in (("links", ApplicantLinkUpdate), ("education", ApplicantEducationUpdate),
                       ("experience", ApplicantExperienceUpdate), ("skills", ApplicantSkillUpdate),
                       ("projects", ApplicantProjectUpdate)):
    _register(_name, _update)
