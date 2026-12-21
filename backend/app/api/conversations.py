"""The career assistant's conversation about an application (Stage 2). Replies are synchronous (the request waits for
the model). Errors carry safe messages only: no provider bodies, prompts or keys."""

import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.agent import pricing
from app.agent.provider import ModelProvider, ProviderError
from app.api.document_drafts import get_generation_provider, get_price_catalog
from app.config import GenerationSettings, get_generation_settings
from app.db import get_db, get_session_factory
from app.api.resume_preparation import PreparationRead
from app.services import ai_usage, conversation_memory, cover_letters, resume_preparation
from app.services.document_drafts import DraftConflictError, DraftNotFoundError
from app.services import conversations as service
from app.services.worker import RESUME_WAKE
from app.models import (
    ApplicantExperience, ApplicantProject, Application, Conversation, ConversationMessage, Job, ProfileProposal,
)
from sqlalchemy import select

router = APIRouter(prefix="/api/applications/{application_id}/conversation", tags=["conversations"])


class MessageRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    role: Literal["user", "assistant"]
    content: str
    model_id: str | None
    created_at: datetime


class ProposalRead(BaseModel):
    """Something the assistant learned (accepted: saved to your professional knowledge; pending: waits for you)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    message_id: uuid.UUID
    action: Literal["add", "correct", "project"]
    status: Literal["pending", "accepted", "dismissed", "undone"]
    auto: bool
    payload: dict[str, Any]
    reason: str | None
    created_at: datetime


class ProjectRef(BaseModel):
    id: uuid.UUID
    name: str


class ConversationRead(BaseModel):
    messages: list[MessageRead]
    learned: list[ProposalRead]
    preparation: PreparationRead
    projects: list[ProjectRef]  # My Profile's projects (to choose one for details that need a job or project)
    jobs: list[ProjectRef] = []  # My Profile's jobs ("Employer — Title"), the other choice


class GroupAction(BaseModel):
    """Everything learned from one message at once. confirm: a project for details that need one (an existing
    `project_id`, or a `new_project` name)."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["confirm", "dismiss", "undo"]
    experience_id: uuid.UUID | None = None  # or a job (one of these three at most)
    # confirm: "profile" saves to My Profile; "application" = true, but only for this application's résumés
    scope: Literal["profile", "application"] = "profile"
    project_id: uuid.UUID | None = None
    new_project: Annotated[str, Field(min_length=1, max_length=200)] | None = None


class MessageCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: Annotated[str, Field(min_length=1, max_length=220)]
    # The applicant's new message; omit it to answer the latest unanswered message again (after a failed reply).
    content: Annotated[str, Field(max_length=service.MAX_MESSAGE_CHARS)] | None = None


@router.get("", response_model=ConversationRead)
def get_conversation(application_id: uuid.UUID, session: Session = Depends(get_db)) -> ConversationRead:
    try:
        conversation = service.find(session, application_id)
    except service.ApplicationNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Application not found") from None
    return _read(session, application_id, conversation)


def _records(session: Session) -> tuple[list[ProjectRef], list[ProjectRef]]:
    """My Profile's projects and jobs ("Employer — Title"), to choose where a detail belongs."""
    projects = [ProjectRef(id=p.id, name=p.name) for p in session.scalars(
        select(ApplicantProject).order_by(ApplicantProject.position))]
    jobs = [ProjectRef(id=e.id, name=f"{e.employer} — {e.title}") for e in session.scalars(
        select(ApplicantExperience).order_by(ApplicantExperience.position))]
    return projects, jobs


def _proposal_reads(proposals: list[Any], projects: list[ProjectRef], jobs: list[ProjectRef]) -> list[ProposalRead]:
    names = {("projects", str(r.id)): r.name for r in projects} | {("experience", str(r.id)): r.name for r in jobs}

    def where(payload: dict[str, Any]) -> str | None:
        """Where a detail is (or would be) saved, for the applicant: "Employer — Title · Client: X" / "Project"."""
        owner = payload.get("owner")
        if not owner:
            return None
        label = names.get((owner[0], owner[1]), "a record no longer in My Profile")
        return f"{label} · {payload['context']}" if payload.get("context") else label

    return [ProposalRead.model_validate(p).model_copy(update={"payload": {
        **p.payload, "needs_record": conversation_memory.needs_record(p), "where": where(p.payload)}}) for p in proposals]


