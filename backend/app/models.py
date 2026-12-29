"""SQLAlchemy persistence models. Schema changes go through Alembic migrations."""

import enum
import uuid
from datetime import date, datetime
from decimal import Decimal

from typing import Any

from sqlalchemy import (
    Boolean, CheckConstraint, Date, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer, LargeBinary, Numeric, String,
    SmallInteger, Text, UniqueConstraint, event, func, text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, Session, mapped_column, object_session, relationship

from app.db import Base


class Job(Base):
    """A saved job lead. A lead is NOT a submitted application."""

    __tablename__ = "jobs"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    company: Mapped[str] = mapped_column(String(200))
    title: Mapped[str] = mapped_column(String(300))
    location: Mapped[str | None] = mapped_column(String(200))
    posting_url: Mapped[str | None] = mapped_column(String(2048))
    description: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)
    # Set when removed from Saved Jobs ("unsaved"). The row is kept: it anchors discovery links, AI assessments,
    # and dedup history, and saving the same posting again clears it instead of creating a duplicate.
    unsaved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        Index("ix_jobs_company", "company"),
        Index("ix_jobs_created_at", "created_at"),
    )


class ApplicationStatus(enum.StrEnum):
    PREPARING = "preparing"  # a draft: started preparing, NOT submitted (no applied_date)
    APPLIED = "applied"
    INTERVIEWING = "interviewing"
    OFFER = "offer"
    REJECTED = "rejected"
    WITHDRAWN = "withdrawn"


class Application(Base):
    """An application record for a saved job: either a draft being prepared (status 'preparing', no applied_date,
    never counted as submitted) or a confirmed submission (any other status, only after the user confirms)."""

    __tablename__ = "applications"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # One application record (draft or submitted) per saved job; this also makes starting a draft idempotent.
    # RESTRICT so a job with an application can't be deleted out from under it.
    job_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("jobs.id", ondelete="RESTRICT"), unique=True
    )
    status: Mapped[str] = mapped_column(String(20), default=ApplicationStatus.APPLIED.value)
    applied_date: Mapped[date | None] = mapped_column(Date)  # NULL only for drafts (ck_applications_draft_dates)
    preparation_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    follow_up_date: Mapped[date | None] = mapped_column(Date)
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    job: Mapped[Job] = relationship(lazy="joined")

    __table_args__ = (
        CheckConstraint(
            "status IN ('preparing', 'applied', 'interviewing', 'offer', 'rejected', 'withdrawn')",
            name="ck_applications_status",
        ),
        CheckConstraint(
            "(status = 'preparing' AND applied_date IS NULL AND follow_up_date IS NULL AND preparation_started_at IS NOT NULL)"
            " OR (status <> 'preparing' AND applied_date IS NOT NULL)",
            name="ck_applications_draft_dates",
        ),
        CheckConstraint(
            "follow_up_date IS NULL OR follow_up_date >= applied_date",
            name="ck_applications_follow_up_after_applied",
        ),
        Index("ix_applications_status", "status"),
        Index("ix_applications_applied_date", "applied_date"),
    )


class CandidateProfile(Base):
    """The single local user's professional profile. Written only by an explicit user save."""

    __tablename__ = "candidate_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    resume_text: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Single-user app: exactly one profile row.
    __table_args__ = (CheckConstraint("id = 1", name="ck_candidate_profiles_singleton"),)


COST_STATUSES = ("none", "reserved", "reported", "assumed")


class AgentRun(Base):
    """One agent execution or metered model call (success or failure); also the AI usage ledger. Holds metadata only:
    no credentials, prompts, resume text or provider error bodies.

    Cost accounting (Stage 2D.1), counted toward the monthly cloud budget by `started_at` (UTC month):
    - none: nothing to count (local model, or refused by the provider before any work, e.g. 401/402/429/503);
    - reserved: in flight; the worst-case estimate counts until settled;
    - reported: the provider reported the actual cost (`reported_cost_usd`), which counts instead of the estimate;
    - assumed: the outcome or the cost is uncertain (timeout, lost response, no cost reported), so the estimate counts.
    """

    __tablename__ = "agent_runs"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(40))
    job_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("jobs.id", ondelete="RESTRICT"))
    # Stage 2D.9B: an assessment of a discovered (not necessarily saved) job, by its identity row.
    discovered_job_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("discovered_jobs.id", ondelete="RESTRICT"))
    status: Mapped[str] = mapped_column(String(20), default="running")
    provider: Mapped[str] = mapped_column(String(50))
    model: Mapped[str] = mapped_column(String(200))
    steps: Mapped[int] = mapped_column(Integer, default=0)
    tool_calls: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    error_type: Mapped[str | None] = mapped_column(String(40))
    error: Mapped[str | None] = mapped_column(Text)
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Structured model calls: finish reasons, reasoning vs answer tokens, and a failure's safe cause (field paths,
    # error types, limits; never prompt or response content).
    diagnostics: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # One user-visible operation (e.g. a generation plus a repair call) shares an operation_id: its calls together
    # stay within the per-generation cost cap.
    operation_id: Mapped[uuid.UUID | None] = mapped_column()
    cost_status: Mapped[str] = mapped_column(String(10), default="none", server_default="none")
    estimated_cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))  # worst case, reserved before the call
    reported_cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))  # as reported by the provider
    provider_request_id: Mapped[str | None] = mapped_column(String(200))  # for reconciliation with the provider

    __table_args__ = (
        CheckConstraint(
            "status IN ('running', 'succeeded', 'failed')", name="ck_agent_runs_status"
        ),
        CheckConstraint(f"cost_status IN {COST_STATUSES}", name="ck_agent_runs_cost_status"),
        CheckConstraint("(estimated_cost_usd IS NULL OR estimated_cost_usd >= 0) AND "
                        "(reported_cost_usd IS NULL OR reported_cost_usd >= 0)", name="ck_agent_runs_cost_amounts"),
        CheckConstraint("cost_status <> 'reserved' OR (status = 'running' AND estimated_cost_usd IS NOT NULL)",
                        name="ck_agent_runs_reserved"),
        CheckConstraint("cost_status <> 'assumed' OR estimated_cost_usd IS NOT NULL", name="ck_agent_runs_assumed"),
        CheckConstraint("cost_status <> 'reported' OR reported_cost_usd IS NOT NULL", name="ck_agent_runs_reported"),
        Index("ix_agent_runs_started_at", "started_at"),
        Index("ix_agent_runs_job_id", "job_id"),
        Index("ix_agent_runs_discovered_job_id", "discovered_job_id"),
        Index("ix_agent_runs_operation_id", "operation_id"),
    )


class JobMatch(Base):
    """A validated AI match assessment, produced by exactly one agent run, of a saved job (`job_id`, AI Matching page)
    or of a discovered job (`discovered_job_id` = the posting's identity row, Stage 2D.9B automatic matching)."""

    __tablename__ = "job_matches"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="RESTRICT"), unique=True
    )
    job_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("jobs.id", ondelete="RESTRICT"))
    discovered_job_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("discovered_jobs.id", ondelete="RESTRICT"))
    # The result: overall_match (before job-match-v4: strong/moderate/weak/insufficient_information) or classification
    # (job-match-v4, Stage 2D.9E), exactly one. Old values are never converted to the new categories.
    overall_match: Mapped[str | None] = mapped_column(String(30))
    classification: Mapped[str | None] = mapped_column(String(30))
    assessment: Mapped[dict[str, Any]] = mapped_column(JSONB)
    job_description: Mapped[str] = mapped_column(Text)
    # sha256 of everything that determines the result; equal hash => reuse instead of a new LLM call.
    input_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # Stage 2D.8C: what the applicant side was. NULL = made from the pasted candidate profile (before My Profile was the
    # source; read as historical). 'my_profile': the matching profile it saw (no contact details), its fingerprint and
    # the prompt version, so staleness is decided from stored facts, never guessed.
    profile_source: Mapped[str | None] = mapped_column(String(20))
    profile_fingerprint: Mapped[str | None] = mapped_column(String(64))
    job_fingerprint: Mapped[str | None] = mapped_column(String(64))  # the job fields and description it saw
    profile_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    prompt_version: Mapped[str | None] = mapped_column(String(40))

    run: Mapped[AgentRun] = relationship(lazy="joined")
    job: Mapped[Job | None] = relationship(lazy="joined")
    discovered_job: Mapped["DiscoveredJob | None"] = relationship(lazy="joined")

    __table_args__ = (
        CheckConstraint(
            "overall_match IN ('strong', 'moderate', 'weak', 'insufficient_information')",
            name="ck_job_matches_overall_match",
        ),
        CheckConstraint("classification IN ('strong_match', 'good_match', 'stretch', 'unlikely', 'insufficient_information')",
                        name="ck_job_matches_classification"),
        CheckConstraint("(overall_match IS NULL) <> (classification IS NULL)", name="ck_job_matches_result"),
        CheckConstraint(
            "profile_source IS NULL OR (profile_source = 'my_profile' AND profile_fingerprint IS NOT NULL "
            "AND job_fingerprint IS NOT NULL AND profile_snapshot IS NOT NULL AND prompt_version IS NOT NULL)",
            name="ck_job_matches_profile_source",
        ),
        CheckConstraint("(job_id IS NULL) <> (discovered_job_id IS NULL)", name="ck_job_matches_subject"),
        CheckConstraint("discovered_job_id IS NULL OR profile_source = 'my_profile'", name="ck_job_matches_discovered_profile"),
        Index("ix_job_matches_job_id", "job_id"),
        Index("ix_job_matches_discovered_job_id", "discovered_job_id", "created_at"),
        Index("ix_job_matches_input_hash", "input_hash"),
        Index("ix_job_matches_created_at", "created_at"),
    )


