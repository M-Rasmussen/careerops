"""Persistent AI resume drafts for Preparing applications (Stage 2D.2B).

Lifecycle: generating -> ready | failed; ready | failed -> discarded. A structurally valid result is stored as ready
even with blocking findings: the report says what is unsupported, and nothing is called verified.

Generation runs in three short steps, with no database connection held while the model works:
1. start   - one transaction: lock the application (lock order: application, then its drafts), check it is Preparing,
             apply the idempotency key, refuse a second generating draft, store the evidence and a generating draft;
2. run     - in the background (in-process): one budgeted model call (ai_usage.metered_completion, operation_id =
             the draft id, so the ledger ties every call to its draft);
3. finish  - one transaction: lock the application again and re-check it. A result for an application submitted in
             the meantime is not kept (the draft fails; the cost stays recorded in the ledger).

A generating draft whose API process is gone (restart) or that is older than STALE_AFTER becomes failed when next
read; its ledger reservation stays charged until settled or swept (ai_usage). Nothing here logs prompts, evidence,
generated text or provider error bodies."""

import hashlib
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.agent import pricing
from app.agent.provider import ModelProvider, ProviderError
from app.agent.resume_draft import ValidationReport
from app.agent.requirements import CLASSIFIER_VERSION, classify_gaps
from app.agent.resume_draft_v5 import (BASELINE_VERSIONS, FAMILY as V5_FAMILY, V8_VERSIONS, authored_by_applicant,
                                       review_aids)
from app.agent.resume_versions import PROMPT_VERSION, Output, assemble, check, output_model, parse, review
from app.agent.resume_facts import ResumeEvidence, evidence_from_json, evidence_to_json
from app.config import GenerationSettings
from app.models import (
    AgentRun, Application, ApplicationStatus, DocumentDraft, DocumentDraftApproval, DocumentVersion,
    RenderedDocumentVersion,
)
from app.schemas import ApplicantSnapshot
from app.services import ai_usage, profile_evidence, profile_statements, resume_baseline
from app.services.applicant_info import snapshot_from_profile
from app.services.applicant_profile import get_profile, lock_profile, resume_preferences
from app.services.resume_generation import GenerationInputError, JobPosting, generate_from_evidence, require_evidence

log = logging.getLogger(__name__)

RUNNER = str(uuid.uuid4())  # this API process. shortcut: assumes one API process; with several, use a worker id table
STALE_AFTER = timedelta(hours=1)
SUBMITTED = "This application is recorded as submitted, so its drafts can't change."
LABELS = {"resume": "resume", "cover_letter": "cover letter"}


class DraftNotFoundError(Exception):
    pass


class DraftConflictError(Exception):
    """A user-facing reason the request conflicts with the draft's or application's state (no private data)."""


class DraftEditError(ValueError):
    """An edit that references records or facts the draft doesn't have."""


class ApprovalRefusedError(ValueError):
    """An approval the draft's own checks don't allow (blocking findings, or warnings not acknowledged)."""


@dataclass(frozen=True)
class Started:
    draft: DocumentDraft
    created: bool  # False: an earlier request with the same idempotency key (no new generation)
    job: JobPosting | None = None
    evidence: ResumeEvidence | None = None


def _lock_application(session: Session, application_id: uuid.UUID) -> Application:
    application = session.scalar(select(Application).where(Application.id == application_id)
                                 .with_for_update(of=Application))
    if application is None:
        raise DraftNotFoundError
    return application


def expire_interrupted(session: Session, application_id: uuid.UUID | None = None, now: datetime | None = None) -> int:
    """Generating drafts whose process is gone (restart) or that ran too long become failed. Caller commits."""
    now = now or datetime.now(timezone.utc)
    stmt = update(DocumentDraft).where(
        DocumentDraft.status == "generating",
        or_(DocumentDraft.runner.is_distinct_from(RUNNER), DocumentDraft.created_at < now - STALE_AFTER),
    ).values(status="failed", error_type="interrupted", updated_at=now,
             error="Generation didn't finish (for example, CareerOps restarted). Any cost of the request stays recorded.")
    if application_id is not None:
        stmt = stmt.where(DocumentDraft.application_id == application_id)
    return session.execute(stmt).rowcount or 0


