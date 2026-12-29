// Browser-only adapter for the public demo. It never calls the API or the real database; the only
// network request is for its own static sample workbook. AI matching replays recorded, fictional
// assessments: no AI provider is ever contacted. Job discovery and the company directory are simulated over
// fictional employers (see ./discovery.ts): no job board or provider is contacted.
import type { Application, ApplicationFilters, Assessment, CandidateProfile, DataAdapter, Job, JobMatch, OverallMatch, ResumePreparation } from "../types";
import { STATUSES } from "../types";
import { addDays, today } from "../dates";
import seed from "./seed.json";
import matching from "./matching.json";
import { discoveryMethods, seedDiscovery, type DiscoveryState } from "./discovery";
import { profileMethods, seedApplicant, type ApplicantState } from "./profile";
import { statementMethods } from "./statements";
import { resumeMethods } from "./resume";
import { applicantInfoMethods, newInfo, type StoredInfo } from "./applicantInfo";
import { demoDocuments } from "./documents";
import { ApiError } from "../api/errors";

const KEY = "careerops-demo-v1";
type StoredApp = Omit<Application, "job">;
type StoredMatch = Omit<JobMatch, "job">;
type Discovery = DiscoveryState;
interface State extends Discovery { jobs: Job[]; apps: StoredApp[]; profile: CandidateProfile; matches: StoredMatch[]; applicant: ApplicantState;
  applicantInfo: Record<string, StoredInfo> }
type Recorded = (typeof matching.recorded_matches)[number];

const seedJob = (r: Recorded) => seed.jobs.find((j) => j.key === r.job)!;
// Demo jobs get fresh IDs per seed, so recorded analyses are matched by company + title.
const recordedFor = (job: Job) =>
  matching.recorded_matches.find((r) => seedJob(r).company === job.company && seedJob(r).title === job.title);

function replay(r: Recorded, jobId: string, at: string): StoredMatch {
  return {
    id: crypto.randomUUID(), job_id: jobId, overall_match: r.assessment.overall_match as OverallMatch,
    assessment: r.assessment as Assessment, job_description: r.job_description, created_at: at, reused: false,
    run: {
      id: crypto.randomUUID(), kind: "job_match", status: "succeeded", provider: "demo", model: "recorded-trace",
      steps: Math.max(...r.tool_calls.map((c) => c.step)), tool_calls: r.tool_calls, error_type: null, error: null,
      input_tokens: r.input_tokens, output_tokens: r.output_tokens, started_at: at, finished_at: at,
    },
  };
}

/** Adds AI-matching seed data; also upgrades demo state saved before AI matching existed. */
function withMatching(s: Pick<State, "jobs" | "apps"> & Partial<State>): Omit<State, keyof Discovery> & Partial<Discovery> {
  const at = `${today()}T12:00:00Z`;
  const matches = matching.recorded_matches.flatMap((r) => {
    const job = s.jobs.find((j) => recordedFor(j) === r);
    return job && r.seeded_days_ago !== null ? [replay(r, job.id, `${addDays(today(), -r.seeded_days_ago)}T12:00:00Z`)] : [];
  });
  // Demo states saved before the applicant profile existed get the fictional one.
  return { profile: { resume_text: matching.profile, created_at: at, updated_at: at }, matches, applicant: seedApplicant(), applicantInfo: {}, ...s };
}

/** Every demo draft has its copy of the demo profile (also for drafts saved before Stage 2B). Demo states saved before
 * projects existed get none: an empty Projects list, and their copies read like the API's version-1 snapshots. */
function withApplicantInfo(s: State): State {
  s = { ...s, applicant: { ...s.applicant, projects: s.applicant.projects ?? [] } };
  for (const info of Object.values(s.applicantInfo ?? {})) info.snapshot.projects ??= [];
  const missing = s.apps.filter((a) => a.status === "preparing" && !s.applicantInfo?.[a.id]);
  if (!missing.length && s.applicantInfo) return s;
  return { ...s, applicantInfo: { ...s.applicantInfo, ...Object.fromEntries(missing.map((a) => [a.id, newInfo(a.id, s.applicant)])) } };
}

/** Adds discovery seed data; also replaces demo discovery state saved by an older demo version. */
function withDiscovery(s: Omit<State, keyof Discovery> & Partial<Discovery>): State {
  if (s.discovered?.every((d) => "review_history" in d && "experience_required" in d && "application_url" in d) &&
      s.companies?.every((c) => "discovery_status" in c) && s.runs?.every((r) => "tasks_total" in r)) return s as State;
  return { ...s, ...seedDiscovery() };
}