# --- Job discovery (Phase 4B) ---
# Discovered postings are leads awaiting review, kept apart from saved jobs and applications.

EMPLOYMENT_TYPE_CHECK = (
    "employment_type IS NULL OR employment_type IN "
    "('Full-time', 'Part-time', 'Contract', 'Contract-to-hire', 'Temporary', 'Internship')"
)
BOARD_PROVIDER_CHECK = "provider IN ('greenhouse', 'lever', 'lever_eu', 'ashby', 'smartrecruiters', 'workable', 'workday')"  # workday: ownership only, no import yet
WORKDAY_SITE_CHECK = (
    "provider <> 'workday' OR (ats_host ~ '^[a-z0-9-]+\\.wd[0-9]+\\.myworkdayjobs\\.com$' AND career_site ~ '^[A-Za-z0-9_-]{1,100}$')"
)
DISCOVERY_STATUSES = "('not_checked', 'discovering', 'verified', 'needs_review', 'unsupported_ats', 'not_found', 'failed')"
JOB_PROVIDER_CHECK = (
    "provider IN ('greenhouse', 'lever', 'lever_eu', 'ashby', 'smartrecruiters', 'workable', 'himalayas', 'jsearch')"
)


class Company(Base):
    """An employer in the registry. Identity comes from a verified domain, a verified ATS board, or a provider's
    own company id (aliases); a display name alone never merges two companies."""

    __tablename__ = "companies"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200))
    domain: Mapped[str | None] = mapped_column(String(253), unique=True)
    website: Mapped[str | None] = mapped_column(String(2048))
    careers_url: Mapped[str | None] = mapped_column(String(2048))
    industry: Mapped[str | None] = mapped_column(String(200))
    engineering_focus: Mapped[str | None] = mapped_column(String(300))
    target_geography: Mapped[str | None] = mapped_column(String(200))
    origin: Mapped[str] = mapped_column(String(20))
    watchlist: Mapped[bool] = mapped_column(Boolean, default=False)
    # verified: curated/manual domain or verified ATS board; provider_reported: an aggregator's company id or
    # website; unresolved: name only.
    verification_status: Mapped[str] = mapped_column(String(20))
    notes: Mapped[str | None] = mapped_column(Text)
    first_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Career-source discovery (official website -> careers page -> ATS board). Evidence is append-only:
    # [{"step": ..., "url": ..., "detail": ..., "at": ISO}].
    discovery_status: Mapped[str] = mapped_column(String(20), default="not_checked")
    discovery_evidence: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    discovery_error: Mapped[str | None] = mapped_column(Text)
    discovery_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    website_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    unsupported_ats: Mapped[str | None] = mapped_column(String(40))  # e.g. "workday", kept for future support
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint("origin IN ('curated_seed', 'manual', 'discovered')", name="ck_companies_origin"),
        CheckConstraint(f"discovery_status IN {DISCOVERY_STATUSES}", name="ck_companies_discovery_status"),
        CheckConstraint(
            "verification_status IN ('verified', 'provider_reported', 'unresolved')",
            name="ck_companies_verification_status",
        ),
        Index("ix_companies_name", "name"),
    )


class CompanyAlias(Base):
    """A provider-specific identity key for a company, e.g. ("himalayas", company slug) or ("name", normalized
    name) for unresolved name-only employers."""

    __tablename__ = "company_aliases"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    company_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(30))
    value: Mapped[str] = mapped_column(String(300))

    __table_args__ = (
        UniqueConstraint("kind", "value", name="uq_company_aliases_kind_value"),
        Index("ix_company_aliases_company_id", "company_id"),
    )


class ProviderRequest(Base):
    """Every metered provider request attempt (logged before it is sent), for budgets and query caching."""

    __tablename__ = "provider_requests"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    provider: Mapped[str] = mapped_column(String(20))
    query_key: Mapped[str] = mapped_column(String(64))
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("ix_provider_requests_provider_requested_at", "provider", "requested_at"),)


class JobSource(Base):
    """A public employer ATS board (the monitoring directory). Verified = its official API answered."""

    __tablename__ = "job_sources"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    provider: Mapped[str] = mapped_column(String(20))
    company_name: Mapped[str] = mapped_column(String(200))
    board_token: Mapped[str] = mapped_column(String(100))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    company_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("companies.id", ondelete="RESTRICT"))
    verification_status: Mapped[str] = mapped_column(String(20), default="unverified")
    verification_evidence: Mapped[str | None] = mapped_column(String(2048))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    last_error_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Set only when the employer's official site links to this board (or the user confirmed it). Only such
    # boards feed the active Job Discovery generation.
    ownership_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ownership_evidence: Mapped[str | None] = mapped_column(String(2048))
    provider_name: Mapped[str | None] = mapped_column(String(200))  # employer name the ATS reports for the board
    board_role: Mapped[str | None] = mapped_column(String(20))  # general | talent_pool, only from evidence
    # Sync scheduling: overdue boards first; failures back off (sync_failures) without blocking other boards.
    next_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sync_failures: Mapped[int] = mapped_column(Integer, default=0)
    last_sync_count: Mapped[int | None] = mapped_column(Integer)  # postings returned by the last successful sync
    # Workday only: a career site is host + tenant (board_token) + site.
    ats_host: Mapped[str | None] = mapped_column(String(253))
    career_site: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint(BOARD_PROVIDER_CHECK, name="ck_job_sources_provider"),
        CheckConstraint(WORKDAY_SITE_CHECK, name="ck_job_sources_workday_site"),
        CheckConstraint("board_role IS NULL OR board_role IN ('general', 'talent_pool')", name="ck_job_sources_board_role"),
        CheckConstraint(
            "verification_status IN ('unverified', 'verified', 'needs_review', 'failed')",
            name="ck_job_sources_verification_status",
        ),
        UniqueConstraint("provider", "board_token", name="uq_job_sources_provider_board"),
        Index("ix_job_sources_company_id", "company_id"),
        Index("ix_job_sources_next_sync_at", "next_sync_at"),
    )

    company: Mapped["Company | None"] = relationship(lazy="joined")


