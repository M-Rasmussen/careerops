"""The AI prepares an application's résumé in the background. Prepare (and Prepare all) writes it at once from what
is already known (My Profile, the original résumé, details confirmed in the conversation), with the writer model
(GENERATION_WRITER_MODEL): no question step, nothing to answer first, and missing qualifications never block it
(Phase 3; an earlier consultation stage asked questions first, and a row it left in `needs_attention` reads as
ready_to_generate). After that, change requests from the conversation wait as pending changes
and are applied together in one revision when the applicant asks. Every step is one bounded operation (Phase 5, see
`process`): the writer, deterministic checks and the rendered PDF's measurements, one independent hiring review and at
most one combined correction, then a deterministic choice; at most MAX_OPERATION_CALLS provider requests, counted
durably in the row so no retry, lease expiry or restart gets a fresh allowance. Every model call goes through
`ai_usage.metered_completion` (allowlisted model, cost cap, monthly budget, ledger).

A durable queue in `resume_preparations` (one row per application): `request` queues work (never twice at once),
`run_next` claims the oldest queued row (SKIP LOCKED) for this API process, and rows claimed by a process that is gone
(or longer than the lease) are queued again, up to MAX_ATTEMPTS. A worker that lost its claim stores nothing. Status
is separate from the application's own status and nothing here submits or selects anything."""

import logging
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import DateTime, cast, or_, select
from sqlalchemy.orm import Session

from app.agent import pricing
from app.agent.provider import ModelProvider, ProviderError
from app.agent import resume_versions as versions
from app.agent import revision_check
from app.agent.resume_draft_v5 import FAMILY as V5_FAMILY, GeneratedResumeV5, authored_by_applicant
from app.agent.revision_check import ChecklistItem
from app.agent.resume_facts import evidence_from_json
from app.agent import resume_review
from app.agent.resume_revision import fact_map, readable, remap
from app.config import GenerationSettings
from app.models import MAX_OPERATION_CALLS, AgentRun, Application, ApplicationStatus, DocumentDraft, ResumePreparation
from app.services import (ai_usage, conversations, document_drafts, profile_evidence, profile_statements,
                          resume_baseline, resume_documents)
from app.services.applicant_profile import resume_preferences
from app.services.resume_generation import GenerationInputError, JobPosting
from app.services.resume import skills as skilldb
from app.services.resume_render import RenderError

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
    for application_id in session.scalars(select(DocumentDraft.application_id).where(DocumentDraft.status == "ready",
                                                                                     DocumentDraft.kind == "resume")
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
            model_id: str | None = None, change: dict[str, Any] | None = None, start: bool = True) -> ResumePreparation:
    """Queues `task` for the application unless work is already queued or running (then that row is returned: no
    duplicate). A change request (`change`: {verbatim, instruction, checklist, ...}) is always recorded first, in
    order, with an id: a running revision leaves it for the next one, so it's never lost. `start=False` only records it
    (a pending change: the conversation never starts a revision by itself); the applicant starts the work (Generate,
    or telling the assistant to apply the changes now), and then every pending change is applied in one revision. A
    revision without a résumé yet becomes a generation (which applies the waiting requests). `task="fresh"`: a new
    résumé from the current My Profile and job, never a revision of the current one (a generation that also applies the
    waiting requests); the current résumé stays until it succeeds."""
    fresh = task == "fresh"
    if fresh:
        task = "generate"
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
    if prep.status != "preparing":  # a running worker keeps the résumé it claimed; it sets the new one when done
        adopt_current(session, prep)
    if change:
        change = {"id": str(uuid.uuid4()), **change}
        prep.requests = [*(prep.requests or []), change]  # a new list: JSONB changes are tracked by assignment
    if not start:  # recorded only: pending until the applicant asks for the update
        if prep.status == "new" and prep.draft_id is not None:  # an earlier résumé: the requests wait to revise it
            prep.status, prep.task, prep.instruction, prep.questions_asked = "ready", "revise", describe(prep.requests), True
        elif prep.status == "new":  # no résumé yet: the requests wait for the first one
            prep.status, prep.task, prep.instruction = "ready_to_generate", "generate", None
        session.commit()
        return prep
    if prep.status == "preparing" and prep.requests:  # asked to apply now while a revision runs: the next one follows
        prep.requests = [{**r, "apply": True} for r in prep.requests]
    if prep.status in ("queued", "preparing"):
        if prep.status == "queued" and prep.requests:
            prep.instruction = describe(prep.requests)
            if prep.task == "generate" and prep.draft_id is not None and not (prep.operation or {}).get("fresh"):
                prep.task = "revise"
        session.commit()
        return prep
    if task in ("revise", "generate") and prep.requests and prep.draft_id is not None and not fresh:
        task = "revise"  # waiting requests apply to the current résumé
    if task == "revise" and prep.draft_id is None:
        task = "generate"
    prep.status, prep.task, prep.model_id = "queued", task, model
    prep.instruction = describe(prep.requests) if prep.requests else None
    prep.attempts, prep.error, prep.runner, prep.claimed_at = 0, None, None, None
    # a new operation: a new bounded allowance (never on recovery); `fresh` keeps it a generation while queued
    prep.provider_calls, prep.operation = 0, {"fresh": True} if fresh else {}
    prep.updated_at = datetime.now(UTC)
    session.commit()
    return prep


def chat_status(prep: ResumePreparation, *, started: bool) -> str:
    """What actually happened to a request made in the chat, from the stored preparation (added to the reply)."""
    n = len(prep.requests or [])
    waiting = f"{n} change{'s' if n != 1 else ''} waiting"
    later = "The preview and downloads change only when the new revision is ready; I'll report what was confirmed."
    if started and prep.status == "preparing":
        return f"A revision is already running, so your pending changes ({waiting}) follow in the next one. {later}"
    if started and prep.status == "queued":
        return f"Writing the résumé now{f' with your pending changes ({waiting})' if n else ''}. {later}"
    if prep.draft_id is None:
        return f"Recorded for your résumé ({waiting}): it's included when you choose Generate résumé."
    if prep.status == "preparing":
        return (f"Recorded in Pending changes ({waiting}). The revision running now doesn't include it: choose Generate "
                "updated résumé when it's done.")
    return (f"Recorded in Pending changes ({waiting}). It isn't in the résumé yet: choose Generate updated résumé to "
            "apply your pending changes.")


