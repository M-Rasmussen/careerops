"""An application's cover letter: written, reviewed, edited, revised, restored and downloaded from the workspace, and only
on the applicant's explicit action (never alongside a résumé, never by the conversation itself).

A cover letter is a document draft of kind "cover_letter", so it reuses document_drafts' steps and safeguards: start
(application locked, idempotency key, one generating cover letter per application, evidence frozen) -> one background
call -> finish (kept only while the application is Preparing). The call is one ai_usage.metered_completion with the
configured résumé writer model (allowlist, cost cap, monthly budget, the ChatGPT plan's gate, daily ceiling and pause,
usage ledger; no automatic retry, no fallback to another provider or model). A failed attempt stays in the history and
never replaces the current letter.

`cover_letters.draft_id` is the current letter: a successful generation sets it (in finish's transaction), Restore points
it at an earlier revision, nothing else moves it. Cover letter changes from the conversation wait in
`cover_letters.requests` and are applied, all together, by Generate / Update cover letter; they're removed only when a
letter including them is written. Download freezes the saved revision (a document_draft_approvals row: the letter as
rendered with My Profile's contact details) and renders it through resume_documents.create_from_approval (storage,
quota, provenance, one document per approval). My Profile, résumés and their drafts are never changed here."""

import io
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from pydantic import ValidationError
from pypdf import PdfReader
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.agent import cover_letter, pricing
from app.agent.cover_letter import CoverLetterOutput
from app.agent.provider import ModelProvider
from app.agent.resume_facts import ResumeEvidence, evidence_from_json
from app.config import GenerationSettings
from app.models import Application, ApplicationStatus, CoverLetter, DocumentDraft, DocumentDraftApproval
from app.services import ai_usage, cover_letter_render, document_drafts, resume_documents
from app.services.document_drafts import DraftConflictError, DraftEditError, DraftNotFoundError
from app.services.resume_generation import JobPosting

KIND = "cover_letter"
SUBMITTED = "This application is recorded as submitted, so its cover letter can't change."
WORKING = "The cover letter is being written. Try again when it's done."


def writer_model(settings: GenerationSettings) -> str:
    """The résumé writer's model (GENERATION_WRITER_MODEL, else the default): cover letters never pick their own."""
    model = settings.model_for("writer")
    if model is None or settings.find(model) is None:
        raise ai_usage.ModelNotAllowedError("No generation model is configured for writing (GENERATION_MODELS).")
    return model


def _ensure(session: Session, application_id: uuid.UUID) -> CoverLetter:
    """The application's row, created if needed, locked until the transaction ends."""
    session.execute(insert(CoverLetter).values(application_id=application_id, requests=[])
                    .on_conflict_do_nothing(index_elements=["application_id"]))
    return session.scalars(select(CoverLetter).where(CoverLetter.application_id == application_id)
                           .with_for_update().execution_options(populate_existing=True)).one()


def _preparing(session: Session, application_id: uuid.UUID) -> Application:
    application = document_drafts._lock_application(session, application_id)  # lock order: application first
    if application.status != ApplicationStatus.PREPARING:
        raise DraftConflictError(SUBMITTED)
    return application


def _generating(session: Session, application_id: uuid.UUID) -> DocumentDraft | None:
    return session.scalar(select(DocumentDraft).where(DocumentDraft.application_id == application_id,
                                                      DocumentDraft.kind == KIND, DocumentDraft.status == "generating"))


def current(session: Session, application_id: uuid.UUID, row: CoverLetter | None = None) -> DocumentDraft | None:
    """The cover letter the workspace shows: the row's current draft, else the newest ready cover letter."""
    row = row if row is not None else session.get(CoverLetter, application_id)
    if row is not None and row.draft_id is not None:
        draft = session.get(DocumentDraft, row.draft_id)
        if draft is not None and draft.status == "ready" and draft.kind == KIND:
            return draft
    return session.scalar(select(DocumentDraft).where(DocumentDraft.application_id == application_id,
                                                      DocumentDraft.kind == KIND, DocumentDraft.status == "ready")
                          .order_by(DocumentDraft.created_at.desc()).limit(1))


def describe(requests: list[dict[str, Any]]) -> str:
    return "\n".join((r.get("instruction") or r["verbatim"]).strip() for r in requests)[:2_000]


# --- Writing ---


@dataclass(frozen=True)
class Started:
    draft: DocumentDraft
    created: bool  # False: an earlier request with this key (nothing new is written)
    run: Callable[[], None] | None = None  # the background step (None for a repeat)