class DiscoveredJob(Base):
    """A posting retrieved from a job source. Identity is (provider, source_posting_id)."""

    __tablename__ = "discovered_jobs"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # SET NULL: removing a source keeps the leads already found.
    source_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("job_sources.id", ondelete="SET NULL"))
    provider: Mapped[str] = mapped_column(String(20))
    source_posting_id: Mapped[str] = mapped_column(String(500))
    company: Mapped[str] = mapped_column(String(200))
    company_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("companies.id", ondelete="RESTRICT"))
    # "<ats>:<posting id>" when the posting is (or links to) a known ATS posting; same key = same job.
    ats_job_key: Mapped[str | None] = mapped_column(String(600))
    requisition_id: Mapped[str | None] = mapped_column(String(100))
    seniority: Mapped[str | None] = mapped_column(String(20))  # only when the provider states it
    employment_type: Mapped[str | None] = mapped_column(String(40))  # only when the provider states it
    # The source's original publish date. Never filled from an "updated" timestamp (that's source_updated_at).
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    title: Mapped[str] = mapped_column(String(300))
    location: Mapped[str | None] = mapped_column(String(200))
    workplace_type: Mapped[str | None] = mapped_column(String(10))
    description: Mapped[str | None] = mapped_column(Text)
    posting_url: Mapped[str | None] = mapped_column(String(2048))  # official posting page from the source
    application_url: Mapped[str | None] = mapped_column(String(2048))  # provider-supplied apply form; never built
    canonical_url: Mapped[str | None] = mapped_column(String(2048))
    salary_min: Mapped[int | None] = mapped_column(Integer)
    salary_max: Mapped[int | None] = mapped_column(Integer)
    salary_currency: Mapped[str | None] = mapped_column(String(3))
    salary_interval: Mapped[str | None] = mapped_column(String(30))
    source_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    filter_result: Mapped[str] = mapped_column(String(10))
    filter_reasons: Mapped[list[str]] = mapped_column(JSONB, default=list)
    review_status: Mapped[str] = mapped_column(String(10), default="new")
    unsaved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Append-only user decisions: [{"action": "saved" | "unsaved" | "skipped" | "later" | "new", "at": ISO}].
    review_history: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    # Kept after "unsave" so saving again reuses the same saved job (and its AI assessments).
    saved_job_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("jobs.id", ondelete="RESTRICT"))
    # Earliest other posting with the same canonical URL: a possible duplicate, shown but never merged.
    duplicate_of_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("discovered_jobs.id", ondelete="SET NULL")
    )
    # Consecutive complete, successful syncs of its board that didn't list it; closed (hidden) after 2. Cleared if
    # the posting reappears. Never set from a failed or empty sync. Nothing is deleted.
    missing_count: Mapped[int] = mapped_column(Integer, default=0)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Set when the posting explicitly isn't a specific opening (interest form, talent pool); hidden from Discovery.
    non_vacancy_reason: Mapped[str | None] = mapped_column(Text)
    # The provider's department/team field, as given (None for sources without one or rows not re-synced yet).
    department: Mapped[str | None] = mapped_column(String(300))
    # Career-role eligibility (Stage 1, `role_eligibility.classify`): is this an occupation the user pursues? Separate
    # from preference fit; never affected by location, workplace, seniority or salary. NULL = not classified yet.
    role_eligibility: Mapped[str | None] = mapped_column(String(10))
    role_family: Mapped[str | None] = mapped_column(String(20))  # a role-family key, "keyword", or NULL
    role_reasons: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    role_version: Mapped[str | None] = mapped_column(String(20))
    # Latest discovery generation this posting was retrieved in; Job Discovery shows only the active one.
    generation: Mapped[int | None] = mapped_column(ForeignKey("discovery_generations.id", ondelete="RESTRICT"))
    # Append-only: one entry per generation it appeared in ({"generation", "via", "provider", "source_id", ...}).
    appearances: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint(JOB_PROVIDER_CHECK, name="ck_discovered_jobs_provider"),
        CheckConstraint("filter_result IN ('match', 'unknown', 'rejected')", name="ck_discovered_jobs_filter_result"),
        CheckConstraint("role_eligibility IS NULL OR role_eligibility IN ('eligible', 'excluded', 'unclear')",
                        name="ck_discovered_jobs_role_eligibility"),
        CheckConstraint(
            "review_status IN ('new', 'saved', 'skipped', 'later')", name="ck_discovered_jobs_review_status"
        ),
        CheckConstraint(
            "workplace_type IS NULL OR workplace_type IN ('remote', 'hybrid', 'onsite')",
            name="ck_discovered_jobs_workplace_type",
        ),
        CheckConstraint(EMPLOYMENT_TYPE_CHECK, name="ck_discovered_jobs_employment_type"),
        CheckConstraint(
            "review_status <> 'saved' OR saved_job_id IS NOT NULL", name="ck_discovered_jobs_saved_has_job"
        ),
        UniqueConstraint("provider", "source_posting_id", name="uq_discovered_jobs_provider_posting"),
        Index("ix_discovered_jobs_canonical_url", "canonical_url"),
        Index("ix_discovered_jobs_first_seen_at", "first_seen_at"),
        Index("ix_discovered_jobs_review_filter", "review_status", "filter_result"),
        Index("ix_discovered_jobs_company_id", "company_id"),
        Index("ix_discovered_jobs_ats_job_key", "ats_job_key"),
        Index("ix_discovered_jobs_posted_at", "posted_at"),
        Index("ix_discovered_jobs_generation", "generation"),
        Index("ix_discovered_jobs_role_eligibility", "role_eligibility"),
    )

    company_ref: Mapped["Company | None"] = relationship(lazy="joined")


class DiscoveryGeneration(Base):
    """A Job Discovery population. The highest id is active; archiving inserts a new one (nothing is deleted)."""

    __tablename__ = "discovery_generations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    label: Mapped[str] = mapped_column(String(200))
    archived_jobs: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DiscoveryTask(Base):
    """Durable work queue: "discover" (company career source) or "sync" (import a verified board's jobs)."""

    __tablename__ = "discovery_tasks"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(20))
    company_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"))
    source_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("job_sources.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(10), default="queued")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    run_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("discovery_runs.id", ondelete="SET NULL"))
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB)  # e.g. a run's feed plan
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (
        CheckConstraint("kind IN ('discover', 'sync', 'feeds')", name="ck_discovery_tasks_kind"),
        CheckConstraint("status IN ('queued', 'running', 'done', 'failed')", name="ck_discovery_tasks_status"),
        CheckConstraint(
            "(kind = 'discover' AND company_id IS NOT NULL) OR (kind = 'sync' AND source_id IS NOT NULL) OR "
            "(kind = 'feeds' AND run_id IS NOT NULL)",
            name="ck_discovery_tasks_target",
        ),
        Index("uq_discovery_tasks_active_company", "kind", "company_id", unique=True,
              postgresql_where=text("status IN ('queued', 'running') AND company_id IS NOT NULL AND kind = 'discover'")),
        Index("uq_discovery_tasks_active_source", "kind", "source_id", unique=True,
              postgresql_where=text("status IN ('queued', 'running') AND kind = 'sync'")),
        Index("ix_discovery_tasks_status_run_after", "status", "run_after"),
        Index("ix_discovery_tasks_run_id", "run_id"),
    )


class DiscoveryRun(Base):
    """One manually started discovery execution; per-source outcomes live in `sources` (JSONB)."""

    __tablename__ = "discovery_runs"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    status: Mapped[str] = mapped_column(String(20), default="running")
    trigger: Mapped[str] = mapped_column(String(10), default="manual")  # manual | scheduled
    sources_checked: Mapped[int] = mapped_column(Integer, default=0)
    sources_failed: Mapped[int] = mapped_column(Integer, default=0)
    jobs_retrieved: Mapped[int] = mapped_column(Integer, default=0)
    jobs_inserted: Mapped[int] = mapped_column(Integer, default=0)
    jobs_updated: Mapped[int] = mapped_column(Integer, default=0)
    duplicates: Mapped[int] = mapped_column(Integer, default=0)
    requests: Mapped[int] = mapped_column(Integer, default=0)
    jobs_unique: Mapped[int] = mapped_column(Integer, default=0)
    jobs_matched: Mapped[int] = mapped_column(Integer, default=0)
    jobs_unknown: Mapped[int] = mapped_column(Integer, default=0)
    companies_created: Mapped[int] = mapped_column(Integer, default=0)
    boards_verified: Mapped[int] = mapped_column(Integer, default=0)
    warnings: Mapped[list[str]] = mapped_column(JSONB, default=list)
    # [{source_id, provider, company, board_token, status, retrieved, inserted, updated, duplicates, duration_ms, error}]
    sources: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_ms: Mapped[int | None] = mapped_column(Integer)

    __table_args__ = (
        CheckConstraint(
            "status IN ('running', 'succeeded', 'partial', 'failed')", name="ck_discovery_runs_status"
        ),
        CheckConstraint("trigger IN ('manual', 'scheduled')", name="ck_discovery_runs_trigger"),
        Index("ix_discovery_runs_started_at", "started_at"),
    )


MATCH_TASK_STATUSES = ("queued", "running", "done", "failed", "cancelled")


