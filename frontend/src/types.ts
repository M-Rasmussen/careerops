// Mirrors backend/app/schemas.py. UUIDs and timestamps arrive as strings; dates as YYYY-MM-DD.

/** Submitted statuses. A draft ("preparing") is not a submission and is never one of these. */
export const STATUSES = ["applied", "interviewing", "offer", "rejected", "withdrawn"] as const;
export type ApplicationStatus = (typeof STATUSES)[number];
/** Any application record's status, including a draft being prepared. */
export type RecordStatus = ApplicationStatus | "preparing";

export interface Job {
  id: string;
  company: string;
  title: string;
  location: string | null;
  posting_url: string | null;
  description: string | null;
  notes: string | null;
  /** Set when removed from Saved Jobs (the record is kept). */
  unsaved_at?: string | null;
  created_at: string;
  updated_at: string;
}

export interface JobCreate {
  company: string;
  title: string;
  location?: string | null;
  posting_url?: string | null;
  description?: string | null;
  notes?: string | null;
}

export interface Application {
  id: string;
  job_id: string;
  status: RecordStatus;
  /** Null only while preparing. */
  applied_date: string | null;
  preparation_started_at: string | null;
  follow_up_date: string | null;
  notes: string | null;
  created_at: string;
  updated_at: string;
  job: Job;
}

/** An application (usually a draft) with its saved job and the discovered posting it came from, if any. */
export interface ApplicationPreparation extends Application {
  posting: DiscoveredJobDetail | null;
  experience_required: string[];
}

export interface ApplicationDraftStart {
  created: boolean;
  preparation_url: string;
  application: Application;
}

export interface ApplicationCreate {
  job_id: string;
  submission_confirmed: true;
  status: ApplicationStatus;
  applied_date: string;
  follow_up_date: string | null;
  notes: string | null;
  /** What was sent, as you confirm it: an exact version id, or null = none of that kind. Left out = unconfirmed. */
  documents?: Partial<Record<DocumentKind, string | null>>;
}

export interface ApplicationUpdate {
  status?: ApplicationStatus;
  applied_date?: string;
  follow_up_date?: string | null;
  notes?: string | null;
}

export interface ApplicationFilters {
  /** Omitted: submitted applications only. "preparing": drafts only. */
  status?: RecordStatus | "";
  company?: string;
  applied_from?: string;
  applied_to?: string;
}

export interface CandidateProfile {
  resume_text: string;
  created_at: string;
  updated_at: string;
}

export type OverallMatch = "strong" | "moderate" | "weak" | "insufficient_information";

export interface Qualification {
  requirement: string;
  category: string;
  evidence: string[];
  note: string;
}

/** Experience fit since job-match-v4 (Stage 2D.9E). Insufficient information is not a poor match. */
export type Classification = "strong_match" | "good_match" | "stretch" | "unlikely" | "insufficient_information";
export const CLASSIFICATION_LABELS: Record<Classification, string> = {
  strong_match: "Strong match", good_match: "Good match", stretch: "Stretch opportunity", unlikely: "Unlikely match",
  insufficient_information: "Insufficient information",
};

/** The stored assessment body: job-match-v4 has classification + strongest_evidence; earlier ones overall_match. */
export interface Assessment {
  overall_match?: OverallMatch;
  classification?: Classification;
  strongest_evidence?: string[];
  recommendation: string;
  supported: Qualification[];
  partial: Qualification[];
  missing: Qualification[];
  uncertainties: string[];
}

export interface ToolCallLog {
  step: number;
  tool: string;
  ok: boolean;
  error: string | null;
}

export interface AgentRun {
  id: string;
  kind: string;
  status: "running" | "succeeded" | "failed";
  provider: string;
  model: string;
  steps: number;
  tool_calls: ToolCallLog[];
  error_type: string | null;
  error: string | null;
  input_tokens: number | null;
  output_tokens: number | null;
  started_at: string;
  finished_at: string | null;
}

export interface JobMatch {
  id: string;
  /** A saved job (AI Matching page) or, for automatic matching, a discovered job (then `job` is null). */
  job_id: string | null;
  discovered_job_id?: string | null;
  /** Before job-match-v4; null for classified assessments. */
  overall_match: OverallMatch | null;
  classification?: Classification | null;
  assessment: Assessment;
  job_description: string;
  created_at: string;
  job: Job | null;
  /** A discovered job's company / title / location. */
  posting?: { company: string; title: string; location: string | null } | null;
  run: AgentRun;
  reused: boolean;
  /** Stage 2D.8C (computed when read): "my_profile" = made from My Profile; absent/null = the old pasted profile. */
  profile_source?: "my_profile" | null;
  /** current: same My Profile, job, model and instructions; stale: one of them changed; historical: the old pasted profile. */
  freshness?: "current" | "stale" | "historical";
  stale_reasons?: string[];
  /** Where each evidence quote comes from in the profile the assessment saw. */
  evidence_sources?: EvidenceSource[];
  /** Which My Profile evidence and instructions it used (fingerprint of the profile it saw). */
  profile_fingerprint?: string | null;
  prompt_version?: string | null;
}

export interface EvidenceSource {
  quote: string;
  kind: "professional" | "project" | "listed_skill" | "education" | "record";
  ref: string | null; record_name: string | null; statement_id: string | null; client_or_context: string | null;
}

/** What AI matching reads from My Profile now (counts only). */
export interface MatchingProfileSummary {
  experience: number; projects: number; statements: number; skills: number; education: number; detailed_entries: number;
  empty: boolean;
}

export interface MatchRequest {
  job_id: string;
  job_description: string;
  force: boolean;
}

export interface AIStatus {
  configured: boolean;
  provider: string | null;
  model: string | null;
  max_steps: number;
  max_runs_per_day: number;
}

// --- Job discovery (Phase 4B) ---

export const PROVIDERS = ["greenhouse", "lever", "lever_eu", "ashby", "smartrecruiters", "workable"] as const;
export type Provider = (typeof PROVIDERS)[number];
export const JOB_PROVIDERS = [...PROVIDERS, "himalayas", "jsearch"] as const;
export type JobProvider = (typeof JOB_PROVIDERS)[number];
/** Boards can also be Workday: ownership is recorded, but jobs can't be imported yet. */
export type BoardProvider = Provider | "workday";
export const PROVIDER_LABELS: Record<JobProvider | "workday", string> = {
  greenhouse: "Greenhouse", lever: "Lever", lever_eu: "Lever (EU)", ashby: "Ashby", smartrecruiters: "SmartRecruiters",
  workable: "Workable", himalayas: "Himalayas", jsearch: "JSearch", workday: "Workday",
};
export const ROLE_FAMILIES = {
  backend: "Backend", software: "Software engineering / SWE II", fullstack: "Full-stack", platform: "Platform",
  devops: "DevOps / infrastructure", support: "Production / application support", sdet: "SDET / QA automation",
} as const;
export type RoleFamily = keyof typeof ROLE_FAMILIES;
export const GEOGRAPHIES = {
  nj: "New Jersey", nyc: "New York City area", remote_us: "US-eligible remote", us_relocation: "Anywhere in the US (relocation)",
} as const;
export type Geography = keyof typeof GEOGRAPHIES;

export type FilterResult = "match" | "unknown" | "rejected";
export type ReviewStatus = "new" | "saved" | "skipped" | "later";
export const WORKPLACE_TYPES = ["remote", "hybrid", "onsite"] as const;
export const SENIORITY_LEVELS = ["intern", "entry", "mid", "senior", "staff", "principal", "lead", "manager"] as const;

export interface JobSource {
  id: string;
  provider: BoardProvider;
  /** Workday only: host and career site (the tenant is board_token). */
  ats_host?: string | null;
  career_site?: string | null;
  /** Whether CareerOps can import this board's jobs; separate from ownership verification. */
  ingestion_supported?: boolean;
  /** Employer name the ATS itself reports for this board (Greenhouse), used as an ownership signal. */
  provider_name?: string | null;
  /** general hiring board vs prospect/talent pool; set only from evidence. */
  board_role?: "general" | "talent_pool" | null;
  next_sync_at?: string | null;
  sync_failures?: number;
  sync_status?: "queued" | "syncing" | "failed" | "ok" | "never" | "not_imported" | null;
  active_jobs?: number;
  company_name: string;
  board_token: string;
  enabled: boolean;
  last_success_at: string | null;
  last_error: string | null;
  last_error_at: string | null;
  created_at: string;
  updated_at: string;
  company_id: string | null;
  /** verified = official API answered and employer ownership is proven; needs_review = API answered, ownership unproven. */
  verification_status: "unverified" | "verified" | "needs_review" | "failed";
  verification_evidence: string | null;
  verified_at: string | null;
  last_checked_at: string | null;
  ownership_verified_at: string | null;
  ownership_evidence: string | null;
  region: string;
  board_url: string;
}

