"""Résumé documents rendered from an approval (Stage 2D.4C), stored as application-owned documents in the existing
Document Library: same bytes storage (deduplicated by SHA-256), same quota, same immutable versions and downloads.

`create_from_approval` renders from the frozen approval only (resume_render), validates the bytes like an upload,
then in one transaction: locks the Preparing application (lock order: application, then stored files and the quota
lock), re-checks for an existing rendering, stores the bytes within the quota, and inserts the document, its version 1
(source "generated") and its provenance row. Any failure rolls all of it back. Never a master, never selected; no
model call. Rendering happens before any lock (it's pure), so a slow rendering never blocks other changes."""

import hashlib
import io
import json
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from pypdf import PdfReader

from app.agent import cover_letter
from app.agent.resume_draft_v5 import BASELINE_VERSIONS, FAMILY as V5_FAMILY, RENDER_V4_VERSIONS  # v5-v7 share the structured layout
from app.agent.resume_facts import evidence_from_json
from app.agent.resume_versions import assemble, parse
from app.models import Document, DocumentVersion, RenderedDocumentVersion
from app.schemas import DocumentDetail
from app.services import document_drafts, document_storage as storage
from app.services.application_documents import _lock_preparing
from app.services.document_validation import MEDIA_TYPES, validate
from app.services.documents import get_document
from app.services import cover_letter_render, resume_render, resume_render_v2, resume_render_v3, resume_render_v4
from app.services.resume_render import FORMATS, RenderError

FORMAT_NAMES = {"pdf": "PDF", "docx": "DOCX"}


def renderer_for(prompt_version: str) -> Any:
    """resume-draft-v10 / resume-revise-v4 drafts render with resume-render-v4 (the PDF template); v7-v9 and their
    revisions with resume-render-v3 (compact); v5/v6 (groups, categorized skills, project links) with resume-render-v2;
    every earlier one keeps resume-render-v1, so its documents stay exactly as they were. Provenance records which one.
    Cover letter drafts render with cover-letter-render-v1 (PDF only)."""
    if prompt_version in cover_letter.VERSIONS:
        return cover_letter_render
    if prompt_version in RENDER_V4_VERSIONS:
        return resume_render_v4
    if prompt_version in BASELINE_VERSIONS:  # v7 and its revisions
        return resume_render_v3  # compact (the applicant's résumé is the formatting baseline)
    return resume_render_v2 if prompt_version in V5_FAMILY else resume_render
FINGERPRINT_VERSION = "approval-content-v1"