def start(session: Session, settings: GenerationSettings, application_id: uuid.UUID, model_id: str,
          idempotency_key: uuid.UUID, *, prompt_version: str | None = None, revision_of: uuid.UUID | None = None,
          instruction: str | None = None, stated: tuple[str, ...] = (), kind: str = "resume") -> Started:
    """Records a generating draft, or returns the draft an earlier request with this key created. Raises
    ai_usage.ModelNotAllowedError, DraftNotFoundError, DraftConflictError or GenerationInputError. A revision
    (resume-revise-v1) records the draft it revises and the applicant's request. `kind` "cover_letter": one generating
    cover letter per application (independent of its résumé), with the withdrawn statements and requests frozen too."""
    label = LABELS[kind]
    if settings.find(model_id) is None:
        raise ai_usage.ModelNotAllowedError("This model isn't one of the configured generation models.")
    version = prompt_version or PROMPT_VERSION
    # The original résumé (master résumé, contact details removed), read before any lock: v7's baseline.
    baseline = resume_baseline.original_resume(session) if version in BASELINE_VERSIONS else ""
    try:
        application = _lock_application(session, application_id)
        existing = session.scalar(select(DocumentDraft).where(DocumentDraft.idempotency_key == idempotency_key))
        if existing is not None:
            if existing.application_id != application_id or existing.model_id != model_id or existing.kind != kind:
                raise DraftConflictError("This request key was already used for a different request.")
            session.commit()
            return Started(existing, created=False)
        if application.status != ApplicationStatus.PREPARING:
            raise DraftConflictError(f"Only applications being prepared can get a generated {label}.")
        expire_interrupted(session, application_id)
        if session.scalar(select(DocumentDraft.id).where(DocumentDraft.application_id == application_id,
                                                         DocumentDraft.kind == kind,
                                                         DocumentDraft.status == "generating")):
            raise DraftConflictError(f"A {label} is already being generated for this application.")
        # The latest saved My Profile, captured here, before the model is called: this draft's evidence never changes
        # afterwards, whatever happens to My Profile or the application's own (historical) applicant information.
        evidence = replace(require_evidence(profile_evidence.current_evidence(session, application_id)), baseline=baseline)
        if kind == "cover_letter":  # what the letter must never state, and the applicant's own instructions
            evidence = replace(evidence, withdrawn=profile_statements.withdrawn_texts(session), stated=stated)
        elif version in V8_VERSIONS:  # v8: standing preferences, withdrawn statements and the requests, frozen too
            evidence = replace(evidence, preferences=resume_preferences(session),
                               withdrawn=profile_statements.withdrawn_texts(session), stated=stated)
        job = application.job
        posting = JobPosting(job.id, job.company, job.title, job.description)
        draft = DocumentDraft(
            id=uuid.uuid4(), application_id=application_id, kind=kind, status="generating", version=1,
            model_id=model_id, prompt_version=version, idempotency_key=idempotency_key, revision_of=revision_of,
            instruction=instruction,
            snapshot_version=FROM_PROFILE, runner=RUNNER, evidence=evidence_to_json(evidence),
            created_at=func.clock_timestamp(),  # not now(): drafts made in one transaction must still be ordered
            job_description_sha256=hashlib.sha256((job.description or "").encode()).hexdigest(),
        )
        session.add(draft)
        session.commit()
    except IntegrityError:
        # Backstops: the same key used concurrently elsewhere, or a second generating draft.
        session.rollback()
        raise DraftConflictError(f"A {label} is already being generated for this application, or this request key "
                                 "was already used.") from None
    except Exception:
        session.rollback()
        raise
    return Started(draft, created=True, job=posting, evidence=evidence)


USAGE_ERRORS: dict[type[Exception], str] = {
    ai_usage.MonthlyBudgetExceededError: "monthly_budget", ai_usage.CostCapExceededError: "cost_cap",
    ai_usage.ModelNotAllowedError: "model_not_allowed", ai_usage.CloudNotConfiguredError: "cloud_not_configured",
    ai_usage.StructuredOutputUnsupportedError: "structured_output_unsupported",
    pricing.PricingUnavailableError: "pricing_unavailable", GenerationInputError: "insufficient_evidence",
    # ChatGPT plan refusals (before any request): not enabled, not connected/paused/not in the account, daily ceiling
    ai_usage.SubscriptionDisabledError: "chatgpt_disabled", ai_usage.SubscriptionUnavailableError: "chatgpt_unavailable",
    ai_usage.SubscriptionLimitError: "chatgpt_daily_limit",
}