export interface DiscoveryFilters {
  role_families: RoleFamily[];
  geographies: Geography[];
  title_keywords: string[];
  excluded_keywords: string[];
  locations: string[];
  workplace_types: (typeof WORKPLACE_TYPES)[number][];
  seniority: (typeof SENIORITY_LEVELS)[number][];
  min_salary: number | null;
  salary_currency: string;
}

export interface CompanyBrief {
  id: string;
  name: string;
  watchlist: boolean;
  verification_status: string;
  /** Only present when the company's identity is verified. */
  website: string | null;
}

export interface PostingLink {
  url: string;
  /** employer = the employer's own ATS posting; aggregator = a job feed's page. */
  kind: "employer" | "aggregator";
  via: string;
}

/** Experience fit (AI), separate from preference fit: the posting's latest automatic assessment and queue state.
 * Never started by listing jobs. insufficient = the posting's description is too short to assess. */
export interface ExperienceMatch {
  status: "not_evaluated" | "queued" | "running" | "current" | "stale" | "historical" | "failed" | "insufficient";
  match_id: string | null;
  overall_match: OverallMatch | null;
  classification?: Classification | null;
  evaluated_at: string | null;
  recommendation: string | null;
  stale_reasons?: string[];
  error_type?: string | null;
  retry_at?: string | null;
}

/** What one matching action queued. */
export interface EnqueueResult {
  eligible: number; queued: number; already_queued: number; current: number; insufficient: number; deferred: number;
}

/** Automatic matching queue: counts from actual tasks and assessments of the jobs visible in Job Discovery. */
export interface MatchingQueueStatus {
  eligible: number;
  by_state: Record<"not_evaluated" | "queued" | "running" | "current" | "stale" | "failed" | "insufficient", number>;
  by_result: Record<string, number>;
  retry_scheduled: number;
  failures: Record<string, number>;
  paused: boolean;
  provider_unavailable_until: string | null;
  provider_error_type: string | null;
  idle_reason: "not_local" | "paused" | "provider_unavailable" | "daily_limit" | null;
  runs_today: number;
  max_runs_per_day: number;
  concurrency: number;
  local_problem: string | null;
  provider: string | null;
  model: string | null;
}

export interface DiscoveredJob {
  id: string;
  source_id: string | null;
  company_id: string | null;
  company_info: CompanyBrief | null;
  ats_job_key: string | null;
  requisition_id: string | null;
  seniority: string | null;
  provider: JobProvider;
  source_posting_id: string;
  company: string;
  title: string;
  location: string | null;
  workplace_type: string | null;
  employment_type: string | null;
  posting_url: string | null;
  /** Apply-form URL supplied by the provider (Lever/Ashby). Null when not supplied; never constructed. */
  application_url: string | null;
  salary_min: number | null;
  salary_max: number | null;
  salary_currency: string | null;
  salary_interval: string | null;
  source_updated_at: string | null;
  /** The source's original posting date; null when the source doesn't give one. */
  posted_at: string | null;
  first_seen_at: string;
  last_seen_at: string;
  filter_result: FilterResult;
  filter_reasons: string[];
  review_status: ReviewStatus;
  saved_job_id: string | null;
  unsaved_at: string | null;
  duplicate_of_id: string | null;
  technologies: string[];
  /** Years of experience the posting explicitly asks for; empty = not specified. Not the AI experience match. */
  experience_required: string[];
  /** Experience requirements as whole sentences in the employer's words, most important first (up to 8). */
  experience_requirements?: string[];
  posting_link: PostingLink | null;
  experience_match: ExperienceMatch;
  /** Career-role eligibility (no AI): eligible / unclear / excluded; null = not classified yet. */
  /** Local (NJ/NYC), remote, or another US place (relocation), from what the posting states. Never means the
   *  employer offers relocation help. */
  location_fit?: "local" | "remote" | "relocation" | null;
  role_eligibility?: "eligible" | "excluded" | "unclear" | null;
  role_family?: string | null;
  role_reasons?: string[];
  department?: string | null;
}

export interface DiscoveredJobDetail extends DiscoveredJob {
  description: string | null;
  review_history: { action: string; at: string }[];
  requirements: { sections_found: boolean; required: string[]; preferred: string[]; experience: string[]; technologies: string[] } | null;
  /** When its employer stopped listing it (kept for history and saved jobs). Absent in older demo data. */
  closed_at?: string | null;
}

export interface DiscoverySummary {
  total: number;
  matching: number;
  by_result: Record<FilterResult, number>;
  /** Distinct active jobs per source provider. */
  by_source: Partial<Record<JobProvider, number>>;
  /** Postings kept from earlier (archived) generations for history and deduplication. */
  archived: number;
  /** Active postings hidden because they aren't a specific opening (interest forms, talent pools). */
  non_vacancies: number;
  /** Postings their employer stopped listing (confirmed by two complete syncs); kept, hidden. */
  closed: number;
  /** Jobs the other filters select whose occupation is excluded (hidden unless asked for). */
  excluded_occupations?: number;
}

export const EMPLOYMENT_TYPES = ["Full-time", "Contract", "Contract-to-hire", "Part-time", "Temporary", "Internship"] as const;
export type EmploymentTypeFilter = (typeof EMPLOYMENT_TYPES)[number] | "unknown";

export const DISCOVERY_SORTS = { discovered: "Newest discovered", posted: "Newest posted", salary: "Highest salary", title: "Job title", company: "Company name" } as const;
export type DiscoverySort = keyof typeof DISCOVERY_SORTS;

export interface DiscoveredJobQuery {
  /** Explicit search-preference results to include (repeatable); empty = any. Never an AI assessment. */
  filter_result?: FilterResult[];
  review_status?: ReviewStatus | "";
  provider?: JobProvider | "";
  q?: string;
  hide_duplicates?: boolean;
  company_id?: string;
  role_family?: RoleFamily | "";
  location?: string;
  workplace?: "remote" | "hybrid" | "onsite" | "unknown" | "";
  seniority?: (typeof SENIORITY_LEVELS)[number] | "";
  min_salary?: number | "";
  posted_within_days?: number | "";
  saved_state?: "saved" | "unsaved" | "never" | "";
  /** Any of EMPLOYMENT_TYPES and/or "unknown"; empty = no filter. */
  employment_type?: EmploymentTypeFilter[];
  sort?: DiscoverySort;
  /** Career-role eligibility: relevant (default) hides excluded occupations; excluded = only them; all. */
  occupations?: Occupations;
}

export type Occupations = "relevant" | "excluded" | "all";

export interface DiscoverySourceOutcome {
  kind: "aggregator" | "board";
  source_id?: string | null;
  provider: JobProvider;
  company: string;
  board_token?: string;
  /** deferred: synced recently or already being synced; it's checked on its own schedule. */
  status: "succeeded" | "failed" | "skipped" | "deferred";
  retrieved: number;
  unique?: number;
  inserted: number;
  updated: number;
  duplicates: number;
  matched?: number;
  unknown?: number;
  requests?: number;
  duration_ms: number;
  error: string | null;
  warnings?: string[];
  /** Board syncs: postings no longer listed (missing) and closed after 2 complete syncs without them. */
  missing?: number;
  closed?: number;
}

export interface DiscoveryRun {
  id: string;
  status: "running" | "succeeded" | "partial" | "failed";
  sources_checked: number;
  sources_failed: number;
  jobs_retrieved: number;
  jobs_inserted: number;
  jobs_updated: number;
  duplicates: number;
  requests: number;
  jobs_unique: number;
  jobs_matched: number;
  jobs_unknown: number;
  companies_created: number;
  boards_verified: number;
  warnings: string[];
  sources: DiscoverySourceOutcome[];
  started_at: string;
  finished_at: string | null;
  duration_ms: number | null;
  trigger: "manual" | "scheduled";
  /** Queue progress: boards (and job feeds) queued for this run. */
  tasks_total: number;
  tasks_done: number;
  tasks_failed: number;
  tasks_remaining: number;
}

export interface Company {
  id: string;
  name: string;
  domain: string | null;
  website: string | null;
  careers_url: string | null;
  industry: string | null;
  engineering_focus: string | null;
  target_geography: string | null;
  origin: "curated_seed" | "manual" | "discovered";
  watchlist: boolean;
  verification_status: "verified" | "provider_reported" | "unresolved";
  notes: string | null;
  first_seen_at: string | null;
  last_seen_at: string | null;
  created_at: string;
  updated_at: string;
  discovery_status: CareerDiscoveryStatus;
  /** `candidate`: a new official domain or careers URL found by discovery, applied only if you accept it. */
  discovery_evidence: { step: string; detail: string; url: string | null; at: string; candidate?: string }[];
  discovery_error: string | null;
  discovery_checked_at: string | null;
  website_verified_at: string | null;
  unsupported_ats: string | null;
  ats_status: "verified" | "unverified" | "needs_review" | "failed" | "none";
  boards: JobSource[];
  /** Distinct jobs in the active Job Discovery generation. */
  job_count: number;
  last_checked_at: string | null;
  last_sync_at: string | null;
}

