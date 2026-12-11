// Resume import on My profile: Upload → Review (edit, include/exclude, resolve conflicts) → Confirm. Nothing is
// written to the profile until "Confirm import"; the server re-validates every value.
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useData } from "../api/context";
import { ErrorBox } from "../components/ui";
import {
  CONTACT_FIELDS, EDUCATION_FIELDS, EXPERIENCE_FIELDS, FieldsForm, LINK_FIELDS, LINK_KINDS, SKILL_FIELDS, dateError, dateRange,
  type Field, type Payload,
} from "../components/ProfileFields";
import type {
  ImportedCollection, ResumeContactSuggestion, ResumeImportRequest, ResumeImportResult, ResumePreview, ResumeRecordSuggestion,
} from "../types";

export const MAX_RESUME_BYTES = 5 * 1024 * 1024; // matches the API defaults (RESUME_MAX_BYTES, DOCUMENT_MAX_BYTES)
const COLLECTIONS: ImportedCollection[] = ["links", "education", "experience", "skills"];
const TITLES: Record<ImportedCollection, string> = { links: "Professional links", education: "Education", experience: "Employment history", skills: "Skills" };
const FIELDS: Record<ImportedCollection, Field[]> = { links: LINK_FIELDS, education: EDUCATION_FIELDS, experience: EXPERIENCE_FIELDS, skills: SKILL_FIELDS };
const CHECKS: Record<ImportedCollection, ((p: Payload) => string | null) | undefined> = {
  links: undefined, education: (p) => dateError(p), experience: (p) => dateError(p, "is_current"), skills: undefined,
};
const contactLabel = (field: string) => CONTACT_FIELDS.find((f) => f.key === field)?.label ?? field;

type ContactChoice = "add" | "keep" | "replace" | "skip";
type RecordAction = "add" | "update" | "skip";
interface ContactItem { s: ResumeContactSuggestion; value: string; choice: ContactChoice }
interface RecordItem { s: ResumeRecordSuggestion; record: Payload; action: RecordAction }
type Review = { contact: ContactItem[] } & Record<ImportedCollection, RecordItem[]>;

/** Client-side checks before upload; the server checks the content again (type is decided by content, not name). */
export function resumeFileProblem(file: File, noun = "resume"): string | null {
  const name = file.name.toLowerCase();
  if (name.endsWith(".doc")) return `Legacy .doc files aren't supported. Save the ${noun} as .docx or PDF.`;
  if (!name.endsWith(".pdf") && !name.endsWith(".docx")) return "Choose a PDF or DOCX file.";
  if (file.size === 0) return "The file is empty.";
  if (file.size > MAX_RESUME_BYTES) return "The file is larger than 5 MB. Choose a smaller PDF or DOCX.";
  return null;
}

const fileType = (name: string) => (name.toLowerCase().endsWith(".pdf") ? "PDF" : name.toLowerCase().endsWith(".docx") ? "Word document (DOCX)" : "Unknown");
const fileSize = (n: number) => (n < 1024 * 1024 ? `${Math.max(1, Math.round(n / 1024))} KB` : `${(n / 1024 / 1024).toFixed(1)} MB`);

/** Safe defaults: existing profile values win; uncertain suggestions start excluded. Nothing is decided silently. */
function initialReview(p: ResumePreview): Review {
  return {
    contact: p.contact.map((s) => ({
      s, value: s.value, choice: s.same ? "keep" : s.existing == null ? (s.status === "found" ? "add" : "skip") : "keep",
    })),
    ...Object.fromEntries(COLLECTIONS.map((c) => [c, p[c].map((s): RecordItem => ({
      s, record: { ...s.record }, action: s.match ? "skip" : s.status === "found" ? "add" : "skip",
    }))])) as Record<ImportedCollection, RecordItem[]>,
  };
}

function buildRequest(r: Review, key: string): ResumeImportRequest {
  const contact = Object.fromEntries(r.contact.filter((c) => (c.choice === "add" || c.choice === "replace") && c.value.trim()).map((c) => [c.s.field, c.value.trim()]));
  const records = (c: ImportedCollection) => r[c].filter((i) => i.action !== "skip").map((i) =>
    i.action === "update" ? { action: "update" as const, target_id: i.s.match!.id, record: i.record } : { action: "add" as const, record: i.record });
  return { idempotency_key: key, contact, links: records("links"), education: records("education"), experience: records("experience"), skills: records("skills") };
}

