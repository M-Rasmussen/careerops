"""AI resume drafts of an application (Stage 2D.2B). Generation is started here and runs in the background; clients
poll the draft. Every route is scoped to the application in the URL (another application's draft is 404) and keeps
the localhost / CSRF protections of every other route. No secrets, contact details or provider error bodies."""

import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.agent import pricing
from app.agent.provider import ModelProvider
from app.agent.resume_draft import GeneratedResume, ResumeDraftOutput, ValidationReport
from app.agent.resume_draft_v5 import GeneratedResumeV5, ResumeDraftOutputV5
from app.config import GenerationSettings, get_document_settings, get_generation_settings
from app.db import get_db, get_session_factory
from app.schemas import DocumentDetail, DocumentDraftCreate, DocumentDraftSummary, DraftUsage
from app.services import ai_usage
from app.services import document_drafts as service
from app.services import resume_documents
from app.services.application_documents import ApplicationNotFoundError
from app.services.document_storage import LibraryQuotaExceededError
from app.services.document_validation import DocumentRejectedError
from app.services.documents import DocumentConflictError
from app.services.resume_generation import GenerationInputError
from app.services.resume_render import RenderError

router = APIRouter(prefix="/api/applications/{application_id}/document-drafts", tags=["document drafts"])


class RenderedDocumentRef(BaseModel):
    format: Literal["pdf", "docx"]
    renderer_version: str
    document_id: uuid.UUID
    version_id: uuid.UUID  # download with GET /api/documents/versions/{version_id}/content
    created_at: datetime


# A stored draft or approval is read in its own version's format. v5 is tried first: its strict content model refuses a
# v4 `skills` list, and its resume requires groups and skill_groups, so a v2-v4 value always falls through to v4's.
Content = Annotated[ResumeDraftOutputV5 | ResumeDraftOutput, Field(union_mode="left_to_right")]
Resume = Annotated[GeneratedResumeV5 | GeneratedResume, Field(union_mode="left_to_right")]


class ApprovalSummary(BaseModel):
    id: uuid.UUID
    draft_id: uuid.UUID
    draft_version: int  # the exact revision approved
    approved_at: datetime
    warnings: int  # warnings present (and acknowledged) at approval; blocking findings are never approved
    warnings_acknowledged: bool
    documents: list[RenderedDocumentRef] = []  # documents rendered from this approval (Stage 2D.4C)


class ApprovalRead(ApprovalSummary):
    """The frozen record (immutable): what a later rendering uses, never the editable draft or My Profile."""

    application_id: uuid.UUID
    model_id: str
    prompt_version: str
    snapshot_version: int
    applicant_info_version: int
    content: Content
    evidence: dict[str, Any]
    resume: Resume
    contact: dict[str, Any]
    report: ValidationReport