export type CareerDiscoveryStatus = "not_checked" | "discovering" | "verified" | "needs_review" | "unsupported_ats" | "not_found" | "failed";

export interface CompanyCreate {
  name: string;
  domain?: string | null;
  watchlist?: boolean;
  notes?: string | null;
}

export interface CompanyUpdate {
  watchlist?: boolean;
  notes?: string | null;
  engineering_focus?: string | null;
  target_geography?: string | null;
  careers_url?: string | null;
  domain?: string | null;
}

export interface CompanyQuery {
  q?: string;
  ats_status?: Company["ats_status"] | "";
  origin?: Company["origin"] | "";
  sort?: "useful" | "name" | "jobs" | "last_seen";
}

export interface DiscoveryCoverage {
  providers: { provider: string; kind: "aggregator" | "ats_boards"; available: boolean; detail: string }[];
  boards_total: number;
  boards_verified: number;
  boards_per_run: number;
  warnings: string[];
}

// --- Applicant profile (/api/applicant-profile). Generic, ATS-neutral names; null = not provided / not answered. ---

export interface ApplicantProfileFields {
  first_name: string | null;
  middle_name: string | null;
  last_name: string | null;
  preferred_name: string | null;
  email: string | null;
  phone: string | null;
  street_address: string | null;
  city: string | null;
  region: string | null;
  postal_code: string | null;
  country: string | null;
  work_authorized_us: boolean | null;
  requires_sponsorship: boolean | null;
  willing_to_relocate: boolean | null;
  preferred_workplace: "remote" | "hybrid" | "onsite" | "flexible" | null;
  preferred_employment_type: string | null;
  earliest_start_date: string | null;
  notice_period: string | null;
  desired_compensation: string | null;
  preferred_locations: string[];
}

interface ProfileRecordBase {
  id: string;
  created_at: string;
  updated_at: string;
}

export interface ProfileLink extends ProfileRecordBase {
  position: number;
  kind: "linkedin" | "github" | "portfolio" | "website" | "other";
  label: string | null;
  url: string;
}

interface DateRange {
  start_year: number | null;
  start_month: number | null;
  /** Education: graduation (expected or actual). */
  end_year: number | null;
  end_month: number | null;
}

export interface ProfileEducation extends ProfileRecordBase, DateRange {
  position: number;
  institution: string;
  degree: string | null;
  field_of_study: string | null;
  currently_attending: boolean;
  location: string | null;
  notes: string | null;
}

export interface ProfileExperience extends ProfileRecordBase, DateRange {
  position: number;
  employer: string;
  title: string;
  employment_type: string | null;
  is_current: boolean;
  location: string | null;
  workplace_type: "remote" | "hybrid" | "onsite" | null;
  /** Responsibilities and accomplishments, multiline. */
  description: string | null;
  technologies: string[];
}

/** A project; `technologies` are the ones used on this project only (the Skills list stays global). Dates optional. */
export interface ProfileProject extends ProfileRecordBase, DateRange {
  position: number;
  name: string;
  /** Role or context: "Personal project", "Capstone, team of 4", ... */
  role: string | null;
  /** An unlabelled link (its meaning was never stated). */
  url: string | null;
  /** GitHub repository (github.com only). */
  repository_url: string | null;
  /** Live demo. */
  demo_url: string | null;
  is_ongoing: boolean;
  description: string | null;
  technologies: string[];
}

export interface ProfileSkill extends ProfileRecordBase {
  name: string;
  category: string;
  proficiency: "beginner" | "intermediate" | "advanced" | "expert" | null;
  years_experience: number | null;
}

export const PROFILE_SECTIONS = ["contact", "links", "education", "experience", "skills", "questions"] as const;
export type ProfileSection = (typeof PROFILE_SECTIONS)[number];

export interface ApplicantProfile extends ApplicantProfileFields {
  /** Null until something has been saved. */
  updated_at: string | null;
  links: ProfileLink[];
  education: ProfileEducation[];
  experience: ProfileExperience[];
  skills: ProfileSkill[];
  projects: ProfileProject[];
  /** Projects are optional and don't count. */
  completeness: { sections: Record<ProfileSection, boolean>; completed: number; total: number };
}

export type ProfileCollection = "links" | "education" | "experience" | "skills" | "projects";
export type ProfileRecord = ProfileLink | ProfileEducation | ProfileExperience | ProfileSkill | ProfileProject;
/** What a resume import can fill (projects are entered manually). */
export type ImportedCollection = Exclude<ProfileCollection, "projects">;

// --- Resume import (/api/applicant-profile/resume). Suggestions only; nothing is saved until the import is confirmed. ---

export const RESUME_CONTACT_FIELDS = ["first_name", "middle_name", "last_name", "email", "phone", "city", "region", "country"] as const;
export type ResumeContactField = (typeof RESUME_CONTACT_FIELDS)[number];
/** Rule-based, not a probability: "found" = the rules matched cleanly. */
export type SuggestionStatus = "found" | "needs_review";

interface ResumeEvidence {
  /** The resume text the suggestion came from. */
  evidence: string;
  section: string | null;
  status: SuggestionStatus;
  notes: string[];
}

export interface ResumeContactSuggestion extends ResumeEvidence {
  field: ResumeContactField;
  value: string;
  existing: string | null;
  same: boolean;
}

export interface ResumeRecordSuggestion extends ResumeEvidence {
  key: string;
  record: Record<string, unknown>;
  /** A saved record this probably duplicates (never decided by employer or school name alone). */
  match: { id: string; summary: string; identical: boolean } | null;
}

export interface ResumePreview {
  parser: string;
  file: { kind: "pdf" | "docx"; size_bytes: number; pages: number | null; characters: number };
  text: string;
  warnings: string[];
  contact: ResumeContactSuggestion[];
  links: ResumeRecordSuggestion[];
  education: ResumeRecordSuggestion[];
  experience: ResumeRecordSuggestion[];
  skills: ResumeRecordSuggestion[];
  unrecognized: { section: string; text: string }[];
}

export interface ResumeRecordImport { action: "add" | "update"; target_id?: string; record: Record<string, unknown> }

export interface ResumeImportRequest {
  /** Same key on a retry, so a request repeated after a timeout can't import twice. */
  idempotency_key: string;
  contact: Partial<Record<ResumeContactField, string>>;
  links: ResumeRecordImport[];
  education: ResumeRecordImport[];
  experience: ResumeRecordImport[];
  skills: ResumeRecordImport[];
}

export interface ResumeImportResult {
  contact_fields: string[];
  added: Record<ImportedCollection, number>;
  updated: Record<ImportedCollection, number>;
  skipped_duplicates: Record<ImportedCollection, number>;
  replayed: boolean;
  profile: ApplicantProfile;
}

// --- Application-specific applicant information (/api/applications/{id}/applicant-info), snapshot schema_version 2 ---
// (version 2 added `projects`; a snapshot stored as version 1 reads with no projects and becomes version 2 when saved.)
// A copy of My Profile made when the draft starts, edited for that application only. `source_id`: the My Profile
// record a record was copied from (null = added for this application).

type SnapshotOf<T> = Omit<T, "created_at" | "updated_at" | "position"> & { source_id: string | null };
export type SnapshotLink = SnapshotOf<ProfileLink>;
export type SnapshotEducation = SnapshotOf<ProfileEducation>;
export type SnapshotExperience = SnapshotOf<ProfileExperience>;
export type SnapshotSkill = SnapshotOf<ProfileSkill>;
export type SnapshotProject = SnapshotOf<ProfileProject>;
export type SnapshotRecord = SnapshotLink | SnapshotEducation | SnapshotExperience | SnapshotSkill | SnapshotProject;

export interface ApplicantSnapshot {
  schema_version: 1 | 2;
  profile: ApplicantProfileFields;
  links: SnapshotLink[];
  education: SnapshotEducation[];
  experience: SnapshotExperience[];
  skills: SnapshotSkill[];
  projects: SnapshotProject[];
}

export interface ApplicantInfo {
  application_id: string;
  /** Send back with every change; a stale version is refused (409). */
  version: number;
  /** False once the application is recorded as submitted. */
  editable: boolean;
  copied_from_profile_at: string | null;
  created_at: string;
  updated_at: string;
  snapshot: ApplicantSnapshot;
  completeness: ApplicantProfile["completeness"];
}