class MatchTask(Base):
    """Durable AI matching queue (Stage 2D.9B): one row per requested assessment of a discovered job identity.

    At most one queued and one running task per identity (partial unique indexes); a worker claims under an advisory
    lock (global concurrency) with `locked_at` as lease and ownership token. A task records the attempt, never the
    result's freshness: the assessment (`match_id`) is judged current or stale on read. Never deleted by the app."""

    __tablename__ = "match_tasks"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    discovered_job_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("discovered_jobs.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(10), default="queued")
    origin: Mapped[str] = mapped_column(String(10))  # discovery | reassess | job | retry
    priority: Mapped[int] = mapped_column(Integer, default=0)  # higher first (a single job asked for by the user)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    run_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_type: Mapped[str | None] = mapped_column(String(40))  # a category only: no prompts, output or error bodies
    outcome: Mapped[str | None] = mapped_column(String(40))  # assessed | reused | skipped:<reason> | superseded
    match_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("job_matches.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(f"status IN {MATCH_TASK_STATUSES}", name="ck_match_tasks_status"),
        CheckConstraint("origin IN ('discovery', 'reassess', 'job', 'retry')", name="ck_match_tasks_origin"),
        CheckConstraint("attempts >= 0", name="ck_match_tasks_attempts"),
        CheckConstraint("status <> 'running' OR locked_at IS NOT NULL", name="ck_match_tasks_lease"),
        Index("uq_match_tasks_queued", "discovered_job_id", unique=True, postgresql_where=text("status = 'queued'")),
        Index("uq_match_tasks_running", "discovered_job_id", unique=True, postgresql_where=text("status = 'running'")),
        Index("ix_match_tasks_claim", "status", "priority", "run_after"),
        Index("ix_match_tasks_job_created", "discovered_job_id", "created_at"),
    )


class MatchingQueueState(Base):
    """Single row: the queue's pause switch and the local model's last outage (the worker waits it out)."""

    __tablename__ = "matching_queue_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    paused: Mapped[bool] = mapped_column(default=False)
    provider_unavailable_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    provider_error_type: Mapped[str | None] = mapped_column(String(40))
    outages: Mapped[int] = mapped_column(Integer, default=0)  # consecutive; sets the backoff
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    __table_args__ = (CheckConstraint("id = 1", name="ck_matching_queue_state_singleton"),)


class DiscoverySettings(Base):
    """Single-row filter preferences (validated by schemas.DiscoveryFilters before storing)."""

    __tablename__ = "discovery_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    filters: Mapped[dict[str, Any]] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (CheckConstraint("id = 1", name="ck_discovery_settings_singleton"),)


# --- Applicant profile (Application Workflow, Stage 2A) ---
# The single local user's reusable application details, kept apart from the AI-matching résumé (candidate_profiles)
# and from application drafts. Field names are generic (not tied to any ATS) so later adapters can map them.

MONTH_CHECK = "({p}_month IS NULL OR ({p}_month BETWEEN 1 AND 12 AND {p}_year IS NOT NULL))"
YEAR_CHECK = "({p}_year IS NULL OR {p}_year BETWEEN 1900 AND 2100)"
RANGE_CHECK = (
    "end_year IS NULL OR start_year IS NULL OR "
    "end_year * 100 + COALESCE(end_month, 12) >= start_year * 100 + COALESCE(start_month, 1)"
)
WORKPLACE_CHECK = "workplace_type IS NULL OR workplace_type IN ('remote', 'hybrid', 'onsite')"
LINK_KINDS = ("linkedin", "github", "portfolio", "website", "other")
PROFICIENCY_LEVELS = ("beginner", "intermediate", "advanced", "expert")


def _date_checks(table: str) -> tuple[CheckConstraint, ...]:
    return (
        CheckConstraint(MONTH_CHECK.format(p="start") + " AND " + MONTH_CHECK.format(p="end"), name=f"ck_{table}_months"),
        CheckConstraint(YEAR_CHECK.format(p="start") + " AND " + YEAR_CHECK.format(p="end"), name=f"ck_{table}_years"),
        CheckConstraint(RANGE_CHECK, name=f"ck_{table}_date_order"),
    )


class _Timestamps:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class ApplicantProfile(_Timestamps, Base):
    """Contact details and common application answers. One row (single-user app, like candidate_profiles); an
    owner column replaces the singleton check if authentication is added. Booleans are NULL until answered."""

    __tablename__ = "applicant_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    first_name: Mapped[str | None] = mapped_column(String(100))
    middle_name: Mapped[str | None] = mapped_column(String(100))
    last_name: Mapped[str | None] = mapped_column(String(100))
    preferred_name: Mapped[str | None] = mapped_column(String(100))
    email: Mapped[str | None] = mapped_column(String(254))
    phone: Mapped[str | None] = mapped_column(String(40))
    street_address: Mapped[str | None] = mapped_column(String(200))
    city: Mapped[str | None] = mapped_column(String(100))
    region: Mapped[str | None] = mapped_column(String(100))  # state / province / region
    postal_code: Mapped[str | None] = mapped_column(String(20))
    country: Mapped[str | None] = mapped_column(String(100))
    work_authorized_us: Mapped[bool | None] = mapped_column(Boolean)
    requires_sponsorship: Mapped[bool | None] = mapped_column(Boolean)
    willing_to_relocate: Mapped[bool | None] = mapped_column(Boolean)
    preferred_workplace: Mapped[str | None] = mapped_column(String(10))
    preferred_employment_type: Mapped[str | None] = mapped_column(String(40))
    earliest_start_date: Mapped[date | None] = mapped_column(Date)
    notice_period: Mapped[str | None] = mapped_column(String(100))
    desired_compensation: Mapped[str | None] = mapped_column(String(100))
    preferred_locations: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    resume_preferences: Mapped[str | None] = mapped_column(Text)  # standing résumé-writing preferences (every application)

    __table_args__ = (
        CheckConstraint("id = 1", name="ck_applicant_profiles_singleton"),
        CheckConstraint(
            "preferred_workplace IS NULL OR preferred_workplace IN ('remote', 'hybrid', 'onsite', 'flexible')",
            name="ck_applicant_profiles_preferred_workplace",
        ),
    )


def _profile_fk() -> Mapped[int]:
    return mapped_column(ForeignKey("applicant_profiles.id", ondelete="CASCADE"))


class ApplicantLink(_Timestamps, Base):
    __tablename__ = "applicant_links"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    profile_id: Mapped[int] = _profile_fk()
    position: Mapped[int] = mapped_column(Integer, default=0)
    kind: Mapped[str] = mapped_column(String(20))
    label: Mapped[str | None] = mapped_column(String(100))
    url: Mapped[str] = mapped_column(String(2048))

    __table_args__ = (
        CheckConstraint(f"kind IN {LINK_KINDS}", name="ck_applicant_links_kind"),
        UniqueConstraint("profile_id", "url", name="uq_applicant_links_url"),
        # One LinkedIn and one GitHub profile, so autofill has an unambiguous linkedin_url / github_url.
        Index("uq_applicant_links_single_kind", "profile_id", "kind", unique=True,
              postgresql_where=text("kind IN ('linkedin', 'github')")),
    )


class ApplicantEducation(_Timestamps, Base):
    __tablename__ = "applicant_education"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    profile_id: Mapped[int] = _profile_fk()
    position: Mapped[int] = mapped_column(Integer, default=0)
    institution: Mapped[str] = mapped_column(String(200))
    degree: Mapped[str | None] = mapped_column(String(100))  # free text: "Bachelor's", "B.S.", ...
    field_of_study: Mapped[str | None] = mapped_column(String(200))
    start_year: Mapped[int | None] = mapped_column(Integer)
    start_month: Mapped[int | None] = mapped_column(Integer)
    end_year: Mapped[int | None] = mapped_column(Integer)  # graduation (expected or actual)
    end_month: Mapped[int | None] = mapped_column(Integer)
    currently_attending: Mapped[bool] = mapped_column(Boolean, default=False)
    location: Mapped[str | None] = mapped_column(String(200))
    notes: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (*_date_checks("applicant_education"), Index("ix_applicant_education_profile", "profile_id"))


class _Described:
    """`description` of an employment record or project is a view of its professional statements (and, for a job, its
    client/context groups): reading renders the active ones in order; assigning text (My Profile's editor, the resume
    import, tests) is applied at the next flush as statement changes - unchanged lines keep their statement, edited
    lines supersede it, removed lines are retracted (`services.profile_statements.sync`). The statements are the only
    source; nothing stores the text."""

    @property
    def description(self) -> str | None:
        if "_pending_description" in self.__dict__:
            return self.__dict__["_pending_description"]
        from app.services.profile_statements import render  # the service imports these models
        return render(self)

    @description.setter
    def description(self, value: str | None) -> None:
        self.__dict__["_pending_description"] = value
        session = object_session(self)
        if session is not None:  # new objects are found in session.new at flush
            session.info.setdefault("pending_descriptions", set()).add(self)


class ApplicantExperience(_Described, _Timestamps, Base):
    """One employment record. Dates may overlap other records (concurrent jobs, contracts)."""

    __tablename__ = "applicant_experience"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    profile_id: Mapped[int] = _profile_fk()
    position: Mapped[int] = mapped_column(Integer, default=0)
    employer: Mapped[str] = mapped_column(String(200))
    title: Mapped[str] = mapped_column(String(200))
    employment_type: Mapped[str | None] = mapped_column(String(40))
    start_year: Mapped[int | None] = mapped_column(Integer)
    start_month: Mapped[int | None] = mapped_column(Integer)
    end_year: Mapped[int | None] = mapped_column(Integer)
    end_month: Mapped[int | None] = mapped_column(Integer)
    is_current: Mapped[bool] = mapped_column(Boolean, default=False)
    location: Mapped[str | None] = mapped_column(String(200))
    workplace_type: Mapped[str | None] = mapped_column(String(10))
    technologies: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    statements: Mapped[list["ProfileStatement"]] = relationship(
        lazy="selectin", order_by="ProfileStatement.position", passive_deletes=True,
        primaryjoin="ApplicantExperience.id == ProfileStatement.experience_id", cascade="save-update, merge, delete")
    contexts: Mapped[list["ProfileContext"]] = relationship(lazy="selectin", order_by="ProfileContext.position",
                                                            passive_deletes=True, cascade="save-update, merge, delete")

    __table_args__ = (
        *_date_checks("applicant_experience"),
        CheckConstraint("NOT is_current OR end_year IS NULL", name="ck_applicant_experience_current_open"),
        CheckConstraint(WORKPLACE_CHECK, name="ck_applicant_experience_workplace"),
        Index("ix_applicant_experience_profile", "profile_id"),
    )


class ApplicantProject(_Described, _Timestamps, Base):
    """One project. `technologies` are those used on this project (attributable evidence); dates are optional."""

    __tablename__ = "applicant_projects"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    profile_id: Mapped[int] = _profile_fk()
    position: Mapped[int] = mapped_column(Integer, default=0)
    name: Mapped[str] = mapped_column(String(200))
    role: Mapped[str | None] = mapped_column(String(200))  # role or context
    url: Mapped[str | None] = mapped_column(String(2048))  # unlabelled link (meaning not stated)
    repository_url: Mapped[str | None] = mapped_column(String(2048))  # GitHub repository (github.com only)
    demo_url: Mapped[str | None] = mapped_column(String(2048))  # live demo
    start_year: Mapped[int | None] = mapped_column(Integer)
    start_month: Mapped[int | None] = mapped_column(Integer)
    end_year: Mapped[int | None] = mapped_column(Integer)
    end_month: Mapped[int | None] = mapped_column(Integer)
    is_ongoing: Mapped[bool] = mapped_column(Boolean, default=False)
    technologies: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    statements: Mapped[list["ProfileStatement"]] = relationship(
        lazy="selectin", order_by="ProfileStatement.position", passive_deletes=True,
        primaryjoin="ApplicantProject.id == ProfileStatement.project_id", cascade="save-update, merge, delete")
    contexts: list["ProfileContext"] = []  # projects are never grouped

    __table_args__ = (
        *_date_checks("applicant_projects"),
        CheckConstraint("NOT is_ongoing OR end_year IS NULL", name="ck_applicant_projects_ongoing_open"),
        Index("ix_applicant_projects_profile", "profile_id"),
    )


class ApplicantEvidenceEntry(_Timestamps, Base):
    """Stage 2D.8A: detailed experience in the applicant's own words (from "Requirements to Verify"), attached to one
    employment record (optionally under one of its client/context headings) or one project. User-provided, never
    verified; the requirement that prompted it is kept as metadata only (never evidence). Insert-only from the API;
    it goes with its record (CASCADE). Read into resume and matching evidence as attributable statements."""

    __tablename__ = "applicant_evidence_entries"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    profile_id: Mapped[int] = _profile_fk()
    experience_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("applicant_experience.id", ondelete="CASCADE"))
    project_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("applicant_projects.id", ondelete="CASCADE"))
    group_heading: Mapped[str | None] = mapped_column(String(200))  # a heading line of the job's description, as written
    body: Mapped[str] = mapped_column(Text)
    technologies: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    result: Mapped[str | None] = mapped_column(Text)
    context: Mapped[str | None] = mapped_column(Text)
    requirement: Mapped[str | None] = mapped_column(String(300))
    provenance: Mapped[str] = mapped_column(String(30), default="user_provided", server_default="user_provided")
    idempotency_key: Mapped[uuid.UUID] = mapped_column()

    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_applicant_evidence_idempotency_key"),
        CheckConstraint("(experience_id IS NULL) <> (project_id IS NULL)", name="ck_applicant_evidence_one_record"),
        CheckConstraint("group_heading IS NULL OR experience_id IS NOT NULL", name="ck_applicant_evidence_group_job"),
        CheckConstraint("char_length(body) BETWEEN 1 AND 20000", name="ck_applicant_evidence_body"),
        CheckConstraint("result IS NULL OR char_length(result) <= 5000", name="ck_applicant_evidence_result"),
        CheckConstraint("context IS NULL OR char_length(context) <= 5000", name="ck_applicant_evidence_context"),
        CheckConstraint("provenance = 'user_provided'", name="ck_applicant_evidence_provenance"),
        Index("ix_applicant_evidence_experience", "experience_id"),
        Index("ix_applicant_evidence_project", "project_id"),
    )