def remove_request(session: Session, application_id: uuid.UUID, request_id: str) -> ResumePreparation:
    """Removes one pending change request. Refused (409) for one a running revision is already applying; a queued
    revision left with no requests is cancelled (the current résumé stays)."""
    prep = session.get(ResumePreparation, application_id, with_for_update=True)
    target = next((r for r in (prep.requests or []) if r.get("id") == request_id), None) if prep else None
    if prep is None or target is None:
        raise PreparationError("That change request isn't pending.", 404)
    if prep.status == "preparing" and prep.claimed_at is not None and _at(target) <= prep.claimed_at:
        raise PreparationError("That change is being applied now. Remove it from the new revision if you don't want it.")
    prep.requests = [r for r in prep.requests if r.get("id") != request_id]
    if prep.status == "queued" and prep.task == "revise":
        if prep.requests:
            prep.instruction = describe(prep.requests)
        else:
            prep.status = "ready"
    session.commit()
    return prep


def _at(change: dict[str, Any]) -> datetime:
    try:
        return datetime.fromisoformat(change["at"])
    except (KeyError, TypeError, ValueError):
        return datetime.min.replace(tzinfo=UTC)


def describe(requests: list[dict[str, Any]]) -> str:
    """The waiting requests, briefly, for display (the writer gets the applicant's exact words)."""
    return "\n".join((r.get("instruction") or r["verbatim"]).strip() for r in requests)[:2_000]


def restore(session: Session, application_id: uuid.UUID, draft_id: uuid.UUID) -> ResumePreparation:
    """Makes an earlier ready draft of this application the current résumé again (nothing is deleted)."""
    prep = session.get(ResumePreparation, application_id, with_for_update=True)
    draft = session.get(DocumentDraft, draft_id)
    if draft is None or draft.application_id != application_id or draft.status != "ready" or draft.kind != "resume":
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


def current_draft(session: Session, application_id: uuid.UUID,
                  prep: ResumePreparation | None = None) -> DocumentDraft | None:
    """The résumé the application works with: the preparation's current draft, else its newest ready draft."""
    prep = prep if prep is not None else session.get(ResumePreparation, application_id)
    if prep is not None and prep.draft_id is not None:
        draft = session.get(DocumentDraft, prep.draft_id)
        if draft is not None and draft.status == "ready":
            return draft
    return session.scalar(select(DocumentDraft).where(DocumentDraft.application_id == application_id,
                                                      DocumentDraft.kind == "resume", DocumentDraft.status == "ready")
                          .order_by(DocumentDraft.created_at.desc()).limit(1))


def adopt_current(session: Session, prep: ResumePreparation) -> None:
    """The revision baseline is the résumé the workspace shows (`current_draft`). When the preparation names none that is
    still ready (an application whose drafts predate preparations, or a draft no longer ready), that résumé becomes its
    current one, so a change request revises it instead of writing a new résumé. Only a draft the revision writer can
    read (the v5 family) is adopted; otherwise nothing changes and the next step is an initial generation. A valid
    current draft (e.g. a restored revision) is never replaced. No model call; the caller holds the row lock."""
    with session.no_autoflush:  # a new row isn't valid until request() sets its status
        current = current_draft(session, prep.application_id, prep)
    if current is not None and current.id != prep.draft_id and current.prompt_version in V5_FAMILY:
        prep.draft_id = current.id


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
    # This claim's token (stored in the row's `operation`): a worker whose row was reclaimed, even by another thread of
    # this process, no longer matches it, so it can't reserve a request, record progress or store an outcome.
    claim: str | None = None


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
        retry_at = ResumePreparation.operation["retry_at"].astext  # set while waiting out a rate limit (_retry_later)
        prep = session.scalar(select(ResumePreparation).where(
            ResumePreparation.status == "queued", or_(retry_at.is_(None), cast(retry_at, DateTime(timezone=True)) <= now))
                              .order_by(ResumePreparation.updated_at).with_for_update(skip_locked=True).limit(1))
        if prep is None:
            return None
        prep.status, prep.runner, prep.claimed_at, prep.attempts = "preparing", RUNNER, now, prep.attempts + 1
        token = str(uuid.uuid4())
        op = {k: v for k, v in (prep.operation or {}).items() if k != "retry_at"}
        prep.operation = {**op, "claim": token}  # the operation's progress (and budget) carry over
        return Claimed(prep.application_id, prep.task, prep.instruction, prep.model_id, prep.draft_id, prep.questions_asked,
                       tuple(prep.requests or ()), token)


def run_next(factory: Callable[[], Session], settings: GenerationSettings, *, provider: ModelProvider | None = None,
             catalog: pricing.PriceCatalog | None = None, now: datetime | None = None) -> bool:
    """Claims and processes one queued preparation. False: nothing queued."""
    item = claim(factory, now)
    if item is None:
        return False
    try:
        process(factory, settings, item, provider=provider, catalog=catalog)
    except (ai_usage.UsageError, pricing.PricingUnavailableError, GenerationInputError,
            document_drafts.DraftConflictError, RenderError) as exc:
        _finish(factory, item, status="failed", error=str(exc)[:500])
    except ProviderError as exc:
        _finish(factory, item, status="failed", error=ai_usage.describe(exc))
    except Exception as exc:
        log.error("Unexpected %s while preparing a résumé (application %s)", type(exc).__name__, item.application_id)
        _finish(factory, item, status="failed", error="Unexpected error while preparing the résumé. Try again.")
    return True


def _finish(factory: Callable[[], Session], item: Claimed, *, note: str | None = None, consumed: bool = False,
            unapplied: set[str] | frozenset[str] = frozenset(), **values: Any) -> bool:
    """Stores the outcome only if this process still holds the claim (else another worker took over: nothing kept).
    `consumed`: the claimed requests were applied, so they leave the list; requests that arrived meanwhile stay and
    queue the next revision."""
    with factory() as session, session.begin():
        prep = session.get(ResumePreparation, item.application_id, with_for_update=True)
        if not _held(prep, item):  # another worker took over (or the claim expired): nothing kept
            return False
        for name, value in values.items():
            setattr(prep, name, value)
        prep.runner = prep.claimed_at = None
        if consumed:
            claimed = {r.get("id") for r in item.requests} - set(unapplied)  # unapplied ones stay, marked
            prep.requests = [{**r, "unapplied": True, "apply": False} if r.get("id") in unapplied else r
                             for r in prep.requests or [] if r.get("id") not in claimed] if None not in claimed else \
                list(prep.requests or [])[len(item.requests):]
        if prep.status == "ready" and any(r.get("apply") for r in prep.requests or []):
            # the applicant asked for these to be applied now while this revision ran: the next revision follows
            prep.status, prep.task, prep.attempts = "queued", "revise", 0
            prep.provider_calls, prep.operation = 0, {}  # asked for while this one ran: its own operation
            prep.instruction = describe(prep.requests)
            from app.services.worker import RESUME_WAKE  # the worker module imports this one
            RESUME_WAKE.set()
        if note:
            conversations.post_assistant(session, item.application_id, note, item.model_id, NOTE_VERSION)
        return True


