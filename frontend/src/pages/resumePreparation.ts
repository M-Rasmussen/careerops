// Shared by the Applications page and the résumé workspace: labels and starting résumé work (with a one-time,
// per-session confirmation before anything is sent to a paid cloud model).
import type { DataAdapter, GenerationStatus, ResumePreparation, ResumePreparationStatus } from "../types";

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

const CONFIRMED = "careerops-resume-cloud-confirmed";

/** Queues résumé work. Returns null when the applicant declines sending data to a cloud model. */
export async function startPreparation(data: DataAdapter, status: GenerationStatus | null | undefined,
  applicationId: string, task: "prepare" | "generate" = "prepare"): Promise<ResumePreparation | null> {
  const model = status?.models.find((m) => m.id === (status.writer_model ?? status.default_model)) ??
    status?.models.find((m) => m.available);
  if (model && !model.local && !sessionStorage.getItem(CONFIRMED)) {
    const ok = window.confirm(`Prepare résumés with ${model.model}? For each application, the job posting, your original ` +
      `resume, My Profile (no contact details) and the conversation are sent to OpenRouter, and each step may cost ` +
      `money within your configured limits.\n\n${status?.privacy.disclosure ?? ""}`);
    if (!ok) return null;
    sessionStorage.setItem(CONFIRMED, "1");
  }
  return data.startResumePreparation(applicationId, task);
}