/** Sections sent are replaced (records: the whole list; a record without `id` is new); `profile` is partial. */
export interface ApplicantInfoUpdate {
  version: number;
  profile?: Partial<ApplicantProfileFields>;
  links?: Record<string, unknown>[];
  education?: Record<string, unknown>[];
  experience?: Record<string, unknown>[];
  skills?: Record<string, unknown>[];
  projects?: Record<string, unknown>[];
}

export interface RecordDifference {
  source_id: string;
  change: "changed" | "new" | "not_in_profile";
  application: Record<string, unknown> | null;
  profile: Record<string, unknown> | null;
}

export interface ApplicantInfoComparison {
  version: number;
  fields: { field: keyof ApplicantProfileFields; application: unknown; profile: unknown }[];
  links: RecordDifference[];
  education: RecordDifference[];
  experience: RecordDifference[];
  skills: RecordDifference[];
  projects: RecordDifference[];
}

/** Field names and My Profile record ids (`source_id`) to copy into the application. */
export interface ApplicantInfoRefresh {
  version: number;
  fields: string[];
  links: string[];
  education: string[];
  experience: string[];
  skills: string[];
  projects: string[];
}

/** One data-access contract shared by the live API and the browser-only demo. */
// --- Document library (Stage 2C). Metadata only: file bytes come only from downloadDocumentVersion. ---
export type DocumentKind = "resume" | "cover_letter";

export interface DocumentVersion {
  id: string;
  version_no: number;
  original_filename: string | null;
  media_type: string;
  size_bytes: number;
  page_count: number | null;
  sha256: string;
  source: "upload" | "copied" | "generated";
  copied_from_version_id: string | null;
  created_at: string;
}

export interface LibraryDocument {
  id: string;
  kind: DocumentKind;
  title: string;
  application_id: string | null;
  is_master: boolean;
  created_at: string;
  updated_at: string;
  latest_version: DocumentVersion;
}

export interface DocumentDetail extends LibraryDocument {
  versions: DocumentVersion[]; // newest first
}

/** The exact version an application intends to use (not proof of what an employer received). */
export interface ApplicationDocumentSelection {
  kind: DocumentKind;
  selected_at: string;
  version: DocumentVersion; // pinned: newer versions of the document never replace it
  document: LibraryDocument; // its latest_version shows whether a newer one exists
}

export interface ApplicationDocuments {
  application_id: string;
  editable: boolean; // Preparing only; a submitted application's selections never change
  selections: ApplicationDocumentSelection[];
  own_documents: LibraryDocument[]; // copies owned by this application
}

/** What was sent with an application. confirmed: you said so (document null = none was sent). unconfirmed: the latest
 * available version, proposed (`basis` = why; null = nothing to propose). Confirmed versions never change by themselves. */
export interface SubmittedDocument {
  kind: DocumentKind;
  state: "confirmed" | "unconfirmed";
  basis: "selected" | "application_document" | "master" | null;
  recorded: "at_submission" | "later" | null;
  confirmed_at: string | null;
  document: LibraryDocument | null;
  version: DocumentVersion | null;
}

export interface SubmittedDocuments {
  application_id: string;
  submitted: boolean;
  items: SubmittedDocument[];
  /** Versions that can be chosen: this application's documents, then the library (master first). */
  choices: Record<DocumentKind, { document: LibraryDocument; version: DocumentVersion }[]>;
}

// --- AI resume drafts (API: /api/applications/{id}/document-drafts; status: /api/ai/generation) ---
// A draft is generated only from the evidence recorded with it (the application's own applicant information at that
// time, never My Profile). `generated` is the model's original output and never changes; `content` is the editable
// version. Checks report unsupported numbers, technologies and citations; passing them is not proof of accuracy.

export interface CitedText { text: string; facts: string[] }
export interface DraftSection { ref: string; bullets: CitedText[] }
export interface DraftGap { requirement: string; note: string }
/** Stage 2D.7A: how much of a gap the draft's own evidence covers (deterministic; about the evidence, not the person). */
export type RequirementStatus = "partially_supported" | "not_documented" | "not_demonstrated" | "uncertain" | "supported_by_dates";
export interface DraftRequirement extends DraftGap {
  status: RequirementStatus;
  explanation: string;
  /** Up to 3 related accomplishments from the draft's evidence. */
  evidence: { id: string; record: string; record_name: string; text: string }[];
  /** Duration requirements of a role or of employment in general (lower bounds; never written onto a resume). */
  duration: { required_years: number; months_at_least: number; scope: "role" | "total"; role: string | null;
    records: string[]; undated: string[] } | null;
}
export type AccomplishmentSource = "experience" | "projects";
export interface AccomplishmentTarget { source: AccomplishmentSource; id: string; name: string; title: string | null; groups: string[] }
export interface EvidenceEntryInput {
  source: AccomplishmentSource; record_id: string; group: string | null;
  /** "Describe your experience": kept exactly as written, line breaks included (up to 20,000 characters). */
  body: string; technologies: string[]; result: string | null; context: string | null;
  /** Metadata only: the requirement that prompted it (never evidence). */
  requirement: string | null;
}
export interface EvidenceEntryPreview {
  record_name: string; group: string | null;
  /** How resume generation and matching will read it: every word kept, split into statements. */
  statements: string[];
  issues: { severity: "blocking" | "warning"; code: string; message: string }[];
  /** Technologies named that aren't in My Profile's skills: offered separately, never added automatically. */
  new_skills: string[]; base_sha256: string; blocked: boolean;
}
export interface EvidenceEntry extends Omit<EvidenceEntryInput, "requirement"> {
  id: string; requirement: string | null; provenance: "user_provided"; created_at: string;
}
export interface ResumeDraftContent {
  summary: CitedText[];
  experience: DraftSection[];
  projects: DraftSection[];
  skills: string[];
  education: string[];
  omitted: string[];
  gaps: DraftGap[];
}
/** resume-draft-v5: like v4, with skills grouped under fixed categories (presentation only; the names are checked). */
export const SKILL_CATEGORIES = ["Languages", "Backend", "Frontend", "Databases", "Cloud & DevOps", "Platforms & Tools", "Testing",
  "Data & AI"] as const;
