"""AI job-match persistence/policy. Limits and reuse are deterministic code.

The applicant side is My Profile (Stage 2D.8C): `profile_evidence.current_evidence` -> `matching_profile`, the same
evidence resume generation uses, captured once per run under the shared profile lock. The old pasted candidate profile
(`candidate_profiles`) is kept read-only for history; assessments made from it read as "historical".

A match request runs in three phases so no DB connection is held while the model works:
1. prepare  - one short transaction: validate, reuse check, rate limit, insert a 'running' run
2. agent    - the tool loop on an in-memory snapshot (no DB access)
3. finalize - one short transaction: record the outcome and, on success, the assessment, atomically
"""

import hashlib
import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agent.matching_profile import Source, fingerprint, is_empty, locate, matching_profile, sources
from app.agent.orchestrator import PROMPT_VERSION, SYSTEM_PROMPT, Outcome, run_agent
from app.agent.provider import ModelProvider, build_provider
from app.agent.tools import RunContext, job_snapshot, tool_specs
from app.config import AISettings, get_ai_settings
from app.models import AgentRun, CandidateProfile, Job, JobMatch
from app.schemas import MatchRequest
from app.services.profile_evidence import current_evidence

# Serializes the rate-limit check with the run insert across concurrent requests (transaction-scoped).
RUN_LIMIT_LOCK = 4_041_001


class JobNotFoundError(Exception):
    pass


class ProfileMissingError(Exception):
    pass


class RateLimitedError(Exception):
    pass


class AlreadyRunningError(Exception):
    """An assessment of this job is in progress: one at a time per job."""


class AgentFailedError(Exception):
    def __init__(self, run_id: uuid.UUID, error_type: str, error: str) -> None:
        super().__init__(error)
        self.run_id, self.error_type, self.error = run_id, error_type, error


def get_profile(session: Session) -> CandidateProfile | None:
    """The pasted profile used before Stage 2D.8C: read-only history, never used for new assessments."""
    return session.get(CandidateProfile, 1)


def current_profile(session: Session) -> dict[str, Any]:
    """My Profile as the matching profile, now (shared profile lock: a concurrent edit is wholly in or out)."""
    return matching_profile(current_evidence(session))