def run(factory: Callable[[], Session], settings: GenerationSettings, draft_id: uuid.UUID, model_id: str,
        evidence: ResumeEvidence, job: JobPosting, *, catalog: pricing.PriceCatalog | None = None,
        provider: ModelProvider | None = None, prompt_version: str | None = None,
        revision: dict[str, Any] | None = None) -> None:
    """The background step, with the prompt version the draft records. Never raises; every outcome ends in finish().
    No automatic retry."""
    def generate() -> tuple[Output, ValidationReport]:
        result = generate_from_evidence(factory, settings, model_id, evidence, job, operation_id=draft_id,
                                        catalog=catalog, provider=provider, prompt_version=prompt_version or PROMPT_VERSION,
                                        revision=revision)
        return result.output, result.report

    execute(factory, draft_id, generate)


def execute(factory: Callable[[], Session], draft_id: uuid.UUID, generate: Callable[[], tuple[Any, ValidationReport]],
            after: Callable[[Session, DocumentDraft], None] | None = None) -> str | None:
    """Runs one generation step (`generate`: one metered model call, returning the validated output and its checks)
    and stores its outcome with finish(). Never raises: provider and usage errors become a failed draft with a safe
    reason. `after` runs in finish()'s transaction when the draft becomes ready."""
    try:
        output, report = generate()
    except ProviderError as exc:
        return finish(factory, draft_id, error=(exc.reason[:40], ai_usage.describe(exc)))
    except tuple(USAGE_ERRORS) as exc:
        return finish(factory, draft_id, error=(USAGE_ERRORS[type(exc)], str(exc)[:500]))
    except Exception as exc:
        log.error("Unexpected %s while generating draft %s", type(exc).__name__, draft_id)  # type only: no content
        return finish(factory, draft_id, error=("internal_error", "Unexpected error while generating the draft."))
    return finish(factory, draft_id, output=output, report=report, after=after)


def finish(factory: Callable[[], Session], draft_id: uuid.UUID, *, output: Any = None,
           report: ValidationReport | None = None, error: tuple[str, str] | None = None,
           after: Callable[[Session, DocumentDraft], None] | None = None) -> str | None:
    """Stores the outcome if the draft is still generating. Returns the final status (None: draft gone). `after(session,
    draft)` runs in the same transaction once the draft is ready (e.g. making a cover letter current)."""
    try:
        with factory() as session, session.begin():
            owner = session.scalar(select(DocumentDraft.application_id).where(DocumentDraft.id == draft_id))
            if owner is None:
                return None  # deleted with its Preparing application
            app_status = session.scalar(select(Application.status).where(Application.id == owner)
                                        .with_for_update(of=Application))  # lock order: application first
            draft = session.scalar(select(DocumentDraft).where(DocumentDraft.id == draft_id).with_for_update())
            if draft is None or draft.status != "generating":
                return draft.status if draft else None  # e.g. already marked interrupted: keep that outcome
            draft.run_id = session.scalar(select(AgentRun.id).where(AgentRun.operation_id == draft_id)
                                          .order_by(AgentRun.started_at.desc()).limit(1))
            if output is not None and app_status == ApplicationStatus.PREPARING:
                draft.generated = draft.content = output.model_dump(mode="json")
                draft.report = (report or ValidationReport()).model_dump(mode="json")
                draft.status = "ready"
                if after is not None:
                    after(session, draft)
            elif output is not None:
                draft.status, draft.error_type = "failed", "application_submitted"
                draft.error = (f"The application was recorded as submitted while this {LABELS[draft.kind]} was being "
                               "generated, so the result wasn't kept. Its cost is still recorded.")
            else:
                draft.status, (draft.error_type, draft.error) = "failed", error or ("internal_error", "Generation failed.")
            return draft.status
    except Exception as exc:
        # The draft stays generating and becomes "interrupted" when next read; the ledger already has the cost.
        log.error("Could not store the outcome of draft %s (%s)", draft_id, type(exc).__name__)
        return None