export type SkillCategory = (typeof SKILL_CATEGORIES)[number];
export interface SkillGroup { category: SkillCategory; skills: string[] }
export interface ResumeDraftV5Content {
  summary: CitedText[];
  experience: DraftSection[];
  projects: DraftSection[];
  skill_groups: SkillGroup[];
  education: string[];
  omitted: string[];
  gaps: DraftGap[];
}
export type AnyDraftContent = ResumeDraftContent | ResumeDraftV5Content;
/** v5 only: a skill its checks accept (the applicant's own, or shown in a record's facts), with a suggested category. */
export interface SkillOption { name: string; category: SkillCategory | null; key: string }
export interface PageEstimate { pages: number; renderer_version: string; draft_version: number }
export interface DraftIssue { severity: "blocking" | "warning"; code: string; location: string; message: string }
/** The current cover letter: its body paragraphs (the header, date, greeting and closing are added when rendering). */
export interface CoverLetterDraft extends DocumentDraftSummary {
  version: number;
  editable: boolean;
  prompt_version: string;
  paragraphs: string[];
  edited: boolean[]; // per paragraph: changed by the applicant
  report: { issues: DraftIssue[] }; // advisory checks
}
export interface CoverLetterRequest { id: string; verbatim: string; instruction: string; message_id?: string | null; at?: string | null }
export interface CoverLetterState {
  current: CoverLetterDraft | null;
  restored: boolean; // the current letter is an earlier revision made current again
  generating: DocumentDraftSummary | null;
  failed: DocumentDraftSummary | null; // the latest attempt failed (the current letter is unchanged)
  history: DocumentDraftSummary[]; // every written letter, newest first
  requests: CoverLetterRequest[]; // changes from the conversation, waiting for Update cover letter
  preparing: boolean;
}
/** `group`: employment accomplishments under a client/context heading carry that heading's fact id. */
export interface EvidenceFact { id: string; kind: "accomplishment" | "context"; text: string; group?: string }
export interface EvidenceRecord {
  ref: string; // X1 (employment) / P1 (project)
  record_id: string;
  name: string; // employer / project
  title: string | null; // job title / project role
  dates: string;
  location: string | null;
  technologies: string[];
  facts: EvidenceFact[];
  /** Projects: ("link" | "repository" | "demo", URL); absent in evidence recorded before Stage 2D.5A. */
  links?: [string, string][];
}
export interface DraftEvidence {
  experience: EvidenceRecord[];
  projects: EvidenceRecord[];
  education: { ref: string; record_id: string; institution: string; degree: string | null; field_of_study: string | null; dates: string }[];
  skills: { name: string; category: string }[];
}
export type DraftStatus = "generating" | "ready" | "failed" | "discarded";
export interface DocumentDraftSummary {
  id: string;
  application_id: string;
  kind: string;
  status: DraftStatus;
  model_id: string;
  created_at: string;
  updated_at: string;
  error_type: string | null;
  error: string | null;
  blocking_issues: number | null;
  warnings: number | null;
  /** >1: edited by hand after generation (updated_at = the last edit). */
  version?: number;
  /** Written as a revision of this draft, on the applicant's request (conversation). */
  revision_of?: string | null;
  instruction?: string | null;
  /** resume-draft-v8: the requested changes checked after the revision was written. */
  verification?: DraftVerification | null;
}
export interface DocumentDraft extends DocumentDraftSummary {
  /** Send back with an edit; a stale version is refused (409). */
  version: number;
  /** Ready, and the application is still being prepared. */
  editable: boolean;
  prompt_version: string;
  /** How to show it, from the server: sections = the v5-family structure, text = v2-v4. */
  layout?: "sections" | "text";
  /** v8-style drafts: a job's client groups follow the order of its bullets. */
  groups_follow_bullets?: boolean;
  snapshot_version: number;
  evidence: DraftEvidence;
  generated: AnyDraftContent | null;
  content: AnyDraftContent | null;
  report: { issues: DraftIssue[] } | null;
  /** `content` assembled by the server (employers, titles and dates from the evidence; v5: employers newest first). */
  resume?: { experience: { ref: string }[] } | null;
  /** v5 only: how each fact is read (a heading or context line is never a bullet on its own). */
  fact_kinds?: Record<string, "heading" | "context" | "accomplishment"> | null;
  /** v5 only: the skills that can be added (nothing else passes the checks). */
  skill_options?: SkillOption[] | null;
  /** The saved revision's gaps, classified against this draft's own evidence (recomputed on read, never stored). */
  requirements?: DraftRequirement[] | null;
  /** Approved revisions of this draft (newest first). An approval is frozen: later edits never change it. */
  approvals: DraftApproval[];
  usage: {
    provider: string; model: string; status: string; cost_status: string;
    estimated_cost_usd: string | null; reported_cost_usd: string | null;
    input_tokens: number | null; output_tokens: number | null;
  } | null;
}
export interface DraftApproval {
  id: string;
  draft_id: string;
  draft_version: number; // the exact revision approved
  approved_at: string;
  warnings: number; // acknowledged at approval (blocking findings are never approved)
  warnings_acknowledged: boolean;
  /** Documents rendered from this approval that still exist (download: downloadDocumentVersion(version_id)). */
  documents: RenderedDocumentRef[];
}
export type RenderFormat = "pdf" | "docx";
export interface RenderedDocumentRef { format: RenderFormat; renderer_version: string; document_id: string; version_id: string; created_at: string }
export interface RenderedDocument {
  created: boolean; // false: this approval was already rendered in this format (nothing new stored)
  format: RenderFormat;
  renderer_version: string;
  version_id: string;
  document: DocumentDetail; // owned by the application; never selected or made master
}
export interface GenerationStatus {
  cloud_configured: boolean;
  default_model: string | null;
  /** Task models configured on the server (they take precedence over a chosen model). */
  writer_model?: string | null;
  assistant_model?: string | null;
  models: { id: string; provider: "ollama" | "openrouter" | "chatgpt"; model: string; local: boolean; available: boolean }[];
  /** What each task uses: its configured model (`fixed`) or the default, and the reasoning effort CareerOps requests. */
  tasks?: Record<"writer" | "assistant", {
    model: string; provider: "ollama" | "openrouter" | "chatgpt"; reasoning_effort: string | null; fixed: boolean;
  } | null>;
  max_output_tokens: number;
  budget: {
    month: string; monthly_budget_usd: string; max_cost_per_generation_usd: string; reported_spent_usd: string;
    estimated_spent_usd: string; reserved_usd: string; remaining_usd: string;
  };
  privacy: { data_collection: "deny"; zdr_required: boolean; disclosure: string };
}

/** The connected ChatGPT account (Sign in with ChatGPT). Never carries tokens or the client id. */
/** The read-only Gmail connection (Gmail settings). Never carries tokens, the client id or secret. */
export interface GmailStatus {
  state: "not_configured" | "not_connected" | "connected" | "needs_reauth" | "unreadable";
  configured: boolean;
  /** Why the server can't use Gmail (names .env settings, never values). */
  problem: string | null;
  account: { email: string } | null;
  connected_at: string | null;
  checked_at: string | null;
  last_error: string | null;
  /** Why the stored connection can't be opened (state "unreadable"). */
  error: string | null;
  pending_sign_in: boolean;
  sign_in_error: string | null;
  access: "read_only";
  redirect_uri: string;
  manage_access_url: string;
  privacy: string;
  sync: GmailSync;
  tracking: GmailTracking;
}

/** The Gmail sync: nothing runs until the import is started; then every `interval_minutes`, at most `lookback_days`. */
export interface GmailSync {
  enabled: boolean;
  running: boolean;
  /** Start import / Sync now is waiting for the worker. */
  requested: boolean;
  initial_import_done: boolean;
  last_success_at: string | null;
  last_attempt_at: string | null;
  next_run_at: string | null;
  retry_at: string | null;
  last_error: string | null;
  /** Dates the 30-day limit couldn't recover after a long downtime. */
  warning: { from: string; to: string } | null;
  scan: { reason: "initial" | "recovery" | "expired"; after: string } | null;
  progress: { examined?: number; stored?: number; skipped_digests?: number; outcome?: string } | null;
  counts: { threads: number; messages: number; incoming: number; outgoing: number; spam: number };
  skipped: { digest: number; unrelated: number };
  interval_minutes: number;
  lookback_days: number;
}

/** Conversation action states (fixed rules on the server; handled / dismissed only by the applicant). */
export type GmailState =
  | "needs_action" | "reply_sent" | "waiting_for_employer" | "upcoming" | "informational" | "uncertain" | "handled"
  | "dismissed";
export type GmailCategory =
  | "offer" | "interview" | "assessment" | "request" | "rejection" | "confirmation" | "outreach" | "follow_up" | "reply"
  | "uncertain";

export interface GmailTracking {
  states: Record<GmailState, number>;
  categories: Record<GmailCategory, number>;
  open: number;
  /** Hidden from the Dashboard by you. */
  hidden: number;
  /** Conversations linked automatically / by you, with suggestions only, and with neither. */
  links: { linked_auto: number; linked_manual: number; suggested: number; unmatched: number };
}

/** What a conversation can be linked to: a saved job (with its application, if any) or a discovered posting. */
export interface GmailLinkTarget {
  kind: "submitted_application" | "preparing_application" | "saved_job" | "discovered_job";
  company: string;
  title: string;
  job_id: string | null;
  discovered_job_id: string | null;
  application_id: string | null;
  application_status: string | null;
  closed: boolean;
}

/** Evidence codes: url, requisition, employer, title, correspondent. Manual links carry none. */
export interface GmailLink {
  target: GmailLinkTarget;
  source: "auto" | "manual";
  evidence: string[];
}

/** One message of a conversation as classified, with your correction if any (incoming messages only). */
export interface GmailMessageItem {
  id: string;
  internal_date: string;
  direction: "incoming" | "outgoing";
  in_spam: boolean;
  category: GmailCategory | null;
  automatic_category: GmailCategory | null;
  action: "reply" | "task" | null;
  corrected: boolean;
  subject: string | null;
  counterpart: { name: string; address: string } | null;
  excerpt: string | null;
  deadline_on: string | null;
  deadline_text: string | null;
  interview_text: string | null;
  gmail_url: string;
  unreadable: boolean;
}

export type GmailStateChoice =
  "needs_action" | "reply_sent" | "waiting_for_employer" | "informational" | "handled" | "dismissed";

/** An employment conversation (untrusted text, shown as text only). Deadlines and interview times are only what the
 * email states; `deadline_relative` = computed from the message date ("within 48 hours"). */