function recordTitle(c: ImportedCollection, r: Payload): string {
  if (c === "links") return `${LINK_KINDS.find(([k]) => k === r.kind)?.[1] ?? "Link"}: ${r.url}`;
  if (c === "education") return String(r.institution || "Institution not found");
  if (c === "experience") return `${r.title || "Title not found"} · ${r.employer || "Employer not found"}`;
  return String(r.name);
}

function recordDetail(c: ImportedCollection, r: Payload): ReactNode {
  const dates = r as { start_year: number | null; start_month: number | null; end_year: number | null; end_month: number | null };
  if (c === "education") {
    return [[r.degree, r.field_of_study].filter(Boolean).join(", ") || "Degree not found", dateRange(dates, Boolean(r.currently_attending), "Attending"), r.location]
      .filter(Boolean).join(" · ");
  }
  if (c === "experience") {
    return (
      <>
        {[dateRange(dates, Boolean(r.is_current), "Present"), r.location, r.workplace_type].filter(Boolean).join(" · ")}
        {Boolean(r.description) && <div className="multiline">{String(r.description)}</div>}
        {(r.technologies as string[]).length > 0 && <div>Technologies: {(r.technologies as string[]).join(", ")}</div>}
      </>
    );
  }
  if (c === "skills") return [r.category, r.proficiency, r.years_experience != null && `${r.years_experience} years`].filter(Boolean).join(" · ");
  return r.label ? String(r.label) : null;
}

function Evidence({ s }: { s: { evidence: string; section: string | null; status: string; notes: string[] } }) {
  return (
    <>
      {s.status === "needs_review" && <span className="badge badge-review-needed">Needs review</span>}
      {s.notes.map((n) => <p key={n} className="small warn-text">{n}</p>)}
      <details className="evidence">
        <summary>Source text{s.section ? ` (${s.section})` : ""}</summary>
        <pre>{s.evidence}</pre>
      </details>
    </>
  );
}

interface Props {
  onImported: (result: ResumeImportResult) => void;
  onClose: () => void;
  onDirty: (id: string, dirty: boolean) => void;
  /** Unsaved edits elsewhere on My profile (the contact form is reloaded with the imported values). */
  otherDirty?: boolean;
}

