"""The AI prepares an application's résumé in the background. Prepare consults first: the assistant model (Haiku)
asks up to three material questions together, once, only when the answers would materially strengthen the résumé;
then the conversation continues until it has what it needs (ready_to_generate) or the applicant skips; the résumé is
written only on Generate (or an explicit "write it now"), by the writer model (Sonnet; GENERATION_WRITER_MODEL).
Without questions it's written at once. After that, change requests from the conversation wait as pending changes
and are applied together in one revision when the applicant asks. Every generated résumé is rendered and its pages
counted; one over a page gets one shortening attempt (see MAX_WRITER_CALLS for the bounded retry policy). Every model
call goes through `ai_usage.metered_completion` (allowlisted model, cost cap, monthly budget, ledger).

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
from app.agent.resume_draft_v5 import FAMILY as V5_FAMILY, PROMPT_VERSION_REVISE_V4, GeneratedResumeV5, authored_by_applicant
from app.agent.revision_check import ChecklistItem
from app.agent.resume_facts import evidence_from_json
from app.agent.resume_revision import remap
from app.config import GenerationSettings
from app.models import Application, ApplicationStatus, DocumentDraft, ResumePreparation
from app.services import (ai_usage, conversations, document_drafts, profile_evidence, profile_statements,
                          resume_baseline, resume_documents)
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
            model_id: str | None = None, change: dict[str, Any] | None = None, start: bool = True) -> ResumePreparation:
    """Queues `task` for the application unless work is already queued or running (then that row is returned: no
    duplicate). A change request (`change`: {verbatim, instruction, checklist, ...}) is always recorded first, in
    order, with an id: a running revision leaves it for the next one, so it's never lost. `start=False` only records it
    (a pending change: the conversation never starts a revision by itself); the applicant starts the work (Generate,
    or telling the assistant to apply the changes now), and then every pending change is applied in one revision. A
    revision without a résumé yet becomes a generation (which applies the waiting requests)."""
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


def mark_ready_to_generate(session: Session, application_id: uuid.UUID) -> None:
    """The consultation has what it needs: the résumé waits for the applicant's Generate (nothing is written now)."""
    prep = session.get(ResumePreparation, application_id, with_for_update=True)
    if prep is not None and prep.status == "needs_attention":
        prep.status = "ready_to_generate"
        session.commit()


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


def current_draft(session: Session, application_id: uuid.UUID,
                  prep: ResumePreparation | None = None) -> DocumentDraft | None:
    """The résumé the application works with: the preparation's current draft, else its newest ready draft."""
    prep = prep if prep is not None else session.get(ResumePreparation, application_id)
    if prep is not None and prep.draft_id is not None:
        draft = session.get(DocumentDraft, prep.draft_id)
        if draft is not None and draft.status == "ready":
            return draft
    return session.scalar(select(DocumentDraft).where(DocumentDraft.application_id == application_id,
                                                      DocumentDraft.status == "ready")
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
            unapplied: set[str] | frozenset[str] = frozenset(), **values: Any) -> bool:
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
            claimed = {r.get("id") for r in item.requests} - set(unapplied)  # unapplied ones stay, marked
            prep.requests = [{**r, "unapplied": True, "apply": False} if r.get("id") in unapplied else r
                             for r in prep.requests or [] if r.get("id") not in claimed] if None not in claimed else \
                list(prep.requests or [])[len(item.requests):]
        if prep.status == "ready" and any(r.get("apply") for r in prep.requests or []):
            # the applicant asked for these to be applied now while this revision ran: the next revision follows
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
        evidence = replace(profile_evidence.current_evidence(session, item.application_id),
                           preferences=resume_preferences(session),
                           withdrawn=profile_statements.withdrawn_texts(session))
        application = session.get(Application, item.application_id)
        job = application.job  # type: ignore[union-attr]
        messages = resume_questions.build_messages(
            replace(evidence, baseline=baseline), job.company, job.title, job.description,
            _recent(session, item.application_id, 20))
        job_id = job.id
    result = ai_usage.metered_completion(factory, settings, settings.model_for("assistant", item.model_id), messages,
                                         kind="resume_questions",
                                         response_format=resume_questions.response_format(), operation_id=uuid.uuid4(),
                                         job_id=job_id, catalog=catalog, provider=provider,
                                         validate=resume_questions.QuestionsOutput.model_validate)
    return resume_questions.clean(result.data)


