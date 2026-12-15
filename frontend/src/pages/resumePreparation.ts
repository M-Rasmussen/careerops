// Shared by the Applications page and the résumé workspace: labels and starting résumé work. Configuring a cloud model
// and its key on the server is the authorization: nothing asks again (spending and privacy limits are server-side).
import type { DataAdapter, ResumePreparation, ResumePreparationStatus } from "../types";

export const PREP_LABELS: Record<ResumePreparationStatus, string> = {
  not_started: "Not started", queued: "Queued", preparing: "Generating", needs_attention: "Consulting",
  ready_to_generate: "Ready to generate", ready: "Résumé ready", failed: "Generation failed",
};

export const isWorking = (p: ResumePreparation | null | undefined) => p?.status === "queued" || p?.status === "preparing";

/** One short state for the applicant: consulting / ready to generate / generating / revising / pending changes /
 * formatting issue / résumé ready / generation failed. `pages`: the current résumé's rendered pages, when known. */
export function stateLabel(p: ResumePreparation | null | undefined, pages?: number | null): string {
  const status = p?.status ?? "not_started";
  if (status === "queued") return "Queued";
  if (status === "preparing") return p?.task === "revise" ? "Revising" : p?.task === "prepare" ? "Reviewing the job" : "Generating";
  if (status === "ready" && (p?.pending_requests ?? 0) > 0) {
    return `Pending changes (${p!.pending_requests})`;
  }
  if (status === "ready" && pages != null && pages > 1) return "Formatting issue";
  return PREP_LABELS[status];
}

/** Queues résumé work (the server refuses duplicates and enforces every limit). */
export function startPreparation(data: DataAdapter, applicationId: string,
  task: "prepare" | "generate" = "prepare"): Promise<ResumePreparation> {
  return data.startResumePreparation(applicationId, task);
}