def _recent(session: Session, application_id: uuid.UUID, limit: int = 12) -> list[tuple[str, str]]:
    conversation = conversations.find(session, application_id)
    return [(m.role, m.content) for m in conversations.messages(session, conversation)][-limit:]


# Phase 5: one bounded operation per Prepare / Generate / Retry / revision the applicant starts.
#   A. the writer (an answer cut off or unreadable is written once more: the existing correction, within the budget);
#   B. deterministic checks and the rendered PDF's measurements (`_assess`);
#   C. one independent hiring review (resume-review-v1);
#   D. at most one combined correction (resume_versions.CORRECT_PROMPT_VERSION), only when the review found material, supported
#      improvements, or the PDF/checks/requests show a correctable problem (`_correction_reasons`);
#   E. final checks and a deterministic choice between the candidate and the correction (`_select`). Then it stops.
# Every outbound request takes one of MAX_OPERATION_CALLS from resume_preparations.provider_calls, committed before it
# is dispatched (a DB CHECK caps it); progress is persisted in `operation`, so a worker retry, lease expiry or restart
# resumes after the last step and never repeats one that was dispatched. The review never runs twice, a correction
# never runs twice, and nothing re-queues itself: the model never decides what runs next.
MAX_WRITER_CALLS = MAX_OPERATION_CALLS  # earlier name, kept for callers
INTERRUPTED = "The résumé preparation was interrupted while the résumé was being written. Try again."
NO_CALLS = "No model calls were left in this step's limit."
# The independent hiring review (agent/resume_review.py, resume-review-v1) is kept for internal testing but not run by
# default: in the Phase 5 evaluation it recommended a correction in every case, including résumés that already met the
# standard. Corrections are triggered by the backend's own measurements (`_correction_reasons`).
AUTOMATIC_REVIEW = False


def _held(prep: ResumePreparation | None, item: Claimed) -> bool:
    """This worker still holds the claim (read under the row lock): same process and the same claim token."""
    return (prep is not None and prep.status == "preparing" and prep.runner == RUNNER
            and (prep.operation or {}).get("claim") == item.claim)


def _reserve(factory: Callable[[], Session], item: Claimed, stage: str, **marks: Any) -> bool:
    """Takes one provider request from the operation's allowance and records the stage, committed before the request
    is dispatched. False: the allowance is used up, or this worker no longer holds the claim."""
    with factory() as session, session.begin():
        prep = session.get(ResumePreparation, item.application_id, with_for_update=True)
        if not _held(prep, item) or prep.provider_calls >= MAX_OPERATION_CALLS:  # type: ignore[union-attr]
            return False
        prep.provider_calls += 1  # type: ignore[union-attr]
        prep.operation = {**(prep.operation or {}), "stage": stage, **marks}  # type: ignore[union-attr]
        prep.claimed_at = datetime.now(UTC)  # type: ignore[union-attr]  # the lease covers one request, not four
        return True


def _update(factory: Callable[[], Session], item: Claimed, **marks: Any) -> None:
    with factory() as session, session.begin():
        prep = session.get(ResumePreparation, item.application_id, with_for_update=True)
        if _held(prep, item):
            prep.operation = {**(prep.operation or {}), **marks}  # type: ignore[union-attr]


def _record_write(factory: Callable[[], Session], item: Claimed, draft_id: uuid.UUID) -> None:
    with factory() as session, session.begin():
        prep = session.get(ResumePreparation, item.application_id, with_for_update=True)
        if _held(prep, item):
            op = dict(prep.operation or {})  # type: ignore[union-attr]
            prep.operation = {**op, "writes": [*op.get("writes", []), str(draft_id)]}  # type: ignore[union-attr]


def _operation(factory: Callable[[], Session], item: Claimed) -> tuple[dict[str, Any], int]:
    with factory() as session:
        prep = session.get(ResumePreparation, item.application_id)
        return (dict(prep.operation or {}), prep.provider_calls) if prep is not None else ({}, MAX_OPERATION_CALLS)


@dataclass
class Budget:
    """The writer's view of the operation's persistent allowance: each take() reserves one provider request."""

    factory: Callable[[], Session]
    item: Claimed
    stage: str = "writing"

    def take(self) -> bool:
        return _reserve(self.factory, self.item, self.stage)


# Phase 6: one automatic retry per operation after an explicit, temporary rate limit (HTTP 429), of the stage that was
# limited only. The row waits as queued with `operation.retry_at` (the worker is freed; claim skips it until then,
# across restarts); `operation.rate_limit` records that the retry is used. The retry is a new provider request: it
# takes one of MAX_OPERATION_CALLS and reserves its own spending (a 429 is refused before inference: its reservation
# was released). Nothing else (timeouts, network errors, quotas, other statuses) is retried.
RATE_LIMIT_DEFAULT = 5.0  # seconds, when the 429 gave no valid Retry-After
RATE_LIMIT_MAX_WAIT = 60.0  # a longer requested wait is reported instead of retried early