export interface GmailConversation {
  id: string;
  category: GmailCategory | null;
  state: GmailState | null;
  decision: "handled" | "dismissed" | null;
  message_count: number;
  last_message_at: string;
  last_direction: "incoming" | "outgoing";
  in_spam: boolean;
  /** The message the subject, sender and excerpt come from (the open request, else the latest received). */
  shown_at: string;
  shown_direction: "incoming" | "outgoing";
  /** Your latest message, if any (also a reply Gmail filed under another conversation). */
  replied_at: string | null;
  /** That message answered one of theirs (false: you wrote first). */
  you_replied: boolean;
  /** Their latest message, when it came after yours. */
  employer_responded_at: string | null;
  /** What the open request asks for. */
  asks: "reply" | "task" | null;
  /** The latest message confirms a completed assessment. */
  completed: boolean;
  /** The request was completed: its confirmation came in another conversation. */
  resolved: boolean;
  /** A newer conversation asks for the same task. */
  repeated: boolean;
  /** This employer confirmed a completed assessment then, without naming the position. */
  completion_hint_at: string | null;
  /** Automated advertising only. */
  marketing: boolean;
  /** Hidden from the Dashboard until a newer message from them. */
  hidden: boolean;
  subject: string | null;
  counterpart: { name: string; address: string } | null;
  excerpt: string | null;
  deadline_on: string | null;
  deadline_relative: boolean;
  deadline_text: string | null;
  interview_at: string | null;
  interview_on: string | null;
  interview_text: string | null;
  gmail_url: string;
  unreadable: boolean;
  link: GmailLink | null;
  suggestions: GmailLink[];
  rejected: GmailLink[];
}

export interface GmailConversationDetail extends GmailConversation {
  messages: GmailMessageItem[];
}

export type GmailTargetRef = { job_id: string } | { discovered_job_id: string };

export interface ChatGPTStatus {
  state: "connected" | "needs_reauth" | "not_connected";
  account: { email: string | null; name: string | null } | null;
  registered: boolean;
  plan_usage_authorized: boolean;
  paused: boolean;
  paused_reason: string | null;
  last_error: string | null;
  pending_sign_in: boolean;
  sign_in_error: string | null;
  models: { slug: string; display_name: string; reasoning_levels: string[] }[];
  models_error: string | null;
  configured_models: { id: string; model: string; in_account: boolean }[];
  applicant_data_enabled: boolean;
  requests_today: number;
  max_requests_per_day: number;
  deadline_seconds: number;
  max_output_chars: number;
  manage_usage_url: string;
  redirect_uri: string;
  privacy: string;
}

/** The career assistant's conversation about one application (Stage 2). */
export interface ConversationMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  model_id: string | null;
  created_at: string;
}

/** The AI's résumé work for one application (separate from the application's own status). */
/** ready_to_generate = no résumé yet (changes recorded for it). The server reports the removed consultation's
 *  waiting rows as ready_to_generate. */
export type ResumePreparationStatus =
  "not_started" | "queued" | "preparing" | "ready_to_generate" | "ready" | "failed";
/** fresh = a new résumé from the current My Profile and job (never a revision of the current one). */
export type PreparationTask = "prepare" | "generate" | "fresh";
export interface VerifiedChange {
  /** heading = an employment heading field (employer, title, dates, location, employment type): not supported. */
  action: "add" | "remove" | "replace" | "edit" | "heading";
  where: string;
  old: string;
  new: string;
  status: "applied" | "partial" | "not_applied" | "unverified" | "unsupported";
  /** A conditional suggestion ("if space permits"): never corrected or kept pending when left out. */
  optional?: boolean;
}

export interface DraftVerification {
  checked_at: string;
  requests: VerifiedChange[];
  unrelated_kept: { unchanged: number; of: number } | null;
  retried: boolean;
  /** The rendered PDF's pages after the step (and whether one shortening attempt was made / helped). */
  page?: { pages: number; attempted: boolean; corrected: boolean; fits: boolean };
  writer_calls?: number;
  /** Phase 5: the independent review and the one optimization (absent on earlier drafts). */
  review?: ResumeReviewSummary;
}

export interface ResumeReviewSummary {
  /** not_requested (the default: no independent review), completed, failed (couldn't run: never "passed"), skipped
   * (no model calls left). */
  status: "not_requested" | "completed" | "failed" | "skipped";
  reason: string | null;
  correction: "not_needed" | "accepted" | "rejected" | "failed" | "not_attempted";
  selection: string | null;
  unresolved: string[];
  gaps: string[];
}

export interface ResumePreparation {
  application_id: string;
  status: ResumePreparationStatus;
  task: "prepare" | "generate" | "revise" | null;
  /** While preparing: writing, reviewing (independent review) or optimizing (the one correction). While queued:
   * rate_limited = waiting for the one automatic retry after a temporary provider rate limit. */
  stage?: "writing" | "reviewing" | "optimizing" | "rate_limited" | null;
  /** The current résumé (a ready draft). */
  draft_id: string | null;
  error: string | null;
  instruction: string | null;
  updated_at: string | null;
  /** Change requests waiting for, or in, a revision (kept until a revision applies them). */
  pending_requests?: number;
  /** unapplied: the last revision tried it and it wasn't found on the résumé (kept for another try). */
  requests?: { id: string | null; instruction: string; at: string | null; unapplied?: boolean }[];
}

/** Something the assistant learned from the conversation: accepted = saved to My Profile's professional knowledge,
 * pending = waits for the applicant to confirm. */
export interface LearnedItem {
  id: string;
  message_id: string;
  action: "add" | "correct" | "project";
  status: "pending" | "accepted" | "dismissed" | "undone";
  auto: boolean;
  /** add/correct: text, nature; project: name, new, changes (an existing project's added details). needs_record: the
   * applicant chooses the job/project for the whole message. */
  payload: {
    text?: string; nature?: string; old_text?: string; context?: string | null; technologies?: string[];
    needs_record?: "experience" | "projects" | null; name?: string; new?: boolean;
    fields?: { technologies?: string[] }; changes?: Record<string, unknown>;
    /** Where it is (or would be) saved: "Employer — Title · Client: X" or the project's name. */
    where?: string | null;
    retract?: boolean;
    /** Confirmed for this application's résumés only (not saved to My Profile). */
    application_only?: boolean;
  };
  reason: string | null;
  created_at: string;
}

/** Confirm/dismiss/undo everything learned from one message; confirm names at most one job or project. */
export interface GroupBody {
  action: "confirm" | "dismiss" | "undo"; experience_id?: string; project_id?: string; new_project?: string;
  /** confirm: application = true, but used only for this application's résumés (My Profile unchanged). */
  scope?: "profile" | "application";
}

export interface Conversation {
  messages: ConversationMessage[];
  learned: LearnedItem[];
  preparation: ResumePreparation;
  /** My Profile's projects and jobs ("Employer — Title"): the choices for details that need one. */
  projects: { id: string; name: string }[];
  jobs?: { id: string; name: string }[];
}

