"""Applicant profile API (/api/applicant-profile; /api/profile is the AI-matching résumé). Single local user: there is
no authentication in CareerOps, so anyone who can reach the API can read this profile (it listens on 127.0.0.1)."""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import ApplicantEvidenceEntry
from app.schemas import (
    ApplicantEducationUpdate, ApplicantExperienceUpdate, ApplicantLinkUpdate, ApplicantProfileRead,
    ApplicantProfileUpdate, ApplicantProjectUpdate, ApplicantSkillUpdate, RecordOrder,
)
from app.services import applicant_profile as service
from app.services import profile_evidence as evidence
from app.services import profile_statements

router = APIRouter(prefix="/api/applicant-profile", tags=["applicant profile"])


@router.get("", response_model=ApplicantProfileRead)
def get_profile(session: Session = Depends(get_db)) -> ApplicantProfileRead:
    """The whole profile with its records and completeness. Empty (never 404) until something is saved."""
    return service.get_profile(session)


@router.patch("", response_model=ApplicantProfileRead)
def update_profile(payload: ApplicantProfileUpdate, session: Session = Depends(get_db)) -> ApplicantProfileRead:
    """Contact details and common answers. Omitted fields are unchanged; null clears a field."""
    return service.update_profile(session, payload)


class ResumePreferences(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: Annotated[str, Field(max_length=service.MAX_PREFERENCES)]


@router.get("/resume-preferences", response_model=ResumePreferences)
def get_resume_preferences(session: Session = Depends(get_db)) -> ResumePreferences:
    return ResumePreferences(text=service.resume_preferences(session))


@router.put("/resume-preferences", response_model=ResumePreferences)
def put_resume_preferences(payload: ResumePreferences, session: Session = Depends(get_db)) -> ResumePreferences:
    """Standing résumé-writing preferences for every application (the writer follows them within its factual limits)."""
    value = service.set_resume_preferences(session, payload.text)
    session.commit()
    return ResumePreferences(text=value)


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


@router.get("/statements", name="list_statements")
def list_statements(history: bool = False, session: Session = Depends(get_db)) -> list[dict[str, Any]]:
    """Professional statements (active; with `history`, superseded and retracted ones too): owner, client/context
    group, the skills each shows, provenance. Read-only."""
    return profile_statements.list_statements(session, history)


class StatementCorrection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: Annotated[str, Field(min_length=1, max_length=2000)]


def _statement_change(session: Session, change: Any) -> list[dict[str, Any]]:
    """Runs one change under the profile lock, commits, and returns every statement with its history (so the page shows
    the result and the provenance). 404 unknown statement; 409 it isn't in a state that allows that change."""
    try:
        change()
        session.commit()
    except profile_statements.StatementError as exc:
        session.rollback()
        code = status.HTTP_404_NOT_FOUND if "not found" in str(exc) else status.HTTP_409_CONFLICT
        raise HTTPException(status_code=code, detail=str(exc)) from None
    return profile_statements.list_statements(session, history=True)


@router.post("/statements/{statement_id}/correct", name="correct_statement")
def correct_statement(statement_id: uuid.UUID, payload: StatementCorrection,
                      session: Session = Depends(get_db)) -> list[dict[str, Any]]:
    """A correction in My Profile: a new active statement in the old one's place; the old one is kept as superseded
    (its provenance and the correction chain stay; Restore undoes it)."""
    return _statement_change(session, lambda: profile_statements.supersede(
        session, statement_id, payload.text, source="profile", source_detail={"via": "my_profile"}))


@router.post("/statements/{statement_id}/retract", name="retract_statement")
def retract_statement(statement_id: uuid.UUID, session: Session = Depends(get_db)) -> list[dict[str, Any]]:
    """Takes a statement out of My Profile without deleting it (kept as retracted; Restore brings it back)."""
    return _statement_change(session, lambda: profile_statements.retract(session, statement_id))


@router.post("/statements/{statement_id}/restore", name="restore_statement")
def restore_statement(statement_id: uuid.UUID, session: Session = Depends(get_db)) -> list[dict[str, Any]]:
    """Undo: a retracted statement becomes active again; a superseded one replaces its correction."""
    return _statement_change(session, lambda: profile_statements.restore(session, statement_id))


# --- Requirements to Verify: detailed experience in the applicant's own words (2D.7A; long-form since 2D.8A) ---


@router.get("/evidence/targets", name="evidence_targets")
def evidence_targets(session: Session = Depends(get_db)) -> list[dict[str, Any]]:
    """Employment and project records detailed experience can be added to, with each job's client/context groups."""
    return evidence.targets(session)


@router.get("/evidence", name="list_evidence")
def list_evidence(session: Session = Depends(get_db)) -> list[dict[str, Any]]:
    """Every saved entry (oldest first), exactly as written."""
    rows = session.scalars(select(ApplicantEvidenceEntry).order_by(ApplicantEvidenceEntry.created_at, ApplicantEvidenceEntry.id))
    return [evidence.entry_read(e) for e in rows]


@router.post("/evidence/preview", name="preview_evidence")
def preview_evidence(payload: evidence.EntryInput, session: Session = Depends(get_db)) -> dict[str, Any]:
    """What would be saved, how it will be read (statements) and what the checks found. Changes nothing."""
    try:
        p = evidence.preview(session, payload)
    except evidence.TargetError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from None
    return {"record_name": p.record_name, "group": p.group, "statements": p.statements, "issues": p.issues,
            "new_skills": p.new_skills, "base_sha256": p.base_sha256, "blocked": p.blocked}


@router.post("/evidence", name="save_evidence")
def save_evidence(payload: evidence.EntrySave, response: Response, session: Session = Depends(get_db)) -> dict[str, Any]:
    """201 saved; 200 this idempotency key was already saved (nothing changes); 409 the record changed since the
    preview; 422 blocking findings, or the record/group is gone."""
    try:
        created, entry = evidence.save(session, payload)
    except evidence.TargetError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from None
    except evidence.StaleRecordError:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                            detail="This record changed in My Profile since the preview. Review it again.") from None
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from None
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return {"saved": created, "entry": evidence.entry_read(entry)}
