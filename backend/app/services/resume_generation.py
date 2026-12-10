"""One job-tailored resume generation for a Preparing application: evidence from the application's own applicant
snapshot (never the live My Profile), one budgeted structured model call, deterministic checks, and the draft with
authoritative facts attached. Nothing is persisted here except the usage ledger row written by ai_usage; drafts,
background execution and rendering come later. No prompt, evidence or output is logged."""

import uuid
from typing import Any
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent import pricing
from app.agent.provider import ModelProvider
from app.agent.resume_draft import ValidationReport
from app.agent.resume_versions import PROMPT_VERSION, Generated, Output, assemble, build_messages, check, output_model, response_format
from app.agent.resume_facts import ResumeEvidence, build_evidence
from app.config import GenerationSettings
from app.models import Application, ApplicationApplicantInfo, ApplicationStatus
from app.schemas import ApplicantSnapshot
from app.services import ai_usage

KIND = "resume_generation"


class GenerationInputError(Exception):
    """The application can't be used for generation (user-facing message, no private data)."""


@dataclass(frozen=True)
class JobPosting:
    id: uuid.UUID | None
    company: str
    title: str
    description: str | None


@dataclass(frozen=True)
class ResumeGeneration:
    resume: Generated  # generated wording + facts from the snapshot, for review
    output: Output  # the model's validated output as returned (what a draft stores as `generated`)
    report: ValidationReport  # blocking problems and warnings; report.ok = no blocking problem found
    evidence: ResumeEvidence  # what the wording was checked against (fact ids -> original text)
    run_id: uuid.UUID  # the usage-ledger row (model, tokens, cost)
    model_id: str
    prompt_version: str = PROMPT_VERSION


def load_inputs(session: Session, application_id: uuid.UUID) -> tuple[ApplicantSnapshot, JobPosting]:
    """Read-only: the Preparing application's own snapshot and its job. Submitted applications are records, not drafts."""
    application = session.get(Application, application_id)
    info = session.scalar(select(ApplicationApplicantInfo).where(ApplicationApplicantInfo.application_id == application_id))
    if application is None or info is None:
        raise GenerationInputError("Application not found.")
    if application.status != ApplicationStatus.PREPARING:
        raise GenerationInputError("Only applications being prepared can get a generated resume.")
    job = application.job
    return ApplicantSnapshot.model_validate(info.snapshot), JobPosting(job.id, job.company, job.title, job.description)


def generate_resume(
    factory: Callable[[], Session], settings: GenerationSettings, model_id: str, snapshot: ApplicantSnapshot,
    job: JobPosting, *, operation_id: uuid.UUID | None = None, catalog: pricing.PriceCatalog | None = None,
    provider: ModelProvider | None = None, now: datetime | None = None,
    prompt_version: str = PROMPT_VERSION,
) -> ResumeGeneration:
    """One structured completion with an allowlisted model, within the budget (ai_usage.metered_completion: no DB
    connection during the call, no retry, no fallback). Raises GenerationInputError, ai_usage.UsageError,
    pricing.PricingUnavailableError or ProviderError (malformed / truncated output: "invalid_response" / "truncated").
    A result with blocking issues is returned, not hidden: the caller decides what the user sees."""
    return generate_from_evidence(factory, settings, model_id, require_evidence(build_evidence(snapshot)), job,
                                  operation_id=operation_id, catalog=catalog, provider=provider, now=now,
                                  prompt_version=prompt_version)


def require_evidence(evidence: ResumeEvidence) -> ResumeEvidence:
    if not any(r.facts for r in (*evidence.experience, *evidence.projects)):
        raise GenerationInputError("Add employment or project descriptions to My Profile first: there is nothing to "
                                   "tailor yet.")
    return evidence


def generate_from_evidence(
    factory: Callable[[], Session], settings: GenerationSettings, model_id: str, evidence: ResumeEvidence,
    job: JobPosting, *, operation_id: uuid.UUID | None = None, catalog: pricing.PriceCatalog | None = None,
    provider: ModelProvider | None = None, now: datetime | None = None,
    prompt_version: str = PROMPT_VERSION, revision: dict[str, Any] | None = None,
) -> ResumeGeneration:
    """generate_resume from already-built evidence (a stored draft generates from the evidence it recorded).
    `revision` (resume-revise-v1): the current resume, the request and recent conversation."""
    result = ai_usage.metered_completion(
        factory, settings, model_id, build_messages(evidence, job.company, job.title, job.description, prompt_version,
                                                    revision), kind=KIND,
        response_format=response_format(prompt_version), operation_id=operation_id or uuid.uuid4(), job_id=job.id,
        catalog=catalog, provider=provider, now=now, validate=output_model(prompt_version).model_validate,
    )
    output: Output = result.data
    return ResumeGeneration(resume=assemble(evidence, output, None, prompt_version), output=output,
                            report=check(evidence, output), evidence=evidence, run_id=result.run_id, model_id=model_id,
                            prompt_version=prompt_version)
