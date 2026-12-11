"""Résumé preparation by the AI (background, per application). Starting it only queues work; the worker in the API
process does it (services.resume_preparation). Nothing here submits, approves or selects anything."""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.config import GenerationSettings, get_generation_settings
from app.db import get_db
from app.services import ai_usage
from app.services import resume_preparation as service
from app.services.worker import RESUME_WAKE

router = APIRouter(tags=["resume preparation"])


class PendingRequest(BaseModel):
    id: str | None  # None only for a request stored before ids existed (it can't be removed individually)
    instruction: str
    at: str | None
    unapplied: bool = False  # the last revision tried it and the check found it not applied: kept for another try


class PreparationRead(BaseModel):
    application_id: uuid.UUID
    # needs_attention = consulting (questions before the first résumé); ready_to_generate = the consultation is done
    status: Literal["not_started", "queued", "preparing", "needs_attention", "ready_to_generate", "ready", "failed"]
    task: str | None
    draft_id: uuid.UUID | None
    error: str | None
    instruction: str | None
    pending_requests: int = 0  # change requests waiting for (or in) a revision
    requests: list[PendingRequest] = []
    updated_at: datetime | None


class PreparationStart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # prepare: consult first (questions only if they'd materially help); generate: write it now, applying every
    # pending change (skips the questions; with a résumé and pending changes: the updated résumé)
    task: Literal["prepare", "generate"] = "prepare"
    model: Annotated[str, Field(min_length=1, max_length=220)] | None = None


class Restore(BaseModel):
    model_config = ConfigDict(extra="forbid")

    draft_id: uuid.UUID


def _refuse(exc: Exception) -> HTTPException:
    if isinstance(exc, service.PreparationError):
        return HTTPException(status_code=exc.status, detail=str(exc))
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc))


@router.get("/api/resume-preparations", response_model=list[PreparationRead])
def list_preparations(session: Session = Depends(get_db)) -> list[PreparationRead]:
    return [PreparationRead(**p) for p in service.list_all(session)]


@router.get("/api/applications/{application_id}/resume-preparation", response_model=PreparationRead)
def get_preparation(application_id: uuid.UUID, session: Session = Depends(get_db)) -> PreparationRead:
    return PreparationRead(**service.view(session, application_id))


@router.post("/api/applications/{application_id}/resume-preparation", response_model=PreparationRead,
             status_code=status.HTTP_202_ACCEPTED)
def start_preparation(application_id: uuid.UUID, payload: PreparationStart, session: Session = Depends(get_db),
                      settings: GenerationSettings = Depends(get_generation_settings)) -> PreparationRead:
    """Queues the work (202). Already queued or running: that work is returned (no duplicate). 404 / 409 (submitted) /
    422 (no configured model, model not allowed)."""
    try:
        prep = service.request(session, settings, application_id, task=payload.task, model_id=payload.model)
    except (service.PreparationError, ai_usage.UsageError) as exc:
        session.rollback()
        raise _refuse(exc) from None
    RESUME_WAKE.set()
    return PreparationRead(**service.read(prep, application_id))


@router.post("/api/applications/{application_id}/resume-preparation/restore", response_model=PreparationRead)
def restore_revision(application_id: uuid.UUID, payload: Restore, session: Session = Depends(get_db)) -> PreparationRead:
    """Makes an earlier revision the current résumé (nothing is deleted)."""
    try:
        prep = service.restore(session, application_id, payload.draft_id)
    except service.PreparationError as exc:
        session.rollback()
        raise _refuse(exc) from None
    return PreparationRead(**service.read(prep, application_id))


@router.delete("/api/applications/{application_id}/resume-preparation/requests/{request_id}",
               response_model=PreparationRead)
def remove_request(application_id: uuid.UUID, request_id: Annotated[str, Field(max_length=64)],
                   session: Session = Depends(get_db)) -> PreparationRead:
    """Removes one pending change (404 not pending; 409 a running revision is applying it)."""
    try:
        prep = service.remove_request(session, application_id, request_id)
    except service.PreparationError as exc:
        session.rollback()
        raise _refuse(exc) from None
    return PreparationRead(**service.read(prep, application_id))