# The bounded retry policy of one preparation step (each is one writer call, all within MAX_WRITER_CALLS):
#   a model failure (cut off / unreadable): the same write once more;
#   a requested change not found afterwards: one corrected attempt;
#   a rendered PDF over one page: one shortening attempt.
# Nothing else calls the writer, and a step never re-queues itself (only the applicant starts the next one).
MAX_WRITER_CALLS = 4


@dataclass
class Budget:
    left: int = MAX_WRITER_CALLS

    def take(self) -> bool:
        if self.left <= 0:
            return False
        self.left -= 1
        return True


def process(factory: Callable[[], Session], settings: GenerationSettings, item: Claimed, *,
            provider: ModelProvider | None = None, catalog: pricing.PriceCatalog | None = None) -> None:
    if item.task == "prepare" and not item.questions_asked:
        questions = ask(factory, settings, item, provider=provider, catalog=catalog)
        if questions:
            lines = "\n".join(f"- {q}" for q in questions)
            _finish(factory, item, status="needs_attention", questions_asked=True,
                    note=f"Before I write your résumé, {'a quick question' if len(questions) == 1 else 'a few quick questions'} "
                         f"about your experience:\n{lines}\n\nAnswer here (in one message or several), or choose Skip and "
                         "I'll write it with what I already know.")
            return
    requests = list(item.requests)
    budget = Budget()
    with factory() as session:
        base = session.get(DocumentDraft, item.draft_id) if item.task == "revise" and item.draft_id else None
        revising = base is not None and base.status == "ready" and base.content is not None and bool(requests)
        before = _resume(base) if revising else None
    draft_id, _ = _write(factory, settings, item, requests, base if revising else None, provider, catalog, budget=budget)
    if draft_id is None:
        return
    # Verify the requested changes; one corrected attempt when some weren't made.
    items = [ChecklistItem.model_validate(c) for r in requests for c in r.get("checklist", [])]
    after = _load(factory, draft_id)
    def check(draft: uuid.UUID, resume: GeneratedResumeV5 | None) -> list[dict[str, Any]]:
        return revision_check.verify(resume, items, rendered_headings(factory, draft, resume)) if resume and items else []

    results = check(draft_id, after)
    retried = False
    # Only a required change found missing is corrected (never an optional, unsupported or unverifiable one), once.
    if missing(results) and budget.left:
        first = _draft(factory, draft_id)
        retry_id, _ = _write(factory, settings, item, requests, first, provider, catalog, budget=budget, quiet=True,
                             missed=missing(results), attempts=1, parent=first.revision_of)
        if retry_id is not None:
            retried = True
            _discard(factory, item.application_id, draft_id)  # superseded by the corrected attempt
            draft_id, after = retry_id, _load(factory, retry_id)
            results = check(retry_id, after) if after else results
    # One page, measured on the PDF the download would produce; one shortening attempt when it runs over.
    page = {"pages": _pages(factory, item.application_id, draft_id), "attempted": False, "corrected": False}
    if page["pages"] > 1 and budget.left:
        page["attempted"] = True
        over = _draft(factory, draft_id)
        fit_id, _ = _write(factory, settings, item, requests, over, provider, catalog, budget=budget, quiet=True,
                           fit={"pages": page["pages"]}, attempts=1, parent=over.revision_of)
        if fit_id is not None:
            fitted = _load(factory, fit_id)
            fit_results = check(fit_id, fitted)
            fit_pages = _pages(factory, item.application_id, fit_id)
            # Kept only if shorter and every change applied before is still applied (each one, not just as many).
            kept_all = all(f["status"] == "applied" for r, f in zip(results, fit_results) if r["status"] == "applied") \
                and len(fit_results) == len(results)
            if fit_pages < page["pages"] and kept_all:
                _discard(factory, item.application_id, draft_id)
                draft_id, after, results = fit_id, fitted, fit_results or results
                page |= {"pages": fit_pages, "corrected": True}
            else:  # the shorter version lost a requested change or wasn't shorter: keep the first
                _discard(factory, item.application_id, fit_id)
    page["fits"] = page["pages"] == 1
    kept = revision_check.kept(before, after, items) if before and after and items else None
    verification = {"checked_at": datetime.now(UTC).isoformat(), "requests": results, "unrelated_kept": kept,
                    "retried": retried, "page": page, "writer_calls": MAX_WRITER_CALLS - budget.left}
    with factory() as session, session.begin():
        row = session.get(DocumentDraft, draft_id, with_for_update=True)
        if row is not None:
            row.verification = verification
    note = report(requests, results, revising)
    if not page["fits"]:
        note += (f"\n\nIt still runs to {page['pages']} pages{' after one shortening attempt' if page['attempted'] else ''}, "
                 "so the one-page check failed. Ask me to shorten it, or edit it below.")
    elif page["corrected"]:
        note += "\n\nThe first version ran over one page, so I shortened it to fit."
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
    _finish(factory, item, status="ready", draft_id=draft_id, questions_asked=True, note=note, consumed=True,
            unapplied=unapplied)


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
        document_drafts.discard(session, application_id, draft_id)


