"""The AI prepares an application's résumé in the background (Stages 3-4): the applicant chooses the application; the
AI asks at most two questions once (only when an answer would materially strengthen the résumé), then generates it
with the existing pipeline (resume-draft-v7), and revises it on request (resume-revise-v1) as a new draft written
against the current My Profile. Every model call goes through `ai_usage.metered_completion` (allowlisted model, cost
cap, monthly budget, ledger).

A durable queue in `resume_preparations` (one row per application): `request` queues work (never twice at once),
`run_next` claims the oldest queued row (SKIP LOCKED) for this API process, and rows claimed by a process that is gone
(or longer than the lease) are queued again, up to MAX_ATTEMPTS. A worker that lost its claim stores nothing. Status
is separate from the application's own status and nothing here submits or selects anything."""

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent import pricing, resume_questions
from app.agent.provider import ModelProvider, ProviderError
from app.agent import resume_versions as versions
from app.agent import revision_check
from app.agent.resume_draft_v5 import FAMILY as V5_FAMILY, PROMPT_VERSION_REVISE_V2, GeneratedResumeV5, authored_by_applicant
from app.agent.revision_check import ChecklistItem
from app.agent.resume_facts import evidence_from_json
from app.agent.resume_revision import remap
from app.config import GenerationSettings
from app.models import Application, ApplicationStatus, DocumentDraft, ResumePreparation
from app.services import ai_usage, conversations, document_drafts, profile_evidence, profile_statements, resume_baseline
from app.services.applicant_profile import resume_preferences
from app.services.resume_generation import GenerationInputError

log = logging.getLogger(__name__)

RUNNER = document_drafts.RUNNER  # this API process
LEASE = timedelta(minutes=20)  # longer than any one preparation (two model calls of at most a few minutes each)
MAX_ATTEMPTS = 3
NOTE_VERSION = "resume-preparation-v1"  # the assistant's status notes in the conversation (no model wording)


