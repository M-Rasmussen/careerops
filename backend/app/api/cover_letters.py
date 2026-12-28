"""An application's cover letter (services/cover_letters). Writing starts only here, on the applicant's explicit Generate
/ Update click, and runs in the background (clients poll GET). Every route is scoped to the application in the URL
(another application's draft is 404) and keeps the localhost / CSRF protections of every other route. No secrets,
contact details or provider error bodies are returned."""

import uuid
from collections.abc import Callable
import datetime as dt
from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Path, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.agent import pricing
from app.agent.provider import ModelProvider
from app.agent.resume_draft import ValidationReport
from app.api.document_drafts import RenderedDocument, get_generation_provider, get_price_catalog
from app.config import GenerationSettings, get_document_settings, get_generation_settings
from app.db import get_db, get_session_factory
from app.schemas import DocumentDraftSummary
from app.services import ai_usage
from app.services import cover_letters as service
from app.services.application_documents import ApplicationNotFoundError
from app.services.document_drafts import DraftConflictError, DraftEditError, DraftNotFoundError
from app.services.document_storage import LibraryQuotaExceededError
from app.services.document_validation import DocumentRejectedError
from app.services.documents import DocumentConflictError
from app.services.resume_generation import GenerationInputError
from app.services.resume_render import RenderError

router = APIRouter(prefix="/api/applications/{application_id}/cover-letter", tags=["cover letters"])


class CoverLetterDraftRead(DocumentDraftSummary):
    version: int  # send back with an edit or download; a stale one is refused (409)
    editable: bool
    prompt_version: str
    paragraphs: list[str]  # the body, in order (header, date, greeting and closing are added when rendering)
    edited: list[bool]  # per paragraph: changed by the applicant (their own words aren't checked as claims)
    report: ValidationReport  # advisory checks of the saved text


class CoverLetterRequest(BaseModel):
    id: str
    verbatim: str  # the applicant's message, as written
    instruction: str  # what to change in the cover letter, in one sentence
    message_id: str | None = None
    at: str | None = None


class CoverLetterRead(BaseModel):
    current: CoverLetterDraftRead | None  # the letter the workspace shows (None: not written yet)
    restored: bool  # the current letter is an earlier revision made current with Restore
    generating: DocumentDraftSummary | None  # being written now
    failed: DocumentDraftSummary | None  # the latest attempt failed (the current letter is unchanged)
    history: list[DocumentDraftSummary]  # every written letter, newest first
    requests: list[CoverLetterRequest]  # changes from the conversation, waiting for Update cover letter
    preparing: bool  # False: the application is submitted (read-only)


class WriteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task: Literal["generate", "revise"] = "generate"  # revise = the current letter with the pending changes
    idempotency_key: uuid.UUID  # one per click: a repeat returns the same draft


class EditRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Annotated[int, Field(ge=1)]
    text: Annotated[str, Field(min_length=1, max_length=20_000)]  # paragraphs separated by blank lines


class RestoreRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    draft_id: uuid.UUID


class DownloadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Annotated[int, Field(ge=1)]  # the saved revision the applicant is looking at
    date: dt.date | None = None  # the applicant's calendar day (their browser), for the letter's date


def _errors(fn: Callable[[], Any]) -> Any:
    try:
        return fn()
    except (DraftNotFoundError, ApplicationNotFoundError):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Cover letter or application not found") from None
    except (DraftConflictError, DocumentConflictError) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from None
    except (DraftEditError, ai_usage.ModelNotAllowedError, GenerationInputError, RenderError,
            DocumentRejectedError) as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from None
    except LibraryQuotaExceededError as exc:
        raise HTTPException(status_code=status.HTTP_507_INSUFFICIENT_STORAGE, detail=str(exc)) from None


def _state(session: Session, application_id: uuid.UUID) -> CoverLetterRead:
    return CoverLetterRead.model_validate(_errors(lambda: service.state(session, application_id)))