STATEMENT_KINDS = ("accomplishment", "context", "learning")
STATEMENT_STATUSES = ("active", "superseded", "retracted")
STATEMENT_SOURCES = ("profile", "resume_import", "detailed_experience", "conversation")


class ProfileContext(_Timestamps, Base):
    """A client or context group of one employment record ("Client: Example Bank"), as the applicant named it. Its
    statements point to it; `position` shares one order with the record's statements. Inactive = removed (kept, so
    statements that once belonged to it still say so)."""

    __tablename__ = "profile_contexts"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    profile_id: Mapped[int] = _profile_fk()
    experience_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applicant_experience.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(200))
    position: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    source: Mapped[str] = mapped_column(String(30), default="profile")

    __table_args__ = (
        CheckConstraint("char_length(btrim(name)) > 0 AND strpos(name, E'\\n') = 0", name="ck_profile_contexts_name"),
        CheckConstraint(f"source IN {STATEMENT_SOURCES}", name="ck_profile_contexts_source"),
        Index("ix_profile_contexts_experience", "experience_id"),
    )


class ProfileStatement(_Timestamps, Base):
    """One piece of professional knowledge in the applicant's words, with a stable id: an accomplishment or context line
    of an employment record or project, or something learned (education, or general familiarity: no record). Never
    rewritten: a correction is a new statement that `supersedes` the old one (status superseded), a removal is a
    retraction, and both can be undone. `source` + `source_detail` say where it came from (e.g. the detailed entry or,
    later, the conversation message). `technologies` are the ones the source named explicitly; the ones its text shows
    are derived when read."""

    __tablename__ = "profile_statements"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    profile_id: Mapped[int] = _profile_fk()
    experience_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("applicant_experience.id", ondelete="CASCADE"))
    project_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("applicant_projects.id", ondelete="CASCADE"))
    education_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("applicant_education.id", ondelete="CASCADE"))
    context_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("profile_contexts.id", ondelete="SET NULL"))
    kind: Mapped[str] = mapped_column(String(20), default="accomplishment")
    technologies: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    position: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(12), default="active", server_default="active")
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("profile_statements.id", ondelete="SET NULL"))
    source: Mapped[str] = mapped_column(String(30), default="profile")
    source_detail: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    context: Mapped[ProfileContext | None] = relationship(lazy="selectin")
    text: Mapped[str] = mapped_column(Text)  # declared last: the name shadows sqlalchemy.text in this class body

    __table_args__ = (
        CheckConstraint("num_nonnulls(experience_id, project_id, education_id) <= 1", name="ck_profile_statements_owner"),
        CheckConstraint("context_id IS NULL OR experience_id IS NOT NULL", name="ck_profile_statements_context_job"),
        CheckConstraint("kind <> 'context' OR num_nonnulls(experience_id, project_id) = 1",
                        name="ck_profile_statements_context_kind"),
        CheckConstraint(f"kind IN {STATEMENT_KINDS}", name="ck_profile_statements_kind"),
        CheckConstraint(f"status IN {STATEMENT_STATUSES}", name="ck_profile_statements_status"),
        CheckConstraint(f"source IN {STATEMENT_SOURCES}", name="ck_profile_statements_source"),
        CheckConstraint("char_length(btrim(text)) BETWEEN 1 AND 20000 AND strpos(text, E'\\n') = 0",
                        name="ck_profile_statements_text"),
        Index("ix_profile_statements_experience", "experience_id"),
        Index("ix_profile_statements_project", "project_id"),
        Index("ix_profile_statements_education", "education_id"),
        Index("ix_profile_statements_supersedes", "supersedes_id"),
    )


@event.listens_for(Session, "after_soft_rollback")
def _forget_descriptions(session: Session, _previous: Any) -> None:
    for record in session.info.pop("pending_descriptions", set()):
        record.__dict__.pop("_pending_description", None)


@event.listens_for(Session, "before_flush")
def _apply_descriptions(session: Session, _context: Any, _instances: Any) -> None:
    """Description text assigned to a job or project becomes statement changes (see `_Described`)."""
    pending = session.info.pop("pending_descriptions", set()) | {
        o for o in session.new if isinstance(o, _Described) and "_pending_description" in o.__dict__}
    if not pending:
        return
    from app.services.profile_statements import sync
    with session.no_autoflush:
        for record in pending:
            if "_pending_description" in record.__dict__ and record not in session.deleted:
                sync(session, record, record.__dict__.pop("_pending_description"))


class ApplicantSkill(_Timestamps, Base):
    __tablename__ = "applicant_skills"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    profile_id: Mapped[int] = _profile_fk()
    name: Mapped[str] = mapped_column(String(100))
    category: Mapped[str] = mapped_column(String(100))
    proficiency: Mapped[str | None] = mapped_column(String(20))
    years_experience: Mapped[int | None] = mapped_column(Integer)

    __table_args__ = (
        CheckConstraint(f"proficiency IS NULL OR proficiency IN {PROFICIENCY_LEVELS}", name="ck_applicant_skills_proficiency"),
        CheckConstraint("years_experience IS NULL OR years_experience BETWEEN 0 AND 70", name="ck_applicant_skills_years"),
        # Case-insensitive: "python" and "Python" are the same skill.
        Index("uq_applicant_skills_name", "profile_id", text("lower(name)"), unique=True),
    )


class ApplicantProfileImport(Base):
    """One confirmed resume import, keyed by the client's idempotency key so a retried request (e.g. after a network
    timeout) returns the first result instead of importing twice. Holds counts and field names only, no resume
    content or personal values."""

    __tablename__ = "applicant_profile_imports"

    key: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64))  # sha256 of the request, so a reused key can't apply other changes
    summary: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ApplicationApplicantInfo(Base):
    """Application-specific copy of the Applicant Profile (Stage 2B), one per application, created with the draft.
    `snapshot` follows schemas.ApplicantSnapshot (schema_version 2; stored version-1 snapshots have no projects).
    Independent of the master profile: editing one never changes the other. `version` increases on every save
    (optimistic concurrency)."""

    __tablename__ = "application_applicant_info"

    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"), primary_key=True)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB)
    version: Mapped[int] = mapped_column(Integer, default=1)
    copied_from_profile_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # master's updated_at then
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    __table_args__ = (CheckConstraint("version >= 1", name="ck_application_applicant_info_version"),)


# --- Document library (Stage 2C) ---
# File bytes live in document_files (content-addressed by SHA-256, immutable, never listed); documents and
# document_versions are the listable metadata. A document is either a library document (application_id NULL; at most
# one master per kind) or belongs to one application. Applications select an exact, immutable version per kind.
# Invariants (enforced by constraints and the triggers in migration 0017):
# - a selection's document has the selection's kind (composite foreign key);
# - an application may select only library documents or its own documents;
# - a document never moves to a different application (it can only be detached to the library);
# - a version's document, number, file, source and creation time never change;
# - a selected version, its document, and stored bytes still in use can't be deleted;
# - an application that still owns documents can't be deleted (the deletion service must delete or detach them first).