function seedState(): State {
  const now = today();
  const ts = (daysAgo: number) => `${addDays(now, -daysAgo)}T12:00:00Z`;
  const ids = new Map<string, string>();
  const jobs: Job[] = seed.jobs.map((j) => {
    const id = crypto.randomUUID();
    ids.set(j.key, id);
    const { key: _key, created_days_ago, ...rest } = j;
    return { ...rest, id, created_at: ts(created_days_ago), updated_at: ts(created_days_ago) };
  });
  const apps: StoredApp[] = seed.applications.map((a) => {
    const applied = addDays(now, -a.applied_days_ago);
    return {
      id: crypto.randomUUID(),
      job_id: ids.get(a.job)!,
      status: a.status as StoredApp["status"],
      applied_date: applied,
      preparation_started_at: null,
      follow_up_date: a.follow_up_in_days === null ? null : addDays(now, a.follow_up_in_days),
      notes: a.notes,
      created_at: `${applied}T12:00:00Z`,
      updated_at: `${applied}T12:00:00Z`,
    };
  });
  // Fictional "preparing" drafts: started, not submitted (no applied date).
  const drafts: StoredApp[] = seed.drafts.map((d) => ({
    id: crypto.randomUUID(), job_id: ids.get(d.job)!, status: "preparing", applied_date: null,
    preparation_started_at: ts(d.started_days_ago), follow_up_date: null, notes: null,
    created_at: ts(d.started_days_ago), updated_at: ts(d.started_days_ago),
  }));
  return withApplicantInfo(withDiscovery(withMatching({ jobs, apps: [...apps, ...drafts] })));
}

function load(): State {
  try {
    const raw = localStorage.getItem(KEY);
    if (raw) return withApplicantInfo(withDiscovery(withMatching(JSON.parse(raw) as State)));
  } catch {
    // Unavailable or corrupt storage: fall back to fresh seed data.
  }
  const state = seedState();
  save(state);
  return state;
}

function save(state: State): void {
  try {
    localStorage.setItem(KEY, JSON.stringify(state));
  } catch {
    // Private mode / blocked storage: changes just won't survive a reload.
  }
}

const clean = (v: string | null | undefined) => (v ?? "").trim() || null;
const nowIso = () => new Date().toISOString();

function checkDates(applied: string, followUp: string | null): void {
  if (applied > addDays(today(), 1)) throw new Error("applied_date: applied_date cannot be in the future");
  if (followUp && followUp < applied) throw new Error("follow_up_date cannot be before applied_date");
}

// Like the API: drafts ("preparing") are listed only when asked for explicitly.
function matches(f: ApplicationFilters, a: Application): boolean {
  const applied = a.applied_date ?? "";
  return (
    (f.status ? a.status === f.status : a.status !== "preparing") &&
    (!f.company || a.job.company.toLowerCase().includes(f.company.toLowerCase())) &&
    (!f.applied_from || applied >= f.applied_from) &&
    (!f.applied_to || applied <= f.applied_to)
  );
}

// Same ordering as the backend: newest applied first, then newest created.
const byApplied = (a: Application, b: Application) =>
  (b.applied_date ?? "").localeCompare(a.applied_date ?? "") || b.created_at.localeCompare(a.created_at);

const DEMO_NO_QUEUE = "Demo mode doesn't run automatic AI matching. The private app assesses jobs in the background with your local model.";

