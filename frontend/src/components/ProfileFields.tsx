// Profile form building blocks shared by My profile and the resume-import review.
import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { ErrorBox, safeExternalUrl } from "./ui";
import type { ProfileSection } from "../types";

// --- Generic form fields: plain inputs, no raw JSON. The server validates everything again. ---

// "tags": comma-separated list; "lines": one item per line (for values that contain commas, like "Portland, OR").
export type FieldType = "text" | "email" | "tel" | "url" | "date" | "textarea" | "select" | "yesno" | "checkbox" | "year" | "month" | "number" | "tags" | "lines";
export interface Field { key: string; label: string; type?: FieldType; options?: [string, string][]; required?: boolean; max?: number; list?: string; wide?: boolean }
export type Values = Record<string, string | boolean>;
export type Payload = Record<string, unknown>;

export const MONTH_NAMES = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const MONTHS: [string, string][] = [["", "—"], ...MONTH_NAMES.map((m, i): [string, string] => [String(i + 1), m])];
const YES_NO: [string, string][] = [["", "Not answered"], ["yes", "Yes"], ["no", "No"]];
const EMAIL = /^[^@\s]+@[^@\s]+\.[^@\s.]+$/;
const PHONE = /^\+?[0-9(][0-9 ().\-/]*(?:\s*(?:x|ext\.?)\s*[0-9]{1,6})?$/i;

function toValues(fields: Field[], src: Payload): Values {
  return Object.fromEntries(fields.map((f) => {
    const v = src[f.key];
    if (f.type === "checkbox") return [f.key, Boolean(v)];
    if (f.type === "yesno") return [f.key, v === true ? "yes" : v === false ? "no" : ""];
    if (f.type === "tags" || f.type === "lines") return [f.key, ((v as string[] | undefined) ?? []).join(f.type === "tags" ? ", " : "\n")];
    return [f.key, v == null ? "" : String(v)];
  }));
}

function toPayload(fields: Field[], values: Values): Payload {
  return Object.fromEntries(fields.map((f) => {
    const v = values[f.key];
    if (f.type === "checkbox") return [f.key, Boolean(v)];
    const s = String(v).trim();
    if (f.type === "yesno") return [f.key, s === "yes" ? true : s === "no" ? false : null];
    if (f.type === "tags" || f.type === "lines") return [f.key, s.split(f.type === "tags" ? "," : "\n").map((t) => t.trim()).filter(Boolean)];
    if (f.type === "year" || f.type === "month" || f.type === "number") return [f.key, s ? Number(s) : null];
    return [f.key, s || null];
  }));
}

/** Mirrors the main server rules so problems show before saving. */
function fieldError(fields: Field[], values: Values): string | null {
  for (const f of fields) {
    const s = String(values[f.key]).trim();
    if (f.required && !s) return `${f.label} is required.`;
    if (!s || f.type === "checkbox") continue;
    if (f.max && s.length > f.max) return `${f.label} is too long (at most ${f.max} characters).`;
    if (f.type === "email" && !EMAIL.test(s)) return "Enter a valid email address.";
    const digits = s.split(/(?:x|ext\.?)\s*\d/i)[0].replace(/\D/g, "").length;
    if (f.type === "tel" && (!PHONE.test(s) || digits < 7 || digits > 15)) {
      return "Enter a valid phone number (7–15 digits; +, spaces, dashes, dots and parentheses are fine).";
    }
    if (f.type === "url" && !safeExternalUrl(s)) return `${f.label} must be an http:// or https:// address.`;
    if (f.type === "year" && !(/^\d{4}$/.test(s) && +s >= 1900 && +s <= 2100)) return `${f.label} must be a year between 1900 and 2100.`;
    if (f.type === "number" && !(/^\d+$/.test(s) && +s <= 70)) return `${f.label} must be a whole number from 0 to 70.`;
  }
  return null;
}

export function dateError(p: Payload, currentKey?: string, currentError = "A current position has no end date. Clear the end date or untick “current”."): string | null {
  for (const k of ["start", "end"]) if (p[`${k}_month`] != null && p[`${k}_year`] == null) return "Add a year for the month you picked.";
  const [sy, sm, ey, em] = ["start_year", "start_month", "end_year", "end_month"].map((k) => p[k] as number | null);
  if (sy != null && ey != null && ey * 100 + (em ?? 12) < sy * 100 + (sm ?? 1)) return "The end date can't be before the start date.";
  if (currentKey && p[currentKey] && ey != null) return currentError;
  return null;
}

function FieldInput({ f, value, onChange, idPrefix }: { f: Field; value: string | boolean; onChange: (v: string | boolean) => void; idPrefix: string }) {
  const label = `${f.label}${f.required ? " *" : ""}`;
  const common = { "aria-required": f.required || undefined };
  if (f.type === "checkbox") {
    return <label className="check wide"><input type="checkbox" checked={Boolean(value)} onChange={(e) => onChange(e.target.checked)} /><span>{f.label}</span></label>;
  }
  const v = String(value);
  const set = (e: { target: { value: string } }) => onChange(e.target.value);
  let input: ReactNode;
  if (f.type === "select" || f.type === "yesno" || f.type === "month") {
    const options = f.type === "yesno" ? YES_NO : f.type === "month" ? MONTHS : f.options!;
    input = <select value={v} onChange={set} {...common}>{options.map(([k, l]) => <option key={k} value={k}>{l}</option>)}</select>;
  } else if (f.type === "textarea" || f.type === "lines") {
    input = <textarea rows={f.type === "lines" ? 3 : 5} value={v} onChange={set} maxLength={f.max} {...common} />;
  } else {
    const types: Record<string, string> = { email: "email", tel: "tel", url: "url", date: "date", year: "number", number: "number" };
    const type = types[f.type ?? ""] ?? "text";
    input = (
      <input type={type} value={v} onChange={set} maxLength={f.max} list={f.list ? `${idPrefix}-${f.list}` : undefined}
        inputMode={f.type === "year" || f.type === "number" ? "numeric" : undefined} {...common} />
    );
  }
  return (
    <label className={f.wide || f.type === "textarea" || f.type === "tags" || f.type === "lines" ? "wide" : undefined}>
      {label}
      {input}
      {f.type === "tags" && <span className="muted small">Separate with commas.</span>}
      {f.type === "lines" && <span className="muted small">One per line.</span>}
    </label>
  );
}

const DATALISTS: Record<string, string[]> = {
  degrees: ["Associate's", "Bachelor's", "Master's", "Doctorate", "Certificate", "Other"],
  employment: ["Full-time", "Part-time", "Contract", "Contract-to-hire", "Temporary", "Internship", "Freelance"],
  categories: ["Programming Languages", "Frameworks and Libraries", "Databases", "Cloud and Infrastructure", "DevOps", "Testing", "Other"],
};

interface FormProps {
  id: string;
  fields: Field[];
  initial: Payload;
  onSave: (payload: Payload) => Promise<unknown>;
  check?: (payload: Payload) => string | null;
  submitLabel?: string;
  onCancel?: () => void;
  onDirty: (id: string, dirty: boolean) => void;
  label: string;
}

/** A plain form with dirty tracking. "Saved." appears only after the save resolves. */
export function FieldsForm({ id, fields, initial, onSave, check, submitLabel = "Save changes", onCancel, onDirty, label }: FormProps) {
  const [values, setValues] = useState(() => toValues(fields, initial));
  const [baseline, setBaseline] = useState(values);
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const dirty = JSON.stringify(values) !== JSON.stringify(baseline);

  useEffect(() => onDirty(id, dirty), [id, dirty, onDirty]);
  useEffect(() => () => onDirty(id, false), [id, onDirty]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    const payload = toPayload(fields, values);
    const problem = fieldError(fields, values) ?? check?.(payload) ?? null;
    setStatus(null);
    if (problem) return setError(problem);
    setError(null);
    setSaving(true);
    try {
      await onSave(payload);
      setBaseline(values);
      setStatus("Saved.");
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSaving(false);
    }
  }

  return (
    <form className="form" onSubmit={submit} noValidate aria-label={label}>
      {error && <ErrorBox message={error} />}
      <div className="form-grid">
        {fields.map((f) => (
          <FieldInput key={f.key} f={f} idPrefix={id} value={values[f.key]}
            onChange={(v) => { setValues((cur) => ({ ...cur, [f.key]: v })); setStatus(null); }} />
        ))}
      </div>
      {fields.filter((f) => f.list).map((f) => (
        <datalist key={f.key} id={`${id}-${f.list}`}>{DATALISTS[f.list!].map((o) => <option key={o} value={o} />)}</datalist>
      ))}
      <div className="form-actions">
        <button type="submit" className="btn btn-primary" disabled={saving}>{saving ? "Saving…" : submitLabel}</button>
        {onCancel && <button type="button" className="btn btn-ghost" onClick={onCancel}>Cancel</button>}
        {dirty && !saving && <span className="muted small" role="status">Unsaved changes</span>}
        {status && !dirty && <span className="saved small" role="status">{status}</span>}
      </div>
    </form>
  );
}

// --- Sections ---

export const CONTACT_FIELDS: Field[] = [
  { key: "first_name", label: "First name", max: 100 }, { key: "middle_name", label: "Middle name", max: 100 },
  { key: "last_name", label: "Last name", max: 100 }, { key: "preferred_name", label: "Preferred name", max: 100 },
  { key: "email", label: "Email", type: "email", max: 254 }, { key: "phone", label: "Phone number", type: "tel", max: 40 },
  { key: "street_address", label: "Street address", max: 200, wide: true }, { key: "city", label: "City", max: 100 },
  { key: "region", label: "State or region", max: 100 }, { key: "postal_code", label: "ZIP or postal code", max: 20 },
  { key: "country", label: "Country", max: 100 },
];

export const QUESTION_FIELDS: Field[] = [
  { key: "work_authorized_us", label: "Authorized to work in the United States", type: "yesno" },
  { key: "requires_sponsorship", label: "Requires current or future visa sponsorship", type: "yesno" },
  { key: "willing_to_relocate", label: "Willing to relocate", type: "yesno" },
  { key: "preferred_workplace", label: "Preferred work arrangement", type: "select",
    options: [["", "Not answered"], ["remote", "Remote"], ["hybrid", "Hybrid"], ["onsite", "On-site"], ["flexible", "Flexible"]] },
  { key: "preferred_employment_type", label: "Preferred employment type", max: 40, list: "employment" },
  { key: "earliest_start_date", label: "Earliest available start date", type: "date" },
  { key: "notice_period", label: "Notice period", max: 100 },
  { key: "desired_compensation", label: "Desired compensation", max: 100 },
  { key: "preferred_locations", label: "Preferred work locations", type: "lines" },
];

export const LINK_KINDS: [string, string][] = [["linkedin", "LinkedIn"], ["github", "GitHub"], ["portfolio", "Portfolio"], ["website", "Personal website"], ["other", "Other"]];
export const LINK_FIELDS: Field[] = [
  { key: "kind", label: "Type", type: "select", options: LINK_KINDS, required: true },
  { key: "url", label: "URL", type: "url", required: true, max: 2048 },
  { key: "label", label: "Label", max: 100 },
];

export const EDUCATION_FIELDS: Field[] = [
  { key: "institution", label: "Institution", required: true, max: 200 },
  { key: "degree", label: "Degree type", max: 100, list: "degrees" },
  { key: "field_of_study", label: "Field of study", max: 200 },
  { key: "location", label: "Location", max: 200 },
  { key: "start_month", label: "Start month", type: "month" }, { key: "start_year", label: "Start year", type: "year" },
  { key: "end_month", label: "Graduation month", type: "month" }, { key: "end_year", label: "Graduation year", type: "year" },
  { key: "currently_attending", label: "Currently attending", type: "checkbox" },
  { key: "notes", label: "Additional notes", type: "textarea", max: 5000 },
];

export const EXPERIENCE_FIELDS: Field[] = [
  { key: "employer", label: "Employer", required: true, max: 200 }, { key: "title", label: "Job title", required: true, max: 200 },
  { key: "employment_type", label: "Employment type", max: 40, list: "employment" },
  { key: "workplace_type", label: "Work arrangement", type: "select",
    options: [["", "Not stated"], ["remote", "Remote"], ["hybrid", "Hybrid"], ["onsite", "On-site"]] },
  { key: "start_month", label: "Start month", type: "month" }, { key: "start_year", label: "Start year", type: "year" },
  { key: "end_month", label: "End month", type: "month" }, { key: "end_year", label: "End year", type: "year" },
  { key: "is_current", label: "I currently work here", type: "checkbox" },
  { key: "location", label: "Location", max: 200, wide: true },
  { key: "description", label: "Responsibilities and accomplishments", type: "textarea", max: 100000 },
  { key: "technologies", label: "Technologies used", type: "tags" },
];

export const PROJECT_FIELDS: Field[] = [
  { key: "name", label: "Project name", required: true, max: 200 },
  { key: "role", label: "Role or context", max: 200 },
  { key: "repository_url", label: "GitHub repository", type: "url", max: 2048, wide: true },
  { key: "demo_url", label: "Live demo", type: "url", max: 2048, wide: true },
  { key: "url", label: "Other link", type: "url", max: 2048, wide: true },
  { key: "start_month", label: "Start month", type: "month" }, { key: "start_year", label: "Start year", type: "year" },
  { key: "end_month", label: "End month", type: "month" }, { key: "end_year", label: "End year", type: "year" },
  { key: "is_ongoing", label: "Ongoing", type: "checkbox" },
  { key: "description", label: "Description and accomplishments", type: "textarea", max: 100000 },
  { key: "technologies", label: "Technologies used on this project", type: "tags" },
];
export const PROJECT_DATE_ERROR = "An ongoing project has no end date. Clear the end date or untick “Ongoing”.";

export const SKILL_FIELDS: Field[] = [
  { key: "name", label: "Skill", required: true, max: 100 },
  { key: "category", label: "Category", required: true, max: 100, list: "categories" },
  { key: "proficiency", label: "Proficiency", type: "select",
    options: [["", "Not stated"], ["beginner", "Beginner"], ["intermediate", "Intermediate"], ["advanced", "Advanced"], ["expert", "Expert"]] },
  { key: "years_experience", label: "Years of experience", type: "number" },
];

export const SECTION_LABELS: Record<ProfileSection, string> = {
  contact: "Contact information", links: "Professional links", education: "Education and qualifications",
  experience: "Professional experience", skills: "Technical skills", questions: "Common application questions",
};

const ym = (y: number | null, m: number | null) => (y == null ? null : m ? `${MONTH_NAMES[m - 1]} ${y}` : String(y));

export function dateRange(r: { start_year: number | null; start_month: number | null; end_year: number | null; end_month: number | null }, current: boolean, currentLabel: string): string {
  const start = ym(r.start_year, r.start_month);
  const end = current && r.end_year == null ? currentLabel : ym(r.end_year, r.end_month);
  if (!start && !end) return current ? currentLabel : "Dates not provided";
  return start ? `${start} – ${end ?? "?"}` : `${current ? "Expected" : "Until"} ${end}`;
}
