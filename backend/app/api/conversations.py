"""The career assistant's conversation about an application (Stage 2). Replies are synchronous (the request waits for
the model). Errors carry safe messages only: no provider bodies, prompts or keys."""

import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.agent import pricing
from app.agent.provider import ModelProvider, ProviderError
from app.api.document_drafts import get_generation_provider, get_price_catalog
from app.config import GenerationSettings, get_generation_settings
from app.db import get_db, get_session_factory
from app.services import ai_usage
from app.services import conversations as service

router = APIRouter(prefix="/api/applications/{application_id}/conversation", tags=["conversations"])


class MessageRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    role: Literal["user", "assistant"]
    content: str
    model_id: str | None
    created_at: datetime


class ConversationRead(BaseModel):
    messages: list[MessageRead]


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
    return ConversationRead(messages=[MessageRead.model_validate(m) for m in service.messages(session, conversation)])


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
        rows = service.reply(session, factory, settings, application_id, payload.content, payload.model,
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
    return ConversationRead(messages=[MessageRead.model_validate(m) for m in rows])
