"""Conversations with the career assistant about an application (Stage 2). A reply is one metered model call
(`ai_usage.metered_completion`: allowlisted model, per-call cap, monthly budget, usage ledger), made with no database
transaction open. The applicant's message is saved first, so it survives a failed reply; replying again answers the
latest unanswered message. The reply is structured (assistant-chat-v2): facts the applicant stated go through
conversation_memory's deterministic checks; a résumé change request or "write it now" queues résumé work
(resume_preparation) after the reply is committed, and a cover letter change is recorded for the Cover letter tab
(cover_letters; `assistant_chat.route` keeps the two apart). Status notes from the résumé worker are assistant messages too
(`post_assistant`)."""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.agent import assistant_chat, pricing, revision_check
from app.agent.provider import ModelProvider, ProviderError
from app.config import GenerationSettings
from app.agent.resume_facts import evidence_from_json
from app.agent.resume_revision import readable
from app.agent.resume_versions import assemble, parse
from app.models import Application, Conversation, ConversationMessage, DocumentDraft, ProfileProposal, ResumePreparation
from app.services import ai_usage, conversation_memory, cover_letters, profile_statements, resume_baseline
from app.services.applicant_profile import get_profile, lock_profile, resume_preferences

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


def post_assistant(session: Session, application_id: uuid.UUID, content: str, model_id: str | None,
                   prompt_version: str) -> ConversationMessage:
    """A message from the assistant that answers nothing (a status note or questions from résumé preparation)."""
    conversation = _lock(session, application_id)
    message = ConversationMessage(id=uuid.uuid4(), conversation_id=conversation.id, role="assistant", content=content,
                                  model_id=model_id, prompt_version=prompt_version, created_at=datetime.now(UTC))
    session.add(message)
    conversation.updated_at = datetime.now(UTC)
    return message


CHAT_VERSIONS = assistant_chat.VERSIONS


def unanswered(history: list[ConversationMessage]) -> int | None:
    """Index of the applicant's latest message if no chat reply follows it (status notes don't answer anything)."""
    last = max((i for i, m in enumerate(history) if m.role == "user"), default=None)
    if last is None or any(m.role == "assistant" and m.prompt_version in CHAT_VERSIONS for m in history[last + 1:]):
        return None
    return last


def current_resume(session: Session, application_id: uuid.UUID) -> dict[str, Any] | None:
    from app.services.resume_preparation import current_draft
    draft = current_draft(session, application_id)
    if draft is None or not draft.content:
        return None
    resume = assemble(evidence_from_json(draft.evidence), parse(draft.prompt_version, draft.content), None,
                      draft.prompt_version)
    return readable(resume) if hasattr(resume, "skill_groups") else None  # type: ignore[arg-type]


@dataclass(frozen=True)
class Turn:
    conversation_id: uuid.UUID
    answering: uuid.UUID  # the applicant's message being answered
    message: str
    prompt: list[dict[str, str]]
    job_id: uuid.UUID
    refs: dict[str, Any]
    statements: list[dict[str, Any]]
    preparation: str
    projects: list[dict[str, Any]]  # My Profile's projects, to match the ones the applicant describes
    known: str  # the applicant's earlier messages in this conversation (names, links and years they wrote)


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
    last = unanswered(history)
    if last is None:
        session.rollback()
        raise NothingToAnswerError("There's no message to answer. Write one first.")
    history = history[:last + 1]  # notes posted after it aren't part of this turn
    application = session.get(Application, application_id)
    job = application.job  # type: ignore[union-attr]
    lock_profile(session, shared=True)  # the profile as one consistent state
    profile = get_profile(session)
    statements = profile_statements.list_statements(session)
    prep = session.get(ResumePreparation, application_id)
    preparation = (("ready_to_generate" if prep.status == "needs_attention" else prep.status)  # removed consultation
                   if prep else "not_started")
    letter, letter_status, letter_pending = cover_letters.context(session, application_id)
    prompt = assistant_chat.build_messages(
        company=job.company, title=job.title, description=job.description, baseline=baseline, profile=profile,
        statements=statements, history=[(m.role, m.content) for m in history],
        current_resume=current_resume(session, application_id), preparation=preparation,
        preferences=resume_preferences(session), withdrawn=profile_statements.withdrawn_texts(session, limit=50),
        pending=[(r.get("instruction") or r.get("verbatim") or "")[:500] for r in (prep.requests if prep else None) or []],
        cover_letter=letter, cover_letter_status=letter_status, cover_letter_pending=letter_pending)
    turn = Turn(conversation.id, history[-1].id, history[-1].content, prompt, job.id,
                assistant_chat.refs(profile, statements), statements, preparation,
                [p.model_dump(mode="json") for p in profile.projects],
                "\n".join(m.content for m in history[:-1] if m.role == "user")[-60_000:])
    session.commit()
    return turn