def _retry_later(factory: Callable[[], Session], item: Claimed, stage: str) -> tuple[bool, str | None]:
    """After the stage's draft failed: (True, None) = the row now waits for its one rate-limit retry; (False, text) =
    a rate limit that can't be retried, with the applicant's explanation; (False, None) = not a rate limit."""
    with factory() as session, session.begin():
        prep = session.get(ResumePreparation, item.application_id, with_for_update=True)
        if not _held(prep, item):
            return False, None
        op = dict(prep.operation or {})  # type: ignore[union-attr]
        raw = (op.get("writes") or [None])[-1] if stage == "writing" else (op.get("correction") or {}).get("draft")
        draft = session.get(DocumentDraft, uuid.UUID(raw)) if raw else None
        if draft is None or draft.error_type != "rate_limited":
            return False, None
        run = session.get(AgentRun, draft.run_id) if draft.run_id else None
        info = (run.diagnostics if run is not None else None) or {}
        delay = info.get("retry_after_seconds", RATE_LIMIT_DEFAULT)
        if "rate_limit" in op:
            why = "it was retried once automatically and was rate-limited again"
        elif info.get("rate_limit") != "temporary":
            why = "the provider reported a usage quota, not a short rate limit, so it wasn't retried automatically"
        elif not isinstance(delay, (int, float)) or delay > RATE_LIMIT_MAX_WAIT:
            why = "the provider asked to wait more than a minute, so it wasn't retried automatically"
        elif prep.provider_calls >= MAX_OPERATION_CALLS:  # type: ignore[union-attr]
            why = "no requests were left in this operation's limit, so it wasn't retried automatically"
        else:
            at = datetime.now(UTC) + timedelta(seconds=max(0.0, float(delay)))
            if stage == "optimizing":
                op["correction"] = {**op["correction"], "status": "rate_limited"}
            op.pop("claim", None)  # this worker's claim ends here
            prep.operation = {**op, "retry_at": at.isoformat(),  # type: ignore[union-attr]
                              "rate_limit": {"stage": stage, "draft": raw, "delay": delay}}
            prep.status, prep.runner, prep.claimed_at = "queued", None, None  # type: ignore[union-attr]
            prep.attempts = max(0, prep.attempts - 1)  # type: ignore[union-attr]  # waiting isn't an interruption
            return True, None
        if stage == "optimizing":
            return False, f"The automatic optimization was rate-limited by the AI provider: {why}. The first version is kept."
        return False, (f"The AI provider rate-limited the request: {why}. Any earlier résumé is unchanged; you can try "
                       "again in a few minutes.")


def _abandon(factory: Callable[[], Session], item: Claimed, ids: list[str | None]) -> None:
    """Recovery: drafts of this operation still generating were cut off (this worker holds the claim, so no request of
    ours is running for them): failed, so they never block a later generation. Their cost stays recorded."""
    with factory() as session, session.begin():
        if not _held(session.get(ResumePreparation, item.application_id, with_for_update=True), item):
            return
        for raw in [i for i in ids if i]:
            draft = session.get(DocumentDraft, uuid.UUID(raw), with_for_update=True)
            if draft is not None and draft.status == "generating":
                draft.status, draft.error_type = "failed", "interrupted"
                draft.error = "Generation didn't finish (the résumé preparation was interrupted)."


def _ready(factory: Callable[[], Session], ids: list[str | None]) -> uuid.UUID | None:
    """The last of these drafts that is ready (a write that completed before an interruption), else None."""
    with factory() as session:
        for raw in reversed([i for i in ids if i]):
            draft = session.get(DocumentDraft, uuid.UUID(raw))
            if draft is not None and draft.status == "ready" and draft.content:
                return draft.id
    return None


def _key(evidence: Any, fact_id: str) -> str:
    """A fact's identity across evidence captured at different times: its statement source, else record + text."""
    f = evidence.facts[fact_id]
    return f.source or f"{evidence.record(f.record).name}\n{f.text}"


def _assess(factory: Callable[[], Session], item: Claimed, draft_id: uuid.UUID,
            items: list[ChecklistItem]) -> dict[str, Any]:
    """Stage B/E: a ready draft's deterministic checks (as the review screen shows them), the requested changes found
    on it, the facts it cites, and the measurements of the PDF the download would produce."""
    with factory() as session:
        draft = session.get(DocumentDraft, draft_id)
        evidence = evidence_from_json(draft.evidence)  # type: ignore[union-attr]
        content = versions.parse(draft.prompt_version, draft.content)  # type: ignore[union-attr]
        generated = versions.parse(draft.prompt_version, draft.generated) if draft.generated else None  # type: ignore[union-attr]
        report_ = versions.review(evidence, content, generated, document_drafts.earlier_authored(session, draft))  # type: ignore[arg-type]
        layout = resume_documents.layout(session, item.application_id, draft_id)
        resume = _resume(draft)
        headings = headings_of(resume, draft.prompt_version) if resume else {}  # type: ignore[union-attr]
        stored = dict(draft.content)  # type: ignore[union-attr, arg-type]
    cited_ids = {f for x in (*stored["summary"], *(b for sec in (*stored["experience"], *stored["projects"])
                                                   for b in sec["bullets"])) for f in x["facts"] if f in evidence.facts}
    issues = [i.model_dump(mode="json") for i in report_.issues]
    return {"draft": draft_id, "evidence": evidence, "content": stored, "resume": resume, "layout": layout,
            "pages": layout["pages"], "issues": issues,
            "blocking": sum(i["severity"] == "blocking" for i in issues),
            "withdrawn": sum(i["code"] == "withdrawn_fact" for i in issues),
            "first_person": sum(i["code"] == "first_person" for i in issues),
            "results": revision_check.verify(resume, items, headings) if resume and items else [],
            "cited_ids": cited_ids, "cited": {_key(evidence, f) for f in cited_ids},
            "quantified_ids": {f for f in cited_ids if quantified(evidence.facts[f].text)}}


_VERSIONED = re.compile(r"\b([A-Za-z][\w+#.]*)\s+v?\d+(?:\.\d+)*\b")


def quantified(text: str) -> bool:
    """A measured result (a count, percentage, amount, time), not a version number ("Java 17", "Python 3.12": a number
    right after a technology name) and not a bare fragment ("30%."): at least three words around the number."""
    rest = _VERSIONED.sub(lambda m: "" if skilldb.lookup(m.group(1)) else m.group(0), text)
    return any(c.isdigit() for c in rest) and len(re.findall(r"[A-Za-z]{2,}", rest)) >= 3


# Deterministic findings concrete enough to justify the one correction: a line citing another record's fact or a fact
# that doesn't exist, one combining two client groups, or one restating what the applicant corrected or removed. Each
# is fixable from the confirmed evidence. The other checks (wording, technologies, numbers, skills) stay advisory: they
# have known false positives and are only inputs to a correction that runs for another reason.
CONCRETE_FINDINGS = {"wrong_record", "unknown_fact", "mixed_groups", "withdrawn_fact"}


def _correction_reasons(first: dict[str, Any], review: dict[str, Any]) -> list[str]:
    """Stage D's trigger, decided by the backend: an actual PDF overflow, a required change found not applied, a
    concrete factual or attribution finding, or (only when the optional independent review ran) its material, supported
    recommendations. Free space, optional wording, generic strengthening and qualification gaps never do."""
    reasons = []
    if review.get("status") == "completed" and review.get("material"):
        reasons.append("review")
    if first["pages"] > 1:
        reasons.append("layout")
    if missing(first["results"]):
        reasons.append("requests")
    if any(i["code"] in CONCRETE_FINDINGS for i in first["issues"]):
        reasons.append("facts")
    return reasons