export function createDemoAdapter(sampleWorkbookUrl = "/demo/sample-applications.xlsx"): DataAdapter {
  let state = load();
  const commit = () => save(state);
  // In memory only: never persisted, and no file bytes at all. Selections need each application's current status.
  const documents = demoDocuments((id) => state.apps.find((a) => a.id === id)?.status);
  const discovery = discoveryMethods(() => state, (patch) => {
    state = { ...state, ...patch };
    commit();
  });
  const withJob = (a: StoredApp): Application => ({ ...a, job: state.jobs.find((j) => j.id === a.job_id)! });
  const getApp = (id: string) => {
    const app = state.apps.find((a) => a.id === id);
    if (!app) throw new Error("Application not found");
    return app;
  };
  const setApplicant = (applicant: ApplicantState) => {
    state = { ...state, applicant };
    commit();
  };
  const applicantMethods = profileMethods(() => state.applicant, setApplicant);

  return {
    mode: "demo",
    async listJobs(limit, offset) {
      // Unsaved jobs are kept (for discovery links and history) but hidden from Saved Jobs, like the API.
      return state.jobs.filter((j) => !j.unsaved_at).sort((a, b) => b.created_at.localeCompare(a.created_at)).slice(offset, offset + limit);
    },
    async createJob(p) {
      const company = clean(p.company);
      const title = clean(p.title);
      if (!company || !title) throw new Error("company and title are required");
      if (p.posting_url && !/^https?:\/\/\S+$/.test(p.posting_url)) throw new Error("posting_url: must be an http(s) URL");
      const at = nowIso();
      const job: Job = {
        id: crypto.randomUUID(), company, title, location: clean(p.location), posting_url: clean(p.posting_url),
        description: clean(p.description), notes: clean(p.notes), created_at: at, updated_at: at,
      };
      state = { ...state, jobs: [...state.jobs, job] };
      commit();
      return job;
    },
    async listApplications(filters, limit, offset) {
      return state.apps.map(withJob).filter((a) => matches(filters, a)).sort(byApplied).slice(offset, offset + limit);
    },
    async createApplication(p) {
      if (p.submission_confirmed !== true) throw new Error("submission_confirmed must be true");
      if (!STATUSES.includes(p.status)) throw new Error("Invalid status");
      checkDates(p.applied_date, p.follow_up_date);
      if (!state.jobs.some((j) => j.id === p.job_id)) throw new Error("Job not found");
      const existing = state.apps.find((a) => a.job_id === p.job_id);
      if (existing && existing.status !== "preparing") throw new Error("An application for this job already exists");
      const at = nowIso();
      // A confirmed submission turns the job's draft into the submission (one record per job), like the API.
      const app: StoredApp = {
        id: existing?.id ?? crypto.randomUUID(), job_id: p.job_id, status: p.status, applied_date: p.applied_date,
        preparation_started_at: existing?.preparation_started_at ?? null,
        follow_up_date: p.follow_up_date, notes: clean(p.notes), created_at: existing?.created_at ?? at, updated_at: at,
      };
      state = { ...state, apps: [...state.apps.filter((a) => a.id !== app.id), app] };
      commit();
      return withJob(app);
    },
    async updateApplication(id, p) {
      const current = getApp(id);
      if (current.status === "preparing") {
        throw new Error("This application is still being prepared. Record it as submitted once you've actually applied.");
      }
      if (p.status !== undefined && !STATUSES.includes(p.status)) throw new Error("Invalid status");
      const next: StoredApp = { ...current, ...p, updated_at: nowIso() };
      if ("notes" in p) next.notes = clean(p.notes);
      checkDates(next.applied_date!, next.follow_up_date);
      state = { ...state, apps: state.apps.map((a) => (a.id === id ? next : a)) };
      commit();
      return withJob(next);
    },
    async deleteApplication(id) {
      // Like the API: only Preparing drafts can be deleted (with their applicant information); submissions are a record.
      if (getApp(id).status !== "preparing") throw new Error("Submitted applications are kept as a record and can't be deleted.");
      const { [id]: _removed, ...applicantInfo } = state.applicantInfo;
      state = { ...state, apps: state.apps.filter((a) => a.id !== id), applicantInfo };
      documents.forget(id); // its copies and selections go with it (in memory)
      commit();
    },
    async getAIStatus() {
      return { configured: true, provider: "demo", model: "recorded-trace", max_steps: 6, max_runs_per_day: 20 };
    },
    async getProfile() {
      return state.profile;
    },
    async getMatchingProfile() {
      const a = state.applicant; // the fictional My Profile; demo assessments are recorded traces
      const lines = (d?: string | null) => (d ?? "").split("\n").filter((l) => l.trim()).length;
      return {
        experience: a.experience.length, projects: a.projects.length, skills: a.skills.length, education: a.education.length,
        statements: [...a.experience, ...a.projects].reduce((n, r) => n + lines(r.description), 0), detailed_entries: 0,
        empty: !a.experience.length && !a.projects.length && !a.skills.length,
      };
    },
    async requestMatch(p) {
      const job = state.jobs.find((j) => j.id === p.job_id);
      if (!job) throw new Error("Job not found");
      if (!p.job_description.trim()) throw new Error("job_description: String should have at least 1 character");
      const recorded = recordedFor(job);
      if (!recorded) {
        const names = matching.recorded_matches.map((r) => seedJob(r).company).join(", ");
        throw new Error(`Demo mode only has recorded analyses for ${names}. The private app runs the real agent on any saved job.`);
      }
      const existing = state.matches.find((m) => m.job_id === job.id);
      if (existing && !p.force) return { ...existing, reused: true, job };
      const match = replay(recorded, job.id, nowIso());
      state = { ...state, matches: [...state.matches, match] };
      commit();
      return { ...match, job };
    },
    async listMatches(limit, offset) {
      return [...state.matches]
        .sort((a, b) => b.created_at.localeCompare(a.created_at))
        .slice(offset, offset + limit)
        .map((m) => ({ ...m, job: state.jobs.find((j) => j.id === m.job_id)! }));
    },
    async getMatch(id) {
      const m = state.matches.find((x) => x.id === id);
      if (!m) throw new Error("Match not found");
      return { ...m, job: state.jobs.find((j) => j.id === m.job_id)! };
    },
    // Automatic matching isn't simulated: the demo has only recorded traces, and never invents an assessment.
    async getMatchingQueue() {
      const eligible = (await discovery.getDiscoverySummary({})).total;
      return {
        eligible, by_state: { not_evaluated: eligible, queued: 0, running: 0, current: 0, stale: 0, failed: 0, insufficient: 0 },
        by_result: {}, retry_scheduled: 0, failures: {}, paused: false, provider_unavailable_until: null, provider_error_type: null,
        idle_reason: "not_local", runs_today: 0, max_runs_per_day: 20, concurrency: 1, provider: "demo", model: "recorded-trace",
        local_problem: "Demo mode: automatic matching isn't simulated. The private app assesses jobs with your local model.",
      };
    },
    async reassessWithProfile() { throw new Error(DEMO_NO_QUEUE); },
    async assessDiscoveredJob() { throw new Error(DEMO_NO_QUEUE); },
    async retryFailedMatching() { throw new Error(DEMO_NO_QUEUE); },
    async pauseMatching() {},
    async resumeMatching() {},
    async cancelQueuedMatching() { return { cancelled: 0 }; },
    ...discovery,
    async startApplicationDraft(jobId) {
      const job = state.jobs.find((j) => j.id === jobId);
      if (!job) throw new Error("Job not found");
      if (job.unsaved_at) throw new Error("This job isn't in Saved Jobs. Save it again to start or continue its application.");
      const existing = state.apps.find((a) => a.job_id === jobId);
      if (existing && existing.status !== "preparing") throw new Error("An application for this job is already recorded as submitted.");
      const at = nowIso();
      const app: StoredApp = existing ?? {
        id: crypto.randomUUID(), job_id: jobId, status: "preparing", applied_date: null, preparation_started_at: at,
        follow_up_date: null, notes: null, created_at: at, updated_at: at,
      };
      if (!existing) {
        state = { ...state, apps: [...state.apps, app] };
      }
      state = withApplicantInfo(state); // the draft and its copy of the demo profile are saved together
      commit();
      return { created: !existing, preparation_url: `/applications/drafts/${app.id}`, application: withJob(app) };
    },
    async getApplicationPreparation(id) {
      const app = withJob(getApp(id));
      // Employer ATS postings first, like the API.
      const lead = state.discovered.filter((d) => d.saved_job_id === app.job_id)
        .sort((a, b) => Number(b.provider !== "himalayas" && b.provider !== "jsearch") - Number(a.provider !== "himalayas" && a.provider !== "jsearch"))[0];
      const posting = lead ? await discovery.getDiscoveredJob(lead.id) : null;
      return { ...app, posting, experience_required: posting?.experience_required ?? [] };
    },
    ...applicantMethods,
    ...statementMethods(() => state.applicant, setApplicant),
    ...applicantInfoMethods(() => state, (applicantInfo) => {
      state = { ...state, applicantInfo };
      commit();
    }),
    ...resumeMethods(() => state.applicant, setApplicant, applicantMethods),
    // The demo never generates resumes (no model is contacted): no models, no drafts.
    async getGenerationStatus() {
      return {
        cloud_configured: false, default_model: null, models: [], max_output_tokens: 4000,
        budget: { month: today().slice(0, 7), monthly_budget_usd: "0", max_cost_per_generation_usd: "0", reported_spent_usd: "0",
          estimated_spent_usd: "0", reserved_usd: "0", remaining_usd: "0" },
        privacy: { data_collection: "deny", zdr_required: false, disclosure: "The demo doesn't send anything to an AI provider." },
      };
    },
    // The demo never connects a ChatGPT account (no backend, no AI provider).
    async getChatGPTStatus() {
      return {
        state: "not_connected", account: null, registered: false, plan_usage_authorized: false, paused: false,
        paused_reason: null, last_error: null, pending_sign_in: false, sign_in_error: null, models: [], models_error: null,
        configured_models: [], applicant_data_enabled: false, requests_today: 0, max_requests_per_day: 0,
        deadline_seconds: 0, max_output_chars: 0, manage_usage_url: "https://chatgpt.com/settings/usage", redirect_uri: "",
        privacy: "The demo doesn't connect to ChatGPT or send anything to an AI provider.",
      };
    },
    async connectChatGPT(): Promise<{ authorization_url: string }> {
      throw new Error("The demo can't connect a ChatGPT account.");
    },
    async disconnectChatGPT() {
      return { revocation: "not_needed" as const };
    },
    async resumeChatGPT() {},
    // The demo never connects Gmail (no backend; nothing is read).
    async getGmailStatus() {
      return {
        state: "not_configured", configured: false, problem: "The demo doesn't connect to Gmail.", account: null,
        connected_at: null, checked_at: null, last_error: null, error: null, pending_sign_in: false, sign_in_error: null,
        access: "read_only", redirect_uri: "", manage_access_url: "https://myaccount.google.com/connections",
        privacy: "The demo doesn't connect to Gmail or read any email.",
        sync: {
          enabled: false, running: false, requested: false, initial_import_done: false, last_success_at: null, last_attempt_at: null,
          next_run_at: null, retry_at: null, last_error: null, warning: null, scan: null, progress: null,
          counts: { threads: 0, messages: 0, incoming: 0, outgoing: 0, spam: 0 }, skipped: { digest: 0, unrelated: 0 },
          interval_minutes: 15, lookback_days: 30,
        },
        tracking: {
          states: { needs_action: 0, reply_sent: 0, waiting_for_employer: 0, upcoming: 0, informational: 0, uncertain: 0,
                    handled: 0, dismissed: 0 },
          categories: { offer: 0, interview: 0, assessment: 0, request: 0, rejection: 0, confirmation: 0, outreach: 0,
                        follow_up: 0, reply: 0, uncertain: 0 },
          open: 0, hidden: 0,
          links: { linked_auto: 0, linked_manual: 0, suggested: 0, unmatched: 0 },
        },
      } as const;
    },
    async connectGmail(): Promise<{ authorization_url: string }> {
      throw new Error("The demo can't connect Gmail.");
    },
    async checkGmail(): Promise<never> {
      throw new Error("The demo can't connect Gmail.");
    },
    async disconnectGmail() {
      return { revocation: "not_needed" as const, deleted: false };
    },
    async startGmailSync(): Promise<never> {
      throw new Error("The demo can't connect Gmail.");
    },
    async syncGmail(): Promise<never> {
      throw new Error("The demo can't connect Gmail.");
    },
    async pauseGmailSync(): Promise<never> {
      throw new Error("The demo can't connect Gmail.");
    },
    async dismissGmailWarning(): Promise<never> {
      throw new Error("The demo can't connect Gmail.");
    },
    async listGmailConversations() {
      return [];
    },
    async decideGmailConversation(): Promise<never> {
      throw new Error("The demo can't connect Gmail.");
    },
    async hideGmailConversation(): Promise<never> {
      throw new Error("The demo can't connect Gmail.");
    },
    async unhideGmailConversation(): Promise<never> {
      throw new Error("The demo can't connect Gmail.");
    },
    // The demo doesn't record what was sent: nothing confirmed, nothing proposed.
    async getSubmittedDocuments(id) {
      const app = getApp(id);
      return {
        application_id: id, submitted: app.status !== "preparing", choices: { resume: [], cover_letter: [] },
        items: (["resume", "cover_letter"] as const).map((kind) => ({ kind, state: "unconfirmed" as const, basis: null,
          recorded: null, confirmed_at: null, document: null, version: null })),
      };
    },
    async confirmSubmittedDocument(): Promise<never> {
      throw new Error("The demo doesn't record submitted documents.");
    },
    async getGmailConversation(): Promise<never> {
      throw new Error("The demo can't connect Gmail.");
    },
    async searchGmailLinkTargets() {
      return [];
    },
    async linkGmailConversation(): Promise<never> {
      throw new Error("The demo can't connect Gmail.");
    },
    async unlinkGmailConversation(): Promise<never> {
      throw new Error("The demo can't connect Gmail.");
    },
    async rejectGmailSuggestion(): Promise<never> {
      throw new Error("The demo can't connect Gmail.");
    },
    async saveGmailLead(): Promise<never> {
      throw new Error("The demo can't connect Gmail.");
    },
    async setGmailConversationState(): Promise<never> {
      throw new Error("The demo can't connect Gmail.");
    },
    async correctGmailMessage(): Promise<never> {
      throw new Error("The demo can't connect Gmail.");
    },
    // The demo has no assistant: nothing is sent to an AI provider.
    async getConversation(id) {
      getApp(id);
      return { messages: [], learned: [], preparation: notStarted(id), projects: [] };
    },
    async sendConversationMessage() { throw new ApiError(400, "The demo doesn't contact an AI provider."); },
    async updateLearned() { throw new ApiError(404, "Not found"); },
    async updateLearnedGroup() { throw new ApiError(404, "Not found"); },
    async rememberDraftLine() { throw new ApiError(400, "The demo doesn't change My Profile from a résumé."); },
    async listResumePreparations() { return []; },
    async startResumePreparation() { throw new ApiError(400, "The demo doesn't prepare résumés: no AI provider is contacted."); },
    async restoreResumeRevision() { throw new ApiError(404, "That résumé revision isn't available."); },
    async removeResumeRequest() { throw new ApiError(404, "That change request isn't pending."); },
    async listDocumentDrafts(id) {
      getApp(id);
      return [];
    },
    async getDocumentDraft() { throw new ApiError(404, "Draft or application not found"); },
    async getCoverLetter(id) {
      getApp(id);
      return { current: null, restored: false, generating: null, failed: null, history: [], requests: [], preparing: true };
    },
    async writeCoverLetter() { throw new ApiError(422, "The demo doesn't write cover letters: no AI provider is contacted."); },
    async editCoverLetter() { throw new ApiError(404, "Cover letter or application not found"); },
    async restoreCoverLetter() { throw new ApiError(404, "Cover letter or application not found"); },
    async removeCoverLetterRequest() { throw new ApiError(404, "Cover letter or application not found"); },
    async previewCoverLetter() { throw new ApiError(404, "Cover letter or application not found"); },
    async downloadCoverLetter() { throw new ApiError(404, "Cover letter or application not found"); },
    async createDocumentDraft() { throw new ApiError(422, "The demo doesn't generate resumes."); },
    async updateDocumentDraft() { throw new ApiError(404, "Draft or application not found"); },
    async estimateDraftPages() { throw new ApiError(404, "Draft or application not found"); },
    // The demo has no drafts, so "Requirements to Verify" (the only caller) never appears.
    async evidenceTargets() { return []; },
    async previewEvidence() { throw new ApiError(404, "Not available in the demo"); },
    async saveEvidence() { throw new ApiError(404, "Not available in the demo"); },
    async discardDocumentDraft() { throw new ApiError(404, "Draft or application not found"); },
    async approveDocumentDraft() { throw new ApiError(404, "Draft or application not found"); },
    async previewDocumentDraft() { throw new ApiError(404, "Draft or application not found"); },
    async downloadDocumentDraft() { throw new ApiError(404, "Draft or application not found"); },
    async createDocumentFromApproval() { throw new ApiError(404, "Approval or application not found"); },
    ...documents.methods,
    async exportApplications() {
      // shortcut: static pre-generated workbook (ignores filters and demo edits); generate in-browser if it matters.
      const res = await fetch(sampleWorkbookUrl);
      if (!res.ok) throw new Error("Sample workbook is unavailable");
      return { blob: await res.blob(), filename: "careerops-demo-sample.xlsx" };
    },
    reset() {
      state = seedState();
      documents.reset();
      commit();
    },
  };
}

function notStarted(applicationId: string): ResumePreparation {
  return { application_id: applicationId, status: "not_started", task: null, draft_id: null, error: null,
    instruction: null, updated_at: null };
}