def start(session: Session, factory: Callable[[], Session], settings: GenerationSettings, application_id: uuid.UUID,
          task: str, idempotency_key: uuid.UUID, *, catalog: pricing.PriceCatalog | None = None,
          provider: ModelProvider | None = None) -> Started:
    """task "generate": a new letter from the job, the current My Profile, the current résumé and every pending request.
    task "revise": the current letter revised with the pending requests. Raises ModelNotAllowedError,
    DraftNotFoundError, DraftConflictError or GenerationInputError; the caller schedules `run` in the background."""
    from app.services.conversations import current_resume  # (conversations reads the cover letter for its context)

    if task not in ("generate", "revise"):
        raise DraftEditError("Choose generate or revise.")
    model = writer_model(settings)
    try:  # the application stays locked from here to start's commit, so a Remove can't slip in between
        document_drafts._lock_application(session, application_id)
        row = session.scalars(select(CoverLetter).where(CoverLetter.application_id == application_id)
                              .execution_options(populate_existing=True)).one_or_none()
        requests = [dict(r) for r in (row.requests if row else None) or []]  # a request arriving later waits for the next
        base = current(session, application_id, row)
        if task == "revise" and base is None:
            raise DraftConflictError("There's no cover letter to update yet: generate one first.")
        if task == "revise" and not requests:
            raise DraftConflictError("There are no pending cover letter changes to apply.")
    except Exception:
        session.rollback()
        raise
    version = cover_letter.REVISE_VERSION if task == "revise" else cover_letter.PROMPT_VERSION
    resume = current_resume(session, application_id)  # the résumé the workspace shows, if any (never required)
    current_text = [p.text for p in CoverLetterOutput.model_validate(base.content).paragraphs] \
        if task == "revise" and base is not None else None
    started = document_drafts.start(
        session, settings, application_id, model, idempotency_key, prompt_version=version, kind=KIND,
        revision_of=base.id if task == "revise" and base is not None else None,
        instruction=describe(requests) or None, stated=tuple(r["verbatim"] for r in requests))
    if not started.created:
        return Started(started.draft, created=False)
    draft_id, evidence, job = started.draft.id, started.evidence, started.job
    assert evidence is not None and job is not None
    return Started(started.draft, created=True, run=lambda: run(
        factory, settings, draft_id, model, evidence, job, version=version, resume=resume, requests=requests,
        current_text=current_text, catalog=catalog, provider=provider))


def run(factory: Callable[[], Session], settings: GenerationSettings, draft_id: uuid.UUID, model_id: str,
        evidence: ResumeEvidence, job: JobPosting, *, version: str, resume: dict[str, Any] | None,
        requests: list[dict[str, Any]], current_text: list[str] | None, catalog: pricing.PriceCatalog | None = None,
        provider: ModelProvider | None = None) -> str | None:
    """The background step: one writer request. Never raises; the outcome is stored on the draft. On success the letter
    becomes current and the requests it included are removed (one transaction); on failure nothing else changes."""
    def generate() -> tuple[CoverLetterOutput, Any]:
        result = ai_usage.metered_completion(
            factory, settings, model_id,
            cover_letter.build_messages(evidence, job.company, job.title, job.description, prompt_version=version,
                                        resume=resume, requests=requests, current=current_text),
            kind="cover_letter", response_format=cover_letter.response_format(), operation_id=draft_id, job_id=job.id,
            catalog=catalog, provider=provider, validate=CoverLetterOutput.model_validate)
        return result.data, cover_letter.check(evidence, result.data)

    consumed = {r.get("id") for r in requests}

    def adopt(session: Session, draft: DocumentDraft) -> None:
        row = _ensure(session, draft.application_id)
        row.draft_id = draft.id
        row.requests = [r for r in row.requests or [] if r.get("id") not in consumed]

    return document_drafts.execute(factory, draft_id, generate, after=adopt)


# --- Reading, editing, restoring and the pending requests ---


def _content(draft: DocumentDraft, field: str = "content") -> CoverLetterOutput:
    return CoverLetterOutput.model_validate(getattr(draft, field))


def _summary(draft: DocumentDraft) -> dict[str, Any]:
    return {k: v for k, v in document_drafts.summary(draft).items() if k != "verification"}


def view(session: Session, draft: DocumentDraft, editable: bool) -> dict[str, Any]:
    content, generated = _content(draft), _content(draft, "generated")
    report = cover_letter.check(evidence_from_json(draft.evidence), content, generated)  # today's checks, advisory
    return {**_summary(draft), "version": draft.version, "editable": editable, "prompt_version": draft.prompt_version,
            "paragraphs": [p.text for p in content.paragraphs],
            "edited": [p.text not in {g.text for g in generated.paragraphs} for p in content.paragraphs],
            "report": report.model_dump(mode="json")}


