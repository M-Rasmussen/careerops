import type { ApplicationFilters, CompanyQuery, DataAdapter, DiscoveredJobQuery, RenderedDocument } from "../types";
import { ApiError } from "./errors";

/** FastAPI errors: `detail` is a string, or a list of {loc, msg} for 422 validation errors. */
function errorMessage(status: number, body: unknown): string {
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (typeof detail === "string") return detail;
  if (typeof (detail as { message?: unknown } | null)?.message === "string") return (detail as { message: string }).message;
  if (Array.isArray(detail)) {
    return detail
      .map((d: { loc?: unknown[]; msg?: string }) => {
        const field = d.loc?.filter((p) => p !== "body").join(".");
        return field ? `${field}: ${d.msg}` : d.msg;
      })
      .join("; ");
  }
  return `Request failed (HTTP ${status})`;
}

type Init = Omit<RequestInit, "headers"> & { headers?: Record<string, string> };

async function request(path: string, init?: Init): Promise<Response> {
  let res: Response;
  try {
    res = await fetch(path, {
      ...init,
      headers: {
        ...(init?.headers ?? (init?.body ? { "Content-Type": "application/json" } : {})),
        // The API refuses changes without it (CSRF protection: cross-site pages can't add custom headers).
        "X-CareerOps-Request": "1",
      },
    });
  } catch {
    throw new Error("Cannot reach the CareerOps API. Is the backend running?");
  }
  if (!res.ok) {
    const body = await res.json().catch(() => null);
    throw new ApiError(res.status, errorMessage(res.status, body));
  }
  return res;
}

const json = async <T>(path: string, init?: Init) => (await request(path, init)).json() as Promise<T>;

/** A raw-body document upload (the server detects the type from the content). Names travel in percent-encoded headers,
 * never the URL, so they never reach the access log. */
const upload = <T>(path: string, file: File, headers: Record<string, string> = {}) =>
  json<T>(path, { method: "POST", body: file, headers: {
    "Content-Type": "application/octet-stream", "X-Document-Filename": encodeURIComponent(file.name), ...headers,
  } });

/** A file download: the body as a Blob and the server's file name (Content-Disposition), or `fallback`. */
async function download(path: string, fallback: string): Promise<{ blob: Blob; filename: string }> {
  const res = await request(path);
  const match = /filename="([^"]+)"/.exec(res.headers.get("Content-Disposition") ?? "");
  return { blob: await res.blob(), filename: match?.[1] ?? fallback };
}
const send = (method: string, body: unknown): Init => ({ method, body: JSON.stringify(body) });

function query(filters: ApplicationFilters | DiscoveredJobQuery | CompanyQuery, extra: Record<string, number> = {}): string {
  // Empty strings and false are "no filter" and are omitted.
  const params = new URLSearchParams();
  for (const [k, v] of Object.entries({ ...filters, ...extra })) {
    if (Array.isArray(v)) v.forEach((item) => params.append(k, String(item)));
    else if (v !== undefined && v !== "" && v !== false) params.set(k, String(v));
  }
  const s = params.toString();
  return s ? `?${s}` : "";
}