class DocumentDraftApprove(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int  # the revision the user reviewed; any other current version is refused (409)
    acknowledge_warnings: bool = False


class DocumentDraftRead(DocumentDraftSummary):
    version: int
    editable: bool  # ready, and the application is still being prepared
    prompt_version: str
    layout: Literal["sections", "text"]  # sections = v5-family structure; the client never keeps its own version list
    groups_follow_bullets: bool  # v8-style: a job's client groups follow the order of its bullets
    snapshot_version: int
    evidence: dict[str, Any]  # the facts the draft was generated and is checked against
    generated: Content | None  # the model's original output (never changes)
    content: Content | None  # the current, editable version
    resume: Resume | None  # `content` under the snapshot's employers, titles, dates and schools
    report: ValidationReport | None  # checks of `content`: blocking findings and warnings
    fact_kinds: dict[str, Literal["heading", "context", "accomplishment"]] | None = None  # v5: how each fact is read
    skill_options: list[dict[str, Any]] | None = None  # v5: the skills the checks accept (name, category, key)
    # Stage 2D.7A: each gap of `content` (requirement + note unchanged) classified against `evidence`; never stored
    requirements: list[dict[str, Any]] | None = None
    requirements_version: str | None = None
    usage: DraftUsage | None
    approvals: list[ApprovalSummary]  # newest revision first


class DocumentDraftUpdate(BaseModel):
    version: int
    content: Content  # must have the format of the draft's own prompt version (checked by the service: 422)


def get_generation_provider() -> ModelProvider | None:
    """None = the configured model's real endpoint. (Tests install a scripted provider.)"""
    return None


def get_price_catalog() -> pricing.PriceCatalog | None:
    return None  # ai_usage.default_catalog()


def _errors(fn: Callable[[], Any]) -> Any:
    try:
        return fn()
    except service.DraftNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Draft or application not found") from None
    except service.DraftConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from None
    except (service.DraftEditError, service.ApprovalRefusedError, ai_usage.ModelNotAllowedError,
            GenerationInputError) as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from None


def _read(session: Session, draft: Any, editable: bool) -> DocumentDraftRead:
    return DocumentDraftRead.model_validate(service.view(session, draft, editable))


@router.post("", response_model=DocumentDraftRead, status_code=status.HTTP_202_ACCEPTED)
def create_draft(
    application_id: uuid.UUID, payload: DocumentDraftCreate, response: Response, background: BackgroundTasks,
    session: Session = Depends(get_db), factory: Callable[[], Session] = Depends(get_session_factory),
    settings: GenerationSettings = Depends(get_generation_settings),
    provider: ModelProvider | None = Depends(get_generation_provider),
    catalog: pricing.PriceCatalog | None = Depends(get_price_catalog),
) -> DocumentDraftRead:
    """202: generation started (poll the draft). 200: this idempotency key already created the draft returned."""
    started = _errors(lambda: service.start(session, settings, application_id, payload.model, payload.idempotency_key))
    if not started.created:  # a repeat: the same draft as it is now, with its real editability
        response.status_code = status.HTTP_200_OK
        return _read(session, *service.get(session, application_id, started.draft.id))
    background.add_task(service.run, factory, settings, started.draft.id, payload.model, started.evidence,
                        started.job, catalog=catalog, provider=provider, prompt_version=started.draft.prompt_version)
    return _read(session, started.draft, editable=False)  # generating


@router.get("", response_model=list[DocumentDraftSummary])
def list_drafts(application_id: uuid.UUID, session: Session = Depends(get_db)) -> list[DocumentDraftSummary]:
    return [DocumentDraftSummary.model_validate(service.summary(d))
            for d in _errors(lambda: service.list_drafts(session, application_id))]


@router.get("/{draft_id}", response_model=DocumentDraftRead)
def get_draft(application_id: uuid.UUID, draft_id: uuid.UUID, session: Session = Depends(get_db)) -> DocumentDraftRead:
    return _read(session, *_errors(lambda: service.get(session, application_id, draft_id)))


class PageEstimateRead(BaseModel):
    pages: int  # of the PDF this saved revision would become if approved now (renderer_version's rules)
    renderer_version: str
    draft_version: int


@router.get("/{draft_id}/page-estimate", response_model=PageEstimateRead)
def page_estimate(application_id: uuid.UUID, draft_id: uuid.UUID, session: Session = Depends(get_db)) -> PageEstimateRead:
    """Read-only: renders the saved revision in memory to count pages. Nothing is stored, approved or selected."""
    try:
        done = _errors(lambda: resume_documents.estimate_pages(session, application_id, draft_id))
    except RenderError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from None
    return PageEstimateRead(pages=done.pages, renderer_version=done.renderer_version, draft_version=done.draft_version)


@router.get("/{draft_id}/preview", response_class=Response,
            responses={200: {"content": {"application/pdf": {}}, "description": "The saved revision as a PDF"}})
def preview_draft(application_id: uuid.UUID, draft_id: uuid.UUID, session: Session = Depends(get_db)) -> Response:
    """Read-only: the saved revision rendered as a PDF in memory, shown inline. Nothing is stored, approved or selected.
    X-Resume-Pages carries its page count."""
    try:
        p = _errors(lambda: resume_documents.preview(session, application_id, draft_id))
    except RenderError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from None
    return Response(p.data, media_type="application/pdf", headers={
        "Content-Disposition": 'inline; filename="resume-preview.pdf"', "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff", "X-Resume-Pages": str(p.pages)})


class DownloadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Annotated[int, Field(ge=1)]  # the saved revision the user is looking at
    format: Literal["pdf", "docx"]


@router.post("/{draft_id}/download", response_model=None, status_code=status.HTTP_201_CREATED)
def download_draft(application_id: uuid.UUID, draft_id: uuid.UUID, payload: DownloadRequest, response: Response,
                   session: Session = Depends(get_db)) -> Any:
    """Generate -> Review/Edit -> Download. Freezes the saved revision (an automatic approval; findings are advisory and
    recorded with it) and renders it as this application's own PDF or DOCX document (201), or returns the document
    already made from that revision (200). Fetch the file from GET /api/documents/versions/{version_id}/content. Never
    selected for the application. 404 unknown, 409 changed since / not ready / submitted, 422 can't render, 507 quota."""
    try:
        done = _errors(lambda: resume_documents.download(session, application_id, draft_id, payload.version, payload.format,
                                                         get_document_settings().library_max_bytes))
    except ApplicationNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Draft or application not found") from None
    except DocumentConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from None
    except (RenderError, DocumentRejectedError) as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from None
    except LibraryQuotaExceededError as exc:
        raise HTTPException(status_code=status.HTTP_507_INSUFFICIENT_STORAGE, detail=str(exc)) from None
    if not done.created:
        response.status_code = status.HTTP_200_OK
    return RenderedDocument(created=done.created, format=payload.format, renderer_version=done.renderer_version,
                            version_id=done.version_id, document=done.document)


@router.patch("/{draft_id}", response_model=DocumentDraftRead)
def edit_draft(application_id: uuid.UUID, draft_id: uuid.UUID, payload: DocumentDraftUpdate,
               session: Session = Depends(get_db)) -> DocumentDraftRead:
    draft = _errors(lambda: service.edit(session, application_id, draft_id, payload.version, payload.content))
    return _read(session, draft, editable=True)


class RememberLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ref: Annotated[str, Field(min_length=2, max_length=10)]  # the job (X..) or project (P..) the line is on
    text: Annotated[str, Field(min_length=1, max_length=2_000)]
    facts: Annotated[list[Annotated[str, Field(max_length=20)]], Field(max_length=12)] = []


@router.post("/{draft_id}/remember")
def remember_line(application_id: uuid.UUID, draft_id: uuid.UUID, payload: RememberLine, response: Response,
                  session: Session = Depends(get_db)) -> dict[str, bool]:
    """Saves a line the applicant wrote to My Profile (201), or 200 when My Profile already says exactly that."""
    added = _errors(lambda: service.remember(session, application_id, draft_id, payload.ref, payload.text, payload.facts))
    response.status_code = status.HTTP_201_CREATED if added else status.HTTP_200_OK
    return {"added": added}


@router.post("/{draft_id}/discard", response_model=DocumentDraftRead)
def discard_draft(application_id: uuid.UUID, draft_id: uuid.UUID, session: Session = Depends(get_db)) -> DocumentDraftRead:
    return _read(session, _errors(lambda: service.discard(session, application_id, draft_id)), editable=False)


@router.post("/{draft_id}/approve", response_model=ApprovalRead, status_code=status.HTTP_201_CREATED)
def approve_draft(application_id: uuid.UUID, draft_id: uuid.UUID, payload: DocumentDraftApprove, response: Response,
                  session: Session = Depends(get_db)) -> ApprovalRead:
    """201: the reviewed revision is now approved (frozen). 200: that exact revision was already approved (the same
    approval). 409: not ready, not the current revision, or the application is submitted. Findings are advisory and
    never refuse it. No model call; documents and selections are never touched. (The UI downloads via /download.)"""
    done = _errors(lambda: service.approve(session, application_id, draft_id, payload.version, payload.acknowledge_warnings))
    if not done.created:
        response.status_code = status.HTTP_200_OK
    return ApprovalRead.model_validate(_approval(session, done.approval))


@router.get("/{draft_id}/approvals/{approval_id}", response_model=ApprovalRead)
def get_approval(application_id: uuid.UUID, draft_id: uuid.UUID, approval_id: uuid.UUID,
                 session: Session = Depends(get_db)) -> ApprovalRead:
    return ApprovalRead.model_validate(_approval(session, _errors(lambda: service.get_approval(session, application_id, draft_id,
                                                                                         approval_id))))


class RenderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: Literal["pdf", "docx"]


class RenderedDocument(BaseModel):
    created: bool  # False: this approval was already rendered in this format (nothing new was stored)
    format: Literal["pdf", "docx"]
    renderer_version: str
    version_id: uuid.UUID
    document: DocumentDetail  # the application-owned document; never selected or made master


@router.post("/{draft_id}/approvals/{approval_id}/documents", response_model=RenderedDocument,
             status_code=status.HTTP_201_CREATED)
def render_approval(application_id: uuid.UUID, draft_id: uuid.UUID, approval_id: uuid.UUID, payload: RenderRequest,
                    response: Response, session: Session = Depends(get_db)) -> RenderedDocument:
    """Renders the frozen approval as PDF or DOCX into a new document owned by this Preparing application (201), or
    returns the one already rendered for this approval, format and renderer version (200). No model call; the
    document isn't selected. 404 unknown approval, 409 submitted, 422 can't render, 507 library quota."""
    try:
        done = resume_documents.create_from_approval(session, application_id, draft_id, approval_id, payload.format,
                                                     get_document_settings().library_max_bytes)
    except (service.DraftNotFoundError, ApplicationNotFoundError):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Approval or application not found") from None
    except DocumentConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from None
    except (RenderError, DocumentRejectedError) as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from None
    except LibraryQuotaExceededError as exc:
        raise HTTPException(status_code=status.HTTP_507_INSUFFICIENT_STORAGE, detail=str(exc)) from None
    if not done.created:
        response.status_code = status.HTTP_200_OK
    return RenderedDocument(created=done.created, format=payload.format, renderer_version=done.renderer_version,
                            version_id=done.version_id, document=done.document)


def _approval(session: Session, a: Any) -> dict[str, Any]:
    return {**service.approval_summary(a), "documents": service.renderings(session, [a.id])[a.id],
            "application_id": a.application_id, "model_id": a.model_id,
            "prompt_version": a.prompt_version, "snapshot_version": a.snapshot_version,
            "applicant_info_version": a.applicant_info_version, "content": a.content, "evidence": a.evidence,
            "resume": a.resume, "contact": a.contact, "report": a.report}