def _protected(first: dict[str, Any], review: dict[str, Any], items: list[ChecklistItem]) -> set[str]:
    """Fact ids (of the candidate's evidence) that a correction must keep citing: what the reviewer marked to
    preserve, and every quantified accomplishment the candidate shows (unless the overflow is substantial, when
    choosing between results may be necessary). Identity is the fact itself (statement or record + text), never a
    number seen elsewhere. The applicant's own requests win: a fact a required removal or replacement names isn't
    protected."""
    keep = {f for f in review.get("preserve", []) if f in first["cited_ids"]}
    if first["layout"].get("overflow") != "substantial":
        keep |= first["quantified_ids"]
    named = [i.old.casefold() for i in items if i.action in ("remove", "replace") and i.old and not i.optional]
    return {f for f in keep if not any(o in first["evidence"].facts[f].text.casefold() for o in named)}


def _select(first: dict[str, Any], second: dict[str, Any] | None, protected: set[str]) -> tuple[bool, str]:
    """Stage E: the correction replaces the candidate only if it passes every deterministic guard. Interview value
    itself can't be measured: a correction that passes them is preferred because it carries out the review's
    recommendations; this is a policy, not a verified improvement."""
    if second is None:
        return False, "the corrected version couldn't be rendered"
    if second["withdrawn"] > first["withdrawn"]:
        return False, "the corrected version restated something no longer true"
    if second["blocking"] > first["blocking"]:
        return False, "the corrected version had more check findings"
    if second["first_person"] > first["first_person"]:
        return False, "the corrected version used first-person wording"
    if any(a["status"] == "applied" and b["status"] != "applied" for a, b in zip(first["results"], second["results"])):
        return False, "the corrected version undid a requested change"
    if len(missing(second["results"])) > len(missing(first["results"])):
        return False, "the corrected version missed a requested change"
    if second["pages"] > first["pages"]:
        return False, "the corrected version was longer"
    if first["pages"] > 1 and second["pages"] == first["pages"] and \
            second["layout"].get("overflow_pt", 0) >= first["layout"].get("overflow_pt", 0):
        return False, "the corrected version didn't reduce the overflow"
    lost = {_key(first["evidence"], f) for f in protected} - second["cited"]
    if lost:
        return False, f"the corrected version left out {len(lost)} protected accomplishment{'s' if len(lost) > 1 else ''}"
    if first["pages"] > 1 and second["pages"] == 1:
        return True, "it fits on one page and passed every check"
    return True, "it passed every check"


def _job(factory: Callable[[], Session], application_id: uuid.UUID) -> JobPosting:
    with factory() as session:
        job = session.get(Application, application_id).job  # type: ignore[union-attr]
        return JobPosting(job.id, job.company, job.title, job.description)


def _review(factory: Callable[[], Session], settings: GenerationSettings, item: Claimed, first: dict[str, Any],
            before: GeneratedResumeV5 | None, requests: list[dict[str, Any]], provider: ModelProvider | None,
            catalog: pricing.PriceCatalog | None) -> dict[str, Any]:
    """Stage C: one independent review request (already reserved). Any failure leaves the candidate as it is."""
    job = _job(factory, item.application_id)
    messages = resume_review.build_messages(
        first["evidence"], job.company, job.title, job.description, candidate=first["content"],
        rendered=readable(first["resume"]) if first["resume"] else {}, findings=first["issues"],
        layout=first["layout"], requests=requests, previous=readable(before) if before is not None else None)
    try:
        reply = ai_usage.metered_completion(
            factory, settings, settings.model_for("writer", item.model_id), messages, kind="resume_review",  # type: ignore[arg-type]
            response_format=resume_review.response_format(), operation_id=uuid.uuid4(), job_id=job.id,
            catalog=catalog, provider=provider, validate=resume_review.ReviewOutput.model_validate)
    except ProviderError as exc:
        return {"status": "failed", "reason": ai_usage.describe(exc)}
    except (ai_usage.UsageError, pricing.PricingUnavailableError) as exc:
        return {"status": "failed", "reason": str(exc)[:300]}
    except Exception as exc:
        log.error("Unexpected %s during a résumé review (application %s)", type(exc).__name__, item.application_id)
        return {"status": "failed", "reason": "Unexpected error during the review."}
    return {"status": "completed", "run_id": str(reply.run_id), **resume_review.vet(reply.data, first["evidence"])}


def _correct(factory: Callable[[], Session], settings: GenerationSettings, item: Claimed,
             requests: list[dict[str, Any]], first: dict[str, Any], review: dict[str, Any], reasons: list[str],
             protected: set[str], provider: ModelProvider | None,
             catalog: pricing.PriceCatalog | None) -> uuid.UUID | None:
    """Stage D: the one combined correction of the candidate (already reserved; a single attempt, never repeated)."""
    candidate = _draft(factory, first["draft"])

    def extra(evidence: Any) -> dict[str, Any]:
        ids = fact_map(first["evidence"], evidence)[0]  # the candidate's fact ids -> this draft's
        moved = lambda fs: [ids[f] for f in fs if f in ids]  # noqa: E731
        reviewed = {} if review.get("status") != "completed" else {  # only when the optional review ran
            "review": {"recommendations": [r | {"facts": moved(r["facts"])} for r in  # material first, order kept
                                           sorted(review.get("recommendations", []), key=lambda r: r["priority"] != "material")],
                       "factual_concerns": [c | {"facts": moved(c["facts"])} for c in review.get("factual_concerns", [])],
                       "layout_notes": review.get("layout", [])}}
        return reviewed | {
            "layout": {k: v for k, v in first["layout"].items() if k != "renderer"},
            "preserve": moved(sorted(protected)),
            "validation_findings": first["issues"]}

    try:
        draft_id, _, _, _ = _attempt(
            factory, settings, item, requests, candidate, provider, catalog, missing(first["results"]) or None, None,
            candidate.revision_of, version=versions.CORRECT_PROMPT_VERSION, extra=extra,
            on_start=lambda d: _update(factory, item, correction={"status": "started", "reasons": reasons,
                                                                  "draft": str(d)}))
    except (document_drafts.DraftConflictError, GenerationInputError) as exc:
        log.info("The combined correction couldn't start (application %s): %s", item.application_id, type(exc).__name__)
        return None
    return draft_id