def state(session: Session, application_id: uuid.UUID) -> dict[str, Any]:
    """Everything the Cover letter tab shows. Raises DraftNotFoundError."""
    session.expire_all()  # what the background step stored in its own session
    drafts = document_drafts.list_drafts(session, application_id, kind=KIND)  # newest first; interrupted ones settled
    application = session.get(Application, application_id)
    preparing = application is not None and application.status == ApplicationStatus.PREPARING
    row = session.get(CoverLetter, application_id)
    letter = current(session, application_id, row)
    ready = [d for d in drafts if d.status == "ready"]
    latest = drafts[0] if drafts else None
    return {
        "current": view(session, letter, preparing) if letter is not None else None,
        "restored": letter is not None and letter.id != ready[0].id,
        "generating": _summary(latest) if latest is not None and latest.status == "generating" else None,
        "failed": _summary(latest) if latest is not None and latest.status == "failed" else None,  # the latest attempt
        "history": [_summary(d) for d in ready],
        "requests": list(row.requests or []) if row else [],
        "preparing": preparing,
    }


def edit(session: Session, application_id: uuid.UUID, draft_id: uuid.UUID, version: int, text: str) -> None:
    """The applicant's own text for the letter's body (paragraphs separated by blank lines). The generated original is
    kept; the checks are re-run (their own changed paragraphs aren't checked as claims)."""
    try:
        draft = document_drafts._editable(session, application_id, draft_id, kind=KIND)
        if draft.status != "ready":
            raise DraftConflictError("Only a written cover letter can be edited.")
        if draft.version != version:
            raise DraftConflictError("This cover letter was changed elsewhere (for example in another tab). Reload it first.")
        try:
            content = cover_letter.from_text(text, _content(draft))
        except ValidationError:
            raise DraftEditError(f"A cover letter needs 1 to {cover_letter.MAX_PARAGRAPHS} paragraphs of at most "
                                 f"{cover_letter.MAX_PARAGRAPH_CHARS:,} characters each.") from None
        draft.content = content.model_dump(mode="json")
        draft.report = cover_letter.check(evidence_from_json(draft.evidence), content,
                                          _content(draft, "generated")).model_dump(mode="json")
        draft.version += 1
        session.commit()
    except Exception:
        session.rollback()
        raise


def restore(session: Session, application_id: uuid.UUID, draft_id: uuid.UUID) -> None:
    """Makes an earlier cover letter current again (nothing is deleted or rewritten)."""
    try:
        _preparing(session, application_id)
        draft = session.get(DocumentDraft, draft_id)
        if draft is None or draft.application_id != application_id or draft.kind != KIND or draft.status != "ready":
            raise DraftNotFoundError
        if _generating(session, application_id) is not None:
            raise DraftConflictError(WORKING)
        _ensure(session, application_id).draft_id = draft.id
        session.commit()
    except Exception:
        session.rollback()
        raise


def record_request(session: Session, application_id: uuid.UUID, change: dict[str, Any]) -> CoverLetter:
    """Adds a cover letter change from the conversation ({verbatim, instruction, message_id, at}) to the pending ones.
    Never starts writing."""
    try:
        _preparing(session, application_id)
        row = _ensure(session, application_id)
        row.requests = [*(row.requests or []), {"id": str(uuid.uuid4()), **change}]  # a new list: JSONB tracks assignment
        session.commit()
    except Exception:
        session.rollback()
        raise
    return row


def remove_request(session: Session, application_id: uuid.UUID, request_id: str) -> None:
    try:
        _preparing(session, application_id)
        row = _ensure(session, application_id)
        if not any(r.get("id") == request_id for r in row.requests or []):
            raise DraftNotFoundError
        if _generating(session, application_id) is not None:
            raise DraftConflictError(WORKING)
        row.requests = [r for r in row.requests if r.get("id") != request_id]
        session.commit()
    except Exception:
        session.rollback()
        raise


def context(session: Session, application_id: uuid.UUID) -> tuple[list[str] | None, str, list[str]]:
    """For the assistant (read-only, commits nothing): the current letter's paragraphs, none / being_written / ready,
    and the pending requests."""
    row = session.get(CoverLetter, application_id)
    letter = current(session, application_id, row)
    status = "being_written" if _generating(session, application_id) else "ready" if letter else "none"
    return ([p.text for p in _content(letter).paragraphs] if letter else None, status,
            [(r.get("instruction") or r["verbatim"])[:500] for r in (row.requests if row else None) or []])