export const liveAdapter: DataAdapter = {
  mode: "live",
  listJobs: (limit, offset) => json(`/api/jobs?limit=${limit}&offset=${offset}`),
  createJob: (payload) => json("/api/jobs", send("POST", payload)),
  listApplications: (filters, limit, offset) => json(`/api/applications${query(filters, { limit, offset })}`),
  createApplication: (payload) => json("/api/applications", send("POST", payload)),
  updateApplication: (id, payload) => json(`/api/applications/${encodeURIComponent(id)}`, send("PATCH", payload)),
  deleteApplication: async (id, documents) => {
    await request(`/api/applications/${encodeURIComponent(id)}${documents ? `?documents=${documents}` : ""}`, { method: "DELETE" });
  },
  getAIStatus: () => json("/api/ai/status"),
  getProfile: () => json("/api/profile"),
  getMatchingProfile: () => json("/api/ai/matching-profile"),
  requestMatch: (payload) => json("/api/matches", send("POST", payload)),
  listMatches: (limit, offset) => json(`/api/matches?limit=${limit}&offset=${offset}`),
  getMatch: (id) => json(`/api/matches/${encodeURIComponent(id)}`),
  getMatchingQueue: () => json("/api/matching/queue"),
  reassessWithProfile: () => json("/api/matching/queue/reassess", { method: "POST" }),
  assessDiscoveredJob: (id) => json(`/api/matching/queue/jobs/${encodeURIComponent(id)}`, { method: "POST" }),
  pauseMatching: async () => { await request("/api/matching/queue/pause", { method: "POST" }); },
  resumeMatching: async () => { await request("/api/matching/queue/resume", { method: "POST" }); },
  cancelQueuedMatching: () => json("/api/matching/queue/cancel", { method: "POST" }),
  retryFailedMatching: () => json("/api/matching/queue/retry-failed", { method: "POST" }),
  updateJobSource: (id, payload) => json(`/api/discovery/sources/${encodeURIComponent(id)}`, send("PATCH", payload)),
  listCompanies: (q, limit, offset) => json(`/api/companies${query(q, { limit, offset })}`),
  getCompany: (id) => json(`/api/companies/${encodeURIComponent(id)}`),
  createCompany: (payload) => json("/api/companies", send("POST", payload)),
  updateCompany: (id, payload) => json(`/api/companies/${encodeURIComponent(id)}`, send("PATCH", payload)),
  verifyCompanyBoard: (id, url) => json(`/api/companies/${encodeURIComponent(id)}/verify`, send("POST", { url })),
  discoverCompany: (id, deep = false) => json(`/api/companies/${encodeURIComponent(id)}/discover${deep ? "?deep=true" : ""}`, send("POST", {})),
  getDiscoveryCoverage: () => json("/api/discovery/coverage"),
  getDiscoveryFilters: () => json("/api/discovery/filters"),
  saveDiscoveryFilters: (filters) => json("/api/discovery/filters", send("PUT", filters)),
  startDiscoveryRun: () => json("/api/discovery/runs", { method: "POST" }),
  listDiscoveryRuns: (limit, offset) => json(`/api/discovery/runs?limit=${limit}&offset=${offset}`),
  getDiscoveryRun: (id) => json(`/api/discovery/runs/${encodeURIComponent(id)}`),
  listDiscoveredJobs: (q, limit, offset) => json(`/api/discovery/jobs${query(q, { limit, offset })}`),
  getDiscoverySummary: (q) => json(`/api/discovery/jobs/summary${query(q)}`),
  getDiscoveredJob: (id) => json(`/api/discovery/jobs/${encodeURIComponent(id)}`),
  startApplicationDraft: (jobId) => json(`/api/jobs/${encodeURIComponent(jobId)}/application-draft`, { method: "POST" }),
  getApplicationPreparation: (id) => json(`/api/applications/${encodeURIComponent(id)}/preparation`),
  unsaveJob: (id) => json(`/api/jobs/${encodeURIComponent(id)}/unsave`, { method: "POST" }),
  reviewDiscoveredJob: (id, review_status) =>
    json(`/api/discovery/jobs/${encodeURIComponent(id)}`, send("PATCH", { review_status })),
  saveDiscoveredJob: (id) => json(`/api/discovery/jobs/${encodeURIComponent(id)}/save`, { method: "POST" }),
  getApplicantInfo: (id) => json(`/api/applications/${encodeURIComponent(id)}/applicant-info`),
  updateApplicantInfo: (id, update) => json(`/api/applications/${encodeURIComponent(id)}/applicant-info`, send("PATCH", update)),
  compareApplicantInfo: (id) => json(`/api/applications/${encodeURIComponent(id)}/applicant-info/compare`),
  refreshApplicantInfo: (id, req) => json(`/api/applications/${encodeURIComponent(id)}/applicant-info/refresh`, send("POST", req)),
  getApplicantProfile: () => json("/api/applicant-profile"),
  listStatements: (history) => json(`/api/applicant-profile/statements${history ? "?history=true" : ""}`),
  correctStatement: (id, text) => json(`/api/applicant-profile/statements/${encodeURIComponent(id)}/correct`, send("POST", { text })),
  retractStatement: (id) => json(`/api/applicant-profile/statements/${encodeURIComponent(id)}/retract`, { method: "POST" }),
  restoreStatement: (id) => json(`/api/applicant-profile/statements/${encodeURIComponent(id)}/restore`, { method: "POST" }),
  getPendingKnowledge: () => json("/api/learned/pending"),
  getResumePreferences: () => json("/api/applicant-profile/resume-preferences"),
  saveResumePreferences: (text) => json("/api/applicant-profile/resume-preferences", send("PUT", { text })),
  updateApplicantProfile: (patch) => json("/api/applicant-profile", send("PATCH", patch)),
  createProfileRecord: (c, body) => json(`/api/applicant-profile/${c}`, send("POST", body)),
  updateProfileRecord: (c, id, patch) => json(`/api/applicant-profile/${c}/${encodeURIComponent(id)}`, send("PATCH", patch)),
  deleteProfileRecord: async (c, id) => {
    await request(`/api/applicant-profile/${c}/${encodeURIComponent(id)}`, { method: "DELETE" });
  },
  reorderProfileRecords: (c, ids) => json(`/api/applicant-profile/${c}/order`, send("PUT", { ids })),
  evidenceTargets: () => json("/api/applicant-profile/evidence/targets"),
  previewEvidence: (input) => json("/api/applicant-profile/evidence/preview", send("POST", input)),
  saveEvidence: (input) => json("/api/applicant-profile/evidence", send("POST", input)),
  // The raw file is the request body (type detected by content on the server); it is never stored.
  previewResume: (file) =>
    json("/api/applicant-profile/resume/preview", { method: "POST", body: file, headers: { "Content-Type": "application/octet-stream" } }),
  importResume: (req) => json("/api/applicant-profile/resume/import", send("POST", req)),
  exportApplications: (filters) => download(`/api/applications/export.xlsx${query(filters)}`, "applications.xlsx"),
  listDocuments: () => json("/api/documents"),
  getDocument: (id) => json(`/api/documents/${encodeURIComponent(id)}`),
  uploadDocument: (kind, title, file) =>
    upload(`/api/documents?kind=${encodeURIComponent(kind)}`, file, { "X-Document-Title": encodeURIComponent(title) }),
  downloadDocumentVersion: (versionId) => download(`/api/documents/versions/${encodeURIComponent(versionId)}/content`, "document"),
  updateDocument: (id, changes) => json(`/api/documents/${encodeURIComponent(id)}`, send("PATCH", changes)), // title in the body
  uploadDocumentVersion: (id, file) => upload(`/api/documents/${encodeURIComponent(id)}/versions`, file),
  deleteDocument: async (id) => {
    await request(`/api/documents/${encodeURIComponent(id)}`, { method: "DELETE" });
  },
  deleteDocumentVersion: async (versionId) => {
    await request(`/api/documents/versions/${encodeURIComponent(versionId)}`, { method: "DELETE" });
  },
  getApplicationDocuments: (id) => json(`/api/applications/${encodeURIComponent(id)}/documents`),
  getSubmittedDocuments: (id) => json(`/api/applications/${encodeURIComponent(id)}/documents/submitted`),
  confirmSubmittedDocument: (id, kind, versionId) =>
    json(`/api/applications/${encodeURIComponent(id)}/documents/submitted/${kind}`, send("PUT", { version_id: versionId })),
  selectApplicationDocument: (id, kind, versionId) =>
    json(`/api/applications/${encodeURIComponent(id)}/documents/selection/${kind}`, send("PUT", { version_id: versionId })),
  copyApplicationDocument: (id, sourceVersionId) =>
    json(`/api/applications/${encodeURIComponent(id)}/documents`, send("POST", { source_version_id: sourceVersionId })),
  deleteApplicationDocument: async (id, documentId) => {
    await request(`/api/applications/${encodeURIComponent(id)}/documents/${encodeURIComponent(documentId)}`, { method: "DELETE" });
  },
  getGenerationStatus: () => json("/api/ai/generation"),
  getChatGPTStatus: () => json("/api/ai/chatgpt"),
  connectChatGPT: () => json("/api/ai/chatgpt/connect", { method: "POST" }),
  disconnectChatGPT: (forget = false) => json("/api/ai/chatgpt/disconnect", send("POST", { forget })),
  resumeChatGPT: async () => { await request("/api/ai/chatgpt/resume", { method: "POST" }); },
  getGmailStatus: () => json("/api/gmail"),
  connectGmail: () => json("/api/gmail/connect", { method: "POST" }),
  checkGmail: () => json("/api/gmail/check", { method: "POST" }),
  disconnectGmail: (deleteData = false) => json("/api/gmail/disconnect", send("POST", { delete_data: deleteData })),
  startGmailSync: () => json("/api/gmail/sync/start", { method: "POST" }),
  syncGmail: () => json("/api/gmail/sync", { method: "POST" }),
  pauseGmailSync: () => json("/api/gmail/sync/pause", { method: "POST" }),
  dismissGmailWarning: () => json("/api/gmail/sync/warning/dismiss", { method: "POST" }),
  listGmailConversations: (states = [], filter = {}) => {
    const params = new URLSearchParams({ state: states.join(",") });
    if (filter.jobId) params.set("job_id", filter.jobId);
    if (filter.q) params.set("q", filter.q);
    if (filter.hidden !== undefined) params.set("hidden", String(filter.hidden));
    if (filter.limit) params.set("limit", String(filter.limit));
    return json(`/api/gmail/conversations?${params}`);
  },
  decideGmailConversation: (id, action) =>
    json(`/api/gmail/conversations/${encodeURIComponent(id)}/${action}`, { method: "POST" }),
  hideGmailConversation: (id, seen) => json(`/api/gmail/conversations/${encodeURIComponent(id)}/hide`, send("POST", { seen })),
  unhideGmailConversation: (id) => json(`/api/gmail/conversations/${encodeURIComponent(id)}/unhide`, { method: "POST" }),
  getGmailConversation: (id) => json(`/api/gmail/conversations/${encodeURIComponent(id)}`),
  searchGmailLinkTargets: (q) => json(`/api/gmail/link-targets?q=${encodeURIComponent(q)}`),
  linkGmailConversation: (id, target) => json(`/api/gmail/conversations/${encodeURIComponent(id)}/link`, send("PUT", target)),
  unlinkGmailConversation: (id) => json(`/api/gmail/conversations/${encodeURIComponent(id)}/link`, { method: "DELETE" }),
  rejectGmailSuggestion: (id, target) =>
    json(`/api/gmail/conversations/${encodeURIComponent(id)}/reject`, send("POST", target)),
  saveGmailLead: (id, lead) => json(`/api/gmail/conversations/${encodeURIComponent(id)}/lead`, send("POST", lead)),
  setGmailConversationState: (id, state) =>
    json(`/api/gmail/conversations/${encodeURIComponent(id)}/state`, send("POST", { state })),
  correctGmailMessage: (id, category, action = null) =>
    json(`/api/gmail/messages/${encodeURIComponent(id)}/classification`, send("POST", { category, action })),
  getConversation: (id) => json(`/api/applications/${encodeURIComponent(id)}/conversation`),
  sendConversationMessage: (id, model, content) =>
    json(`/api/applications/${encodeURIComponent(id)}/conversation/messages`,
      send("POST", content === null ? { model } : { model, content })),
  updateLearned: (id, itemId, action) =>
    json(`/api/applications/${encodeURIComponent(id)}/conversation/learned/${encodeURIComponent(itemId)}/${action}`, send("POST", {})),
  updateLearnedGroup: (id, messageId, body) =>
    json(`/api/applications/${encodeURIComponent(id)}/conversation/learned/messages/${encodeURIComponent(messageId)}`,
      send("POST", body)),
  rememberDraftLine: (id, draftId, line) =>
    json(`/api/applications/${encodeURIComponent(id)}/document-drafts/${encodeURIComponent(draftId)}/remember`,
      send("POST", line)),
  listResumePreparations: () => json("/api/resume-preparations"),
  startResumePreparation: (id, task) =>
    json(`/api/applications/${encodeURIComponent(id)}/resume-preparation`, send("POST", { task })),
  restoreResumeRevision: (id, draftId) =>
    json(`/api/applications/${encodeURIComponent(id)}/resume-preparation/restore`, send("POST", { draft_id: draftId })),
  removeResumeRequest: (id, requestId) =>
    json(`/api/applications/${encodeURIComponent(id)}/resume-preparation/requests/${encodeURIComponent(requestId)}`,
      { method: "DELETE" }),
  listDocumentDrafts: (id) => json(`/api/applications/${encodeURIComponent(id)}/document-drafts`),
  getCoverLetter: (id) => json(`/api/applications/${encodeURIComponent(id)}/cover-letter`),
  writeCoverLetter: (id, task, idempotencyKey) =>
    json(`/api/applications/${encodeURIComponent(id)}/cover-letter`, send("POST", { task, idempotency_key: idempotencyKey })),
  editCoverLetter: (id, draftId, version, text) =>
    json(`/api/applications/${encodeURIComponent(id)}/cover-letter/drafts/${encodeURIComponent(draftId)}`,
      send("PATCH", { version, text })),
  restoreCoverLetter: (id, draftId) =>
    json(`/api/applications/${encodeURIComponent(id)}/cover-letter/restore`, send("POST", { draft_id: draftId })),
  removeCoverLetterRequest: (id, requestId) =>
    json(`/api/applications/${encodeURIComponent(id)}/cover-letter/requests/${encodeURIComponent(requestId)}`,
      { method: "DELETE" }),
  previewCoverLetter: async (id, draftId, date) => {
    const res = await request(`/api/applications/${encodeURIComponent(id)}/cover-letter/drafts/${encodeURIComponent(draftId)}/preview?date=${encodeURIComponent(date)}`);
    return { blob: await res.blob(), pages: Number(res.headers.get("X-Pages") ?? 0) };
  },
  downloadCoverLetter: async (id, draftId, version, date) => {
    const made = await json<RenderedDocument>(
      `/api/applications/${encodeURIComponent(id)}/cover-letter/drafts/${encodeURIComponent(draftId)}/download`,
      send("POST", { version, date }));
    return download(`/api/documents/versions/${encodeURIComponent(made.version_id)}/content`, "cover-letter.pdf");
  },
  getDocumentDraft: (id, draftId) =>
    json(`/api/applications/${encodeURIComponent(id)}/document-drafts/${encodeURIComponent(draftId)}`),
  createDocumentDraft: (id, model, idempotencyKey) =>
    json(`/api/applications/${encodeURIComponent(id)}/document-drafts`, send("POST", { model, idempotency_key: idempotencyKey })),
  updateDocumentDraft: (id, draftId, version, content) =>
    json(`/api/applications/${encodeURIComponent(id)}/document-drafts/${encodeURIComponent(draftId)}`,
      send("PATCH", { version, content })),
  estimateDraftPages: (id, draftId) =>
    json(`/api/applications/${encodeURIComponent(id)}/document-drafts/${encodeURIComponent(draftId)}/page-estimate`),
  previewDocumentDraft: async (id, draftId) => {
    const res = await request(`/api/applications/${encodeURIComponent(id)}/document-drafts/${encodeURIComponent(draftId)}/preview`);
    return { blob: await res.blob(), pages: Number(res.headers.get("X-Resume-Pages") ?? 0) };
  },
  downloadDocumentDraft: async (id, draftId, version, format) => {
    const made = await json<RenderedDocument>(
      `/api/applications/${encodeURIComponent(id)}/document-drafts/${encodeURIComponent(draftId)}/download`,
      send("POST", { version, format }));
    return download(`/api/documents/versions/${encodeURIComponent(made.version_id)}/content`, `resume.${format}`);
  },
  approveDocumentDraft: (id, draftId, version, acknowledgeWarnings) =>
    json(`/api/applications/${encodeURIComponent(id)}/document-drafts/${encodeURIComponent(draftId)}/approve`,
      send("POST", { version, acknowledge_warnings: acknowledgeWarnings })),
  createDocumentFromApproval: (id, draftId, approvalId, format) =>
    json(`/api/applications/${encodeURIComponent(id)}/document-drafts/${encodeURIComponent(draftId)}/approvals/` +
      `${encodeURIComponent(approvalId)}/documents`, send("POST", { format })),
  discardDocumentDraft: (id, draftId) =>
    json(`/api/applications/${encodeURIComponent(id)}/document-drafts/${encodeURIComponent(draftId)}/discard`, { method: "POST" }),
  clearApplicationDocument: async (id, kind) => {
    await request(`/api/applications/${encodeURIComponent(id)}/documents/selection/${kind}`, { method: "DELETE" });
  },
};
