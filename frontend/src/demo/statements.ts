// Demo-only professional knowledge: each line of a fictional job's or project's description is one statement, like the
// API's view of My Profile. Corrections and removals edit that line in the browser; the demo keeps no history, so
// there is nothing to restore. No network requests.
import { ApiError } from "../api/errors";
import type { DataAdapter, ProfileStatement } from "../types";
import type { ApplicantState } from "./profile";

type Methods = Pick<DataAdapter, "listStatements" | "correctStatement" | "retractStatement" | "restoreStatement" | "getPendingKnowledge">;
const BULLET = /^\s*[-•*]\s+/;

function lines(description: string | null): string[] {
  return (description ?? "").split("\n").filter((l) => l.trim());
}

export function statementMethods(get: () => ApplicantState, set: (s: ApplicantState) => void): Methods {
  const all = (): ProfileStatement[] => {
    const a = get();
    const records = [
      ...a.experience.map((r) => ({ r, source: "experience" as const, name: r.employer })),
      ...a.projects.map((r) => ({ r, source: "projects" as const, name: r.name })),
    ];
    return records.flatMap(({ r, source, name }) => lines(r.description).map((line, i) => ({
      id: `demo:${r.id}:${i}`, owner: { source, record_id: r.id, name }, context: null, kind: "accomplishment" as const,
      text: line.replace(BULLET, "").trim(), technologies: [], skills: [], status: "active" as const, supersedes_id: null,
      source: "profile" as const, source_detail: {}, created_at: r.created_at, updated_at: r.updated_at,
    })));
  };

  /** Rewrites the description line a statement id points to (null removes it). */
  const change = (id: string, text: string | null): ProfileStatement[] => {
    const [, recordId, index] = id.split(":");
    const a = get();
    const edit = <T extends { id: string; description: string | null; updated_at: string }>(rows: T[]) => rows.map((r) => {
      if (r.id !== recordId) return r;
      const current = lines(r.description);
      const i = Number(index);
      if (!(i in current)) throw new ApiError(404, "Statement not found");
      const prefix = current[i].match(BULLET)?.[0] ?? "";
      const next = text === null ? current.filter((_, n) => n !== i) : current.map((l, n) => (n === i ? prefix + text : l));
      return { ...r, description: next.join("\n") || null, updated_at: new Date().toISOString() };
    });
    if (!a.experience.some((r) => r.id === recordId) && !a.projects.some((r) => r.id === recordId)) {
      throw new ApiError(404, "Statement not found");
    }
    set({ ...a, experience: edit(a.experience), projects: edit(a.projects) });
    return all();
  };

  return {
    async listStatements() { return all(); },
    async correctStatement(id, text) {
      const clean = text.split(/\s+/).filter(Boolean).join(" ");
      if (!clean) throw new ApiError(422, "A statement needs some text.");
      return change(id, clean);
    },
    async retractStatement(id) { return change(id, null); },
    async restoreStatement() { throw new ApiError(409, "The demo doesn't keep statement history."); },
    // The demo has no assistant, so nothing is ever learned or waiting.
    async getPendingKnowledge() { return { groups: [], projects: [], jobs: [] }; },
  };
}