@router.get("", response_model=CoverLetterRead)
def get_cover_letter(application_id: uuid.UUID, session: Session = Depends(get_db)) -> CoverLetterRead:
    return _state(session, application_id)


@router.post("", response_model=CoverLetterRead, status_code=status.HTTP_202_ACCEPTED)
def write_cover_letter(
    application_id: uuid.UUID, payload: WriteRequest, response: Response, background: BackgroundTasks,
    session: Session = Depends(get_db), factory: Callable[[], Session] = Depends(get_session_factory),
    settings: GenerationSettings = Depends(get_generation_settings),
    provider: ModelProvider | None = Depends(get_generation_provider),
    catalog: pricing.PriceCatalog | None = Depends(get_price_catalog),
) -> CoverLetterRead:
    """202: writing started (poll GET). 200: this idempotency key already started it. 409 already being written / no
    letter or no pending changes to revise / submitted; 422 no writer model or nothing in My Profile to write from."""
    started = _errors(lambda: service.start(session, factory, settings, application_id, payload.task,
                                            payload.idempotency_key, catalog=catalog, provider=provider))
    if started.run is None:
        response.status_code = status.HTTP_200_OK
    else:
        background.add_task(started.run)
    return _state(session, application_id)


@router.patch("/drafts/{draft_id}", response_model=CoverLetterRead)
def edit_cover_letter(application_id: uuid.UUID, draft_id: uuid.UUID, payload: EditRequest,
                      session: Session = Depends(get_db)) -> CoverLetterRead:
    _errors(lambda: service.edit(session, application_id, draft_id, payload.version, payload.text))
    return _state(session, application_id)


@router.post("/restore", response_model=CoverLetterRead)
def restore_cover_letter(application_id: uuid.UUID, payload: RestoreRequest,
                         session: Session = Depends(get_db)) -> CoverLetterRead:
    _errors(lambda: service.restore(session, application_id, payload.draft_id))
    return _state(session, application_id)


@router.delete("/requests/{request_id}", response_model=CoverLetterRead)
def remove_request(application_id: uuid.UUID, request_id: Annotated[str, Path(max_length=64)],
                   session: Session = Depends(get_db)) -> CoverLetterRead:
    _errors(lambda: service.remove_request(session, application_id, request_id))
    return _state(session, application_id)


@router.get("/drafts/{draft_id}/preview", response_class=Response,
            responses={200: {"content": {"application/pdf": {}}, "description": "The saved revision as a PDF"}})
def preview_cover_letter(application_id: uuid.UUID, draft_id: uuid.UUID, session: Session = Depends(get_db),
                         on: Annotated[dt.date | None, Query(alias="date")] = None) -> Response:
    """Read-only: the saved revision as the PDF a download makes (the downloaded file itself once downloaded).
    X-Pages carries its page count."""
    p = _errors(lambda: service.preview(session, application_id, draft_id, service.letter_day(on)))
    return Response(p.data, media_type="application/pdf", headers={
        "Content-Disposition": 'inline; filename="cover-letter-preview.pdf"', "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff", "X-Pages": str(p.pages)})


@router.post("/drafts/{draft_id}/download", response_model=RenderedDocument, status_code=status.HTTP_201_CREATED)
def download_cover_letter(application_id: uuid.UUID, draft_id: uuid.UUID, payload: DownloadRequest, response: Response,
                          session: Session = Depends(get_db)) -> RenderedDocument:
    """The saved revision as this application's own cover letter PDF (201), or the one already made from it (200).
    Fetch the file from GET /api/documents/versions/{version_id}/content (First_Last_Company_Cover_Letter.pdf). Never
    selected for the application. 404, 409 changed since / submitted, 422 can't render, 507 library quota."""
    done = _errors(lambda: service.download(session, application_id, draft_id, payload.version,
                                            service.letter_day(payload.date), get_document_settings().library_max_bytes))
    if not done.created:
        response.status_code = status.HTTP_200_OK
    return RenderedDocument(created=done.created, format="pdf", renderer_version=done.renderer_version,
                            version_id=done.version_id, document=done.document)