def input_hash(ctx: RunContext, provider: ModelProvider, settings: AISettings) -> str:
    """Fingerprint of everything that can change the result: exactly what the model sees (prompt, tool
    schemas, job snapshot, description, applicant profile) plus which model/endpoint evaluates it."""
    payload = {
        "version": PROMPT_VERSION,
        "system": SYSTEM_PROMPT,
        "tools": tool_specs(),
        "provider": provider.name,
        "model": provider.model,
        "base_url": settings.base_url,
        "job": ctx.job,
        "job_description": ctx.job_description,
        "profile": ctx.profile,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class Subject:
    """The job side of one assessment: what the model sees, and which saved or discovered job it's filed under."""

    job: dict[str, Any]  # job_snapshot() or match_queue.posting_snapshot()
    description: str
    job_fingerprint: str
    job_id: uuid.UUID | None = None
    discovered_job_id: uuid.UUID | None = None


def context(subject: Subject, profile: dict[str, Any], provider: ModelProvider, settings: AISettings) -> tuple[RunContext, str]:
    ctx = RunContext(job=subject.job, profile=profile, job_description=subject.description)
    return ctx, input_hash(ctx, provider, settings)


def existing_match(session: Session, digest: str) -> uuid.UUID | None:
    """The latest assessment made from identical inputs (only successful runs produce matches; the filter is a guard)."""
    return session.scalars(select(JobMatch.id).join(JobMatch.run)
                           .where(JobMatch.input_hash == digest, AgentRun.status == "succeeded")
                           .order_by(JobMatch.created_at.desc()).limit(1)).first()


def start_run(session: Session, settings: AISettings, provider: ModelProvider, subject: Subject) -> uuid.UUID:
    """Daily limit check + the 'running' run, serialized by RUN_LIMIT_LOCK (caller's transaction). RateLimitedError."""
    session.execute(select(func.pg_advisory_xact_lock(RUN_LIMIT_LOCK)))
    if runs_today(session) >= settings.max_runs_per_day:
        raise RateLimitedError
    run = AgentRun(kind="job_match", job_id=subject.job_id, discovered_job_id=subject.discovered_job_id, status="running",
                   provider=provider.name, model=provider.model, steps=0, tool_calls=[])
    session.add(run)
    session.flush()
    return run.id


def runs_today(session: Session) -> int:
    """Matching's own runs in the last 24 h: document-generation calls in the same ledger never use up this quota."""
    since = datetime.now(timezone.utc) - timedelta(days=1)
    return session.scalar(select(func.count()).select_from(AgentRun)
                          .where(AgentRun.kind == "job_match", AgentRun.started_at >= since)) or 0


def record(session: Session, run_id: uuid.UUID, outcome: Outcome, ctx: RunContext, digest: str, subject: Subject,
           keep: bool = True) -> uuid.UUID | None:
    """Finishes the run and, on success, stores the assessment (caller's transaction). keep=False: the work was taken
    over by another worker, so the run is recorded as superseded and no second assessment is stored."""
    run = session.get_one(AgentRun, run_id)
    if not keep:
        outcome = replace(outcome, assessment=None, error_type="superseded", error="Taken over by another worker")
    run.status = "succeeded" if outcome.assessment else "failed"
    run.steps = outcome.steps
    run.tool_calls = list(outcome.tool_calls)
    run.input_tokens, run.output_tokens = outcome.input_tokens, outcome.output_tokens
    run.error_type, run.error = outcome.error_type, outcome.error and outcome.error[:2000]
    run.finished_at = datetime.now(timezone.utc)
    if outcome.assessment is None:
        return None
    match = JobMatch(
        run_id=run_id, job_id=subject.job_id, discovered_job_id=subject.discovered_job_id,
        overall_match=getattr(outcome.assessment, "overall_match", None),
        classification=getattr(outcome.assessment, "classification", None),
        assessment=outcome.assessment.model_dump(mode="json"),
        job_description=ctx.job_description,
        input_hash=digest,
        profile_source="my_profile",
        profile_fingerprint=fingerprint(ctx.profile),
        job_fingerprint=subject.job_fingerprint,
        profile_snapshot=ctx.profile,
        prompt_version=PROMPT_VERSION,
        created_at=datetime.now(timezone.utc),  # orders assessments (now() ties within one transaction)
    )
    session.add(match)
    session.flush()
    return match.id


def request_match(
    factory: Callable[[], Session], provider: ModelProvider, settings: AISettings, data: MatchRequest
) -> tuple[uuid.UUID, bool]:
    """A saved job, from the AI Matching page. Returns (match_id, reused). Raises the errors above."""
    with factory() as session, session.begin():
        job = session.get(Job, data.job_id)
        if job is None:
            raise JobNotFoundError
        profile = current_profile(session)
        if is_empty(profile):
            raise ProfileMissingError
        snapshot = job_snapshot(job)
        subject = Subject(snapshot, data.job_description, job_fingerprint(snapshot, data.job_description), job_id=job.id)
        ctx, digest = context(subject, profile, provider, settings)
        if not data.force and (existing := existing_match(session, digest)) is not None:
            return existing, True
        session.execute(select(func.pg_advisory_xact_lock(RUN_LIMIT_LOCK)))
        if session.scalar(select(AgentRun.id).where(
                AgentRun.kind == "job_match", AgentRun.job_id == job.id, AgentRun.status == "running",
                AgentRun.started_at >= datetime.now(timezone.utc) - running_window(settings)).limit(1)):
            raise AlreadyRunningError
        run_id = start_run(session, settings, provider, subject)

    outcome = run_agent(provider, settings.max_steps, ctx)

    # shortcut: if this final write itself fails the run stays 'running'; a stale-run sweep can fix that later.
    with factory() as session, session.begin():
        match_id = record(session, run_id, outcome, ctx, digest, subject)
    if match_id is None:
        raise AgentFailedError(run_id, outcome.error_type or "internal_error", outcome.error or "Agent failed")
    return match_id, False


def list_matches(session: Session, job_id: uuid.UUID | None, limit: int, offset: int) -> list[JobMatch]:
    stmt = select(JobMatch).order_by(JobMatch.created_at.desc(), JobMatch.id.desc())
    if job_id is not None:
        stmt = stmt.where(JobMatch.job_id == job_id)
    return list(session.scalars(stmt.limit(limit).offset(offset)))


def get_match(session: Session, match_id: uuid.UUID) -> JobMatch | None:
    return session.get(JobMatch, match_id)


def running_window(settings: AISettings) -> timedelta:
    """How long a 'running' assessment can really be in progress (every step at its timeout, plus a minute). An older
    'running' row is a crash leftover and no longer blocks a new request."""
    return timedelta(seconds=settings.max_steps * settings.timeout_seconds + 60)


# --- Staleness (read-only; nothing here changes an assessment) ---


def job_fingerprint(job: dict[str, Any], description: str) -> str:
    return hashlib.sha256(json.dumps({"job": job, "description": description}, sort_keys=True).encode()).hexdigest()


def configured_model(settings: AISettings | None = None) -> tuple[str, str] | None:
    """(provider, model) new assessments would use now; None when matching isn't configured."""
    provider = build_provider(settings or get_ai_settings())
    return (provider.name, provider.model) if provider else None


def freshness(match: JobMatch, current_fp: str, model: tuple[str, str] | None,
              postings: dict[uuid.UUID, str] | None = None) -> tuple[str, list[str]]:
    """("current" | "stale" | "historical", reasons), from what the assessment recorded: the My Profile evidence, the
    saved job and description (a discovered job: its posting's fingerprint now, from `postings`, keyed by identity;
    see match_queue.posting_fingerprints), the instructions, and (when matching is configured) the model."""
    if match.profile_source is None:
        return "historical", ["Made from the pasted resume text used before My Profile."]
    reasons = []
    if match.profile_fingerprint != current_fp:
        reasons.append("My Profile changed since this assessment.")
    discovered = getattr(match, "discovered_job_id", None)
    if discovered is not None:
        now = (postings or {}).get(discovered)
        if now is None:
            reasons.append("This posting is no longer listed in Job Discovery.")
        elif match.job_fingerprint != now:
            reasons.append("The job posting changed since this assessment.")
    elif match.job_fingerprint != job_fingerprint(job_snapshot(match.job), match.job_description):  # type: ignore[arg-type]
        reasons.append("The saved job changed since this assessment.")
    if match.prompt_version != PROMPT_VERSION:
        reasons.append("The matching instructions changed since this assessment.")
    if model is not None and (match.run.provider, match.run.model) != model:
        reasons.append("A different matching model is configured now.")
    return ("stale" if reasons else "current"), reasons


def evidence_sources(match: JobMatch) -> list[dict[str, Any]]:
    """Where each evidence quote comes from in the profile the assessment saw (professional / project / skill ...)."""
    if match.profile_snapshot is None:
        return []
    candidates = sources(match.profile_snapshot)
    seen: dict[str, dict[str, Any]] = {}
    body = match.assessment or {}
    quotes = [*body.get("strongest_evidence", []),
              *(quote for section in ("supported", "partial", "missing") for q in body.get(section, []) for quote in q.get("evidence", []))]
    for quote in quotes:
        if quote not in seen and (src := locate(quote, candidates)) is not None:
            seen[quote] = {"quote": quote, **_source(src)}
    return list(seen.values())


def _source(s: Source) -> dict[str, Any]:
    return {"kind": s.kind, "ref": s.ref, "record_name": s.record_name, "statement_id": s.statement_id,
            "client_or_context": s.client_or_context}
