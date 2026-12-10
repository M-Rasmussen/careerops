"""Conversations with the career assistant about an application (Stage 2). A reply is one metered model call
(`ai_usage.metered_completion`: allowlisted model, per-call cap, monthly budget, usage ledger), made with no database
transaction open. The applicant's message is saved first, so it survives a failed reply; replying again answers the
latest unanswered message. Nothing here changes My Profile, drafts or documents."""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.agent import assistant_chat, pricing
from app.agent.provider import ModelProvider, ProviderError
from app.config import GenerationSettings
from app.models import Application, Conversation, ConversationMessage, ProfileStatement
from app.services import ai_usage, resume_baseline
from app.services.applicant_profile import get_profile, lock_profile

MAX_MESSAGE_CHARS = 20_000


class ApplicationNotFoundError(Exception):
    pass


class NothingToAnswerError(Exception):
    """No unanswered message from the applicant (409)."""


def find(session: Session, application_id: uuid.UUID) -> Conversation | None:
    if session.get(Application, application_id) is None:
        raise ApplicationNotFoundError
    return session.scalar(select(Conversation).where(Conversation.application_id == application_id))


def messages(session: Session, conversation: Conversation | None) -> list[ConversationMessage]:
    if conversation is None:
        return []
    return list(session.scalars(select(ConversationMessage).where(ConversationMessage.conversation_id == conversation.id)
                                .order_by(ConversationMessage.created_at, ConversationMessage.id)))


def _lock(session: Session, application_id: uuid.UUID) -> Conversation:
    """The application's conversation, created if needed, locked until the transaction ends (one writer at a time)."""
    if session.get(Application, application_id) is None:
        raise ApplicationNotFoundError
    session.execute(insert(Conversation).values(id=uuid.uuid4(), application_id=application_id)
                    .on_conflict_do_nothing(index_elements=["application_id"],
                                            index_where=Conversation.application_id.isnot(None)))
    return session.scalars(select(Conversation).where(Conversation.application_id == application_id)
                           .with_for_update()).one()


@dataclass(frozen=True)
class Turn:
    conversation_id: uuid.UUID
    answering: uuid.UUID  # the applicant's message being answered
    prompt: list[dict[str, str]]
    job_id: uuid.UUID


def prepare(session: Session, application_id: uuid.UUID, content: str | None) -> Turn:
    """Saves the applicant's message (if any) and builds what the model will see. Commits."""
    baseline = resume_baseline.original_resume(session)  # read before any lock (isolated extractor)
    conversation = _lock(session, application_id)
    if content is not None and content.strip():
        session.add(ConversationMessage(id=uuid.uuid4(), conversation_id=conversation.id, role="user",
                                        content=content.strip(), created_at=datetime.now(UTC)))
        conversation.updated_at = datetime.now(UTC)
        session.flush()
    history = messages(session, conversation)
    if not history or history[-1].role != "user":
        session.rollback()
        raise NothingToAnswerError("There's no message to answer. Write one first.")
    application = session.get(Application, application_id)
    job = application.job  # type: ignore[union-attr]
    lock_profile(session, shared=True)  # the profile as one consistent state
    other = [s.text for s in session.scalars(select(ProfileStatement).where(
        ProfileStatement.status == "active", ProfileStatement.experience_id.is_(None),
        ProfileStatement.project_id.is_(None)).order_by(ProfileStatement.created_at))]
    prompt = assistant_chat.build_messages(
        company=job.company, title=job.title, description=job.description, baseline=baseline,
        profile=get_profile(session), other=other, history=[(m.role, m.content) for m in history])
    turn = Turn(conversation.id, history[-1].id, prompt, job.id)
    session.commit()
    return turn


def reply(session: Session, factory: Callable[[], Session], settings: GenerationSettings, application_id: uuid.UUID,
          content: str | None, model_id: str, *, catalog: pricing.PriceCatalog | None = None,
          provider: ModelProvider | None = None) -> list[ConversationMessage]:
    """Saves `content` (when given), answers the latest unanswered message, and returns the whole conversation. Raises
    ApplicationNotFoundError, NothingToAnswerError, ai_usage.UsageError subclasses, pricing.PricingUnavailableError or
    ProviderError (the applicant's message stays saved; the cost of a failed call is recorded)."""
    if settings.find(model_id) is None:
        raise ai_usage.ModelNotAllowedError("This model isn't one of the configured generation models.")
    turn = prepare(session, application_id, content)
    result = ai_usage.metered_completion(factory, settings, model_id, turn.prompt, kind="assistant_chat",
                                         operation_id=uuid.uuid4(), job_id=turn.job_id, catalog=catalog,
                                         provider=provider)
    text = (result.reply.content or "").strip()
    if not text:
        raise ProviderError("invalid_response", "The model returned an empty reply", reason="invalid_response")
    conversation = _lock(session, application_id)
    latest = messages(session, conversation)
    if latest and latest[-1].id == turn.answering:  # otherwise another reply answered it meanwhile: keep that one
        session.add(ConversationMessage(id=uuid.uuid4(), conversation_id=conversation.id, role="assistant",
                                        content=text[:100_000], model_id=model_id,
                                        prompt_version=assistant_chat.PROMPT_VERSION, run_id=result.run_id,
                                        created_at=datetime.now(UTC)))
        conversation.updated_at = datetime.now(UTC)
    session.commit()
    return messages(session, conversation)