def _draft(session: Session, application_id: uuid.UUID, draft_id: uuid.UUID, lock: bool = False,
           kind: str = "resume") -> DocumentDraft:
    stmt = select(DocumentDraft).where(DocumentDraft.id == draft_id, DocumentDraft.application_id == application_id,
                                       DocumentDraft.kind == kind)  # a résumé route never reaches a cover letter
    draft = session.scalar(stmt.with_for_update() if lock else stmt)
    if draft is None:
        raise DraftNotFoundError  # also for another application's draft
    return draft


def _editable(session: Session, application_id: uuid.UUID, draft_id: uuid.UUID, kind: str = "resume") -> DocumentDraft:
    application = _lock_application(session, application_id)  # lock order: application, then the draft
    draft = _draft(session, application_id, draft_id, lock=True, kind=kind)
    if application.status != ApplicationStatus.PREPARING:
        raise DraftConflictError(SUBMITTED)
    return draft


def _check_sources(evidence: ResumeEvidence, content: Output) -> None:
    """The editor can reorder, reword, remove and re-cite, but never point at records or facts the draft doesn't have
    (and so never change an employer, title, date, school or record id)."""
    problems = []
    for kind, prefix, sections in (("experience", "X", content.experience), ("projects", "P", content.projects)):
        for i, section in enumerate(sections):
            if not section.ref.startswith(prefix) or evidence.record(section.ref) is None:
                problems.append(f"{kind}[{i}]: unknown record")
            for j, bullet in enumerate(section.bullets):
                if any(f not in evidence.facts for f in bullet.facts):
                    problems.append(f"{kind}[{i}].bullets[{j}]: unknown fact")
    education = {e.ref for e in evidence.education}
    problems += [f"summary[{i}]: unknown fact" for i, s in enumerate(content.summary)
                 if any(f not in evidence.facts and f not in education for f in s.facts)]
    problems += [f"education[{i}]: unknown record" for i, ref in enumerate(content.education) if ref not in education]
    problems += [f"omitted[{i}]: unknown record" for i, ref in enumerate(content.omitted) if evidence.record(ref) is None]
    if problems:
        raise DraftEditError("; ".join(problems[:10]))


def edit(session: Session, application_id: uuid.UUID, draft_id: uuid.UUID, version: int,
         content: Output) -> DocumentDraft:
    """Replaces the editable content of a ready draft and re-runs the same checks as for generated text. The generated
    original is never changed. The content must have the format of the draft's own prompt version."""
    try:
        draft = _editable(session, application_id, draft_id)
        if draft.status != "ready":
            raise DraftConflictError("Only a ready draft can be edited.")
        if draft.version != version:
            raise DraftConflictError("This draft was changed elsewhere (for example in another tab). Reload it first.")
        if type(content) is not output_model(draft.prompt_version):
            raise DraftEditError(f"This content doesn't have the format of this draft ({draft.prompt_version}).")
        evidence = evidence_from_json(draft.evidence)
        _check_sources(evidence, content)
        draft.content = content.model_dump(mode="json")
        generated = parse(draft.prompt_version, draft.generated) if draft.generated else None
        draft.report = review(evidence, content, generated, earlier_authored(session, draft)).model_dump(mode="json")
        draft.version += 1
        session.commit()
    except Exception:
        session.rollback()
        raise
    return draft