export function ResumeImport({ onImported, onClose, onDirty, otherDirty = false }: Props) {
  const data = useData();
  const demo = data.mode === "demo";
  const [stage, setStage] = useState<"upload" | "review" | "confirm">("upload");
  const [file, setFile] = useState<File | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState<ResumePreview | null>(null);
  const [review, setReview] = useState<Review | null>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const attempt = useRef<{ body: string; key: string } | null>(null);
  const headingRef = useRef<HTMLHeadingElement>(null);

  useEffect(() => onDirty("resume-import", review !== null), [review, onDirty]);
  useEffect(() => () => onDirty("resume-import", false), [onDirty]);
  useEffect(() => headingRef.current?.focus(), [stage]);

  async function extract(f: File | null) {
    setError(null);
    setBusy(true);
    try {
      const p = await data.previewResume(f ?? new File([], "sample-resume.pdf"));
      setPreview(p);
      setReview(initialReview(p));
      setStage("review");
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  function choose(f: File | null) {
    setFile(f);
    setError(null);
    setProblem(f ? resumeFileProblem(f) : null);
  }

  const request = useMemo(() => review && buildRequest(review, ""), [review]);
  const counts = request && {
    contact: Object.keys(request.contact).length,
    ...Object.fromEntries(COLLECTIONS.map((c) => [c, request[c].length])),
  } as Record<"contact" | ImportedCollection, number>;
  const selected = counts ? Object.values(counts).reduce((a, b) => a + b, 0) : 0;

  async function confirm() {
    if (!review) return;
    if (otherDirty && !window.confirm("You have unsaved edits on My profile. The import reloads your profile, so those edits will be lost. Import anyway?")) return;
    const body = JSON.stringify(buildRequest(review, ""));
    // Same selections → same key, so a retry after a timeout can't import twice.
    if (attempt.current?.body !== body) attempt.current = { body, key: crypto.randomUUID() };
    setError(null);
    setBusy(true);
    try {
      const result = await data.importResume(buildRequest(review, attempt.current.key));
      setReview(null);
      onImported(result);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const update = (fn: (r: Review) => Review) => setReview((r) => (r ? fn(r) : r));
  const setContact = (i: number, patch: Partial<ContactItem>) =>
    update((r) => ({ ...r, contact: r.contact.map((c, j) => (j === i ? { ...c, ...patch } : c)) }));
  const setRecord = (c: ImportedCollection, i: number, patch: Partial<RecordItem>) =>
    update((r) => ({ ...r, [c]: r[c].map((x, j) => (j === i ? { ...x, ...patch } : x)) }));

  const heading = (text: string) => <h2 id="import-h" ref={headingRef} tabIndex={-1}>{text}</h2>;

  if (stage === "upload") {
    return (
      <section className="card import" aria-labelledby="import-h">
        {heading("Import resume")}
        <p className="muted small">
          PDF or DOCX, up to 5 MB. The file is read on this computer only: it isn't stored, and it isn't sent to an AI or any other
          service. You review everything before anything is added to your profile.
        </p>
        {demo ? (
          <p className="notice">Demo: uses a recorded extraction of a fictional resume. No file is uploaded or read.</p>
        ) : (
          <label className="file-pick">
            Resume file (PDF or DOCX)
            <input type="file" accept=".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
              onChange={(e) => choose(e.target.files?.[0] ?? null)} />
          </label>
        )}
        {file && !demo && (
          <dl className="file-info">
            <dt>File</dt><dd>{file.name}</dd>
            <dt>Type</dt><dd>{fileType(file.name)}</dd>
            <dt>Size</dt><dd>{fileSize(file.size)}</dd>
          </dl>
        )}
        {problem && <ErrorBox message={problem} />}
        {error && <ErrorBox message={error} onRetry={busy ? undefined : () => void extract(file)} />}
        {busy && <p role="status" className="muted">Reading your resume…</p>}
        <div className="form-actions">
          <button type="button" className="btn btn-primary" disabled={busy || (!demo && (!file || problem !== null))} onClick={() => void extract(file)}>
            {demo ? "Use the sample resume" : "Extract information"}
          </button>
          <button type="button" className="btn btn-ghost" onClick={onClose} disabled={busy}>Cancel</button>
        </div>
      </section>
    );
  }

  if (!preview || !review || !counts) return null;

  const discard = () => {
    if (window.confirm("Discard this resume import? Nothing has been added to your profile.")) {
      setReview(null);
      onClose();
    }
  };

  if (stage === "confirm") {
    const setFields = review.contact.filter((c) => c.choice === "add").map((c) => contactLabel(c.s.field));
    const replaced = review.contact.filter((c) => c.choice === "replace").map((c) => contactLabel(c.s.field));
    const n = (c: ImportedCollection, a: RecordAction) => review[c].filter((i) => i.action === a).length;
    return (
      <section className="card import" aria-labelledby="import-h">
        {heading("Confirm import")}
        <p>These changes will be made to your profile. Everything else stays as it is; nothing is deleted.</p>
        <ul className="import-summary">
          <li>Contact information: {setFields.length || replaced.length
            ? [setFields.length && `add ${setFields.join(", ")}`, replaced.length && `replace ${replaced.join(", ")}`].filter(Boolean).join("; ")
            : "no changes"}</li>
          {COLLECTIONS.map((c) => (
            <li key={c}>{TITLES[c]}: {n(c, "add") || n(c, "update") ? [n(c, "add") && `add ${n(c, "add")}`, n(c, "update") && `update ${n(c, "update")}`].filter(Boolean).join(", ") : "no changes"}</li>
          ))}
        </ul>
        <p className="muted small">Exact duplicates of records already in your profile are skipped automatically.</p>
        {selected === 0 && <p className="warn-text">Nothing is selected. Go back to the review to include something.</p>}
        {error && <ErrorBox message={`Nothing was imported: ${error}`} />}
        <div className="form-actions">
          <button type="button" className="btn btn-primary" disabled={busy || selected === 0} onClick={() => void confirm()}>
            {busy ? "Importing…" : error ? "Try again" : "Confirm import"}
          </button>
          <button type="button" className="btn" disabled={busy} onClick={() => { setError(null); setStage("review"); }}>Back to review</button>
          <button type="button" className="btn btn-ghost" disabled={busy} onClick={discard}>Cancel import</button>
        </div>
      </section>
    );
  }

  return (
    <section className="card import" aria-labelledby="import-h">
      {heading("Review resume import")}
      <p className="muted small">
        {file ? `${file.name} · ` : ""}{preview.file.kind.toUpperCase()}{preview.file.pages ? ` · ${preview.file.pages} page(s)` : ""}.
        Found by fixed rules (not AI): check every value, fix anything wrong, and choose what to import. Items marked
        “Needs review” start excluded.
      </p>
      {preview.warnings.map((w) => <p key={w} className="notice notice-warn">{w}</p>)}

      <h3>1. Contact information</h3>
      {review.contact.length === 0 ? <p className="muted">No contact details found.</p> : (
        <ul className="records">
          {review.contact.map((c, i) => {
            const label = contactLabel(c.s.field);
            return (
              <li key={c.s.field} className="record import-item">
                <div className="record-main">
                  <label>{label} from resume
                    <input value={c.value} maxLength={c.s.field === "email" ? 254 : 100} disabled={c.s.same}
                      onChange={(e) => setContact(i, { value: e.target.value })} />
                  </label>
                  <div className="small">In your profile: {c.s.existing ?? <span className="muted">empty</span>}{c.s.same && " (same)"}</div>
                  <Evidence s={c.s} />
                </div>
                <div className="record-actions">
                  {c.s.same ? <span className="muted small">Already in your profile</span> : (
                    <select aria-label={`Action for ${label}`} value={c.choice} onChange={(e) => setContact(i, { choice: e.target.value as ContactChoice })}>
                      {c.s.existing == null
                        ? <><option value="add">Add to profile</option><option value="skip">Skip</option></>
                        : <><option value="keep">Keep existing</option><option value="replace">Replace with resume value</option><option value="skip">Skip</option></>}
                    </select>
                  )}
                </div>
              </li>
            );
          })}
        </ul>
      )}

      {COLLECTIONS.map((c, n) => (
        <div key={c}>
          <h3>{n + 2}. {TITLES[c]}</h3>
          {review[c].length === 0 ? <p className="muted">Nothing found.</p> : (
            <ul className="records">
              {review[c].map((item, i) => {
                const title = recordTitle(c, item.record);
                return (
                  <li key={item.s.key} className={`record import-item${item.action === "skip" ? " excluded" : ""}`}>
                    {editing === item.s.key ? (
                      <FieldsForm id={`import-${item.s.key}`} label={`Edit ${title}`} fields={FIELDS[c]} initial={item.record}
                        check={CHECKS[c]} submitLabel="Use these values" onDirty={onDirty} onCancel={() => setEditing(null)}
                        onSave={async (payload) => { setRecord(c, i, { record: { ...item.record, ...payload } }); setEditing(null); }} />
                    ) : (
                      <>
                        <div className="record-main">
                          <strong>{title}</strong>
                          <div className="muted small">{recordDetail(c, item.record)}</div>
                          {item.s.match && (
                            <p className="small">
                              {item.s.match.identical ? "Already in your profile: " : "Possibly already in your profile: "}{item.s.match.summary}
                            </p>
                          )}
                          <Evidence s={item.s} />
                        </div>
                        <div className="record-actions">
                          <select aria-label={`Action for ${title}`} value={item.action} onChange={(e) => setRecord(c, i, { action: e.target.value as RecordAction })}>
                            <option value="add">{item.s.match ? "Add as new" : "Include"}</option>
                            {item.s.match && <option value="update">Update existing</option>}
                            <option value="skip">{item.s.match ? "Skip" : "Exclude"}</option>
                          </select>
                          <button type="button" className="btn btn-small" disabled={editing !== null} onClick={() => setEditing(item.s.key)}>
                            Edit<span className="sr-only"> {title}</span>
                          </button>
                        </div>
                      </>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      ))}

      <h3>6. Unrecognized or uncertain information</h3>
      <p className="muted small">Not imported. Copy anything useful into your profile by hand.</p>
      {preview.unrecognized.length === 0 ? <p className="muted">None.</p> : (
        <ul className="records">
          {preview.unrecognized.map((u, i) => <li key={i} className="record"><div className="record-main"><strong>{u.section}</strong><pre className="evidence-text">{u.text}</pre></div></li>)}
        </ul>
      )}
      <details className="evidence">
        <summary>Full extracted text</summary>
        <pre>{preview.text}</pre>
      </details>

      <div className="form-actions">
        <button type="button" className="btn btn-primary" disabled={editing !== null} onClick={() => setStage("confirm")}>
          Review changes ({selected} selected)
        </button>
        <button type="button" className="btn btn-ghost" onClick={discard}>Cancel import</button>
      </div>
    </section>
  );
}