def _pages(factory: Callable[[], Session], application_id: uuid.UUID, draft_id: uuid.UUID) -> int:
    with factory() as session:
        return resume_documents.estimate_pages(session, application_id, draft_id).pages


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
           quiet: bool = False, attempts: int = 2, parent: uuid.UUID | None | bool = False) -> tuple[uuid.UUID | None, str]:
    """One generation (base None) or revision of `base`, with the requests. Returns the ready draft's id, or None after
    recording the failure (unless `quiet`: a failed corrective attempt keeps the first result). An answer that was cut
    off or didn't match the schema is tried again within `attempts` and the step's writer budget (a new draft; the
    failed one stays as a record). `parent`: the revision_of to record when it isn't `base` (a corrective attempt
    belongs where the draft it corrects belongs)."""
    draft_id, prompt_version, error = None, "", None
    for attempt in range(attempts):
        if not budget.take():
            error = error or "The résumé couldn't be generated within this step's limit of model calls."
            break
        draft_id, prompt_version, error_type, error = _attempt(factory, settings, item, requests, base, provider,
                                                               catalog, missed, fit, parent)
        if draft_id is not None or error_type not in RETRYABLE:
            break
    if draft_id is None:
        if not quiet:
            _finish(factory, item, status="failed", error=(error or "The résumé couldn't be generated.")[:500])
        return None, prompt_version
    return draft_id, prompt_version


def _attempt(factory: Callable[[], Session], settings: GenerationSettings, item: Claimed, requests: list[dict[str, Any]],
             base: DocumentDraft | None, provider: ModelProvider | None, catalog: pricing.PriceCatalog | None,
             missed: list[dict[str, Any]] | None, fit: dict[str, int] | None,
             parent: uuid.UUID | None | bool) -> tuple[uuid.UUID | None, str, str | None, str | None]:
    writer = settings.model_for("writer", item.model_id)
    with factory() as session:
        started = document_drafts.start(
            session, settings, item.application_id, writer, uuid.uuid4(),
            prompt_version=PROMPT_VERSION_REVISE_V4 if base is not None else None,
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
        draft_id, prompt_version = started.draft.id, started.draft.prompt_version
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
        return {"application_id": application_id, "status": "not_started", "task": None, "draft_id": None,
                "error": None, "instruction": None, "updated_at": None, "pending_requests": 0, "requests": []}
    return {"application_id": prep.application_id, "status": prep.status, "task": prep.task, "draft_id": prep.draft_id,
            "error": prep.error, "instruction": prep.instruction, "updated_at": prep.updated_at,
            "pending_requests": len(prep.requests or []),
            "requests": [{"id": r.get("id"), "instruction": (r.get("instruction") or r.get("verbatim") or "")[:500],
                          "at": r.get("at"), "unapplied": bool(r.get("unapplied"))} for r in prep.requests or []]}