def chat_status(session: Session, application_id: uuid.UUID) -> str:
    """The app's own account of a recorded cover letter change, appended to the assistant's reply."""
    row = session.get(CoverLetter, application_id)
    n = len(row.requests or []) if row else 0
    action = "Update cover letter" if current(session, application_id, row) else "Generate cover letter"
    return (f"Recorded as a cover letter change ({n} pending): it's applied when you choose {action} in the Cover letter "
            "tab. Your résumé isn't changed by it.")


# --- Preview and download (PDF) ---


def letter_day(requested: date | None, today: date | None = None) -> date:
    """The letter's date: the applicant's own calendar day (sent by their browser) when it's within a day of the
    server's UTC date, else the UTC date."""
    today = today or datetime.now(UTC).date()
    return requested if requested is not None and abs(requested - today) <= timedelta(days=1) else today


def _letter(session: Session, draft: DocumentDraft, on: date) -> dict[str, Any]:
    job = session.get(Application, draft.application_id).job  # type: ignore[union-attr]
    return cover_letter.assemble(_content(draft), job.company, job.title, on)


@dataclass(frozen=True)
class Preview:
    data: bytes
    pages: int
    draft_version: int


def preview(session: Session, application_id: uuid.UUID, draft_id: uuid.UUID, on: date) -> Preview:
    """The saved revision as its PDF: the downloaded file exactly, if this revision was downloaded (its frozen letter,
    date and contact details), else as a download now would make it. Read-only."""
    draft = document_drafts.get(session, application_id, draft_id, kind=KIND)[0]
    if draft.status != "ready":
        raise DraftConflictError("This cover letter has no content yet.")
    approval = session.scalar(select(DocumentDraftApproval).where(DocumentDraftApproval.draft_id == draft.id,
                                                                  DocumentDraftApproval.draft_version == draft.version))
    if approval is not None:
        letter, contact = approval.resume, approval.contact
    else:
        letter = _letter(session, draft, on)
        contact = document_drafts.contact_header(document_drafts.profile_snapshot(session))
    data = cover_letter_render.render("pdf", letter, contact)
    return Preview(data, len(PdfReader(io.BytesIO(data)).pages), draft.version)


def approve(session: Session, application_id: uuid.UUID, draft_id: uuid.UUID, version: int,
            on: date) -> DocumentDraftApproval:
    """Freezes the saved revision the applicant is looking at (`version`): the letter as rendered on `on`, My Profile's
    contact details now, and the advisory checks. One approval per revision (a repeat returns it)."""
    try:
        draft = document_drafts._editable(session, application_id, draft_id, kind=KIND)  # application, then the draft
        if draft.status != "ready":
            raise DraftConflictError("Only a written cover letter can be downloaded.")
        if draft.version != version:
            raise DraftConflictError("This cover letter changed after you opened it (for example in another tab). "
                                     "Reload it first.")
        existing = session.scalar(select(DocumentDraftApproval).where(DocumentDraftApproval.draft_id == draft.id,
                                                                      DocumentDraftApproval.draft_version == version))
        if existing is not None:
            session.commit()
            return existing
        content = _content(draft)
        report = cover_letter.check(evidence_from_json(draft.evidence), content, _content(draft, "generated"))
        approval = DocumentDraftApproval(
            id=uuid.uuid4(), application_id=application_id, draft_id=draft.id, draft_version=draft.version,
            model_id=draft.model_id, prompt_version=draft.prompt_version, snapshot_version=draft.snapshot_version,
            applicant_info_version=document_drafts.FROM_PROFILE, content=content.model_dump(mode="json"),
            evidence=draft.evidence, resume=_letter(session, draft, on),
            contact=document_drafts.contact_header(document_drafts.profile_snapshot(session)),
            report=report.model_dump(mode="json"), warnings_acknowledged=bool(report.issues))
        session.add(approval)
        session.commit()
        return approval
    except IntegrityError:
        session.rollback()  # backstop: the same revision approved concurrently
        existing = session.scalar(select(DocumentDraftApproval).where(DocumentDraftApproval.draft_id == draft_id,
                                                                      DocumentDraftApproval.draft_version == version))
        if existing is None or existing.application_id != application_id:
            raise
        return existing
    except Exception:
        session.rollback()
        raise


def download(session: Session, application_id: uuid.UUID, draft_id: uuid.UUID, version: int, on: date,
             quota: int) -> resume_documents.Created:
    """The saved revision as this application's own cover letter PDF (a new document, or the one already made from
    this revision). Never selected for the application or made master."""
    approval = approve(session, application_id, draft_id, version, on)
    return resume_documents.create_from_approval(session, application_id, draft_id, approval.id, "pdf", quota)