DOCUMENT_KINDS = ("resume", "cover_letter")
DOCUMENT_MEDIA_TYPES = ("application/pdf", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
VERSION_SOURCES = ("upload", "copied", "generated")  # "generated" is reserved for AI drafts (Stage 2D)


class DocumentFile(Base):
    __tablename__ = "document_files"

    sha256: Mapped[str] = mapped_column(String(64), primary_key=True)
    content: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)  # loaded only when asked for (document_storage.read)
    size_bytes: Mapped[int] = mapped_column(Integer)
    media_type: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        CheckConstraint("sha256 = encode(sha256(content), 'hex')", name="ck_document_files_sha256"),
        CheckConstraint("size_bytes > 0 AND size_bytes = octet_length(content)", name="ck_document_files_size"),
        CheckConstraint(f"media_type IN {DOCUMENT_MEDIA_TYPES}", name="ck_document_files_media_type"),
    )


class Document(Base):
    __tablename__ = "documents"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    kind: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(200))
    # RESTRICT: deleting an application never removes or silently moves its documents; the caller decides.
    application_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("applications.id", ondelete="RESTRICT"))
    is_master: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        CheckConstraint(f"kind IN {DOCUMENT_KINDS}", name="ck_documents_kind"),
        CheckConstraint("length(btrim(title)) > 0", name="ck_documents_title"),
        CheckConstraint("NOT is_master OR application_id IS NULL", name="ck_documents_master_in_library"),
        UniqueConstraint("id", "kind", name="uq_documents_id_kind"),  # target of the selections' kind check
        Index("uq_documents_one_master_per_kind", "kind", unique=True, postgresql_where=text("is_master")),
        Index("ix_documents_application_id", "application_id"),
    )


class DocumentVersion(Base):
    __tablename__ = "document_versions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    version_no: Mapped[int] = mapped_column(Integer)
    file_sha256: Mapped[str] = mapped_column(ForeignKey("document_files.sha256", ondelete="RESTRICT"))
    original_filename: Mapped[str | None] = mapped_column(String(255))  # display only, never a path
    page_count: Mapped[int | None] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(String(20))
    copied_from_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("document_versions.id", ondelete="SET NULL"))
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        CheckConstraint("version_no >= 1", name="ck_document_versions_number"),
        CheckConstraint(f"source IN {VERSION_SOURCES}", name="ck_document_versions_source"),
        CheckConstraint("page_count IS NULL OR page_count >= 1", name="ck_document_versions_pages"),
        UniqueConstraint("document_id", "version_no", name="uq_document_versions_number"),
        UniqueConstraint("id", "document_id", name="uq_document_versions_id_document"),  # target of the selections' FK
        Index("ix_document_versions_file", "file_sha256"),
    )


class ApplicationDocumentSelection(Base):
    """The exact version an application will use, per kind."""

    __tablename__ = "application_document_selections"

    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"), primary_key=True)
    kind: Mapped[str] = mapped_column(String(20), primary_key=True)
    document_id: Mapped[uuid.UUID] = mapped_column()
    version_id: Mapped[uuid.UUID] = mapped_column()
    selected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        # The version belongs to the document, and the document has the selection's kind. RESTRICT: selected versions
        # and their documents can't be deleted.
        ForeignKeyConstraint(["version_id", "document_id"], ["document_versions.id", "document_versions.document_id"],
                             name="fk_selection_version", ondelete="RESTRICT"),
        ForeignKeyConstraint(["document_id", "kind"], ["documents.id", "documents.kind"],
                             name="fk_selection_document_kind", ondelete="RESTRICT"),
        Index("ix_application_document_selections_version", "version_id"),
    )


class ApplicationSubmittedDocument(Base):
    """The exact version the applicant confirms was sent with a submitted application, per kind (Phase 5). Both ids NULL
    = confirmed that none of this kind was sent; no row = not confirmed. Written only by the applicant's confirmation
    (at Mark as applied or later); never moved by newer versions, masters or résumé revisions. Same integrity rules as
    selections (owner trigger in migration 0043)."""

    __tablename__ = "application_submitted_documents"

    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"), primary_key=True)
    kind: Mapped[str] = mapped_column(String(20), primary_key=True)
    document_id: Mapped[uuid.UUID | None] = mapped_column()
    version_id: Mapped[uuid.UUID | None] = mapped_column()
    recorded: Mapped[str] = mapped_column(String(20))  # 'at_submission' | 'later'
    confirmed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        ForeignKeyConstraint(["version_id", "document_id"], ["document_versions.id", "document_versions.document_id"],
                             name="fk_submitted_version", ondelete="RESTRICT"),
        ForeignKeyConstraint(["document_id", "kind"], ["documents.id", "documents.kind"],
                             name="fk_submitted_document_kind", ondelete="RESTRICT"),
        CheckConstraint("kind IN ('resume', 'cover_letter')", name="ck_submitted_documents_kind"),
        CheckConstraint("recorded IN ('at_submission', 'later')", name="ck_submitted_documents_recorded"),
        CheckConstraint("(document_id IS NULL) = (version_id IS NULL)", name="ck_submitted_documents_both"),
        Index("ix_application_submitted_documents_version", "version_id"),
    )


DRAFT_KINDS = ("resume", "cover_letter")
DRAFT_STATUSES = ("generating", "ready", "failed", "discarded")


class DocumentDraft(Base):
    """An AI-generated document draft for one application (Stage 2D.2B). `generated` is the model's validated output,
    written once and never changed; `content` is the user's editable copy; `report` the checks of `content`.
    `evidence` is exactly what the draft was generated and is checked against (no contact details). Model, tokens and
    cost live on the agent_runs row (`run_id`). Identity, evidence and `generated` are immutable (trigger); nothing
    returns to generating, failed can only become discarded, discarded is final. One generating draft per application
    and kind. Every résumé query filters kind = 'resume' (a cover letter is never a résumé revision or the current
    résumé); cover letters are `services/cover_letters`."""

    __tablename__ = "document_drafts"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # CASCADE: drafts are working material of a Preparing application (submitted applications can't be deleted).
    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(12), default="generating")
    version: Mapped[int] = mapped_column(Integer, default=1)  # optimistic concurrency for edits
    model_id: Mapped[str] = mapped_column(String(220))  # the allowlisted model requested ("openrouter:vendor/model")
    prompt_version: Mapped[str] = mapped_column(String(40))
    idempotency_key: Mapped[uuid.UUID] = mapped_column()
    snapshot_version: Mapped[int] = mapped_column(Integer)  # 0: My Profile at generation (2D.6B); >=1: application_applicant_info.version used
    job_description_sha256: Mapped[str] = mapped_column(String(64))
    runner: Mapped[str | None] = mapped_column(String(36))  # API process running the generation (restart detection)
    run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agent_runs.id", ondelete="SET NULL"))
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONB)
    generated: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    content: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    report: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    verification: Mapped[dict[str, Any] | None] = mapped_column(JSONB)  # requested changes checked after generation
    error_type: Mapped[str | None] = mapped_column(String(40))
    error: Mapped[str | None] = mapped_column(String(500))  # a safe, user-facing message (never provider bodies)
    # A revision (resume-revise-v1): the draft it revised and the applicant's request, in their words.
    revision_of: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("document_drafts.id", ondelete="SET NULL"))
    instruction: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        CheckConstraint("kind IN ('resume', 'cover_letter')", name="ck_document_drafts_kind"),  # DRAFT_KINDS
        CheckConstraint(f"status IN {DRAFT_STATUSES}", name="ck_document_drafts_status"),
        CheckConstraint("version >= 1", name="ck_document_drafts_version"),
        CheckConstraint("status <> 'generating' OR generated IS NULL", name="ck_document_drafts_generating"),
        CheckConstraint("status <> 'ready' OR (generated IS NOT NULL AND content IS NOT NULL AND report IS NOT NULL)",
                        name="ck_document_drafts_ready"),
        CheckConstraint("status <> 'failed' OR error_type IS NOT NULL", name="ck_document_drafts_failed"),
        UniqueConstraint("idempotency_key", name="uq_document_drafts_idempotency_key"),
        Index("ix_document_drafts_application", "application_id"),
        Index("uq_document_drafts_one_generating", "application_id", "kind", unique=True,
              postgresql_where=text("status = 'generating'")),
    )


class DocumentDraftApproval(Base):
    """An explicit approval of one exact draft revision (Stage 2D.4B): a frozen, self-contained copy of what was
    approved, so a later rendering never depends on the editable draft, My Profile, the application's (still editable)
    applicant information or a model call. `content` is the approved draft content, `evidence` the facts it was checked
    against, `resume` the content placed under those records' employers/titles/dates/schools (for a cover letter draft:
    the letter as rendered, `cover_letter.assemble`: date, company, position, paragraphs), `contact` the résumé
    header fields from the application's applicant information at approval, `report` the checks re-run at approval.
    Insert-only: any UPDATE is refused (trigger). One approval per draft revision (unique), so a repeated request returns
    the same approval. Rows go only with their application/draft (CASCADE), i.e. when a Preparing draft is deleted."""

    __tablename__ = "document_draft_approvals"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"))
    draft_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("document_drafts.id", ondelete="CASCADE"))
    draft_version: Mapped[int] = mapped_column(Integer)
    model_id: Mapped[str] = mapped_column(String(220))
    prompt_version: Mapped[str] = mapped_column(String(40))
    snapshot_version: Mapped[int] = mapped_column(Integer)  # the draft's (0: generated from My Profile)
    applicant_info_version: Mapped[int] = mapped_column(Integer)  # where `contact` came from (0: My Profile at approval)
    content: Mapped[dict[str, Any]] = mapped_column(JSONB)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONB)
    resume: Mapped[dict[str, Any]] = mapped_column(JSONB)
    contact: Mapped[dict[str, Any]] = mapped_column(JSONB)
    report: Mapped[dict[str, Any]] = mapped_column(JSONB)
    warnings_acknowledged: Mapped[bool] = mapped_column(Boolean)
    approved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        CheckConstraint("draft_version >= 1", name="ck_document_draft_approvals_version"),
        UniqueConstraint("draft_id", "draft_version", name="uq_document_draft_approvals_revision"),
        Index("ix_document_draft_approvals_application", "application_id"),
    )