export interface DataAdapter {
  mode: "live" | "demo";
  listJobs(limit: number, offset: number): Promise<Job[]>;
  createJob(payload: JobCreate): Promise<Job>;
  listApplications(filters: ApplicationFilters, limit: number, offset: number): Promise<Application[]>;
  createApplication(payload: ApplicationCreate): Promise<Application>;
  updateApplication(id: string, payload: ApplicationUpdate): Promise<Application>;
  /** Preparing drafts only. `documents` is required (409 otherwise) when the draft owns documents: keep them in the
   * library, or delete them with the draft. */
  deleteApplication(id: string, documents?: "keep" | "delete"): Promise<void>;
  exportApplications(filters: ApplicationFilters): Promise<{ blob: Blob; filename: string }>;
  getAIStatus(): Promise<AIStatus>;
  /** The pasted profile used before My Profile (read-only history; the demo's recorded traces quote it). */
  getProfile(): Promise<CandidateProfile | null>;
  /** Explicit user save only; nothing else writes the profile. */
  /** What AI matching will read from My Profile (counts only). AI matching has no separate profile to maintain. */
  getMatchingProfile(): Promise<MatchingProfileSummary>;
  /** Starts an AI analysis (may cost money in live mode); only call from a user action. */
  requestMatch(payload: MatchRequest): Promise<JobMatch>;
  listMatches(limit: number, offset: number): Promise<JobMatch[]>;
  getMatch(id: string): Promise<JobMatch>;
  /** Automatic matching queue (local model only; assessments run in the background). */
  getMatchingQueue(): Promise<MatchingQueueStatus>;
  /** Queues every job whose assessment is missing or stale for the latest My Profile. Contacts no job source. */
  reassessWithProfile(): Promise<EnqueueResult>;
  /** Queues one discovered job ahead of the rest (unless its assessment is current). */
  assessDiscoveredJob(id: string): Promise<EnqueueResult>;
  pauseMatching(): Promise<void>;
  resumeMatching(): Promise<void>;
  cancelQueuedMatching(): Promise<{ cancelled: number }>;
  retryFailedMatching(): Promise<EnqueueResult>;
  /** Enables or disables monitoring of one employer ATS board. */
  updateJobSource(id: string, payload: { enabled?: boolean }): Promise<JobSource>;
  listCompanies(query: CompanyQuery, limit: number, offset: number): Promise<Company[]>;
  getCompany(id: string): Promise<Company>;
  createCompany(payload: CompanyCreate): Promise<Company>;
  updateCompany(id: string, payload: CompanyUpdate): Promise<Company>;
  /** Verifies a pasted Greenhouse/Lever/Ashby/SmartRecruiters/Workable URL through the provider's API (one read-only request in live mode). */
  verifyCompanyBoard(id: string, url: string): Promise<JobSource>;
  /** Re-runs career-source discovery for one company (bounded) and imports jobs from verified boards. */
  discoverCompany(id: string, deep?: boolean): Promise<Company>;
  getDiscoveryCoverage(): Promise<DiscoveryCoverage>;
  getDiscoveryFilters(): Promise<DiscoveryFilters>;
  saveDiscoveryFilters(filters: DiscoveryFilters): Promise<DiscoveryFilters>;
  /** Checks all enabled sources (real network requests in live mode); only call from a user action. */
  startDiscoveryRun(): Promise<DiscoveryRun>;
  listDiscoveryRuns(limit: number, offset: number): Promise<DiscoveryRun[]>;
  getDiscoveryRun(id: string): Promise<DiscoveryRun>;
  listDiscoveredJobs(query: DiscoveredJobQuery, limit: number, offset: number): Promise<DiscoveredJob[]>;
  /** Counts over all discovered jobs (not just one page) for the same filters. */
  getDiscoverySummary(query: DiscoveredJobQuery): Promise<DiscoverySummary>;
  getDiscoveredJob(id: string): Promise<DiscoveredJobDetail>;
  /** Starts (or returns the existing) "preparing" draft for a saved job. Never records a submission. */
  startApplicationDraft(jobId: string): Promise<ApplicationDraftStart>;
  getApplicationPreparation(id: string): Promise<ApplicationPreparation>;
  /** Removes a job from Saved Jobs without deleting it. Refused if a submitted application is recorded (drafts are kept). */
  unsaveJob(jobId: string): Promise<Job>;
  reviewDiscoveredJob(id: string, status: "new" | "skipped" | "later"): Promise<DiscoveredJob>;
  /** Adds the lead to Saved Jobs (idempotent). Never records an application. */
  saveDiscoveredJob(id: string): Promise<DiscoveredJob>;
  getApplicantProfile(): Promise<ApplicantProfile>;
  /** Professional knowledge statements (active; with `history`, corrected and removed ones too). */
  listStatements(history: boolean): Promise<ProfileStatement[]>;
  /** A correction: the old statement is kept as superseded. Each returns every statement with its history. */
  correctStatement(id: string, text: string): Promise<ProfileStatement[]>;
  /** Takes a statement out of My Profile (kept as retracted, never deleted). */
  retractStatement(id: string): Promise<ProfileStatement[]>;
  /** Undoes a removal, or a correction (restoring the earlier text). */
  restoreStatement(id: string): Promise<ProfileStatement[]>;
  /** Learned details still waiting for a decision, across applications (resolved with updateLearnedGroup). */
  getPendingKnowledge(): Promise<PendingKnowledge>;
  /** Standing résumé-writing preferences, used for every application. */
  getResumePreferences(): Promise<{ text: string }>;
  saveResumePreferences(text: string): Promise<{ text: string }>;
  /** Partial update: omitted fields are unchanged, null clears. Returns the whole profile. */
  updateApplicantProfile(patch: Partial<ApplicantProfileFields>): Promise<ApplicantProfile>;
  createProfileRecord(collection: ProfileCollection, body: Record<string, unknown>): Promise<ProfileRecord>;
  updateProfileRecord(collection: ProfileCollection, id: string, patch: Record<string, unknown>): Promise<ProfileRecord>;
  deleteProfileRecord(collection: ProfileCollection, id: string): Promise<void>;
  /** Every record id of the collection, in the new order (links, education, experience). */
  reorderProfileRecords(collection: Exclude<ProfileCollection, "skills">, ids: string[]): Promise<ProfileRecord[]>;
  /** Employment and project records detailed experience can be added to, with each job's client/context groups. */
  evidenceTargets(): Promise<AccomplishmentTarget[]>;
  /** What would be saved, how it will be read and what the checks found. Changes nothing. */
  previewEvidence(input: EvidenceEntryInput): Promise<EvidenceEntryPreview>;
  /** Saves the confirmed entry to My Profile (409 if the record changed since the preview; the same key twice saves once). */
  saveEvidence(input: EvidenceEntryInput & { base_sha256: string; idempotency_key: string; confirmed: true }):
    Promise<{ saved: boolean; entry: EvidenceEntry }>;
  /** The application's own copy of My Profile (created by startApplicationDraft). */
  getApplicantInfo(applicationId: string): Promise<ApplicantInfo>;
  /** Changes this application's copy only, never My Profile. */
  updateApplicantInfo(applicationId: string, update: ApplicantInfoUpdate): Promise<ApplicantInfo>;
  compareApplicantInfo(applicationId: string): Promise<ApplicantInfoComparison>;
  /** Copies only the selected My Profile values into the application. */
  refreshApplicantInfo(applicationId: string, request: ApplicantInfoRefresh): Promise<ApplicantInfo>;
  /** Reads a PDF/DOCX resume locally and returns suggestions. Changes nothing. */
  previewResume(file: File): Promise<ResumePreview>;
  /** Library documents (not application copies), newest first. */
  listDocuments(): Promise<LibraryDocument[]>;
  getDocument(id: string): Promise<DocumentDetail>;
  /** A new library document (version 1, never the master). The title and file name travel in headers, never the URL. */
  uploadDocument(kind: DocumentKind, title: string, file: File): Promise<DocumentDetail>;
  /** The exact bytes of that version, with the server-provided safe file name. */
  downloadDocumentVersion(versionId: string): Promise<{ blob: Blob; filename: string }>;
  /** Rename and/or set or clear the master flag (one master per kind: setting one replaces the previous). */
  updateDocument(id: string, changes: { title?: string; is_master?: boolean }): Promise<DocumentDetail>;
  /** The next version of a document (409 if identical to the current version). */
  uploadDocumentVersion(id: string, file: File): Promise<DocumentDetail>;
  /** Refused (409) for the master or a document an application has selected. */
  deleteDocument(id: string): Promise<void>;
  /** Earlier versions only; refused (409) for the current version or one an application has selected. */
  deleteDocumentVersion(versionId: string): Promise<void>;
  getApplicationDocuments(applicationId: string): Promise<ApplicationDocuments>;
  getSubmittedDocuments(applicationId: string): Promise<SubmittedDocuments>;
  /** Confirms or corrects what was sent with a submitted application (null = none of that kind). */
  confirmSubmittedDocument(applicationId: string, kind: DocumentKind, versionId: string | null): Promise<SubmittedDocuments>;
  /** Selects an exact version (of a library document or this application's own) for a Preparing application. */
  selectApplicationDocument(applicationId: string, kind: DocumentKind, versionId: string): Promise<ApplicationDocuments>;
  /** Clears that selection; the document itself is untouched. */
  clearApplicationDocument(applicationId: string, kind: DocumentKind): Promise<void>;
  /** A new document owned by this Preparing application whose version 1 copies an exact library version (same bytes,
   * provenance in copied_from_version_id). Never selected automatically; the library document is unchanged. */
  copyApplicationDocument(applicationId: string, sourceVersionId: string): Promise<DocumentDetail>;
  /** Deletes one of this Preparing application's own copies with all its versions (409 while it's selected). */
  deleteApplicationDocument(applicationId: string, documentId: string): Promise<void>;
  /** Which generation models the server allows (none = generation is off). */
  getGenerationStatus(): Promise<GenerationStatus>;
  getChatGPTStatus(): Promise<ChatGPTStatus>;
  /** Starts Sign in with ChatGPT: the browser goes to the returned URL and comes back to AI settings. */
  connectChatGPT(): Promise<{ authorization_url: string }>;
  /** Revokes the session at OpenAI (reported when unconfirmed) and removes the stored credentials. */
  disconnectChatGPT(forget?: boolean): Promise<{ revocation: "confirmed" | "not_confirmed" | "not_needed" }>;
  /** Resumes plan usage after a usage-limit pause. */
  resumeChatGPT(): Promise<void>;
  getGmailStatus(): Promise<GmailStatus>;
  /** Starts Google's sign-in for read-only Gmail access: the browser goes to the URL and comes back to Gmail settings. */
  connectGmail(): Promise<{ authorization_url: string }>;
  /** Verifies the connection with Gmail's profile endpoint (the address only; no email is read). */
  checkGmail(): Promise<GmailStatus>;
  /** Stops syncing, revokes the grant at Google (reported when unconfirmed) and removes the stored credentials;
   * `deleteData` also deletes every stored Gmail message and the sync state. */
  disconnectGmail(deleteData?: boolean): Promise<{ revocation: "confirmed" | "not_confirmed" | "not_needed"; deleted: boolean }>;
  /** Starts the Gmail import (the last 30 days), then a sync every 15 minutes. */
  startGmailSync(): Promise<GmailStatus>;
  syncGmail(): Promise<GmailStatus>;
  pauseGmailSync(): Promise<GmailStatus>;
  dismissGmailWarning(): Promise<GmailStatus>;
  /** `jobId`: conversations linked to or suggested for that saved job / application. `q`: text search. */
  listGmailConversations(states?: GmailState[], filter?: { jobId?: string; q?: string; limit?: number; hidden?: boolean }): Promise<GmailConversation[]>;
  /** Hides a conversation from the Dashboard (only there; `seen` = its last_message_at as shown) or shows it again. The
   * answer says whether it is hidden: a message newer than `seen` keeps it visible. */
  hideGmailConversation(id: string, seen: string): Promise<{ hidden: boolean }>;
  unhideGmailConversation(id: string): Promise<{ hidden: boolean }>;
  /** Marks a conversation handled or dismissed, or reopens it. Applications are never changed. */
  decideGmailConversation(id: string, action: "handled" | "dismiss" | "reopen"): Promise<{ state: GmailState }>;
  getGmailConversation(id: string): Promise<GmailConversationDetail>;
  /** Applications and saved jobs (all), and open discovered postings matching `q`. */
  searchGmailLinkTargets(q: string): Promise<GmailLinkTarget[]>;
  /** Links replace any earlier link; unlinking means "never this job again" for that conversation. No application
   * status ever changes. */
  linkGmailConversation(id: string, target: GmailTargetRef): Promise<Pick<GmailConversation, "link" | "suggestions" | "rejected">>;
  unlinkGmailConversation(id: string): Promise<Pick<GmailConversation, "link" | "suggestions" | "rejected">>;
  rejectGmailSuggestion(id: string, target: GmailTargetRef): Promise<Pick<GmailConversation, "link" | "suggestions" | "rejected">>;
  /** Saves a job lead (Saved jobs) and links it; never creates an application. */
  saveGmailLead(id: string, lead: { company: string; title: string; posting_url?: string | null }): Promise<{ job_id: string }>;
  setGmailConversationState(id: string, state: GmailStateChoice): Promise<{ state: GmailState }>;
  /** `category: null` = the automatic classification again. */
  correctGmailMessage(id: string, category: GmailCategory | null, action?: "reply" | "task" | null): Promise<{ ok: true }>;
  getConversation(applicationId: string): Promise<Conversation>;
  /** Saves `content` (when given) and returns the conversation with the assistant's reply; null content retries the
   * latest unanswered message. */
  sendConversationMessage(applicationId: string, model: string, content: string | null): Promise<Conversation>;
  /** confirm / dismiss a pending item, or undo a saved one. */
  updateLearned(applicationId: string, itemId: string, action: "confirm" | "dismiss" | "undo"): Promise<Conversation>;
  /** Everything learned from one message at once; confirm may name the project for details that need one. */
  updateLearnedGroup(applicationId: string, messageId: string,
    body: GroupBody): Promise<Conversation>;
  /** Saves a résumé line the applicant wrote to My Profile, under the job/project (and client group) it's on.
   * `added` false: My Profile already says exactly that. */
  rememberDraftLine(applicationId: string, draftId: string, line: { ref: string; text: string; facts: string[] }):
    Promise<{ added: boolean }>;
  listResumePreparations(): Promise<ResumePreparation[]>;
  /** Queues résumé work (prepare: may ask up to two questions first; generate: write it now). May cost money with a
   * cloud model: only from a deliberate user action. Already queued or running: that work is returned. */
  startResumePreparation(applicationId: string, task: PreparationTask): Promise<ResumePreparation>;
  /** Makes an earlier ready revision the current résumé again. */
  restoreResumeRevision(applicationId: string, draftId: string): Promise<ResumePreparation>;
  /** Removes one pending change request. */
  removeResumeRequest(applicationId: string, requestId: string): Promise<ResumePreparation>;
  listDocumentDrafts(applicationId: string): Promise<DocumentDraftSummary[]>; // newest first
  getCoverLetter(applicationId: string): Promise<CoverLetterState>;
  /** Writes a cover letter (generate: a new one; revise: the current one with the pending changes) with the résumé
   * writer's model. Only from a deliberate click; one key per click (a repeat returns the same letter). */
  writeCoverLetter(applicationId: string, task: "generate" | "revise", idempotencyKey: string): Promise<CoverLetterState>;
  /** Saves the body as edited (paragraphs separated by blank lines); a stale `version` is refused (409). */
  editCoverLetter(applicationId: string, draftId: string, version: number, text: string): Promise<CoverLetterState>;
  restoreCoverLetter(applicationId: string, draftId: string): Promise<CoverLetterState>;
  removeCoverLetterRequest(applicationId: string, requestId: string): Promise<CoverLetterState>;
  /** The saved revision as its PDF (the downloaded file itself once downloaded), dated `date` (YYYY-MM-DD). */
  previewCoverLetter(applicationId: string, draftId: string, date: string): Promise<{ blob: Blob; pages: number }>;
  /** Kept as this application's own cover letter document (First_Last_Company_Cover_Letter.pdf); never selected. */
  downloadCoverLetter(applicationId: string, draftId: string, version: number, date: string): Promise<{ blob: Blob; filename: string }>;
  getDocumentDraft(applicationId: string, draftId: string): Promise<DocumentDraft>;
  /** Starts a generation (may cost money with a cloud model): only from a deliberate user action, never retried. */
  createDocumentDraft(applicationId: string, model: string, idempotencyKey: string): Promise<DocumentDraft>;
  /** Saves edited text; the server re-runs the checks. A stale `version` is refused (409), never overwritten. */
  updateDocumentDraft(applicationId: string, draftId: string, version: number, content: AnyDraftContent): Promise<DocumentDraft>;
  /** Pages of the PDF the saved revision would become if approved now. Read-only: nothing is stored or approved. */
  estimateDraftPages(applicationId: string, draftId: string): Promise<PageEstimate>;
  /** The saved revision as a PDF rendered in memory (nothing stored), with its page count. */
  previewDocumentDraft(applicationId: string, draftId: string): Promise<{ blob: Blob; pages: number }>;
  /** Download the saved revision `version` as PDF or DOCX: kept as this application's own document (an automatic
   * approval records the revision and its advisory checks); never selected for the application. */
  downloadDocumentDraft(applicationId: string, draftId: string, version: number, format: RenderFormat): Promise<{ blob: Blob; filename: string }>;
  discardDocumentDraft(applicationId: string, draftId: string): Promise<DocumentDraft>;
  /** Freezes the reviewed revision `version` (409 if it changed since; 422 with blocking findings or unacknowledged
   * warnings). Never creates or selects a document and never calls a model. */
  approveDocumentDraft(applicationId: string, draftId: string, version: number, acknowledgeWarnings: boolean): Promise<DraftApproval>;
  /** Renders an approval as PDF/DOCX into a new document owned by the application (or returns the existing one). No
   * model call; the document is never selected. */
  createDocumentFromApproval(applicationId: string, draftId: string, approvalId: string, format: RenderFormat): Promise<RenderedDocument>;
  /** Applies only the confirmed selections, all or nothing. */
  importResume(request: ResumeImportRequest): Promise<ResumeImportResult>;
  /** Demo only: restore the seed data. */
  reset?(): void;
}

// --- Professional knowledge (My Profile; API: /api/applicant-profile/statements, /api/learned/pending) ---

export type StatementSource = "profile" | "resume_import" | "detailed_experience" | "conversation";

export interface ProfileStatement {
  id: string;
  owner: { source: "experience" | "projects" | "education" | "general"; record_id: string | null; name: string | null };
  context: { id: string; name: string } | null; // a job's client/context group
  kind: "accomplishment" | "context" | "learning";
  text: string;
  technologies: string[];
  skills: string[];
  status: "active" | "superseded" | "retracted";
  supersedes_id: string | null;
  source: StatementSource;
  source_detail: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface PendingKnowledgeGroup {
  application_id: string;
  company: string;
  title: string;
  application_status: RecordStatus;
  message_id: string;
  message: string;
  created_at: string;
  learned: LearnedItem[];
}

export interface PendingKnowledge {
  groups: PendingKnowledgeGroup[];
  projects: { id: string; name: string }[];
  jobs: { id: string; name: string }[];
}
