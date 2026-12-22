"""Pydantic request/response schemas."""

import re
import uuid
from decimal import Decimal
from datetime import date, datetime, timedelta, timezone
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, HttpUrl, StringConstraints, computed_field, create_model, model_validator

from app.models import ApplicationStatus
from app.services.discovery_filters import DEFAULT_GEOGRAPHIES, GEOGRAPHIES, ROLE_FAMILY_KEYS, SENIORITY_LEVELS
from app.services.job_sources import BOARD_TOKEN_PATTERN, PROVIDERS, board_page_url

RequiredStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
OptionalStr = Annotated[str, StringConstraints(strip_whitespace=True)]


def _empty_to_none(value: str | None) -> str | None:
    return value or None


class JobCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    company: Annotated[RequiredStr, Field(max_length=200)]
    title: Annotated[RequiredStr, Field(max_length=300)]
    location: Annotated[OptionalStr | None, Field(max_length=200), AfterValidator(_empty_to_none)] = None
    posting_url: Annotated[HttpUrl | None, Field(max_length=2048)] = None
    description: Annotated[OptionalStr | None, AfterValidator(_empty_to_none)] = None
    notes: Annotated[OptionalStr | None, AfterValidator(_empty_to_none)] = None


class JobRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    company: str
    title: str
    location: str | None
    posting_url: str | None
    description: str | None
    notes: str | None
    unsaved_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


def _not_future(value: date) -> date:
    # One day of slack so a user ahead of UTC can still enter "today" in their time zone.
    if value > datetime.now(timezone.utc).date() + timedelta(days=1):
        raise ValueError("applied_date cannot be in the future")
    return value


AppliedDate = Annotated[date, AfterValidator(_not_future)]


def _submitted(value: ApplicationStatus) -> ApplicationStatus:
    # Drafts are only created by POST /api/jobs/{id}/application-draft; a submission can never be "preparing".
    if value == ApplicationStatus.PREPARING:
        raise ValueError("'preparing' is a draft status; start a draft from Saved Jobs instead")
    return value


SubmittedStatus = Annotated[ApplicationStatus, AfterValidator(_submitted)]
Notes = Annotated[OptionalStr | None, AfterValidator(_empty_to_none)]


class ApplicationCreate(BaseModel):
    """Recording an application requires explicit confirmation that it was actually submitted."""

    model_config = ConfigDict(extra="forbid")

    job_id: uuid.UUID
    submission_confirmed: Literal[True]
    status: SubmittedStatus = ApplicationStatus.APPLIED
    applied_date: AppliedDate
    follow_up_date: date | None = None
    notes: Notes = None
    # What was sent, as the applicant confirms it: kind -> exact document version (null = none of that kind was sent).
    # A kind left out stays unconfirmed. Recorded in the same transaction as the submission.
    documents: dict[Literal["resume", "cover_letter"], uuid.UUID | None] | None = None


class ApplicationUpdate(BaseModel):
    """Partial update. Omitted fields are unchanged; job_id cannot change."""

    model_config = ConfigDict(extra="forbid")

    # Defaults are not validated, so omitting these is fine but an explicit null is rejected.
    status: SubmittedStatus = None  # type: ignore[assignment]
    applied_date: AppliedDate = None  # type: ignore[assignment]
    follow_up_date: date | None = None
    notes: Notes = None


class ApplicationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    job_id: uuid.UUID
    status: ApplicationStatus
    applied_date: date | None  # None only while preparing (a draft is not a submission)
    preparation_started_at: datetime | None = None
    follow_up_date: date | None
    notes: str | None
    created_at: datetime
    updated_at: datetime
    job: JobRead


# --- AI matching (Phase 4A) ---

MAX_RESUME_CHARS = 50_000
MAX_JOB_DESCRIPTION_CHARS = 30_000


class ProfileUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    resume_text: Annotated[RequiredStr, Field(max_length=MAX_RESUME_CHARS)]


class ProfileRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    resume_text: str
    created_at: datetime
    updated_at: datetime


OverallMatch = Literal["strong", "moderate", "weak", "insufficient_information"]
QualificationCategory = Literal[
    "required_skill", "preferred_skill", "experience", "experience_level",
    "education", "certification", "project", "other",
]
ShortText = Annotated[RequiredStr, Field(max_length=500)]