# The copied approval metadata is complete, or (legacy rows only) entirely absent: never partly filled.
PROVENANCE_ALL_OR_NONE = (
    "(approval_sha256 IS NULL AND fingerprint_version IS NULL AND model_id IS NULL AND prompt_version IS NULL "
    "AND approved_at IS NULL AND warnings_acknowledged IS NULL) OR (approval_sha256 IS NOT NULL AND fingerprint_version "
    "IS NOT NULL AND model_id IS NOT NULL AND prompt_version IS NOT NULL AND approved_at IS NOT NULL AND "
    "warnings_acknowledged IS NOT NULL)"
)


class RenderedDocumentVersion(Base):
    """Provenance of a document version rendered from an approval (Stage 2D.4C), one row per generated version.
    The approval, application and draft ids are copied values, not foreign keys: an approval goes with its draft when
    a Preparing application is deleted, while a document kept in the library must keep saying where it came from.
    Since 2D.4E it also copies, at rendering, the approval's content fingerprint (resume_documents.approval_fingerprint,
    `fingerprint_version`), model, prompt version, approval time and warning acknowledgement: enough to identify what
    was approved, not to reconstruct it (the approval's evidence and text go with the approval). Those columns are all
    set, or all empty only for a row rendered before 2D.4E whose approval no longer existed at migration (CHECK).
    Insert-only: UPDATE is refused, and DELETE is refused while its version exists (it goes only with its version).
    One rendering per approval, format and renderer version (unique), so a repeated request returns the existing one."""

    __tablename__ = "rendered_document_versions"

    version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("document_versions.id", ondelete="CASCADE"), primary_key=True)
    approval_id: Mapped[uuid.UUID] = mapped_column()
    application_id: Mapped[uuid.UUID] = mapped_column()
    draft_id: Mapped[uuid.UUID] = mapped_column()
    draft_version: Mapped[int] = mapped_column(Integer)
    format: Mapped[str] = mapped_column(String(10))
    renderer_version: Mapped[str] = mapped_column(String(40))
    approval_sha256: Mapped[str | None] = mapped_column(String(64))  # the approval content, not the file's bytes
    fingerprint_version: Mapped[str | None] = mapped_column(String(40))
    model_id: Mapped[str | None] = mapped_column(String(220))
    prompt_version: Mapped[str | None] = mapped_column(String(40))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    warnings_acknowledged: Mapped[bool | None] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        CheckConstraint("format IN ('pdf', 'docx')", name="ck_rendered_document_versions_format"),
        CheckConstraint(PROVENANCE_ALL_OR_NONE, name="ck_rendered_document_versions_provenance"),
        CheckConstraint("approval_sha256 ~ '^[0-9a-f]{64}$'", name="ck_rendered_document_versions_sha256"),
        UniqueConstraint("approval_id", "format", "renderer_version", name="uq_rendered_document_versions_render"),
    )


class Conversation(Base):
    """A conversation with the career assistant (Stage 2). `application_id` set = about that application (at most one
    each, deleted with it); NULL = a general career conversation (later). Messages never change professional
    knowledge by themselves."""

    __tablename__ = "conversations"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    application_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("uq_conversations_application", "application_id", unique=True,
              postgresql_where=text("application_id IS NOT NULL")),
    )


class ConversationMessage(Base):
    """One turn, in order of `created_at` (set by the application, so turns saved in one transaction stay ordered). An
    assistant turn records the model, the instructions' version and its usage-ledger run."""

    __tablename__ = "conversation_messages"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"))
    role: Mapped[str] = mapped_column(String(12))
    content: Mapped[str] = mapped_column(Text)
    model_id: Mapped[str | None] = mapped_column(String(220))
    prompt_version: Mapped[str | None] = mapped_column(String(40))
    run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agent_runs.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint("role IN ('user', 'assistant')", name="ck_conversation_messages_role"),
        CheckConstraint("char_length(btrim(content)) BETWEEN 1 AND 100000", name="ck_conversation_messages_content"),
        CheckConstraint("role = 'user' OR (model_id IS NOT NULL AND prompt_version IS NOT NULL)",
                        name="ck_conversation_messages_assistant"),
        Index("ix_conversation_messages_conversation", "conversation_id", "created_at"),
    )


class CoverLetter(Base):
    """An application's cover letter work (no row = none yet). `draft_id` = the current cover letter (a ready
    document_drafts row of kind cover_letter; Restore points it at an earlier revision). `requests` = cover letter
    changes from the conversation, oldest first, waiting for the applicant's Update cover letter: removed only when a
    letter including them is written. Writing happens only on the applicant's explicit action (never with a résumé)."""

    __tablename__ = "cover_letters"

    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"), primary_key=True)
    draft_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("document_drafts.id", ondelete="SET NULL"))
    requests: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


PREPARATION_STATUSES = ("queued", "preparing", "needs_attention", "ready_to_generate", "ready", "failed")
PREPARATION_TASKS = ("prepare", "generate", "revise")


MAX_OPERATION_CALLS = 4  # Phase 5: provider requests of one preparation operation, at most (also a DB CHECK)


class ResumePreparation(Base):
    """The AI's résumé work for one application (no row = not started). `task` is what the worker does when the row is
    queued: prepare or generate (written at once; Phase 3 removed the questions step), or revise the current
    draft with `instruction`. `draft_id` = the current résumé (restoring an earlier revision points here). Separate from
    the application's own status; never submits anything."""

    __tablename__ = "resume_preparations"

    application_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"), primary_key=True)
    status: Mapped[str] = mapped_column(String(20))
    task: Mapped[str] = mapped_column(String(12))
    instruction: Mapped[str | None] = mapped_column(Text)  # the requests being worked on, for display
    # Change requests waiting for a revision, oldest first: removed only when a revision including them succeeds.
    requests: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    model_id: Mapped[str] = mapped_column(String(220))
    draft_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("document_drafts.id", ondelete="SET NULL"))
    questions_asked: Mapped[bool] = mapped_column(Boolean, default=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    # Phase 5: outbound model requests consumed by the current operation (reserved before each one; never reset by a
    # retry, lease expiry or restart, only by a new operation the applicant starts) and its persisted progress.
    provider_calls: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    operation: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    error: Mapped[str | None] = mapped_column(String(500))  # safe, user-facing
    runner: Mapped[str | None] = mapped_column(String(36))
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        CheckConstraint(f"status IN {PREPARATION_STATUSES}", name="ck_resume_preparations_status"),
        CheckConstraint(f"task IN {PREPARATION_TASKS}", name="ck_resume_preparations_task"),
        CheckConstraint("task <> 'revise' OR instruction IS NOT NULL", name="ck_resume_preparations_instruction"),
        CheckConstraint(f"provider_calls BETWEEN 0 AND {MAX_OPERATION_CALLS}", name="ck_resume_preparations_provider_calls"),
        Index("ix_resume_preparations_queue", "status", "updated_at"),
    )


PROPOSAL_STATUSES = ("pending", "accepted", "dismissed", "undone")