@dataclass(frozen=True)
class Replied:
    messages: list[ConversationMessage]
    proposals: list[ProfileProposal]
    resume_change: dict[str, Any] | None  # a revision request: {verbatim, instruction, checklist, message_id, at}
    write_resume_now: bool  # the applicant explicitly asked for the résumé to be written / updated now
    reply_id: uuid.UUID | None = None  # the stored reply (the app adds the request's actual status to it)
    unsupported: int = 0  # requested changes the Career Assistant can't make (employment headings): never recorded
    headings: tuple[Any, ...] = ()  # those heading items (checked against the current résumé's rendered heading)
    cover_letter_change: dict[str, Any] | None = None  # a cover letter request: {verbatim, instruction, message_id, at}


def reply(session: Session, factory: Callable[[], Session], settings: GenerationSettings, application_id: uuid.UUID,
          content: str | None, model_id: str, *, catalog: pricing.PriceCatalog | None = None,
          provider: ModelProvider | None = None) -> Replied:
    """Saves `content` (when given), answers the latest unanswered message, saves what the checks allow it to
    remember, and returns the conversation. Raises ApplicationNotFoundError, NothingToAnswerError, ai_usage.UsageError
    subclasses, pricing.PricingUnavailableError or ProviderError (the applicant's message stays saved; the cost of a
    failed call is recorded)."""
    model_id = settings.model_for("assistant", model_id) or model_id  # the configured assistant model, if any
    if settings.find(model_id) is None:
        raise ai_usage.ModelNotAllowedError("This model isn't one of the configured generation models.")
    turn = prepare(session, application_id, content)
    result = ai_usage.metered_completion(factory, settings, model_id, turn.prompt, kind="assistant_chat",
                                         operation_id=uuid.uuid4(), job_id=turn.job_id, catalog=catalog,
                                         provider=provider, response_format=assistant_chat.response_format(),
                                         validate=assistant_chat.ChatOutput.model_validate)
    # A request naming only the cover letter never reaches the résumé (and the reverse).
    output: assistant_chat.ChatOutput = assistant_chat.route(turn.message, result.data)
    text = assistant_chat.guard(output.reply)
    if not text:
        raise ProviderError("invalid_response", "The model returned an empty reply", reason="invalid_response")
    conversation = _lock(session, application_id)
    latest = messages(session, conversation)
    answered = unanswered(latest) is not None and latest[unanswered(latest)].id == turn.answering  # type: ignore[index]
    proposals: list[ProfileProposal] = []
    reply_id = None
    if answered:  # otherwise another reply answered it meanwhile: keep that one, act on nothing
        proposals = conversation_memory.capture(
            session, conversation_id=conversation.id, message_id=turn.answering, message=turn.message,
            application_id=application_id, facts=output.remember, refs=turn.refs, statements=turn.statements,
            projects=output.projects, existing_projects=turn.projects, known=turn.known, withdraw=output.withdraw)
        reply_id = uuid.uuid4()
        session.add(ConversationMessage(id=reply_id, conversation_id=conversation.id, role="assistant",
                                        content=text[:100_000], model_id=model_id,
                                        prompt_version=assistant_chat.PROMPT_VERSION, run_id=result.run_id,
                                        created_at=datetime.now(UTC)))
        conversation.updated_at = datetime.now(UTC)
    session.commit()
    change, unsupported = None, 0
    if answered and output.resume_change is not None:
        checklist = output.resume_change.checklist
        unsupported = sum(revision_check.unsupported(i) for i in checklist)
        if not checklist or unsupported < len(checklist):  # only heading changes: nothing a revision could do
            change = {"verbatim": turn.message, "instruction": output.resume_change.instruction.strip(),
                      "checklist": [i.model_dump() for i in checklist],
                      "message_id": str(turn.answering), "at": datetime.now(UTC).isoformat()}
    letter = None
    if answered and output.cover_letter_change is not None:
        letter = {"verbatim": turn.message, "instruction": output.cover_letter_change.instruction.strip(),
                  "message_id": str(turn.answering), "at": datetime.now(UTC).isoformat()}
    return Replied(messages(session, conversation), proposals, change, output.write_resume_now and answered, reply_id,
                   unsupported,
                   tuple(i for i in (output.resume_change.checklist if answered and output.resume_change else [])
                         if revision_check.unsupported(i)), letter)


def add_status(session: Session, message_id: uuid.UUID | None, status: str) -> None:
    """Appends the app's own account of what happened to a request (from the stored state) to the assistant's reply."""
    message = session.get(ConversationMessage, message_id) if message_id else None
    if message is not None and status:
        message.content = f"{message.content}\n\n{status}"[:100_000]
        session.commit()