def _summary(review: dict[str, Any], reasons: list[str], correction: dict[str, Any], outcome: tuple[bool, str] | None,
             final: dict[str, Any]) -> dict[str, Any]:
    """What the operation did, stored with the final draft's verification: short, honest, never a score."""
    if not reasons:
        state = "not_needed"
    elif correction.get("status") == "not_attempted":
        state = "not_attempted"
    elif outcome is None:
        state = "failed"
    else:
        state = "accepted" if outcome[0] else "rejected"
    unresolved = [correction["rate_limited"]] if correction.get("rate_limited") else []
    if final["pages"] > 1:
        unresolved.append(f"Still {final['pages']} pages: about {final['layout'].get('overflow_lines', '?')} lines run "
                          "past page one.")
    if final["withdrawn"]:
        unresolved.append(f"{final['withdrawn']} line{'s' if final['withdrawn'] > 1 else ''} may restate something you "
                          "corrected or removed in My Profile (see Checks in Edit résumé).")
    if final["blocking"]:
        unresolved.append(f"{final['blocking']} check finding{'s' if final['blocking'] > 1 else ''} to review (see "
                          "Checks in Edit résumé).")
    if "requests" in reasons and missing(final["results"]):
        unresolved.append("A requested change still wasn't found in the résumé (kept in Pending changes).")
    if "review" in reasons and state != "accepted":
        unresolved.append("The reviewer's recommended improvements weren't applied" +
                          (f": {outcome[1]}." if outcome and not outcome[0] else "."))
        concerns = review.get("factual_concerns") or []
        if concerns:
            unresolved.append(f"The reviewer raised {len(concerns)} accuracy concern{'s' if len(concerns) > 1 else ''} "
                              "to check yourself: " + "; ".join(c["concern"] for c in concerns[:3]))
    done = review.get("status") == "completed"
    return {
        "version": resume_review.PROMPT_VERSION, "status": review.get("status"), "reason": review.get("reason"),
        "correction": state, "correction_reasons": reasons,
        "selection": outcome[1] if outcome else correction.get("reason"),
        "unresolved": unresolved,
        "gaps": [g["requirement"] for g in review.get("gaps", []) if g.get("kind") == "genuine_gap"][:5] if done else [],
        "details": {k: review.get(k) for k in ("weaknesses", "recommendations", "rejected", "factual_concerns", "layout")}
        if done else None,
    }


WHY = {"layout": "to fit one page", "requests": "to apply a missed change", "facts": "to fix a factual or attribution "
       "finding", "review": "from the review"}


def review_note(summary: dict[str, Any]) -> str:
    """One or two plain sentences for the conversation's completion note ("" when nothing needed optimizing). Without
    the optional independent review, nothing about a review is said."""
    status, correction = summary["status"], summary["correction"]
    if status == "not_requested":
        why = " and ".join(WHY[r] for r in summary.get("correction_reasons", []) if r in WHY)
        text = {"not_needed": "",
                "accepted": f"One automatic optimization was applied ({why}).",
                "rejected": f"An automatic optimization ({why}) wasn't used ({summary['selection']}), so this is the "
                            "first version.",
                "failed": f"An automatic optimization ({why}) couldn't be completed, so this is the first version.",
                "not_attempted": "No model calls were left for an automatic optimization."}[correction]
        return "\n\n".join(t for t in (text, *summary["unresolved"]) if t)
    if status == "completed":
        text = {"not_needed": "Independent review: done, and no changes were needed.",
                "accepted": "Independent review: done, and one optimization was applied.",
                "rejected": f"Independent review: done. The suggested optimization wasn't used ({summary['selection']}), "
                            "so this is the reviewed version.",
                "failed": "Independent review: done, but the optimization couldn't be completed, so this is the reviewed "
                          "version.",
                "not_attempted": "Independent review: done, but no model calls were left to apply its suggestions."}[correction]
    else:
        text = f"The independent review couldn't be completed ({summary['reason'] or 'unknown'}), so this résumé hasn't " \
               "been independently reviewed."
        if correction == "accepted":
            text += " A layout optimization was applied."
    return "\n\n".join([text, *summary["unresolved"]])