def remember(session: Session, application_id: uuid.UUID, draft_id: uuid.UUID, ref: str, text: str,
             facts: list[str]) -> bool:
    """Saves a line the applicant wrote on this résumé to My Profile, as their own statement of the job or project it's
    on (`ref`), in the client/context group of the facts it cites. False: My Profile already says exactly that."""
    from app.models import ProfileContext, ProfileStatement

    draft = get(session, application_id, draft_id)[0]
    evidence = evidence_from_json(draft.evidence)
    record = evidence.record(ref) if ref[:1] in ("X", "P") else None
    if record is None:
        raise DraftEditError("That line isn't on a job or project of this résumé.")
    group = next((g for f in facts if (fact := evidence.facts.get(f)) and fact.record == ref
                  and (g := fact.id if fact.kind == "context" else fact.group)), None)
    heading = evidence.facts.get(group) if group else None
    context = None
    if heading is not None and (heading.source or "").startswith("context:"):
        row = session.get(ProfileContext, uuid.UUID(heading.source.split(":", 1)[1]))
        context = row.name if row is not None and row.active else None
    from app.models import ApplicantExperience, ApplicantProject
    # The evidence holds a snapshot's record ids: find My Profile's record through its statements, else by name.
    model_ = ApplicantExperience if ref.startswith("X") else ApplicantProject
    column = ProfileStatement.experience_id if ref.startswith("X") else ProfileStatement.project_id
    sources = [uuid.UUID(f.source.split(":", 1)[1]) for f in record.facts if (f.source or "").startswith("statement:")]
    record_id = session.scalar(select(column).where(ProfileStatement.id.in_(sources), column.isnot(None)).limit(1)) \
        if sources else None
    if record_id is None:
        named = model_.employer if ref.startswith("X") else model_.name
        matches = list(session.scalars(select(model_.id).where(named == record.name)))
        record_id = matches[0] if len(matches) == 1 else None
    if record_id is None:
        raise DraftEditError("That job or project isn't in My Profile anymore.")
    owner = ("experience" if ref.startswith("X") else "projects", record_id)
    clean = " ".join(text.split())
    lock_profile(session)
    if any(" ".join(t.split()).casefold() == clean.casefold() for t in session.scalars(
            select(ProfileStatement.text).where(column == record_id, ProfileStatement.status == "active"))):
        session.commit()
        return False
    try:
        profile_statements.add(session, text=clean, source="profile", owner=owner, context=context,
                               source_detail={"via": "resume_edit", "application_id": str(application_id),
                                              "draft_id": str(draft_id)})
        session.commit()
    except profile_statements.StatementError as exc:
        session.rollback()
        raise DraftEditError(str(exc)) from None
    return True


def discard(session: Session, application_id: uuid.UUID, draft_id: uuid.UUID) -> DocumentDraft:
    try:
        draft = _editable(session, application_id, draft_id)
        if draft.status == "generating":
            raise DraftConflictError("This draft is still being generated; it can be discarded once it's finished.")
        if draft.status != "discarded":
            draft.status = "discarded"
            draft.version += 1
        session.commit()
    except Exception:
        session.rollback()
        raise
    return draft


# Résumé header fields copied into an approval (no street address, postal code or application answers).
CONTACT_FIELDS = ("first_name", "middle_name", "last_name", "preferred_name", "email", "phone", "city", "region", "country")


# snapshot_version / applicant_info_version 0: taken from My Profile when the draft was generated / approved (Stage
# 2D.6B). Drafts and approvals made earlier record the application's applicant-information version (1 or more).
FROM_PROFILE = 0


def profile_snapshot(session: Session) -> ApplicantSnapshot:
    """My Profile exactly as saved now, read under the shared profile lock, so a concurrent edit is either wholly in
    or wholly out. Held until the caller's transaction ends (short: never across a model call)."""
    lock_profile(session, shared=True)
    return snapshot_from_profile(get_profile(session))


def contact_header(snapshot: ApplicantSnapshot) -> dict[str, Any]:
    """The résumé header an approval freezes: contact fields and links of the application's applicant information."""
    contact: dict[str, Any] = {f: getattr(snapshot.profile, f) for f in CONTACT_FIELDS}
    contact["links"] = [{"kind": link.kind, "label": link.label, "url": str(link.url)} for link in snapshot.links]
    return contact


@dataclass(frozen=True)
class Approved:
    approval: DocumentDraftApproval
    created: bool  # False: this exact revision was already approved (the same approval is returned)