def _read(session: Session, application_id: uuid.UUID, conversation: Any) -> ConversationRead:
    projects, jobs = _records(session)
    return ConversationRead(
        messages=[MessageRead.model_validate(m) for m in service.messages(session, conversation)],
        learned=_proposal_reads(conversation_memory.for_conversation(session, conversation.id) if conversation else [],
                                projects, jobs),
        preparation=PreparationRead(**resume_preparation.view(session, application_id)),
        projects=projects, jobs=jobs)


# --- Learned details still waiting for a decision, across every application (My Profile's inbox) ---

pending_router = APIRouter(prefix="/api/learned", tags=["conversations"])


class PendingGroup(BaseModel):
    """What one of the applicant's messages taught the assistant that still waits for them. Confirm, dismiss or undo
    with POST /api/applications/{application_id}/conversation/learned/messages/{message_id}."""

    application_id: uuid.UUID
    company: str
    title: str
    application_status: str
    message_id: uuid.UUID
    message: str  # the applicant's message, shortened
    created_at: datetime
    learned: list[ProposalRead]  # every item learned from that message (pending ones wait; the rest are context)


class PendingKnowledge(BaseModel):
    groups: list[PendingGroup]
    projects: list[ProjectRef]
    jobs: list[ProjectRef]


@pending_router.get("/pending", response_model=PendingKnowledge)
def pending_knowledge(session: Session = Depends(get_db)) -> PendingKnowledge:
    """Read-only. Messages with learned details waiting for a decision, newest first. Optional: nothing here ever
    blocks résumé preparation."""
    waiting = (select(ProfileProposal.message_id).where(ProfileProposal.status == "pending").distinct()).subquery()
    rows = session.execute(
        select(ConversationMessage, Conversation.application_id, Application.status, Job.company, Job.title)
        .join(waiting, waiting.c.message_id == ConversationMessage.id)
        .join(Conversation, Conversation.id == ConversationMessage.conversation_id)
        .join(Application, Application.id == Conversation.application_id)
        .join(Job, Job.id == Application.job_id)
        .order_by(ConversationMessage.created_at.desc(), ConversationMessage.id)).all()
    projects, jobs = _records(session)
    groups = []
    for message, application_id, app_status, company, title in rows:
        proposals = list(session.scalars(select(ProfileProposal).where(ProfileProposal.message_id == message.id)
                                         .order_by(ProfileProposal.created_at, ProfileProposal.id)))
        text = " ".join(message.content.split())
        groups.append(PendingGroup(
            application_id=application_id, company=company, title=title, application_status=app_status,
            message_id=message.id, message=text if len(text) <= 280 else text[:279] + "…", created_at=message.created_at,
            learned=_proposal_reads(proposals, projects, jobs)))
    return PendingKnowledge(groups=groups, projects=projects, jobs=jobs)


@router.post("/messages", response_model=ConversationRead)
def send_message(
    application_id: uuid.UUID, payload: MessageCreate, session: Session = Depends(get_db),
    factory: Callable[[], Session] = Depends(get_session_factory),
    settings: GenerationSettings = Depends(get_generation_settings),
    provider: ModelProvider | None = Depends(get_generation_provider),
    catalog: pricing.PriceCatalog | None = Depends(get_price_catalog),
) -> ConversationRead:
    """The whole conversation with the assistant's reply. 404 application; 409 nothing to answer; 422 refused before
    any model call (model, budget, cost cap, configuration); 503 prices unavailable; 502 the model call failed (the
    message is kept: send again without content to retry)."""
    try:
        replied = service.reply(session, factory, settings, application_id, payload.content, payload.model,
                                catalog=catalog, provider=provider)
    except service.ApplicationNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Application not found") from None
    except service.NothingToAnswerError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from None
    except ai_usage.UsageError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from None
    except pricing.PricingUnavailableError:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="The model's current price couldn't be checked, so nothing was sent. Try again later.") from None
    except ProviderError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                            detail=f"The assistant couldn't reply: {ai_usage.describe(exc)} Your message is saved; try again.") from None
    _queue(session, settings, application_id, payload.model, replied)
    return _read(session, application_id, service.find(session, application_id))