def process(factory: Callable[[], Session], settings: GenerationSettings, item: Claimed, *,
            provider: ModelProvider | None = None, catalog: pricing.PriceCatalog | None = None) -> None:
    requests = list(item.requests)
    items = [ChecklistItem.model_validate(c) for r in requests for c in r.get("checklist", [])]
    with factory() as session:
        base = session.get(DocumentDraft, item.draft_id) if item.task == "revise" and item.draft_id else None
        revising = base is not None and base.status == "ready" and base.content is not None and bool(requests)
        before = _resume(base) if revising else None
    op, _ = _operation(factory, item)

    # A. The candidate: written once (recovery uses a write that completed; one that was dispatched is never repeated).
    candidate = _ready(factory, [op.get("candidate")])
    writes, limited = op.get("writes", []), op.get("rate_limit") or {}
    waited = limited.get("stage") == "writing" and writes[-1:] == [limited.get("draft")]  # its one retry is due
    if candidate is None:
        if op.get("stage") and not waited:  # a write was reserved or dispatched before an interruption
            candidate = _ready(factory, op.get("writes", [])[-1:])
            if candidate is None:
                _abandon(factory, item, op.get("writes", []))
                _finish(factory, item, status="failed", error=INTERRUPTED)
                return
        else:
            # An unreadable answer before the rate limit already used the writer's one extra write.
            candidate, _ = _write(factory, settings, item, requests, base if revising else None, provider, catalog,
                                  budget=Budget(factory, item), on_start=lambda d: _record_write(factory, item, d),
                                  attempts=2 - max(0, len(writes) - 1) if waited else 2)
            if candidate is None:
                return
        _update(factory, item, candidate=str(candidate))

    # B. Deterministic checks and the PDF's measurements.
    first = _assess(factory, item, candidate, items)

    # C. One independent review (never repeated: an interrupted one counts as failed).
    review = op.get("review")
    if review is None:
        if not AUTOMATIC_REVIEW:  # the default: no review request; the backend's own triggers decide (stage D)
            review = {"status": "not_requested"}
        elif _reserve(factory, item, "reviewing", review={"status": "started"}):
            review = _review(factory, settings, item, first, before, requests, provider, catalog)
        else:
            review = {"status": "skipped", "reason": NO_CALLS}
        _update(factory, item, review=review)
    elif review.get("status") == "started":
        review = {"status": "failed", "reason": "the review was interrupted"}
        _update(factory, item, review=review)

    # D. At most one combined correction, only when justified.
    reasons = _correction_reasons(first, review)
    protected = _protected(first, review, items)
    correction = op.get("correction") or {}
    corrected: uuid.UUID | None = None
    if (not correction or correction.get("status") == "rate_limited") and reasons:  # or its rate-limit retry is due
        limited_note = None
        if _reserve(factory, item, "optimizing", correction={"status": "started", "reasons": reasons}):
            corrected = _correct(factory, settings, item, requests, first, review, reasons, protected, provider, catalog)
            if corrected is None:
                waiting, limited_note = _retry_later(factory, item, "optimizing")
                if waiting:
                    return  # the candidate is kept in `operation`; only the correction is retried
            started_draft = (_operation(factory, item)[0].get("correction") or {}).get("draft")  # kept for diagnosis
            correction = {"status": "done" if corrected else "failed", "reasons": reasons,
                          "draft": str(corrected) if corrected else started_draft}
            if limited_note:
                correction["rate_limited"] = limited_note
        else:
            correction = {"status": "not_attempted", "reasons": reasons, "reason": NO_CALLS}
        _update(factory, item, correction=correction)
    elif correction.get("status") in ("started", "done"):  # recovery: use it only if it completed
        corrected = _ready(factory, [correction.get("draft")])
        if corrected is None:
            _abandon(factory, item, [correction.get("draft")])
        correction = {**correction, "status": "done" if corrected else "failed"}
        _update(factory, item, correction=correction)

    # E. Final checks and the choice; then stop.
    final, outcome, loser = first, None, None
    if corrected is not None:
        try:
            second = _assess(factory, item, corrected, items)
        except RenderError:
            second = None
        outcome = _select(first, second, protected)
        final, loser = (second, candidate) if outcome[0] else (first, corrected)  # type: ignore[assignment]
    summary = _summary(review, reasons, correction, outcome, final)
    page = {"pages": final["pages"], "attempted": "layout" in reasons and correction.get("status") in ("done", "failed"),
            "corrected": final is not first and final["pages"] < first["pages"], "fits": final["pages"] == 1}
    results = final["results"]
    after = final["resume"]
    kept = revision_check.kept(before, after, items) if before and after and items else None
    _, calls = _operation(factory, item)
    verification = {"checked_at": datetime.now(UTC).isoformat(), "requests": results, "unrelated_kept": kept,
                    "retried": correction.get("status") in ("done", "failed"), "page": page, "provider_calls": calls,
                    "writer_calls": calls - (review.get("status") in ("completed", "failed")),  # the review is no writer
                    "review": summary, "layout": {k: v for k, v in final["layout"].items() if k != "spill_text"}}
    with factory() as session, session.begin():
        held = _held(session.get(ResumePreparation, item.application_id, with_for_update=True), item)
        row = session.get(DocumentDraft, final["draft"], with_for_update=True)
        if row is not None and held:  # a worker that lost its claim writes nothing
            row.verification = verification
    note = "\n\n".join(t for t in (report(requests, results, revising), review_note(summary)) if t)
    # A request with a change found not applied stays pending (marked), so it's never lost with the ones that were.
    unapplied, at = set(), 0
    for r in requests:
        n = len(r.get("checklist", []))
        if missing(results[at:at + n]) and r.get("id"):
            unapplied.add(r["id"])
        at += n
    if unapplied:
        note += ("\n\nI kept the request" + ("s" if len(unapplied) > 1 else "") +
                 " I couldn't apply in Pending changes: remove or reword them, then Generate updated résumé.")
    note += "\n\nTell me anything you'd like changed: I'll collect your changes until you choose Generate updated résumé."
    if _finish(factory, item, status="ready", draft_id=final["draft"], questions_asked=True, note=note, consumed=True,
               unapplied=unapplied) and loser is not None:
        _discard(factory, item.application_id, loser)  # only once the choice is stored (a recovery repeats it otherwise)


def headings_of(resume: GeneratedResumeV5, prompt_version: str) -> dict[str, str]:
    """Each job's heading line as the draft's own renderer draws it (by ref): what a heading request is checked
    against. Renderers without structured headings (v1-v3) draw "Employer — Title, Location — Dates"."""
    module = resume_documents.renderer_for(prompt_version)
    draw = getattr(module, "heading_text", None)
    out = {}
    for s in resume.experience:
        section = s.model_dump(mode="json")
        out[s.ref] = draw(section) if draw else " — ".join(
            t for t in (s.name, ", ".join(t for t in (s.title, s.location) if t), s.dates) if t)
    return out


def rendered_headings(factory: Callable[[], Session], draft_id: uuid.UUID,
                      resume: GeneratedResumeV5 | None) -> dict[str, str]:
    return headings_of(resume, _draft(factory, draft_id).prompt_version) if resume is not None else {}


def heading_status(session: Session, application_id: uuid.UUID, items: list[ChecklistItem]) -> str | None:
    """For heading requests made in the chat (never sent to the writer): already shown by the current résumé's
    heading (a presentation of the confirmed record), else None (not something the Career Assistant can change)."""
    draft = current_draft(session, application_id)
    resume = _resume(draft)
    headings = headings_of(resume, draft.prompt_version) if resume is not None and draft is not None else {}
    if headings and items and all(revision_check._heading_shown(i, resume, headings) for i in items):  # type: ignore[arg-type]
        jobs = {revision_check._heading_job(resume, i.where).ref for i in items}  # type: ignore[arg-type, union-attr]
        return "The résumé's heading already shows this: " + "; ".join(headings[j] for j in sorted(jobs)) + \
            ". It comes from My Profile, so nothing needs to be generated."
    return None