def approve(session: Session, application_id: uuid.UUID, draft_id: uuid.UUID, version: int,
            acknowledge_warnings: bool) -> Approved:
    """Freezes the draft's current revision. Locks the application, then the draft (the same order as edits), so an
    edit and an approval are serialized and an approval only ever copies the exact revision the user reviewed
    (`version`). The checks are re-run and recorded with it; they're advisory (the applicant is responsible for the
    résumé), so findings never refuse an approval and `acknowledge_warnings` is kept only for API compatibility. Writes
    nothing but the approval: no model call, no document, selection or master change. Downloading a draft approves it
    this way automatically (`resume_documents.download`). Raises DraftNotFoundError or DraftConflictError (state or
    version)."""
    try:
        draft = _editable(session, application_id, draft_id)
        if draft.status != "ready":
            raise DraftConflictError("Only a ready draft can be approved.")
        if draft.version != version:
            raise DraftConflictError("This draft changed after you reviewed it (for example in another tab). Reload it "
                                     "and review it again before approving.")
        existing = session.scalar(select(DocumentDraftApproval).where(DocumentDraftApproval.draft_id == draft.id,
                                                                      DocumentDraftApproval.draft_version == version))
        if existing is not None:
            session.commit()
            return Approved(existing, created=False)
        evidence = evidence_from_json(draft.evidence)
        content = parse(draft.prompt_version, draft.content)
        _check_sources(evidence, content)
        generated = parse(draft.prompt_version, draft.generated) if draft.generated else None
        report = review(evidence, content, generated, earlier_authored(session, draft))
        contact = contact_header(profile_snapshot(session))  # the header as My Profile has it now
        approval = DocumentDraftApproval(
            id=uuid.uuid4(), application_id=application_id, draft_id=draft.id, draft_version=draft.version,
            model_id=draft.model_id, prompt_version=draft.prompt_version, snapshot_version=draft.snapshot_version,
            applicant_info_version=FROM_PROFILE, content=content.model_dump(mode="json"), evidence=draft.evidence,
            resume=assemble(evidence, content, generated, draft.prompt_version).model_dump(mode="json"),
            contact=contact, report=report.model_dump(mode="json"), warnings_acknowledged=bool(report.issues),
        )
        session.add(approval)
        session.commit()
    except IntegrityError:
        # Backstop: the same revision approved concurrently (the row locks above normally serialize this).
        session.rollback()
        existing = session.scalar(select(DocumentDraftApproval).where(DocumentDraftApproval.draft_id == draft_id,
                                                                      DocumentDraftApproval.draft_version == version))
        if existing is None or existing.application_id != application_id:
            raise
        return Approved(existing, created=False)
    except Exception:
        session.rollback()
        raise
    return Approved(approval, created=True)


def approvals(session: Session, draft_id: uuid.UUID) -> list[DocumentDraftApproval]:
    return list(session.scalars(select(DocumentDraftApproval).where(DocumentDraftApproval.draft_id == draft_id)
                                .order_by(DocumentDraftApproval.draft_version.desc())))


def get_approval(session: Session, application_id: uuid.UUID, draft_id: uuid.UUID,
                 approval_id: uuid.UUID) -> DocumentDraftApproval:
    approval = session.scalar(select(DocumentDraftApproval).where(
        DocumentDraftApproval.id == approval_id, DocumentDraftApproval.draft_id == draft_id,
        DocumentDraftApproval.application_id == application_id))
    if approval is None:
        raise DraftNotFoundError  # also another application's or draft's approval
    return approval


def renderings(session: Session, approval_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[dict[str, Any]]]:
    """Documents rendered from these approvals that still exist (Stage 2D.4C), oldest first."""
    out: dict[uuid.UUID, list[dict[str, Any]]] = {i: [] for i in approval_ids}
    if approval_ids:
        rows = session.execute(
            select(RenderedDocumentVersion, DocumentVersion.document_id)
            .join(DocumentVersion, DocumentVersion.id == RenderedDocumentVersion.version_id)
            .where(RenderedDocumentVersion.approval_id.in_(approval_ids))
            .order_by(RenderedDocumentVersion.created_at, RenderedDocumentVersion.format))
        for r, document_id in rows:
            out[r.approval_id].append({"format": r.format, "renderer_version": r.renderer_version,
                                       "document_id": document_id, "version_id": r.version_id, "created_at": r.created_at})
    return out


def approval_summary(a: DocumentDraftApproval) -> dict[str, Any]:
    issues = a.report.get("issues", [])
    return {"id": a.id, "draft_id": a.draft_id, "draft_version": a.draft_version, "approved_at": a.approved_at,
            "warnings": sum(i["severity"] == "warning" for i in issues), "warnings_acknowledged": a.warnings_acknowledged}


def _approval_summaries(session: Session, draft_id: uuid.UUID) -> list[dict[str, Any]]:
    found = approvals(session, draft_id)
    documents = renderings(session, [a.id for a in found])
    return [{**approval_summary(a), "documents": documents[a.id]} for a in found]


def get(session: Session, application_id: uuid.UUID, draft_id: uuid.UUID,
        kind: str = "resume") -> tuple[DocumentDraft, bool]:
    """(draft, editable). Interrupted generations are settled first."""
    if expire_interrupted(session, application_id):
        session.commit()
    application = session.get(Application, application_id)
    draft = _draft(session, application_id, draft_id, kind=kind)
    return draft, draft.status == "ready" and application is not None and application.status == ApplicationStatus.PREPARING


