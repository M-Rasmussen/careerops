// Messages between an executor (this extension, or another one later) and the backend. Nothing here names Chrome, a
// selector or an element, and there is deliberately no way to express "submit".
export const PROTOCOL = 2;

export type FieldKind = "text" | "email" | "tel" | "textarea" | "date" | "radio" | "checkbox" | "checkboxes" | "select"
  | "combobox" | "file" | "unsupported";

export interface Field {
  key: string; // stable within a page, across reloads
  label: string;
  kind: FieldKind;
  required: boolean;
  value: string; // "" = empty; checkbox: "yes"; checkboxes: options joined with "|"; file: the attached file's name
  options?: string[]; // as shown; absent for a combobox whose options load only when searched
  maxLength?: number;
  byUser: boolean; // the applicant typed, chose or cleared this themselves
}

export interface PageRead {
  posting: { employer: string; position: string }; // as the page shows them; the address comes from the browser instead
  step: string; // "" for one-page forms
  fields: Field[];
  errors: string[];
  canAdvance: boolean; // there is another page before the final one
}

export interface PlanItem {
  key: string;
  value?: string;
  own?: boolean; // the applicant decided this, on the page or in CareerOps: may replace what they entered before
  document?: { kind: "resume" | "cover_letter"; name: string; sha256: string };
}

export interface NeedsYou { key: string; label: string; reason: string }

export interface Plan {
  items: PlanItem[]; // empty: nothing left to fill on this page
  next: "fill" | "advance" | "ready" | "needs_you" | "stop";
  needsYou: NeedsYou[];
}

export interface FillResult { key: string; ok: boolean; skipped?: boolean; reason?: string } // skipped: the applicant is changing it themselves

export type RunStatus = "idle" | "running" | "paused" | "stopped" | "done";
export type AttemptState = "queued" | "working" | "needs_you" | "ready" | "submit_clicked" | "submitted" | "unknown"
  | "not_submitted" | "skipped" | "blocked" | "stopped";

export interface Evidence { heading: string; reference: string }

// What a page may ask of the extension. It never names an attempt, an address or a file.
export type PageMessage =
  | { op: "tick" }
  | { op: "page"; read: PageRead; fresh: boolean } // fresh: the first read since this page was loaded
  | { op: "results"; results: FillResult[] }
  | { op: "document"; kind: "resume" | "cover_letter"; sha256: string }
  | { op: "edit"; key: string; label: string; kind: FieldKind; value: string; sha256?: string } // sha256: of a file they attached, never the file itself
  | { op: "no_form" }
  | { op: "submit_clicked" }
  | { op: "outcome"; outcome: "confirmed" | "rejected" | "unknown"; evidence?: Evidence; errors?: string[] };

export interface Notice { id: string; title: string; message: string } // shown at most once per id

export interface Tick { run: RunStatus; state: AttemptState; status: string; notice: Notice | null }