def _queue(session: Session, settings: GenerationSettings, application_id: uuid.UUID, model: str,
           replied: service.Replied) -> None:
    """After the reply is saved: a change request is recorded as a pending change; only an explicit "write / apply it
    now" starts work (all pending changes together). Ordinary conversation, answers and saved facts never start a
    generation. A refusal (submitted application, model not allowed) leaves the reply."""
    status = ""
    try:
        if replied.write_resume_now:
            prep = resume_preparation.request(session, settings, application_id, task="generate", model_id=model,
                                              change=replied.resume_change)
            RESUME_WAKE.set()
            status = resume_preparation.chat_status(prep, started=True)
        elif replied.resume_change:
            prep = resume_preparation.request(session, settings, application_id, task="revise", model_id=model,
                                              change=replied.resume_change, start=False)
            status = resume_preparation.chat_status(prep, started=False)
    except (resume_preparation.PreparationError, ai_usage.UsageError) as exc:
        session.rollback()
        if replied.write_resume_now or replied.resume_change:
            status = f"This request wasn't recorded: {exc}"
    if replied.unsupported:
        shown = resume_preparation.heading_status(session, application_id, list(replied.headings))
        status = f"{status}\n\n" + (shown or f"{resume_preparation.UNSUPPORTED}. " + (
            "That part isn't in the request." if replied.resume_change else "This wasn't added to Pending changes."))
    if replied.cover_letter_change:  # recorded only: the cover letter is written from its own tab
        try:
            cover_letters.record_request(session, application_id, replied.cover_letter_change)
            status = f"{status}\n\n{cover_letters.chat_status(session, application_id)}"
        except (DraftConflictError, DraftNotFoundError) as exc:
            status = f"{status}\n\nThis cover letter request wasn't recorded: {exc or 'application not found'}"
    service.add_status(session, replied.reply_id, status.strip())


def _proposal_action(action: str):  # type: ignore[no-untyped-def]
    def handler(application_id: uuid.UUID, proposal_id: uuid.UUID, session: Session = Depends(get_db)) -> ConversationRead:
        try:
            conversation = service.find(session, application_id)
            if conversation is None:
                raise conversation_memory.ProposalError("Not found", 404)
            if action == "confirm":
                conversation_memory.confirm(session, conversation.id, proposal_id, application_id)
            elif action == "dismiss":
                conversation_memory.dismiss(session, conversation.id, proposal_id)
            else:
                conversation_memory.undo(session, conversation.id, proposal_id)
            session.commit()
        except service.ApplicationNotFoundError:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Application not found") from None
        except conversation_memory.ProposalError as exc:
            session.rollback()
            raise HTTPException(status_code=exc.status, detail=str(exc)) from None
        return _read(session, application_id, conversation)
    return handler


for _action in ("confirm", "dismiss", "undo"):
    router.add_api_route(f"/learned/{{proposal_id}}/{_action}", _proposal_action(_action), methods=["POST"],
                         response_model=ConversationRead, name=f"learned_{_action}")


@router.post("/learned/messages/{message_id}", response_model=ConversationRead)
def learned_group(application_id: uuid.UUID, message_id: uuid.UUID, payload: GroupAction,
                  session: Session = Depends(get_db)) -> ConversationRead:
    """Confirm, dismiss or undo everything learned from one message. 404; 409 already changed; 422 a project is
    needed."""
    try:
        conversation = service.find(session, application_id)
        if conversation is None:
            raise conversation_memory.ProposalError("Not found", 404)
        if payload.action == "confirm":
            conversation_memory.resolve(session, conversation.id, message_id, application_id,
                                        project_id=payload.project_id, new_project=payload.new_project,
                                        experience_id=payload.experience_id, scope=payload.scope)
        elif payload.action == "dismiss":
            conversation_memory.dismiss_group(session, conversation.id, message_id)
        else:
            conversation_memory.undo_group(session, conversation.id, message_id)
        session.commit()
    except service.ApplicationNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Application not found") from None
    except conversation_memory.ProposalError as exc:
        session.rollback()
        raise HTTPException(status_code=exc.status, detail=str(exc)) from None
    return _read(session, application_id, conversation)