def missing(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Required changes found not made: the only ones corrected (once) and kept in Pending changes."""
    return [x for x in results if x["status"] == "not_applied" and not x.get("optional")]


UNSUPPORTED = ("Each job's heading (employer, title, dates, location, employment type) comes from My Profile, and this "
               "résumé's template doesn't show the requested change, so the Career Assistant can't make it: change the "
               "job in My Profile if the record itself is wrong")


def report(requests: list[dict[str, Any]], results: list[dict[str, Any]], revising: bool) -> str:
    """What the finished step did, from the stored draft's verification only (never the chat's claims). Every change
    that isn't confirmed is listed by what is known about it; a fully confirmed step stays short."""
    if not requests:
        return "Your résumé is ready."
    ready = ("The updated résumé is ready: the preview and downloads show it." if revising else
             "Your résumé is ready: the preview and downloads show it.")
    if not results:  # requests without a checklist: nothing to check them against
        return f"{ready}\n\nYour requests ({describe(requests)}) couldn't be verified automatically: please check the preview."

    def label(x: dict[str, Any]) -> str:
        return f"- {x['action']} {x['new'] or x['old']}".rstrip() + (f" ({x['where']})" if x["where"] else "")

    optional = [x for x in results if x.get("optional") and x["status"] in ("not_applied", "partial", "unverified")]
    groups = [
        ("Confirmed in the résumé:", [x for x in results if x["status"] == "applied"]),
        ("Partly found, please check:", [x for x in results if x["status"] == "partial" and x not in optional]),
        ("Couldn't be verified automatically, please check the preview:",
         [x for x in results if x["status"] == "unverified" and x not in optional]),
        ("Not applied (kept in Pending changes):", missing(results)),
        (f"Not changed: {UNSUPPORTED}:", [x for x in results if x["status"] == "unsupported"]),
        ("Optional suggestions not included (space or relevance):", optional),
    ]
    return "\n\n".join([ready, *(f"{title}\n" + "\n".join(label(x) for x in xs) for title, xs in groups if xs)])


def _draft(factory: Callable[[], Session], draft_id: uuid.UUID) -> DocumentDraft:
    with factory() as session:
        draft = session.get(DocumentDraft, draft_id)
        session.expunge(draft)
        return draft


def _load(factory: Callable[[], Session], draft_id: uuid.UUID) -> GeneratedResumeV5 | None:
    with factory() as session:
        return _resume(session.get(DocumentDraft, draft_id))


def _discard(factory: Callable[[], Session], application_id: uuid.UUID, draft_id: uuid.UUID) -> None:
    with factory() as session:
        draft = session.get(DocumentDraft, draft_id)
        if draft is not None and draft.status != "discarded":  # recovery may repeat the final choice
            document_drafts.discard(session, application_id, draft_id)


def _resume(draft: DocumentDraft | None) -> GeneratedResumeV5 | None:
    """A ready v5-family draft's content as the résumé reads it (None otherwise)."""
    if draft is None or draft.status != "ready" or not draft.content or draft.prompt_version not in V5_FAMILY:
        return None
    evidence = evidence_from_json(draft.evidence)
    content = versions.parse(draft.prompt_version, draft.content)
    original = versions.parse(draft.prompt_version, draft.generated) if draft.generated else None
    return versions.assemble(evidence, content, original, draft.prompt_version)  # type: ignore[return-value]


RETRYABLE = ("invalid_response", "truncated")


def _write(factory: Callable[[], Session], settings: GenerationSettings, item: Claimed, requests: list[dict[str, Any]],
           base: DocumentDraft | None, provider: ModelProvider | None, catalog: pricing.PriceCatalog | None, *,
           budget: Budget, missed: list[dict[str, Any]] | None = None, fit: dict[str, int] | None = None,
           quiet: bool = False, attempts: int = 2, parent: uuid.UUID | None | bool = False,
           on_start: Callable[[uuid.UUID], None] | None = None) -> tuple[uuid.UUID | None, str]:
    """One generation (base None) or revision of `base`, with the requests. Returns the ready draft's id, or None after
    recording the failure (unless `quiet`: a failed corrective attempt keeps the first result). An answer that was cut
    off or didn't match the schema is tried again within `attempts` and the step's writer budget (a new draft; the
    failed one stays as a record). `parent`: the revision_of to record when it isn't `base` (a corrective attempt
    belongs where the draft it corrects belongs)."""
    draft_id, prompt_version, error, error_type = None, "", None, None
    for attempt in range(attempts):
        if not budget.take():
            error = error or "The résumé couldn't be generated within this step's limit of model calls."
            break
        draft_id, prompt_version, error_type, error = _attempt(factory, settings, item, requests, base, provider,
                                                               catalog, missed, fit, parent, on_start=on_start)
        if draft_id is not None or error_type not in RETRYABLE:
            break
    if draft_id is None and error_type == "rate_limited":
        waiting, why = _retry_later(factory, item, "writing")
        if waiting:
            return None, prompt_version
        error = why or error
    if draft_id is None:
        if not quiet:
            _finish(factory, item, status="failed", error=(error or "The résumé couldn't be generated.")[:500])
        return None, prompt_version
    return draft_id, prompt_version


def _attempt(factory: Callable[[], Session], settings: GenerationSettings, item: Claimed, requests: list[dict[str, Any]],
             base: DocumentDraft | None, provider: ModelProvider | None, catalog: pricing.PriceCatalog | None,
             missed: list[dict[str, Any]] | None, fit: dict[str, int] | None,
             parent: uuid.UUID | None | bool, *, version: str | None = None,
             extra: Callable[[Any], dict[str, Any]] | None = None,
             on_start: Callable[[uuid.UUID], None] | None = None) -> tuple[uuid.UUID | None, str, str | None, str | None]:
    writer = settings.model_for("writer", item.model_id)
    with factory() as session:
        started = document_drafts.start(
            session, settings, item.application_id, writer, uuid.uuid4(),
            prompt_version=version or (versions.REVISE_PROMPT_VERSION if base is not None else None),
            revision_of=(parent if parent is not False else base.id) if base is not None else None,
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
        if fit:
            revision["fit_to_page"] = fit
        if extra is not None:
            revision |= extra(started.evidence)
        draft_id, prompt_version = started.draft.id, started.draft.prompt_version
    if on_start is not None:
        on_start(draft_id)  # recorded before the request is dispatched, for recovery
    document_drafts.run(factory, settings, draft_id, writer, started.evidence, started.job, catalog=catalog,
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
        return {"application_id": application_id, "status": "not_started", "task": None, "draft_id": None, "stage": None,
                "error": None, "instruction": None, "updated_at": None, "pending_requests": 0, "requests": []}
    status = "ready_to_generate" if prep.status == "needs_attention" else prep.status  # left by the removed consultation
    stage = (prep.operation or {}).get("stage") if prep.status == "preparing" else \
        "rate_limited" if prep.status == "queued" and (prep.operation or {}).get("retry_at") else None
    return {"application_id": prep.application_id, "status": status, "task": prep.task, "draft_id": prep.draft_id,
            "stage": stage,
            "error": prep.error, "instruction": prep.instruction, "updated_at": prep.updated_at,
            "pending_requests": len(prep.requests or []),
            "requests": [{"id": r.get("id"), "instruction": (r.get("instruction") or r.get("verbatim") or "")[:500],
                          "at": r.get("at"), "unapplied": bool(r.get("unapplied"))} for r in prep.requests or []]}