def approval_fingerprint(resume: dict[str, Any], contact: dict[str, Any]) -> str:
    """SHA-256 (hex) of an approval's frozen content, reproducible from the stored approval:
    UTF-8 bytes of the JSON object {"contact": <approval.contact>, "format": "approval-content-v1",
    "resume": <approval.resume>} (values exactly as stored, JSON types), keys sorted at every level, separators ","
    and ":", no whitespace, non-ASCII characters written as themselves. Changing any of this needs a new
    FINGERPRINT_VERSION. It identifies the approved content; it can't be turned back into it."""
    canonical = json.dumps({"contact": contact, "format": FINGERPRINT_VERSION, "resume": resume}, sort_keys=True,
                           ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class PageEstimate:
    pages: int
    renderer_version: str
    draft_version: int


@dataclass(frozen=True)
class Preview:
    data: bytes
    pages: int
    renderer_version: str
    draft_version: int


def preview(session: Session, application_id: uuid.UUID, draft_id: uuid.UUID, fmt: str = "pdf") -> Preview:
    """The saved draft revision rendered in memory exactly as a download would render it now (the same assembly, header
    and renderer). Read-only: nothing is stored, approved or changed. Raises DraftNotFoundError, DraftConflictError (no
    content yet) or RenderError (characters the PDF font lacks)."""
    draft = document_drafts.get(session, application_id, draft_id)[0]
    if not draft.content:
        raise document_drafts.DraftConflictError("This draft has no content yet.")
    evidence = evidence_from_json(draft.evidence)
    content = parse(draft.prompt_version, draft.content)
    resume = assemble(evidence, content, None, draft.prompt_version).model_dump(mode="json")
    contact = document_drafts.contact_header(document_drafts.profile_snapshot(session))  # as a download now would
    renderer = renderer_for(draft.prompt_version)
    data = renderer.render(fmt, resume, contact)
    pages = len(PdfReader(io.BytesIO(data)).pages) if fmt == "pdf" else 0
    return Preview(data, pages, renderer.RENDERER_VERSION, draft.version)


def estimate_pages(session: Session, application_id: uuid.UUID, draft_id: uuid.UUID) -> PageEstimate:
    """Pages of the PDF the saved draft revision would become (see `preview`). Read-only."""
    p = preview(session, application_id, draft_id)
    return PageEstimate(p.pages, p.renderer_version, p.draft_version)


# Phase 5: what the rendered PDF shows, in lines of the template's body text, for the reviewer and the one combined
# correction. A few lines past page one is a minor overflow (consolidate); more is substantial (also select).
MINOR_OVERFLOW_LINES = 8
SAFETY_LINES = 2  # lines a correction frees beyond the measured overflow
SPILL_CHARS = 1500


def layout(session: Session, application_id: uuid.UUID, draft_id: uuid.UUID) -> dict[str, Any]:
    """Pages, space and overflow of the PDF the download would produce (the same render as `preview`), plus the text
    that fell past page one. Line counts use the template's body leading. Read-only."""
    p = preview(session, application_id, draft_id)
    out: dict[str, Any] = {"pages": p.pages, "renderer": p.renderer_version}
    draft = document_drafts.get(session, application_id, draft_id)[0]
    renderer = renderer_for(draft.prompt_version)
    if renderer is not resume_render_v4:  # earlier templates: pages only
        return out
    resume = assemble(evidence_from_json(draft.evidence), parse(draft.prompt_version, draft.content), None,
                      draft.prompt_version).model_dump(mode="json")
    contact = document_drafts.contact_header(document_drafts.profile_snapshot(session))
    m = renderer.measure(resume, contact)
    w = renderer.wrap(resume, contact)
    line = renderer.DESIGN.base[1]
    overflow = (m.pages - 2) * m.content_height + m.last_page_used if m.pages > 1 else 0.0  # past page one
    overflow_lines = int(-(-overflow // line))  # rounded up
    spill = "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(p.data)).pages[1:]).strip()
    return out | {
        "content_height_pt": round(m.content_height, 1), "remaining_pt": round(m.remaining, 1),
        "overflow_pt": round(overflow, 1), "overflow_lines": overflow_lines,
        # A page break moves whole entries (a heading stays with its first bullet), so freeing exactly the overflow
        # often isn't enough: the correction is asked for a margin on top.
        "lines_to_free": overflow_lines + SAFETY_LINES if m.pages > 1 else 0,
        "free_lines": int(m.remaining // line) if m.pages == 1 else 0,
        "overflow": "none" if m.pages == 1 else "minor" if overflow <= MINOR_OVERFLOW_LINES * line else "substantial",
        "spill_text": spill[:SPILL_CHARS],
        "wrap": {"summary_lines": w.summary_lines, "short_last_lines": list(w.short_last_lines)}}


def download(session: Session, application_id: uuid.UUID, draft_id: uuid.UUID, version: int, fmt: str,
             quota: int) -> "Created":
    """Generate -> Review/Edit -> Download: freezes the saved revision the user is looking at (`version`; an approval
    made automatically, its advisory findings recorded with it) and renders it into this Preparing application's own
    document through the usual storage, validation, quota and provenance. Both steps are idempotent: downloading the
    same revision again returns the same document. Never selected for the application or made master."""
    approved = document_drafts.approve(session, application_id, draft_id, version, acknowledge_warnings=True)
    return create_from_approval(session, application_id, draft_id, approved.approval.id, fmt, quota)


@dataclass(frozen=True)
class Created:
    document: DocumentDetail
    version_id: uuid.UUID
    created: bool  # False: this approval was already rendered in this format (the existing document is returned)
    renderer_version: str


def _existing(session: Session, approval_id: uuid.UUID, fmt: str, renderer: str) -> tuple[uuid.UUID, uuid.UUID] | None:
    row = session.execute(
        select(RenderedDocumentVersion.version_id, DocumentVersion.document_id)
        .join(DocumentVersion, DocumentVersion.id == RenderedDocumentVersion.version_id)
        .where(RenderedDocumentVersion.approval_id == approval_id, RenderedDocumentVersion.format == fmt,
               RenderedDocumentVersion.renderer_version == renderer)).first()
    return (row.version_id, row.document_id) if row else None


def create_from_approval(session: Session, application_id: uuid.UUID, draft_id: uuid.UUID, approval_id: uuid.UUID,
                         fmt: str, library_limit: int) -> Created:
    """Raises document_drafts.DraftNotFoundError (no such approval for this application's draft),
    application_documents.ApplicationNotFoundError, documents.DocumentConflictError (submitted), RenderError,
    document_validation.DocumentRejectedError or storage.LibraryQuotaExceededError."""
    if fmt not in FORMATS:
        raise RenderError("Choose PDF or DOCX.")
    approval = document_drafts.get_approval(session, application_id, draft_id, approval_id)  # scoped to the application
    renderer = renderer_for(approval.prompt_version)
    version_name = renderer.RENDERER_VERSION
    found = _existing(session, approval.id, fmt, version_name)
    if found:
        session.commit()
        return Created(get_document(session, found[1]), found[0], created=False, renderer_version=version_name)
    data = renderer.render(fmt, approval.resume, approval.contact)  # the frozen approval is the only input
    validated = validate(data)  # the same checks as an upload, in an isolated process
    if validated.media_type != MEDIA_TYPES[fmt]:
        raise RenderError("The rendered file didn't validate as the requested format.")
    draft_version, approval_ref, approval_prompt = approval.draft_version, (approval.id, approval.draft_id), approval.prompt_version
    # Copied now from the frozen approval, so a kept document still says what it was rendered from after the approval
    # has gone with its draft.
    frozen = {"approval_sha256": approval_fingerprint(approval.resume, approval.contact),
              "fingerprint_version": FINGERPRINT_VERSION, "model_id": approval.model_id,
              "prompt_version": approval.prompt_version, "approved_at": approval.approved_at,
              "warnings_acknowledged": approval.warnings_acknowledged}
    session.commit()  # ends the read; the write below starts with the application lock
    try:
        _lock_preparing(session, application_id)
        found = _existing(session, approval_ref[0], fmt, version_name)  # a concurrent request may have just stored it
        if found:
            session.commit()
            return Created(get_document(session, found[1]), found[0], created=False, renderer_version=version_name)
        stored = storage.store_within_quota(session, data, validated.media_type, library_limit)
        letter = approval_prompt in cover_letter.VERSIONS  # a cover letter's approval renders a cover letter document
        document = Document(id=uuid.uuid4(), kind="cover_letter" if letter else "resume", application_id=application_id,
                            is_master=False, title=f"Generated {'cover letter' if letter else 'resume'}, draft revision "
                                                   f"{draft_version} ({FORMAT_NAMES[fmt]})")
        session.add(document)
        session.flush()
        version = DocumentVersion(id=uuid.uuid4(), document_id=document.id, version_no=1, file_sha256=stored.sha256,
                                  original_filename=None, page_count=validated.page_count, source="generated")
        session.add(version)
        session.flush()
        session.add(RenderedDocumentVersion(version_id=version.id, approval_id=approval_ref[0], application_id=application_id,
                                            draft_id=approval_ref[1], draft_version=draft_version, format=fmt,
                                            renderer_version=version_name, **frozen))
        session.commit()
    except IntegrityError:
        session.rollback()  # backstop: the same rendering stored concurrently
        found = _existing(session, approval_ref[0], fmt, version_name)
        if found is None:
            raise
        return Created(get_document(session, found[1]), found[0], created=False, renderer_version=version_name)
    except Exception:
        session.rollback()
        raise
    return Created(get_document(session, document.id), version.id, created=True, renderer_version=version_name)