class Qualification(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requirement: ShortText
    category: QualificationCategory
    evidence: Annotated[list[ShortText], Field(max_length=5)] = Field(
        default_factory=list, description="Verbatim quotes copied from the resume. Never paraphrase."
    )
    note: Annotated[OptionalStr, Field(max_length=1000)] = ""


class Assessment(BaseModel):
    """The stored body of assessments made before job-match-v4 (history; read only, never reinterpreted)."""

    model_config = ConfigDict(extra="forbid")

    overall_match: OverallMatch
    recommendation: Annotated[RequiredStr, Field(max_length=3000)] = Field(
        description="Explanation of the overall recommendation."
    )
    supported: Annotated[list[Qualification], Field(max_length=30)] = Field(
        description="Requirements clearly supported by resume evidence (evidence required)."
    )
    partial: Annotated[list[Qualification], Field(max_length=30)] = Field(
        description="Requirements only partly supported (evidence required)."
    )
    missing: Annotated[list[Qualification], Field(max_length=30)] = Field(
        description="Requirements missing from or not verifiable in the resume."
    )
    uncertainties: Annotated[list[Annotated[RequiredStr, Field(max_length=1000)]], Field(max_length=15)] = Field(
        default_factory=list, description="Insufficient or ambiguous information."
    )


# Stage 2D.9E: experience-fit classification (job-match-v4). The order is the ranking order; "insufficient_information"
# is not a rank: the posting or the evidence can't support a judgement, which is not a poor match.
Classification = Literal["strong_match", "good_match", "stretch", "unlikely", "insufficient_information"]
CLASSIFICATION_RANK = ("strong_match", "good_match", "stretch", "unlikely")


class FitAssessment(BaseModel):
    """Arguments of the save_match_assessment tool since job-match-v4, and the stored assessment body."""

    model_config = ConfigDict(extra="forbid")

    classification: Classification = Field(description=(
        "strong_match: documented experience directly supports nearly all essential requirements, including the core "
        "technical responsibilities (minor preferred items may be missing). good_match: most core requirements met, "
        "some only partly shown. stretch: transferable experience and a reasonable foundation, but one or more "
        "substantial requirements not shown. unlikely: several important or essential qualifications not shown; "
        "substantially outside the documented background. insufficient_information: the posting or the profile "
        "can't support a reliable evaluation (not a synonym for unlikely)."))
    recommendation: Annotated[RequiredStr, Field(max_length=1500)] = Field(
        description="Concise explanation of the classification: the strongest relevant experience and the most "
                    "significant gaps.")
    strongest_evidence: Annotated[list[ShortText], Field(max_length=3)] = Field(
        default_factory=list, description="Up to 3 verbatim quotes from the profile: the most relevant experience "
                                          "for this job. Required unless unlikely or insufficient_information.")
    supported: Annotated[list[Qualification], Field(max_length=30)] = Field(
        description="Requirements clearly supported by profile evidence (evidence required).")
    partial: Annotated[list[Qualification], Field(max_length=30)] = Field(
        description="Requirements only partly supported (evidence required).")
    missing: Annotated[list[Qualification], Field(max_length=30)] = Field(
        description="Significant requirements not shown in the profile.")
    uncertainties: Annotated[list[Annotated[RequiredStr, Field(max_length=1000)]], Field(max_length=15)] = Field(
        default_factory=list, description="Insufficient or ambiguous information.")


class MatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: uuid.UUID
    job_description: Annotated[RequiredStr, Field(max_length=MAX_JOB_DESCRIPTION_CHARS)]
    # Re-run the agent even if an assessment for identical inputs exists.
    force: bool = False


class AgentRunRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: str
    status: str
    provider: str
    model: str
    steps: int
    tool_calls: list[dict]
    error_type: str | None
    error: str | None
    input_tokens: int | None
    output_tokens: int | None
    started_at: datetime
    finished_at: datetime | None


class JobMatchRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    job_id: uuid.UUID | None  # a saved job (AI Matching page) ...
    discovered_job_id: uuid.UUID | None = None  # ... or a discovered job (automatic matching, Stage 2D.9B)
    overall_match: OverallMatch | None  # before job-match-v4
    classification: Classification | None = None  # job-match-v4 and later
    assessment: FitAssessment | Assessment
    job_description: str
    created_at: datetime
    job: JobRead | None
    posting: dict[str, Any] | None = None  # a discovered job's company/title/location as assessed
    run: AgentRunRead
    reused: bool = False
    # Stage 2D.8C (computed on read, never stored): "historical" = made from the old pasted profile; "stale" = My
    # Profile, the job, the model or the instructions changed since; "current" otherwise.
    profile_source: Literal["my_profile"] | None = None
    freshness: Literal["current", "stale", "historical"] = "historical"
    stale_reasons: list[str] = Field(default_factory=list)
    evidence_sources: list[dict[str, Any]] = Field(default_factory=list)  # where each quote is in the profile it saw
    profile_fingerprint: str | None = None  # the My Profile evidence revision it used
    prompt_version: str | None = None


class MatchingProfileSummary(BaseModel):
    """What AI matching will read from My Profile now (counts only; the content is My Profile itself)."""

    experience: int
    projects: int
    statements: int
    skills: int
    education: int
    detailed_entries: int
    empty: bool


class EnqueueResult(BaseModel):
    """What one matching action queued (Stage 2D.9B). eligible = visible postings considered."""

    eligible: int
    queued: int
    already_queued: int
    current: int
    insufficient: int
    deferred: int  # over MATCHING_MAX_ENQUEUE: queued by the next action


class MatchingQueueStatus(BaseModel):
    """Counts from actual tasks and assessments of the postings visible in Job Discovery; nothing estimated."""

    eligible: int
    by_state: dict[str, int]  # not_evaluated, queued, running, current, stale, failed, insufficient
    by_result: dict[str, int]  # current assessments by result
    retry_scheduled: int
    failures: dict[str, int]  # failed tasks by error category
    paused: bool
    provider_unavailable_until: datetime | None
    provider_error_type: str | None
    idle_reason: str | None  # not_local | paused | provider_unavailable | daily_limit
    runs_today: int
    max_runs_per_day: int
    concurrency: int
    local_problem: str | None
    provider: str | None = None
    model: str | None = None


class AIStatus(BaseModel):
    configured: bool
    provider: str | None
    model: str | None
    max_steps: int
    max_runs_per_day: int


# --- Job discovery (Phase 4B) ---

Provider = Literal["greenhouse", "lever", "lever_eu", "ashby", "smartrecruiters", "workable"]
BoardProvider = Literal["greenhouse", "lever", "lever_eu", "ashby", "smartrecruiters", "workable", "workday"]  # workday: recorded, not imported
JobProvider = Literal["greenhouse", "lever", "lever_eu", "ashby", "smartrecruiters", "workable", "himalayas", "jsearch"]
BoardToken = Annotated[str, StringConstraints(strip_whitespace=True, pattern=BOARD_TOKEN_PATTERN)]
Keyword = Annotated[RequiredStr, Field(max_length=100)]
Keywords = Annotated[list[Keyword], Field(max_length=50)]
FilterResult = Literal["match", "unknown", "rejected"]
ReviewStatus = Literal["new", "saved", "skipped", "later"]


class JobSourceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: Provider
    company_name: Annotated[RequiredStr, Field(max_length=200)]
    board_token: BoardToken
    enabled: bool = True
    company_id: uuid.UUID | None = None


class JobSourceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Omitted = unchanged; explicit null is rejected (defaults are not validated).
    company_name: Annotated[RequiredStr, Field(max_length=200)] = None  # type: ignore[assignment]
    enabled: bool = None  # type: ignore[assignment]


class JobSourceRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    provider: BoardProvider
    company_name: str
    board_token: str
    ats_host: str | None = None
    career_site: str | None = None
    enabled: bool
    last_success_at: datetime | None
    last_error: str | None
    last_error_at: datetime | None
    created_at: datetime
    updated_at: datetime
    company_id: uuid.UUID | None
    # verified = the official API answered; needs_review = it answered but employer ownership isn't proven.
    verification_status: Literal["unverified", "verified", "needs_review", "failed"]
    verification_evidence: str | None
    verified_at: datetime | None
    last_checked_at: datetime | None
    ownership_verified_at: datetime | None = None
    ownership_evidence: str | None = None
    provider_name: str | None = None  # employer name the ATS reports for this board, when it does
    board_role: Literal["general", "talent_pool"] | None = None  # from evidence only; None = unknown
    # Sync: last_success_at = last successful sync, last_checked_at = last attempt, next_sync_at = when it's due.
    next_sync_at: datetime | None = None
    sync_failures: int = 0
    # Filled by the company services: queued | syncing | failed | ok | never | not_imported; active postings it lists.
    sync_status: str | None = None
    active_jobs: int = 0

    @computed_field  # type: ignore[prop-decorator]
    @property
    def region(self) -> str:
        return "EU" if self.provider == "lever_eu" else "Global"

    @computed_field  # type: ignore[prop-decorator]
    @property
    def board_url(self) -> str:
        if self.provider == "workday":
            return f"https://{self.ats_host}/{self.career_site}"
        return board_page_url(self.provider, self.board_token)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def ingestion_supported(self) -> bool:
        """Separate from ownership: whether CareerOps can import this board's jobs (no Workday adapter yet)."""
        return self.provider in PROVIDERS


class DiscoveryFilters(BaseModel):
    """Empty lists / null mean "no preference" for that criterion."""

    model_config = ConfigDict(extra="forbid")

    # Defaults cover every role family and the local + remote geographies so discovery works before any setup.
    role_families: list[Literal[ROLE_FAMILY_KEYS]] = Field(default_factory=lambda: list(ROLE_FAMILY_KEYS))  # type: ignore[valid-type]
    geographies: list[Literal[GEOGRAPHIES]] = Field(default_factory=lambda: list(DEFAULT_GEOGRAPHIES))  # type: ignore[valid-type]
    title_keywords: Keywords = Field(default_factory=list, description="Extra title words that count as a match")
    excluded_keywords: Keywords = Field(default_factory=list, description="Reject if the title contains any")
    locations: Keywords = Field(default_factory=list, description="Location must contain one (remote jobs exempt if remote is accepted)")
    workplace_types: list[Literal["remote", "hybrid", "onsite"]] = Field(default_factory=list)
    seniority: list[Literal[SENIORITY_LEVELS]] = Field(default_factory=list)  # type: ignore[valid-type]
    min_salary: Annotated[int, Field(ge=0, le=10_000_000)] | None = None
    salary_currency: Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")] = "USD"


class CompanyBrief(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    watchlist: bool
    verification_status: str
    website: str | None = None  # filled only when the company's identity is verified


class PostingLink(BaseModel):
    url: str
    kind: Literal["employer", "aggregator"]  # employer = the employer's own ATS posting
    via: str  # provider whose URL this is


class ExperienceMatch(BaseModel):
    """Experience fit of a discovered job (Stage 2D.9F): its posting's latest automatic assessment and queue state, never
    computed here. queued/running = waiting or in progress (the previous result, if any, is still shown); current /
    stale as in `matching.freshness`; failed = the latest attempt failed; insufficient = the posting's description is
    too short to assess; not_evaluated = nothing yet. Separate from preference fit."""

    status: Literal["not_evaluated", "queued", "running", "current", "stale", "historical", "failed", "insufficient"]
    match_id: uuid.UUID | None = None
    overall_match: str | None = None  # before job-match-v4
    classification: str | None = None  # job-match-v4
    evaluated_at: datetime | None = None
    recommendation: str | None = None
    stale_reasons: list[str] = Field(default_factory=list)
    error_type: str | None = None  # the last failed attempt's category (failed, or queued for a retry)
    retry_at: datetime | None = None  # queued: not before this time


class DiscoveredJobRead(BaseModel):
    """List item: compact (no description). Details come from GET /api/discovery/jobs/{id}."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    source_id: uuid.UUID | None
    company_id: uuid.UUID | None
    company_ref: CompanyBrief | None = Field(serialization_alias="company_info")
    ats_job_key: str | None
    requisition_id: str | None
    seniority: str | None
    provider: JobProvider
    source_posting_id: str
    company: str
    title: str
    location: str | None
    workplace_type: str | None
    employment_type: str | None
    posting_url: str | None
    # The provider's own apply-form URL (Lever/Ashby applyUrl). None when the source has none; never constructed.
    application_url: str | None = None
    salary_min: int | None
    salary_max: int | None
    salary_currency: str | None
    salary_interval: str | None
    source_updated_at: datetime | None
    posted_at: datetime | None
    first_seen_at: datetime
    last_seen_at: datetime
    filter_result: FilterResult
    filter_reasons: list[str]
    department: str | None = None
    # Career-role eligibility (Stage 1), separate from preference fit; None = not classified yet.
    location_fit: Literal["local", "remote", "relocation"] | None = None  # discovery_filters.location_fit, on read
    role_eligibility: Literal["eligible", "excluded", "unclear"] | None = None
    role_family: str | None = None
    role_reasons: list[str] = Field(default_factory=list)
    review_status: ReviewStatus
    saved_job_id: uuid.UUID | None
    unsaved_at: datetime | None
    duplicate_of_id: uuid.UUID | None
    # Filled by the service.
    technologies: list[str] = Field(default_factory=list)
    # Years of experience the posting explicitly asks for (empty = not specified). Not the AI experience match.
    experience_required: list[str] = Field(default_factory=list)
    # Up to 8 experience requirements in the employer's words, most important first (job_insights.experience_requirements).
    experience_requirements: list[str] = Field(default_factory=list)
    posting_link: PostingLink | None = None
    experience_match: ExperienceMatch = ExperienceMatch(status="not_evaluated")


class JobRequirements(BaseModel):
    sections_found: bool
    required: list[str]
    preferred: list[str]
    experience: list[str]
    technologies: list[str]


class DiscoveredJobDetail(DiscoveredJobRead):
    description: str | None
    review_history: list[dict]
    appearances: list[dict] = Field(default_factory=list)  # source history, one entry per generation
    non_vacancy_reason: str | None = None  # why it's hidden from Discovery, if it is
    closed_at: datetime | None = None  # when its employer stopped listing it (kept for history and saved jobs)
    requirements: JobRequirements | None = None


class DiscoverySummary(BaseModel):
    total: int  # distinct jobs in the active generation (a job seen through several sources counts once)
    matching: int  # jobs matching the current filters
    by_result: dict[str, int]  # preference results among the current filters, ignoring the result filter
    by_source: dict[str, int] = Field(default_factory=dict)  # provider -> distinct active jobs
    archived: int = 0  # rows kept from earlier generations (history and deduplication only)
    non_vacancies: int = 0  # active postings hidden because they aren't a specific opening (interest forms etc.)
    closed: int = 0  # postings their employer stopped listing (confirmed by 2 complete syncs); kept, hidden
    excluded_occupations: int = 0  # jobs the other filters select whose occupation is excluded (hidden unless asked for)


DiscoverySort = Literal["discovered", "posted", "salary", "title", "company", "experience"]


class ReviewUpdate(BaseModel):
    """Saving goes through POST .../save so it always creates or links a saved job."""

    model_config = ConfigDict(extra="forbid")

    review_status: Literal["new", "skipped", "later"]


class DiscoveryRunRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    status: Literal["running", "succeeded", "partial", "failed"]
    sources_checked: int
    sources_failed: int
    jobs_retrieved: int
    jobs_inserted: int
    jobs_updated: int
    duplicates: int
    requests: int
    jobs_unique: int
    jobs_matched: int
    jobs_unknown: int
    companies_created: int
    boards_verified: int
    warnings: list[str]
    sources: list[dict]
    started_at: datetime
    finished_at: datetime | None
    duration_ms: int | None
    trigger: Literal["manual", "scheduled"] = "manual"
    # Progress from the task queue (filled by the service): boards and feeds queued for this run.
    tasks_total: int = 0
    tasks_done: int = 0
    tasks_failed: int = 0
    tasks_remaining: int = 0


# --- Company registry ---

DomainStr = Annotated[str, StringConstraints(strip_whitespace=True, max_length=253)]
UrlOrNone = Annotated[HttpUrl | None, Field(max_length=2048)]
ShortOpt = Annotated[OptionalStr | None, Field(max_length=300), AfterValidator(_empty_to_none)]


class CompanyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[RequiredStr, Field(max_length=200)]
    domain: DomainStr | None = None
    website: UrlOrNone = None
    careers_url: UrlOrNone = None
    industry: ShortOpt = None
    engineering_focus: ShortOpt = None
    target_geography: ShortOpt = None
    watchlist: bool = False
    notes: Notes = None


class CompanyUpdate(BaseModel):
    """Partial update; omitted fields are unchanged. Send null to clear optional fields."""

    model_config = ConfigDict(extra="forbid")

    name: Annotated[RequiredStr, Field(max_length=200)] = None  # type: ignore[assignment]
    domain: DomainStr | None = None
    website: UrlOrNone = None
    careers_url: UrlOrNone = None
    industry: ShortOpt = None
    engineering_focus: ShortOpt = None
    target_geography: ShortOpt = None
    watchlist: bool = None  # type: ignore[assignment]
    notes: Notes = None


class CompanyRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    domain: str | None
    website: str | None
    careers_url: str | None
    industry: str | None
    engineering_focus: str | None
    target_geography: str | None
    origin: Literal["curated_seed", "manual", "discovered"]
    watchlist: bool
    verification_status: Literal["verified", "provider_reported", "unresolved"]
    notes: str | None
    first_seen_at: datetime | None
    last_seen_at: datetime | None
    created_at: datetime
    updated_at: datetime
    discovery_status: Literal[
        "not_checked", "discovering", "verified", "needs_review", "unsupported_ats", "not_found", "failed"
    ] = "not_checked"
    discovery_evidence: list[dict] = Field(default_factory=list)
    discovery_error: str | None = None
    discovery_checked_at: datetime | None = None
    website_verified_at: datetime | None = None
    unsupported_ats: str | None = None
    # Filled by the service: ATS boards and job counts.
    ats_status: Literal["verified", "unverified", "needs_review", "failed", "none"] = "none"
    boards: list[JobSourceRead] = Field(default_factory=list)
    job_count: int = 0  # distinct jobs in the active Job Discovery generation
    last_checked_at: datetime | None = None
    last_sync_at: datetime | None = None


class VerifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: Annotated[RequiredStr, Field(max_length=2048)]


class ProviderCoverage(BaseModel):
    provider: str
    kind: Literal["aggregator", "ats_boards"]
    available: bool
    detail: str


class DiscoveryCoverage(BaseModel):
    providers: list[ProviderCoverage]
    boards_total: int
    boards_verified: int
    boards_per_run: int
    warnings: list[str]


# --- Application drafts (Application Workflow, Stage 1) ---


class ApplicationDraftStart(BaseModel):
    created: bool  # False: the existing draft was returned
    preparation_url: str  # frontend route of the preparation page
    application: ApplicationRead


class ApplicationPreparation(ApplicationRead):
    """A draft (or any application) with what CareerOps knows about its job. `job` is the saved job's own record
    (captured when it was saved, so it survives posting changes); `posting` is the employer posting it was saved
    from, if any, with current details (still returned after the posting closes)."""

    posting: DiscoveredJobDetail | None = None
    experience_required: list[str] = Field(default_factory=list)


# --- Applicant profile (Application Workflow, Stage 2A) ---
# Generic, ATS-neutral field names (first_name, email, linkedin link, education[], experience[], skills[],
# work_authorized_us, requires_sponsorship, ...). Dates are year + optional month; booleans are null until answered.

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s.]+$")
# Digits with common separators, optional leading "+", optional extension. International formats allowed.
_PHONE = re.compile(r"^\+?[0-9(][0-9 ().\-/]*(?:\s*(?:x|ext\.?)\s*[0-9]{1,6})?$", re.IGNORECASE)


def _email(value: str | None) -> str | None:
    if value is not None and not _EMAIL.match(value):
        raise ValueError("Enter a valid email address")
    return value


def _phone(value: str | None) -> str | None:
    if value is None:
        return None
    main = re.split(r"(?i)\s*(?:x|ext\.?)\s*\d", value)[0]
    if not _PHONE.match(value) or not 7 <= sum(c.isdigit() for c in main) <= 15:
        raise ValueError("Enter a valid phone number (7–15 digits; +, spaces, dashes, dots and parentheses are fine)")
    return value


def _text(max_length: int) -> Any:
    return Annotated[OptionalStr | None, Field(max_length=max_length), AfterValidator(_empty_to_none)]


def _required(max_length: int) -> Any:
    return Annotated[RequiredStr, Field(max_length=max_length)]


def _str_list(max_items: int, max_length: int) -> Any:
    def clean(values: list[str]) -> list[str]:
        out: list[str] = []
        for v in (v.strip() for v in values):
            if v and v.lower() not in (o.lower() for o in out):
                out.append(v)
        return out
    return Annotated[list[Annotated[str, Field(max_length=max_length)]], Field(max_length=max_items), AfterValidator(clean)]


Year = Annotated[int, Field(ge=1900, le=2100)]
Month = Annotated[int, Field(ge=1, le=12)]
WorkplaceType = Literal["remote", "hybrid", "onsite"]


class ApplicantProfileUpdate(BaseModel):
    """Partial update of contact details and common answers: omitted fields are unchanged, null clears a field."""

    model_config = ConfigDict(extra="forbid")

    first_name: _text(100) = None
    middle_name: _text(100) = None
    last_name: _text(100) = None
    preferred_name: _text(100) = None
    email: Annotated[_text(254), AfterValidator(_email)] = None
    phone: Annotated[_text(40), AfterValidator(_phone)] = None
    street_address: _text(200) = None
    city: _text(100) = None
    region: _text(100) = None
    postal_code: _text(20) = None
    country: _text(100) = None
    work_authorized_us: bool | None = None
    requires_sponsorship: bool | None = None
    willing_to_relocate: bool | None = None
    preferred_workplace: Literal["remote", "hybrid", "onsite", "flexible"] | None = None
    preferred_employment_type: _text(40) = None
    earliest_start_date: date | None = None
    notice_period: _text(100) = None
    desired_compensation: _text(100) = None
    preferred_locations: _str_list(20, 100) = Field(default_factory=list)


def _check_dates(m: Any, open_flag: str | None = None, open_error: str = "A current position has no end date") -> Any:
    for p in ("start", "end"):
        if getattr(m, f"{p}_month") is not None and getattr(m, f"{p}_year") is None:
            raise ValueError(f"{p}_month needs {p}_year")
    if m.start_year is not None and m.end_year is not None and \
            (m.end_year, m.end_month or 12) < (m.start_year, m.start_month or 1):
        raise ValueError("The end date can't be before the start date")
    if open_flag and getattr(m, open_flag) and m.end_year is not None:
        raise ValueError(open_error)
    return m


class _Dated(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start_year: Year | None = None
    start_month: Month | None = None
    end_year: Year | None = None
    end_month: Month | None = None


class ApplicantLinkCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["linkedin", "github", "portfolio", "website", "other"]
    label: _text(100) = None
    url: Annotated[HttpUrl, Field(max_length=2048)]  # http(s) only


class ApplicantEducationCreate(_Dated):
    institution: _required(200)
    degree: _text(100) = None
    field_of_study: _text(200) = None
    currently_attending: bool = False
    location: _text(200) = None
    notes: Annotated[OptionalStr | None, Field(max_length=5000), AfterValidator(_empty_to_none)] = None

    @model_validator(mode="after")
    def check_dates(self) -> "ApplicantEducationCreate":
        return _check_dates(self)


class ApplicantExperienceCreate(_Dated):
    employer: _required(200)
    title: _required(200)
    employment_type: _text(40) = None
    is_current: bool = False
    location: _text(200) = None
    workplace_type: WorkplaceType | None = None
    description: Annotated[OptionalStr | None, Field(max_length=100_000), AfterValidator(_empty_to_none)] = None
    technologies: _str_list(50, 60) = Field(default_factory=list)

    @model_validator(mode="after")
    def check_dates(self) -> "ApplicantExperienceCreate":
        return _check_dates(self, "is_current")


def _github_repository(url: HttpUrl) -> HttpUrl:
    """A GitHub repository link: github.com/<owner>/<repository>[/...]."""
    if (url.host or "").lower() not in ("github.com", "www.github.com") or len([p for p in (url.path or "").split("/") if p]) < 2:
        raise ValueError("Enter a GitHub repository link (https://github.com/owner/repository)")
    return url


class ApplicantProjectCreate(_Dated):
    """A project (personal, academic, open-source or within a job). `technologies` are the ones used on this project
    only, so they can be attributed to it; the Skills list stays global. Dates are optional."""

    name: _required(200)
    role: _text(200) = None  # role or context: "Personal project", "Capstone, team of 4", ...
    url: Annotated[HttpUrl, Field(max_length=2048)] | None = None  # http(s) only; an unlabelled link
    repository_url: Annotated[HttpUrl, Field(max_length=2048), AfterValidator(_github_repository)] | None = None
    demo_url: Annotated[HttpUrl, Field(max_length=2048)] | None = None  # live demo, http(s) only
    is_ongoing: bool = False
    description: Annotated[OptionalStr | None, Field(max_length=100_000), AfterValidator(_empty_to_none)] = None
    technologies: _str_list(50, 60) = Field(default_factory=list)

    @model_validator(mode="after")
    def check_dates(self) -> "ApplicantProjectCreate":
        return _check_dates(self, "is_ongoing", "An ongoing project has no end date")


class ApplicantSkillCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: _required(100)
    category: _required(100)
    proficiency: Literal["beginner", "intermediate", "advanced", "expert"] | None = None  # only if the user states it
    years_experience: Annotated[int, Field(ge=0, le=70)] | None = None  # only if the user states it


def _partial(model: type[BaseModel]) -> type[BaseModel]:
    """PATCH body: the same fields, all optional. The merged record is re-validated with the full model."""
    fields: Any = {name: (Any, None) for name in model.model_fields}
    return create_model(f"{model.__name__.removesuffix('Create')}Update", __config__=ConfigDict(extra="forbid"), **fields)


ApplicantLinkUpdate = _partial(ApplicantLinkCreate)
ApplicantEducationUpdate = _partial(ApplicantEducationCreate)
ApplicantExperienceUpdate = _partial(ApplicantExperienceCreate)
ApplicantSkillUpdate = _partial(ApplicantSkillCreate)
ApplicantProjectUpdate = _partial(ApplicantProjectCreate)


class _RecordRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    created_at: datetime
    updated_at: datetime


class ApplicantLinkRead(_RecordRead):
    position: int
    kind: str
    label: str | None
    url: str


class ApplicantEducationRead(_RecordRead):
    position: int
    institution: str
    degree: str | None
    field_of_study: str | None
    start_year: int | None
    start_month: int | None
    end_year: int | None
    end_month: int | None
    currently_attending: bool
    location: str | None
    notes: str | None


class ApplicantExperienceRead(_RecordRead):
    position: int
    employer: str
    title: str
    employment_type: str | None
    start_year: int | None
    start_month: int | None
    end_year: int | None
    end_month: int | None
    is_current: bool
    location: str | None
    workplace_type: str | None
    description: str | None
    technologies: list[str]


class ApplicantProjectRead(_RecordRead):
    position: int
    name: str
    role: str | None
    url: str | None
    repository_url: str | None
    demo_url: str | None
    start_year: int | None
    start_month: int | None
    end_year: int | None
    end_month: int | None
    is_ongoing: bool
    description: str | None
    technologies: list[str]


class ApplicantSkillRead(_RecordRead):
    name: str
    category: str
    proficiency: str | None
    years_experience: int | None


class ProfileCompleteness(BaseModel):
    """Informational only; never blocks saving. Each section is complete when its core information is present."""

    sections: dict[str, bool]
    completed: int
    total: int


class ApplicantProfileRead(BaseModel):
    """The whole profile. Returned even before anything is saved (all fields empty, `updated_at` null)."""

    model_config = ConfigDict(from_attributes=True)

    first_name: str | None = None
    middle_name: str | None = None
    last_name: str | None = None
    preferred_name: str | None = None
    email: str | None = None
    phone: str | None = None
    street_address: str | None = None
    city: str | None = None
    region: str | None = None
    postal_code: str | None = None
    country: str | None = None
    work_authorized_us: bool | None = None
    requires_sponsorship: bool | None = None
    willing_to_relocate: bool | None = None
    preferred_workplace: str | None = None
    preferred_employment_type: str | None = None
    earliest_start_date: date | None = None
    notice_period: str | None = None
    desired_compensation: str | None = None
    preferred_locations: list[str] = Field(default_factory=list)
    updated_at: datetime | None = None
    links: list[ApplicantLinkRead] = Field(default_factory=list)
    education: list[ApplicantEducationRead] = Field(default_factory=list)
    experience: list[ApplicantExperienceRead] = Field(default_factory=list)
    skills: list[ApplicantSkillRead] = Field(default_factory=list)
    projects: list[ApplicantProjectRead] = Field(default_factory=list)
    completeness: ProfileCompleteness | None = None


class RecordOrder(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ids: Annotated[list[uuid.UUID], Field(max_length=500)]


# --- Resume import (Stage 2A.1). Suggestions are reviewed and edited by the user; nothing is saved until confirmed. ---

ResumeContactField = Literal["first_name", "middle_name", "last_name", "email", "phone", "city", "region", "country"]
SuggestionStatus = Literal["found", "needs_review"]  # rule-based: "found" = the rules matched cleanly; not a probability


class ResumeContactSuggestion(BaseModel):
    field: ResumeContactField
    value: str
    evidence: str  # the resume text it came from
    section: str | None
    status: SuggestionStatus
    notes: list[str]
    existing: str | None  # the saved profile value, if any
    same: bool  # the saved value already equals the suggestion


class ResumeRecordMatch(BaseModel):
    """A saved record this suggestion probably duplicates (never decided by employer or school name alone)."""

    id: uuid.UUID
    summary: str
    identical: bool  # every value in the suggestion is already in the saved record


class ResumeRecordSuggestion(BaseModel):
    key: str
    record: dict[str, Any]  # fields of the collection's Create model
    evidence: str
    section: str | None
    status: SuggestionStatus
    notes: list[str]
    match: ResumeRecordMatch | None = None


class ResumeFileInfo(BaseModel):
    kind: Literal["pdf", "docx"]
    size_bytes: int
    pages: int | None
    characters: int


class ResumeUnrecognized(BaseModel):
    section: str
    text: str


class ResumePreview(BaseModel):
    parser: str
    file: ResumeFileInfo
    text: str  # everything extracted, for reference while reviewing
    warnings: list[str]
    contact: list[ResumeContactSuggestion]
    links: list[ResumeRecordSuggestion]
    education: list[ResumeRecordSuggestion]
    experience: list[ResumeRecordSuggestion]
    skills: list[ResumeRecordSuggestion]
    unrecognized: list[ResumeUnrecognized]


class ResumeRecordImport(BaseModel):
    """Add a new record, or update one existing record of the same collection (by id). `record` is validated with the
    collection's Create model on the server; the client's copy is never trusted."""

    model_config = ConfigDict(extra="forbid")

    action: Literal["add", "update"]
    target_id: uuid.UUID | None = None
    record: dict[str, Any]

    @model_validator(mode="after")
    def check_target(self) -> "ResumeRecordImport":
        if (self.action == "update") != (self.target_id is not None):
            raise ValueError("target_id is required to update a record, and not allowed when adding one")
        return self


class ResumeImportRequest(BaseModel):
    """Only the selected changes. Common application questions (work authorization, sponsorship, relocation, salary,
    availability) can't be imported: the contact keys are limited to ResumeContactField."""

    model_config = ConfigDict(extra="forbid")

    idempotency_key: uuid.UUID
    contact: dict[ResumeContactField, str] = Field(default_factory=dict)
    links: Annotated[list[ResumeRecordImport], Field(max_length=50)] = Field(default_factory=list)
    education: Annotated[list[ResumeRecordImport], Field(max_length=50)] = Field(default_factory=list)
    experience: Annotated[list[ResumeRecordImport], Field(max_length=50)] = Field(default_factory=list)
    skills: Annotated[list[ResumeRecordImport], Field(max_length=200)] = Field(default_factory=list)


class ResumeImportSummary(BaseModel):
    contact_fields: list[str]
    added: dict[str, int]
    updated: dict[str, int]
    skipped_duplicates: dict[str, int]


class ResumeImportResult(ResumeImportSummary):
    replayed: bool  # true when this key was already imported (a retry); nothing was changed again
    profile: ApplicantProfileRead


# --- Application-specific applicant information (Stage 2B) ---
# Data contract for later document generation and ATS autofill: ApplicantSnapshot, schema_version 2 (2 added
# `projects`; a stored version-1 snapshot reads as one without projects and is written as version 2 on its next
# save). `profile` has the same fields as the Applicant Profile (null = not provided / not answered); each record
# has the profile's Create fields plus a stable `id` and `source_id` (the My Profile record it was copied from;
# null = added for this application). List order is the user's order.


class _SnapshotRecord(BaseModel):
    id: uuid.UUID = Field(default_factory=uuid.uuid4)  # assigned on save when omitted
    source_id: uuid.UUID | None = None


class SnapshotLink(ApplicantLinkCreate, _SnapshotRecord):
    pass


class SnapshotEducation(ApplicantEducationCreate, _SnapshotRecord):
    pass


class SnapshotExperience(ApplicantExperienceCreate, _SnapshotRecord):
    pass


class SnapshotSkill(ApplicantSkillCreate, _SnapshotRecord):
    pass


class SnapshotProject(ApplicantProjectCreate, _SnapshotRecord):
    pass


class ApplicantSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1, 2] = 2
    profile: ApplicantProfileUpdate = Field(default_factory=ApplicantProfileUpdate)
    links: Annotated[list[SnapshotLink], Field(max_length=50)] = Field(default_factory=list)
    education: Annotated[list[SnapshotEducation], Field(max_length=50)] = Field(default_factory=list)
    experience: Annotated[list[SnapshotExperience], Field(max_length=50)] = Field(default_factory=list)
    skills: Annotated[list[SnapshotSkill], Field(max_length=200)] = Field(default_factory=list)
    projects: Annotated[list[SnapshotProject], Field(max_length=50)] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_records(self) -> "ApplicantSnapshot":
        """The same uniqueness rules as My Profile (no values in the messages)."""
        for name in ("links", "education", "experience", "skills", "projects"):
            ids = [r.id for r in getattr(self, name)]
            if len(ids) != len(set(ids)):
                raise ValueError(f"{name}: record ids must be unique")
        urls = [str(r.url) for r in self.links]  # exact, like My Profile's unique constraint (or copying could fail)
        kinds = [r.kind for r in self.links if r.kind in ("linkedin", "github")]
        if len(urls) != len(set(urls)) or len(kinds) != len(set(kinds)):
            raise ValueError("links: each link only once, and at most one LinkedIn and one GitHub profile")
        names = [r.name.lower() for r in self.skills]
        if len(names) != len(set(names)):
            raise ValueError("skills: each skill only once")
        return self


class ApplicantInfoRead(BaseModel):
    application_id: uuid.UUID
    version: int
    editable: bool  # false once the application is recorded as submitted
    copied_from_profile_at: datetime | None
    created_at: datetime
    updated_at: datetime
    snapshot: ApplicantSnapshot
    completeness: ProfileCompleteness


class ApplicantInfoUpdate(BaseModel):
    """Replaces the sections sent (records: the whole list, in order); `profile` is partial (omitted fields keep
    their values). `version` must be the one last read, or the save is refused."""

    model_config = ConfigDict(extra="forbid")

    version: int
    profile: ApplicantProfileUpdate | None = None
    links: Annotated[list[SnapshotLink], Field(max_length=50)] | None = None
    education: Annotated[list[SnapshotEducation], Field(max_length=50)] | None = None
    experience: Annotated[list[SnapshotExperience], Field(max_length=50)] | None = None
    skills: Annotated[list[SnapshotSkill], Field(max_length=200)] | None = None
    projects: Annotated[list[SnapshotProject], Field(max_length=50)] | None = None


class FieldDifference(BaseModel):
    field: str
    application: Any
    profile: Any


class RecordDifference(BaseModel):
    """`changed`: both exist and differ; `new`: in My Profile, not in this application; `not_in_profile`: copied
    from a record that My Profile no longer has (shown for information; never removed automatically)."""

    source_id: uuid.UUID
    change: Literal["changed", "new", "not_in_profile"]
    application: dict[str, Any] | None
    profile: dict[str, Any] | None


class ApplicantInfoComparison(BaseModel):
    version: int
    fields: list[FieldDifference]
    links: list[RecordDifference]
    education: list[RecordDifference]
    experience: list[RecordDifference]
    skills: list[RecordDifference]
    projects: list[RecordDifference]


class ApplicantInfoRefresh(BaseModel):
    """Copies the selected My Profile values into the application: field names, and record ids from My Profile
    (`source_id` in the comparison). Everything not selected is kept."""

    model_config = ConfigDict(extra="forbid")

    version: int
    fields: Annotated[list[str], Field(max_length=50)] = Field(default_factory=list)
    links: Annotated[list[uuid.UUID], Field(max_length=50)] = Field(default_factory=list)
    education: Annotated[list[uuid.UUID], Field(max_length=50)] = Field(default_factory=list)
    experience: Annotated[list[uuid.UUID], Field(max_length=50)] = Field(default_factory=list)
    skills: Annotated[list[uuid.UUID], Field(max_length=200)] = Field(default_factory=list)
    projects: Annotated[list[uuid.UUID], Field(max_length=50)] = Field(default_factory=list)


# --- Document library (Stage 2C). Metadata only: file bytes are only ever returned by the download endpoint. ---

DocumentKind = Literal["resume", "cover_letter"]


class DocumentVersionRead(BaseModel):
    id: uuid.UUID
    version_no: int
    original_filename: str | None
    media_type: str
    size_bytes: int
    page_count: int | None
    sha256: str
    source: str
    copied_from_version_id: uuid.UUID | None = None  # provenance of a copy (cleared if that source version is deleted)
    created_at: datetime


class DocumentRead(BaseModel):
    id: uuid.UUID
    kind: DocumentKind
    title: str
    application_id: uuid.UUID | None
    is_master: bool
    created_at: datetime
    updated_at: datetime
    latest_version: DocumentVersionRead


class DocumentDetail(DocumentRead):
    versions: list[DocumentVersionRead]  # newest first


class DocumentUpdate(BaseModel):
    """Rename and/or set or clear the master flag. Omitted = unchanged; explicit null is rejected."""

    model_config = ConfigDict(extra="forbid")

    title: Annotated[RequiredStr, Field(max_length=200)] = None  # type: ignore[assignment]
    is_master: bool = None  # type: ignore[assignment]


class DocumentCopyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_version_id: uuid.UUID


class DocumentSelectionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version_id: uuid.UUID


class ApplicationDocumentSelectionRead(BaseModel):
    """The exact version an application intends to use for one kind (not proof of what an employer received)."""

    kind: DocumentKind
    selected_at: datetime
    version: DocumentVersionRead  # the selected version; document.latest_version shows whether a newer one exists
    document: DocumentRead


class ApplicationDocuments(BaseModel):
    application_id: uuid.UUID
    editable: bool  # Preparing drafts only; a submitted application's selections never change
    selections: list[ApplicationDocumentSelectionRead]  # at most one per kind
    own_documents: list[DocumentRead]  # documents owned by this application (may or may not be selected)


class SubmittedDocumentRead(BaseModel):
    """What was sent with an application, per kind. confirmed: the applicant said so (document None = none was sent).
    unconfirmed: the latest available version, proposed for confirmation (`basis` says why; None = nothing to propose)."""

    kind: DocumentKind
    state: Literal["confirmed", "unconfirmed"]
    basis: Literal["selected", "application_document", "master"] | None
    recorded: Literal["at_submission", "later"] | None
    confirmed_at: datetime | None
    document: DocumentRead | None
    version: DocumentVersionRead | None


class SubmittedDocumentChoice(BaseModel):
    document: DocumentRead
    version: DocumentVersionRead


class SubmittedDocuments(BaseModel):
    application_id: uuid.UUID
    submitted: bool
    items: list[SubmittedDocumentRead]  # resume, cover_letter
    choices: dict[DocumentKind, list[SubmittedDocumentChoice]]  # this application's documents, then the library


class SubmittedDocumentUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version_id: uuid.UUID | None  # null = none of this kind was sent


# --- AI document generation (Stage 2D): read-only status. No secrets; money as decimal strings (USD). ---


class GenerationModelRead(BaseModel):
    id: str  # what a client sends to choose this model; anything else is refused
    provider: Literal["ollama", "openrouter", "chatgpt"]
    model: str
    local: bool
    available: bool  # OpenRouter models need an API key; ChatGPT ones a connected plan and applicant data enabled


class GenerationBudget(BaseModel):
    """CareerOps' own estimates for the current UTC month. The only hard cap is the OpenRouter key's spending limit."""

    month: str
    monthly_budget_usd: Decimal
    max_cost_per_generation_usd: Decimal
    reported_spent_usd: Decimal  # actual costs reported by OpenRouter
    estimated_spent_usd: Decimal  # charged at the estimate because the actual cost wasn't reported
    reserved_usd: Decimal  # requests in progress (worst case)
    remaining_usd: Decimal


class GenerationPrivacy(BaseModel):
    data_collection: Literal["deny"]
    zdr_required: bool
    disclosure: str


class GenerationTaskRead(BaseModel):
    """What a task actually uses: `fixed` = configured on the server (a client's choice is ignored), else the default."""

    model: str
    provider: Literal["ollama", "openrouter", "chatgpt"]
    reasoning_effort: str | None  # requested by CareerOps; ChatGPT applies it only if the model advertises that level
    fixed: bool


class GenerationStatus(BaseModel):
    cloud_configured: bool
    default_model: str | None
    writer_model: str | None = None  # résumé writing (generation, revision, page fitting); None = the chosen model
    assistant_model: str | None = None  # consultation and conversation; None = the chosen model
    models: list[GenerationModelRead]
    tasks: dict[Literal["writer", "assistant"], GenerationTaskRead | None]
    max_output_tokens: int
    budget: GenerationBudget
    privacy: GenerationPrivacy


# --- Document drafts (Stage 2D.2B) ---


class DocumentDraftCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: Annotated[str, Field(min_length=1, max_length=220)]  # an id from GET /api/ai/generation; nothing else
    idempotency_key: uuid.UUID  # the same key again returns the same draft (no second generation)


class DocumentDraftSummary(BaseModel):
    id: uuid.UUID
    application_id: uuid.UUID
    kind: str
    status: Literal["generating", "ready", "failed", "discarded"]
    model_id: str
    created_at: datetime
    updated_at: datetime
    error_type: str | None
    error: str | None
    version: int = 1  # >1: edited by hand after generation (updated_at = the last edit)
    revision_of: uuid.UUID | None = None  # written as a revision of this draft, on the applicant's request:
    instruction: str | None = None
    verification: dict[str, Any] | None = None  # requested changes checked after generation (v8)
    blocking_issues: int | None  # None until generated; 0 means no blocking finding, not "verified"
    warnings: int | None


class DraftUsage(BaseModel):
    provider: str
    model: str
    status: str
    cost_status: str  # none / reserved / reported / assumed (see the AI usage ledger)
    estimated_cost_usd: Decimal | None
    reported_cost_usd: Decimal | None
    input_tokens: int | None
    output_tokens: int | None