class ProfileProposal(Base):
    """Something the applicant said in a conversation that would change their professional knowledge: an addition or a
    correction of a statement. Validated by deterministic checks; `auto` = accepted without asking (clear, additive,
    their own words, no duplicate or conflict); otherwise pending with `reason` until confirmed or dismissed. Accepted
    ones point to the statement they created (which outlives the conversation)."""

    __tablename__ = "profile_proposals"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    conversation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"))
    message_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("conversation_messages.id", ondelete="CASCADE"))
    action: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(12))
    auto: Mapped[bool] = mapped_column(Boolean, default=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    reason: Mapped[str | None] = mapped_column(String(300))
    statement_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("profile_statements.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        CheckConstraint("action IN ('add', 'correct', 'project')", name="ck_profile_proposals_action"),
        CheckConstraint(f"status IN {PROPOSAL_STATUSES}", name="ck_profile_proposals_status"),
        Index("ix_profile_proposals_conversation", "conversation_id"),
    )


GMAIL_RELEVANCE = ("recruiting_system", "job_board", "employer", "content", "known_correspondent", "thread")
GMAIL_SKIPPED = ("unrelated", "digest", "trash", "draft", "chat", "too_old", "self")
# Phase 3 (services/gmail_tracking): message categories (reply / follow_up for the applicant's own messages, follow_up
# or uncertain for an incoming message nothing recognisable was found in) and conversation states
GMAIL_CATEGORIES = ("offer", "interview", "assessment", "request", "rejection", "confirmation", "outreach", "follow_up",
                    "reply", "uncertain")
GMAIL_MANUAL_CATEGORIES = tuple(c for c in GMAIL_CATEGORIES if c != "reply")  # "reply" = the applicant's own
GMAIL_DECISIONS = ("needs_action", "reply_sent", "waiting_for_employer", "informational", "handled", "dismissed")
GMAIL_STATES = ("needs_action", "reply_sent", "waiting_for_employer", "upcoming", "informational", "uncertain", "handled",
                "dismissed")


class GmailSyncState(Base):
    """The Gmail sync (one row, id = 1, created on demand: a database restored without Gmail data starts over). Written
    only with this row locked; a worker writes only while `generation` and its lease are unchanged (services/gmail_sync).
    `last_success_at` = when the last complete sync started (everything before it is covered); `scan` = a time scan in
    progress ({after, page_token, history_id, started_at, reason}); `warning` = a downtime gap the 30-day limit left."""

    __tablename__ = "gmail_sync_state"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, default=1)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    generation: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    account_hash: Mapped[str | None] = mapped_column(Text)
    history_id: Mapped[str | None] = mapped_column(Text)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_owner: Mapped[str | None] = mapped_column(Text)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    scan: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    progress: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    failures: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    warning: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        CheckConstraint("id = 1", name="ck_gmail_sync_state_single_row"),
        CheckConstraint("(lease_owner IS NULL) = (lease_until IS NULL)", name="ck_gmail_sync_state_lease"),
    )


class GmailThread(Base):
    """A Gmail conversation with at least one stored message."""

    __tablename__ = "gmail_threads"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    gmail_thread_id: Mapped[str] = mapped_column(Text, unique=True)
    first_message_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_message_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    message_count: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    # computed from the messages (gmail_tracking.track); decision/decided_at only by the applicant
    category: Mapped[str | None] = mapped_column(Text)
    action_state: Mapped[str | None] = mapped_column(Text)
    deadline_on: Mapped[date | None] = mapped_column(Date)
    deadline_relative: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    interview_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    interview_on: Mapped[date | None] = mapped_column(Date)
    action_message_id: Mapped[uuid.UUID | None] = mapped_column()  # the open request (its deadline wording)
    event_message_id: Mapped[uuid.UUID | None] = mapped_column()  # the confirmed interview (its wording)
    decision: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # hidden from the Dashboard by the applicant: the latest message they had seen (a newer incoming one shows it again)
    hidden_through: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # a newer conversation asks for the same task; a completion confirmation that may concern this one (gmail_tasks)
    repeated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("gmail_threads.id", name="fk_gmail_threads_repeated_by", ondelete="SET NULL"))
    completion_hint_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("ix_gmail_threads_repeated_by", "repeated_by"),
        Index("ix_gmail_threads_last_message_at", "last_message_at"),
        Index("ix_gmail_threads_action_state", "action_state"),
        CheckConstraint(f"category IS NULL OR category IN {GMAIL_CATEGORIES}", name="ck_gmail_threads_category"),
        CheckConstraint(f"action_state IS NULL OR action_state IN {GMAIL_STATES}", name="ck_gmail_threads_action_state"),
        CheckConstraint(f"decision IS NULL OR decision IN {GMAIL_DECISIONS}", name="ck_gmail_threads_decision"),
        CheckConstraint("(decision IS NULL) = (decided_at IS NULL)", name="ck_gmail_threads_decided"),
    )


class GmailMessage(Base):
    """One stored employment-related message (stored once: Gmail id unique). `content` = sealed JSON, minimized once
    classified (from, to, cc, subject, a 500-character excerpt of the new text, the verbatim deadline and interview
    wording; rows not yet classified, rule_version NULL, still hold the Phase 2 body); `party_hashes` = keyed hashes of
    the other side's addresses (sender of an incoming message, recipients of a sent one), for equality lookups only.
    The classification columns are readable (gmail_tracking.classify)."""

    __tablename__ = "gmail_messages"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    gmail_id: Mapped[str] = mapped_column(Text, unique=True)
    thread_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("gmail_threads.id", ondelete="CASCADE"))
    internal_date: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    direction: Mapped[str] = mapped_column(Text)
    in_spam: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    relevance: Mapped[str] = mapped_column(Text)
    party_hashes: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default=text("'{}'::text[]"))
    content: Mapped[bytes] = mapped_column(LargeBinary)
    body_truncated: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    category: Mapped[str | None] = mapped_column(Text)
    action: Mapped[str | None] = mapped_column(Text)  # what it asks of the applicant: 'reply' | 'task'
    signals: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default=text("'{}'::text[]"))
    deadline_on: Mapped[date | None] = mapped_column(Date)
    deadline_relative: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    interview_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    interview_on: Mapped[date | None] = mapped_column(Date)
    rule_version: Mapped[int | None] = mapped_column(Integer)
    # the applicant's correction of a received message (kept across reclassification; NULL = the automatic one)
    manual_category: Mapped[str | None] = mapped_column(Text)
    manual_action: Mapped[str | None] = mapped_column(Text)
    # keyed hashes of the stated posting ids ("id:") and the subject ("subject:"), and the assessment's "kind:" (gmail_tasks)
    task_keys: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default=text("'{}'::text[]"))
    message_ref: Mapped[str | None] = mapped_column(Text)  # keyed hash of its Message-ID
    reply_ref: Mapped[str | None] = mapped_column(Text)  # keyed hash of the Message-ID it answers
    completed_by: Mapped[uuid.UUID | None] = mapped_column(  # the confirmation that this request was completed
        ForeignKey("gmail_messages.id", name="fk_gmail_messages_completed_by", ondelete="SET NULL"))
    stored_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        CheckConstraint("direction IN ('incoming', 'outgoing')", name="ck_gmail_messages_direction"),
        CheckConstraint(f"relevance IN {GMAIL_RELEVANCE}", name="ck_gmail_messages_relevance"),
        CheckConstraint(f"category IS NULL OR category IN {GMAIL_CATEGORIES}", name="ck_gmail_messages_category"),
        CheckConstraint("action IS NULL OR action IN ('reply', 'task')", name="ck_gmail_messages_action"),
        CheckConstraint(f"manual_category IS NULL OR manual_category IN {GMAIL_MANUAL_CATEGORIES}",
                        name="ck_gmail_messages_manual_category"),
        CheckConstraint("manual_action IS NULL OR (manual_action IN ('reply', 'task') AND manual_category IS NOT NULL)",
                        name="ck_gmail_messages_manual_action"),
        Index("ix_gmail_messages_thread", "thread_id"),
        Index("ix_gmail_messages_message_ref", "message_ref"),
        Index("ix_gmail_messages_reply_ref", "reply_ref"),
        Index("ix_gmail_messages_completed_by", "completed_by"),
        Index("ix_gmail_messages_internal_date", "internal_date"),
        Index("ix_gmail_messages_party_hashes", "party_hashes", postgresql_using="gin"),
    )


class GmailThreadLink(Base):
    """A conversation's link to a saved job (its application, if any, follows from the job) or a discovered posting
    (job_id is filled in once that posting is saved). linked: at most one per conversation; suggested: automatic only;
    rejected: the applicant's "not this one" (never suggested or linked again automatically). `evidence` holds rule
    codes only (url, requisition, employer, title, correspondent), never email content (gmail_matching)."""

    __tablename__ = "gmail_thread_links"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    thread_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("gmail_threads.id", ondelete="CASCADE"))
    job_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"))
    discovered_job_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("discovered_jobs.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = mapped_column(Text)
    evidence: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default=text("'{}'::text[]"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        CheckConstraint("job_id IS NOT NULL OR discovered_job_id IS NOT NULL", name="ck_gmail_thread_links_target"),
        CheckConstraint("status IN ('linked', 'suggested', 'rejected')", name="ck_gmail_thread_links_status"),
        CheckConstraint("source IN ('auto', 'manual')", name="ck_gmail_thread_links_source"),
        CheckConstraint("status <> 'suggested' OR source = 'auto'", name="ck_gmail_thread_links_suggested_auto"),
        CheckConstraint("status <> 'rejected' OR source = 'manual'", name="ck_gmail_thread_links_rejected_manual"),
        Index("uq_gmail_thread_links_linked", "thread_id", unique=True, postgresql_where=text("status = 'linked'")),
        Index("uq_gmail_thread_links_job", "thread_id", "job_id", unique=True,
              postgresql_where=text("job_id IS NOT NULL")),
        Index("uq_gmail_thread_links_discovered", "thread_id", "discovered_job_id", unique=True,
              postgresql_where=text("job_id IS NULL")),
        Index("ix_gmail_thread_links_job_id", "job_id"),
    )


class GmailSkipped(Base):
    """A Gmail id examined and not kept (no content), so a replayed sync doesn't fetch it again. Purged after 35 days."""

    __tablename__ = "gmail_skipped"

    gmail_id: Mapped[str] = mapped_column(Text, primary_key=True)
    reason: Mapped[str] = mapped_column(Text)
    skipped_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (CheckConstraint(f"reason IN {GMAIL_SKIPPED}", name="ck_gmail_skipped_reason"),
                      Index("ix_gmail_skipped_skipped_at", "skipped_at"))
