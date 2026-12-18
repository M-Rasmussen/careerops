// Shared by the Applications page and the résumé workspace: labels and starting résumé work. Configuring a cloud model
// and its key on the server is the authorization: nothing asks again (spending and privacy limits are server-side).
import type { DataAdapter, PreparationTask, ResumePreparation, ResumePreparationStatus } from "../types";

export const PREP_LABELS: Record<ResumePreparationStatus, string> = {
  not_started: "Not started", queued: "Queued", preparing: "Preparing résumé",
  ready_to_generate: "Ready to generate", ready: "Résumé ready", failed: "Generation failed",
};

export const isWorking = (p: ResumePreparation | null | undefined) => p?.status === "queued" || p?.status === "preparing";

/** One short state for the applicant: ready to generate / preparing / reviewing / optimizing / revising / pending
 * changes / formatting issue / résumé ready / generation failed. `pages`: the current résumé's rendered pages, when known. */
export function stateLabel(p: ResumePreparation | null | undefined, pages?: number | null): string {
  const status = p?.status ?? "not_started";
  if (status === "queued") return p?.stage === "rate_limited" ? "Rate-limited, retrying" : "Queued";
  if (status === "preparing") {
    if (p?.stage === "reviewing") return "Reviewing résumé";
    if (p?.stage === "optimizing") return "Optimizing résumé";
    return p?.task === "revise" ? "Revising résumé" : "Preparing résumé";
  }
  if (status === "ready" && (p?.pending_requests ?? 0) > 0) {
    return `Pending changes (${p!.pending_requests})`;
  }
  if (status === "ready" && pages != null && pages > 1) return "Formatting issue";
  return PREP_LABELS[status];
}

/** What the background work is doing now, as one sentence. */
export function progressText(p: ResumePreparation | null | undefined): string {
  if (p?.stage === "rate_limited") return "Temporarily rate-limited. Retrying when available…";
  if (p?.stage === "reviewing") return "Reviewing the résumé as a recruiter and hiring manager would…";
  if (p?.stage === "optimizing") return "Optimizing the résumé…";
  if (p?.task === "revise") {
    const n = p.pending_requests ?? 0;
    return `Applying your ${n > 1 ? `${n} changes` : "change"}…`;
  }
  return "Writing your résumé…";
}

/** Queues résumé work (the server refuses duplicates and enforces every limit). */
export function startPreparation(data: DataAdapter, applicationId: string,
  task: PreparationTask = "prepare"): Promise<ResumePreparation> {
  return data.startResumePreparation(applicationId, task);
}