def list_drafts(session: Session, application_id: uuid.UUID, kind: str = "resume") -> list[DocumentDraft]:
    if session.get(Application, application_id) is None:
        raise DraftNotFoundError
    if expire_interrupted(session, application_id):
        session.commit()
    return list(session.scalars(select(DocumentDraft).where(DocumentDraft.application_id == application_id,
                                                            DocumentDraft.kind == kind)
                                .order_by(DocumentDraft.created_at.desc(), DocumentDraft.id)))


def earlier_authored(session: Session, draft: DocumentDraft, depth: int = 100) -> tuple[set[str], set[str]]:
    """Lines and skills the applicant wrote in the revisions this draft descends from (a revision keeps them verbatim,
    so they're still theirs here, not the model's claims)."""
    lines: set[str] = set()
    skills: set[str] = set()
    seen = {draft.id}
    parent = session.get(DocumentDraft, draft.revision_of) if draft.revision_of else None
    while parent is not None and parent.id not in seen and len(seen) < depth:
        seen.add(parent.id)
        mine = authored_by_applicant(parent.content, parent.generated)
        lines |= mine[0]
        skills |= mine[1]
        parent = session.get(DocumentDraft, parent.revision_of) if parent.revision_of else None
    return lines, skills


def view(session: Session, draft: DocumentDraft, editable: bool) -> dict[str, Any]:
    """The draft for the review screen: evidence (the applicant's own facts, no contact details), the generated
    original, the editable content assembled under the authoritative facts (edited text marked), the checks, usage."""
    evidence = evidence_from_json(draft.evidence)
    generated = parse(draft.prompt_version, draft.generated) if draft.generated else None
    content = parse(draft.prompt_version, draft.content) if draft.content else None
    run = session.get(AgentRun, draft.run_id) if draft.run_id else None
    # The checks are deterministic and advisory: shown as today's checker reads the saved content (so a fixed false
    # finding disappears from existing drafts too); the stored report stays as it was at save time.
    report = review(evidence, content, generated, earlier_authored(session, draft)) if content and draft.status == "ready" else (
        ValidationReport.model_validate(draft.report) if draft.report else None)
    return {
        **summary(draft), "version": draft.version, "editable": editable, "prompt_version": draft.prompt_version,
        "snapshot_version": draft.snapshot_version, "evidence": draft.evidence, "generated": generated,
        # How the client shows it, decided here from the recorded version (the one list of versions, resume_versions):
        # "sections" = the v5-family structure (skill_groups, grouped bullets), "text" = v2-v4 (flat skills).
        "layout": "sections" if draft.prompt_version in V5_FAMILY else "text",
        "groups_follow_bullets": draft.prompt_version in V8_VERSIONS,
        "content": content,
        "resume": assemble(evidence, content, generated, draft.prompt_version) if content else None,
        "report": report,
        **(review_aids(evidence) if draft.prompt_version in V5_FAMILY else {"fact_kinds": None, "skill_options": None}),
        # Requirements to Verify: the saved revision's gaps against this draft's own evidence (recomputed, never stored)
        "requirements": classify_gaps(content.gaps, evidence, draft.created_at.date()) if content else None,
        "requirements_version": CLASSIFIER_VERSION if content else None,
        "approvals": _approval_summaries(session, draft.id),
        "usage": None if run is None else {
            "provider": run.provider, "model": run.model, "status": run.status, "cost_status": run.cost_status,
            "estimated_cost_usd": run.estimated_cost_usd, "reported_cost_usd": run.reported_cost_usd,
            "input_tokens": run.input_tokens, "output_tokens": run.output_tokens},
    }


def summary(draft: DocumentDraft) -> dict[str, Any]:
    issues = (draft.report or {}).get("issues", [])
    return {
        "id": draft.id, "application_id": draft.application_id, "kind": draft.kind, "status": draft.status,
        "model_id": draft.model_id, "created_at": draft.created_at, "updated_at": draft.updated_at,
        "version": draft.version, "error_type": draft.error_type, "error": draft.error, "revision_of": draft.revision_of,
        "instruction": draft.instruction, "verification": draft.verification,
        "blocking_issues": sum(i["severity"] == "blocking" for i in issues) if draft.report else None,
        "warnings": sum(i["severity"] == "warning" for i in issues) if draft.report else None,
    }