class PreparationError(Exception):
    """The application can't be prepared (not found / not Preparing / nothing to restore). `status`: 404 or 409."""

    def __init__(self, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.status = status


def default_model(settings: GenerationSettings) -> str:
    model = settings.default_model if settings.default_model and settings.find(settings.default_model) else None
    model = model or (settings.models[0].id if settings.models else None)
    if model is None:
        raise ai_usage.ModelNotAllowedError("No generation model is configured (GENERATION_MODELS).")
    return model


def get(session: Session, application_id: uuid.UUID) -> ResumePreparation | None:
    return session.get(ResumePreparation, application_id)


def list_all(session: Session) -> list[dict[str, Any]]:
    """Every application with résumé work, including ones with a ready draft from direct generation (no row)."""
    rows = {p.application_id: read(p, p.application_id) for p in session.scalars(select(ResumePreparation))}
    for application_id in session.scalars(select(DocumentDraft.application_id).where(DocumentDraft.status == "ready")
                                          .distinct()):
        if application_id not in rows:
            rows[application_id] = view(session, application_id)
    return list(rows.values())


def view(session: Session, application_id: uuid.UUID) -> dict[str, Any]:
    """The preparation as shown: no row but a ready draft (generated directly) reads as ready with that draft."""
    prep = session.get(ResumePreparation, application_id)
    if prep is None and (draft := current_draft(session, application_id)) is not None:
        return {**read(None, application_id), "status": "ready", "draft_id": draft.id}
    return read(prep, application_id)


def request(session: Session, settings: GenerationSettings, application_id: uuid.UUID, *, task: str = "prepare",
            model_id: str | None = None, change: dict[str, Any] | None = None) -> ResumePreparation:
    """Queues `task` for the application unless work is already queued or running (then that row is returned: no
    duplicate). A change request (`change`: {verbatim, instruction, checklist, ...}) is always recorded first, in
    order: a running revision leaves it for the next one, so it's never lost. A revision without a résumé yet becomes a
    generation (which applies the waiting requests)."""
    app_status = session.scalar(select(Application.status).where(Application.id == application_id)
                                .with_for_update(of=Application))
    if app_status is None:
        raise PreparationError("Application not found", 404)
    if app_status != ApplicationStatus.PREPARING:
        raise PreparationError("This application is recorded as submitted, so its résumé is no longer prepared.")
    model = model_id or default_model(settings)
    if settings.find(model) is None:
        raise ai_usage.ModelNotAllowedError("This model isn't one of the configured generation models.")
    prep = session.get(ResumePreparation, application_id, with_for_update=True)
    if prep is None:
        prep = ResumePreparation(application_id=application_id, questions_asked=False, status="new", task=task,
                                 model_id=model, requests=[])
        session.add(prep)
    if change:
        prep.requests = [*(prep.requests or []), change]  # a new list: JSONB changes are tracked by assignment
    if prep.status in ("queued", "preparing"):
        if prep.status == "queued" and prep.requests:
            prep.instruction = describe(prep.requests)
            if prep.task == "generate" and prep.draft_id is not None:
                prep.task = "revise"
        session.commit()
        return prep
    if task in ("revise", "generate") and prep.requests and prep.draft_id is not None:
        task = "revise"  # waiting requests apply to the current résumé
    if task == "revise" and prep.draft_id is None:
        task = "generate"
    prep.status, prep.task, prep.model_id = "queued", task, model
    prep.instruction = describe(prep.requests) if prep.requests else None
    prep.attempts, prep.error, prep.runner, prep.claimed_at = 0, None, None, None
    prep.updated_at = datetime.now(UTC)
    session.commit()
    return prep


def describe(requests: list[dict[str, Any]]) -> str:
    """The waiting requests, briefly, for display (the writer gets the applicant's exact words)."""
    return "\n".join((r.get("instruction") or r["verbatim"]).strip() for r in requests)[:2_000]


def restore(session: Session, application_id: uuid.UUID, draft_id: uuid.UUID) -> ResumePreparation:
    """Makes an earlier ready draft of this application the current résumé again (nothing is deleted)."""
    prep = session.get(ResumePreparation, application_id, with_for_update=True)
    draft = session.get(DocumentDraft, draft_id)
    if draft is None or draft.application_id != application_id or draft.status != "ready":
        raise PreparationError("That résumé revision isn't available.", 404)
    if prep is not None and prep.status in ("queued", "preparing"):
        raise PreparationError("The résumé is being updated. Try again when it's done.")
    if prep is None:
        prep = ResumePreparation(application_id=application_id, task="generate", model_id=draft.model_id,
                                 questions_asked=True)
        session.add(prep)
    prep.status, prep.draft_id, prep.error = "ready", draft.id, None
    session.commit()
    return prep


def current_draft(session: Session, application_id: uuid.UUID) -> DocumentDraft | None:
    """The résumé the application works with: the preparation's current draft, else its newest ready draft."""
    prep = session.get(ResumePreparation, application_id)
    if prep is not None and prep.draft_id is not None:
        draft = session.get(DocumentDraft, prep.draft_id)
        if draft is not None and draft.status == "ready":
            return draft
    return session.scalar(select(DocumentDraft).where(DocumentDraft.application_id == application_id,
                                                      DocumentDraft.status == "ready")
                          .order_by(DocumentDraft.created_at.desc()).limit(1))


# --- The worker's side ---


@dataclass(frozen=True)
class Claimed:
    application_id: uuid.UUID
    task: str
    instruction: str | None
    model_id: str
    draft_id: uuid.UUID | None
    questions_asked: bool
    requests: tuple[dict[str, Any], ...] = ()  # the waiting requests when claimed: removed only when they succeed


def recover(session: Session, now: datetime) -> None:
    """Rows claimed by another (gone) process, or for longer than the lease, are queued again (or fail after
    MAX_ATTEMPTS)."""
    stale = session.scalars(select(ResumePreparation).where(ResumePreparation.status == "preparing").with_for_update(
        skip_locked=True))
    for prep in stale:
        if prep.runner == RUNNER and prep.claimed_at and now - prep.claimed_at < LEASE:
            continue
        if prep.attempts >= MAX_ATTEMPTS:
            prep.status, prep.error = "failed", "The résumé preparation was interrupted several times. Try again."
        else:
            prep.status = "queued"
        prep.runner = prep.claimed_at = None


def claim(factory: Callable[[], Session], now: datetime | None = None) -> Claimed | None:
    now = now or datetime.now(UTC)
    with factory() as session, session.begin():
        recover(session, now)
        prep = session.scalar(select(ResumePreparation).where(ResumePreparation.status == "queued")
                              .order_by(ResumePreparation.updated_at).with_for_update(skip_locked=True).limit(1))
        if prep is None:
            return None
        prep.status, prep.runner, prep.claimed_at, prep.attempts = "preparing", RUNNER, now, prep.attempts + 1
        return Claimed(prep.application_id, prep.task, prep.instruction, prep.model_id, prep.draft_id, prep.questions_asked,
                       tuple(prep.requests or ()))


def run_next(factory: Callable[[], Session], settings: GenerationSettings, *, provider: ModelProvider | None = None,
             catalog: pricing.PriceCatalog | None = None, now: datetime | None = None) -> bool:
    """Claims and processes one queued preparation. False: nothing queued."""
    item = claim(factory, now)
    if item is None:
        return False
    try:
        process(factory, settings, item, provider=provider, catalog=catalog)
    except (ai_usage.UsageError, pricing.PricingUnavailableError, GenerationInputError,
            document_drafts.DraftConflictError) as exc:
        _finish(factory, item, status="failed", error=str(exc)[:500])
    except ProviderError as exc:
        _finish(factory, item, status="failed", error=ai_usage.describe(exc))
    except Exception as exc:
        log.error("Unexpected %s while preparing a résumé (application %s)", type(exc).__name__, item.application_id)
        _finish(factory, item, status="failed", error="Unexpected error while preparing the résumé. Try again.")
    return True


def _finish(factory: Callable[[], Session], item: Claimed, *, note: str | None = None, consumed: bool = False,
            **values: Any) -> bool:
    """Stores the outcome only if this process still holds the claim (else another worker took over: nothing kept).
    `consumed`: the claimed requests were applied, so they leave the list; requests that arrived meanwhile stay and
    queue the next revision."""
    with factory() as session, session.begin():
        prep = session.get(ResumePreparation, item.application_id, with_for_update=True)
        if prep is None or prep.status != "preparing" or prep.runner != RUNNER:
            return False
        for name, value in values.items():
            setattr(prep, name, value)
        prep.runner = prep.claimed_at = None
        if consumed:
            prep.requests = list(prep.requests or [])[len(item.requests):]
        if prep.requests and prep.status == "ready":  # more requests arrived while this one ran: next revision
            prep.status, prep.task, prep.attempts = "queued", "revise", 0
            prep.instruction = describe(prep.requests)
            from app.services.worker import RESUME_WAKE  # the worker module imports this one
            RESUME_WAKE.set()
        if note:
            conversations.post_assistant(session, item.application_id, note, item.model_id, NOTE_VERSION)
        return True


def _recent(session: Session, application_id: uuid.UUID, limit: int = 12) -> list[tuple[str, str]]:
    conversation = conversations.find(session, application_id)
    return [(m.role, m.content) for m in conversations.messages(session, conversation)][-limit:]


def ask(factory: Callable[[], Session], settings: GenerationSettings, item: Claimed, *,
        provider: ModelProvider | None, catalog: pricing.PriceCatalog | None) -> list[str]:
    with factory() as session:
        baseline = resume_baseline.original_resume(session)
        evidence = replace(profile_evidence.current_evidence(session), preferences=resume_preferences(session),
                           withdrawn=profile_statements.withdrawn_texts(session))
        application = session.get(Application, item.application_id)
        job = application.job  # type: ignore[union-attr]
        messages = resume_questions.build_messages(
            replace(evidence, baseline=baseline), job.company, job.title, job.description,
            _recent(session, item.application_id, 20))
        job_id = job.id
    result = ai_usage.metered_completion(factory, settings, item.model_id, messages, kind="resume_questions",
                                         response_format=resume_questions.response_format(), operation_id=uuid.uuid4(),
                                         job_id=job_id, catalog=catalog, provider=provider,
                                         validate=resume_questions.QuestionsOutput.model_validate)
    return resume_questions.clean(result.data)


def process(factory: Callable[[], Session], settings: GenerationSettings, item: Claimed, *,
            provider: ModelProvider | None = None, catalog: pricing.PriceCatalog | None = None) -> None:
    if item.task == "prepare" and not item.questions_asked:
        questions = ask(factory, settings, item, provider=provider, catalog=catalog)
        if questions:
            lines = "\n".join(f"- {q}" for q in questions)
            _finish(factory, item, status="needs_attention", questions_asked=True,
                    note=f"Before I write your résumé, {'a quick question' if len(questions) == 1 else 'two quick questions'} "
                         f"about your experience:\n{lines}\n\nAnswer here, or choose Skip and I'll write it with what I "
                         "already know.")
            return
    requests = list(item.requests)
    with factory() as session:
        base = session.get(DocumentDraft, item.draft_id) if item.task == "revise" and item.draft_id else None
        revising = base is not None and base.status == "ready" and base.content is not None and bool(requests)
        before = _resume(base) if revising else None
    draft_id, attempt = _write(factory, settings, item, requests, base if revising else None, provider, catalog)
    if draft_id is None:
        return
    # Verify the requested changes; one corrected attempt when some weren't made.
    items = [ChecklistItem.model_validate(c) for r in requests for c in r.get("checklist", [])]
    with factory() as session:
        after = _resume(session.get(DocumentDraft, draft_id))
    results = revision_check.verify(after, items) if after and items else []
    missed = [x for x in results if x["status"] == "not_applied"]
    retried = False
    if missed:
        with factory() as session:
            first = session.get(DocumentDraft, draft_id)
        retry_id, _ = _write(factory, settings, item, requests, first, provider, catalog, missed=missed, quiet=True)
        if retry_id is not None:
            retried = True
            with factory() as session:
                document_drafts.discard(session, item.application_id, draft_id)  # superseded by the corrected attempt
                after = _resume(session.get(DocumentDraft, retry_id))
            draft_id = retry_id
            results = revision_check.verify(after, items) if after else results
    kept = revision_check.kept(before, after, items) if before and after and items else None
    verification = {"checked_at": datetime.now(UTC).isoformat(), "requests": results, "unrelated_kept": kept,
                    "retried": retried}
    with factory() as session, session.begin():
        row = session.get(DocumentDraft, draft_id, with_for_update=True)
        if row is not None:
            row.verification = verification
    not_done = [x for x in results if x["status"] == "not_applied"]
    done = describe(requests) if requests else ""
    if not requests:
        note = "Your résumé is ready. Tell me anything you'd like changed, or download it."
    else:
        note = f"I've updated your résumé: {done}." if revising else f"Your résumé is ready, with your requests: {done}."
        if not_done:
            note += "\n\nI couldn't confirm these changes, so please check them:\n" + "\n".join(
                f"- {x['action']} {x['new'] or x['old']}" + (f" ({x['where']})" if x["where"] else "") for x in not_done)
        note += "\nThe preview shows the new version; earlier versions stay in the history."
    _finish(factory, item, status="ready", draft_id=draft_id, questions_asked=True, note=note, consumed=True)


def _resume(draft: DocumentDraft | None) -> GeneratedResumeV5 | None:
    """A ready v5-family draft's content as the résumé reads it (None otherwise)."""
    if draft is None or draft.status != "ready" or not draft.content or draft.prompt_version not in V5_FAMILY:
        return None
    evidence = evidence_from_json(draft.evidence)
    content = versions.parse(draft.prompt_version, draft.content)
    original = versions.parse(draft.prompt_version, draft.generated) if draft.generated else None
    return versions.assemble(evidence, content, original, draft.prompt_version)  # type: ignore[return-value]


def _write(factory: Callable[[], Session], settings: GenerationSettings, item: Claimed, requests: list[dict[str, Any]],
           base: DocumentDraft | None, provider: ModelProvider | None, catalog: pricing.PriceCatalog | None, *,
           missed: list[dict[str, Any]] | None = None, quiet: bool = False) -> tuple[uuid.UUID | None, str]:
    """One generation (base None) or revision of `base`, with the requests. Returns the ready draft's id, or None after
    recording the failure (unless `quiet`: a failed corrected attempt keeps the first result). An answer that was cut
    off or didn't match the schema is tried once more (a new draft; the failed one stays as a record)."""
    for attempt in range(2):
        draft_id, prompt_version, error_type, error = _attempt(factory, settings, item, requests, base, provider,
                                                               catalog, missed)
        if draft_id is not None or error_type not in RETRYABLE or attempt:
            break
    if draft_id is None:
        if not quiet:
            _finish(factory, item, status="failed", error=(error or "The résumé couldn't be generated.")[:500])
        return None, prompt_version
    return draft_id, prompt_version


RETRYABLE = ("invalid_response", "truncated")


def _attempt(factory: Callable[[], Session], settings: GenerationSettings, item: Claimed, requests: list[dict[str, Any]],
             base: DocumentDraft | None, provider: ModelProvider | None, catalog: pricing.PriceCatalog | None,
             missed: list[dict[str, Any]] | None) -> tuple[uuid.UUID | None, str, str | None, str | None]:
    with factory() as session:
        started = document_drafts.start(
            session, settings, item.application_id, item.model_id, uuid.uuid4(),
            prompt_version=PROMPT_VERSION_REVISE_V2 if base is not None else None,
            revision_of=base.id if base is not None else None,
            instruction=describe(requests) if requests else None,
            stated=tuple(r["verbatim"] for r in requests))
        revision: dict[str, Any] = {"requests": requests}
        if base is not None:
            earlier = document_drafts.earlier_authored(session, base)[0] | authored_by_applicant(base.content, base.generated)[0]
            revision |= {
                "current": remap(evidence_from_json(base.evidence), started.evidence, base.content,  # type: ignore[arg-type]
                                 profile_statements.successors(session), earlier, mark=True),
                "conversation": [{"role": r, "content": c} for r, c in _recent(session, item.application_id)]}
        if missed:
            revision["not_yet_applied"] = [{k: x[k] for k in ("action", "where", "old", "new")} for x in missed]
        draft_id, prompt_version = started.draft.id, started.draft.prompt_version
    document_drafts.run(factory, settings, draft_id, item.model_id, started.evidence, started.job, catalog=catalog,
                        provider=provider, prompt_version=prompt_version, revision=revision)
    with factory() as session:
        draft = session.get(DocumentDraft, draft_id)
        if draft is None:
            return None, prompt_version, None, "The draft was removed."
        if draft.status != "ready":
            return None, prompt_version, draft.error_type, draft.error
    return draft_id, prompt_version, None, None


def read(prep: ResumePreparation | None, application_id: uuid.UUID) -> dict[str, Any]:
    if prep is None:
        return {"application_id": application_id, "status": "not_started", "task": None, "draft_id": None,
                "error": None, "instruction": None, "updated_at": None, "pending_requests": 0}
    return {"application_id": prep.application_id, "status": prep.status, "task": prep.task, "draft_id": prep.draft_id,
            "error": prep.error, "instruction": prep.instruction, "updated_at": prep.updated_at,
            "pending_requests": len(prep.requests or [])}

