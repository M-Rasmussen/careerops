import { useEffect, useState } from "react";
import { Link } from "react-router";
import { useData } from "../api/context";
import { ApiError } from "../api/errors";
import type {
  AccomplishmentInput, AccomplishmentPreview, AccomplishmentSaved, AccomplishmentSource, AccomplishmentTarget, DraftGap,
  DraftRequirement, RequirementStatus,
} from "../types";

// Stage 2D.7A: the draft's gaps, classified against its own evidence, with "Add my experience" (one accomplishment, in
// the applicant's own words, confirmed, saved to My Profile). Never changes this draft: new evidence reaches later drafts.

const LABELS: Record<RequirementStatus, string> = {
  partially_supported: "Partially supported", not_documented: "Not documented", not_demonstrated: "Not demonstrated",
  uncertain: "Needs review", supported_by_dates: "Dates support it",
};
const MAX = 300;

export function RequirementsToVerify({ requirements, gaps }: { requirements?: DraftRequirement[] | null; gaps: DraftGap[] }) {
  const items: DraftRequirement[] = requirements ?? gaps.map((g) => ({
    ...g, status: "uncertain", explanation: "Not classified.", evidence: [], duration: null }));
  return (
    <section aria-label="Requirements to Verify" className="requirements">
      <h4>Requirements to Verify</h4>
      {items.length === 0 ? <p className="muted small">None listed. That doesn't mean every requirement is met.</p> : (
        <>
          <p className="muted small">The draft couldn't support these with your saved evidence. That's about what your
            profile shows, not about what you can do.</p>
          <ul className="requirement-list">{items.map((r, i) => <Requirement key={i} r={r} />)}</ul>
        </>
      )}
    </section>
  );
}

function Requirement({ r }: { r: DraftRequirement }) {
  const [open, setOpen] = useState(false);
  return (
    <li aria-label={r.requirement}>
      <div className="requirement-head">
        <strong>{r.requirement}</strong> <span className={`badge requirement-${r.status}`}>{LABELS[r.status]}</span>
      </div>
      <p className="small">{r.explanation}</p>
      {r.note && <p className="muted small">Draft note: {r.note}</p>}
      {r.evidence.length > 0 && (
        <details className="small"><summary>Related evidence ({r.evidence.length})</summary>
          <ul className="reasons">{r.evidence.map((e) => <li key={e.id}>{e.record_name}: {e.text}</li>)}</ul>
        </details>
      )}
      {!open ? (
        <button type="button" className="btn btn-small" onClick={() => setOpen(true)}>Add my experience</button>
      ) : <AddExperience requirement={r} onClose={() => setOpen(false)} />}
    </li>
  );
}

type Step = { kind: "form" } | { kind: "preview"; preview: AccomplishmentPreview } | { kind: "saved"; saved: AccomplishmentSaved; skills: string[] };

function AddExperience({ requirement, onClose }: { requirement: DraftRequirement; onClose: () => void }) {
  const adapter = useData();
  const [targets, setTargets] = useState<AccomplishmentTarget[] | null>(null);
  const [source, setSource] = useState<AccomplishmentSource>("experience");
  const [recordId, setRecordId] = useState("");
  const [group, setGroup] = useState("");
  const [action, setAction] = useState("");
  const [technologies, setTechnologies] = useState("");
  const [result, setResult] = useState("");
  const [context, setContext] = useState("");
  const [step, setStep] = useState<Step>({ kind: "form" });
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [added, setAdded] = useState<string[]>([]);

  useEffect(() => {
    adapter.accomplishmentTargets().then(setTargets, (e: Error) => setError(e.message));
  }, [adapter]);

  const records = (targets ?? []).filter((t) => t.source === source);
  const record = records.find((t) => t.id === recordId);
  const input = (): AccomplishmentInput => ({
    source, record_id: recordId, group: group || null, action, requirement: requirement.requirement,
    technologies: technologies.split(",").map((t) => t.trim()).filter(Boolean), result: result || null, context: context || null,
  });

  async function run(fn: () => Promise<void>) {
    setBusy(true);
    setError(null);
    try { await fn(); } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }

  const preview = () => run(async () => {
    if (!recordId) throw new Error(`Choose ${source === "experience" ? "an employer" : "a project"}.`);
    if (!action.trim()) throw new Error("Describe what you personally did.");
    setConfirmed(false);
    setStep({ kind: "preview", preview: await adapter.previewAccomplishment(input()) });
  });

  const save = (p: AccomplishmentPreview) => run(async () => {
    try {
      const saved = await adapter.saveAccomplishment({ ...input(), base_sha256: p.base_sha256, confirmed: true });
      setStep({ kind: "saved", saved, skills: p.new_skills });
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) setStep({ kind: "form" });
      throw e;
    }
  });

  const addSkill = (name: string) => run(async () => {
    await adapter.createProfileRecord("skills", { name, category: "Technical" });
    setAdded((a) => [...a, name]);
  });

  return (
    <div className="add-experience" role="group" aria-label={`Add my experience: ${requirement.requirement}`}>
      {error && <p className="error small" role="alert">{error}</p>}
      {step.kind === "form" && (
        <form aria-label="Add my experience" onSubmit={(e) => { e.preventDefault(); void preview(); }}>
          <p className="muted small">Describe a real example from your own work. It's saved to My Profile as you write it, for
            future resume drafts; CareerOps doesn't rewrite or verify it.</p>
          <fieldset className="inline-choice">
            <legend>Experience source</legend>
            {(["experience", "projects"] as const).map((s) => (
              <label key={s}><input type="radio" name="source" checked={source === s}
                onChange={() => { setSource(s); setRecordId(""); setGroup(""); }} />
                {s === "experience" ? "Professional experience" : "Personal project"}</label>
            ))}
          </fieldset>
          {targets && records.length === 0 ? (
            <p className="small">No {source === "experience" ? "employment records" : "projects"} in My Profile yet.{" "}
              <Link to="/profile">Add one in My Profile</Link>, then come back.</p>
          ) : (
            <label>Employer or project
              <select value={recordId} onChange={(e) => { setRecordId(e.target.value); setGroup(""); }} disabled={!targets}>
                <option value="">Choose…</option>
                {records.map((t) => <option key={t.id} value={t.id}>{t.name}{t.title ? ` — ${t.title}` : ""}</option>)}
              </select>
            </label>
          )}
          {record && record.groups.length > 0 && (
            <label>Client/context
              <select value={group} onChange={(e) => setGroup(e.target.value)}>
                <option value="">None (not under a client)</option>
                {record.groups.map((g) => <option key={g} value={g}>{g}</option>)}
              </select>
            </label>
          )}
          <label>What did you personally do? *
            <textarea value={action} maxLength={MAX} rows={3} onChange={(e) => setAction(e.target.value)} />
          </label>
          <label>Technologies used <span className="muted small">(optional, comma-separated)</span>
            <input value={technologies} onChange={(e) => setTechnologies(e.target.value)} />
          </label>
          <label>Result or impact <span className="muted small">(optional; numbers aren't required)</span>
            <input value={result} maxLength={MAX} onChange={(e) => setResult(e.target.value)} />
          </label>
          <label>Additional context <span className="muted small">(optional)</span>
            <input value={context} maxLength={MAX} onChange={(e) => setContext(e.target.value)} />
          </label>
          <div className="actions">
            <button type="submit" className="btn btn-small" disabled={busy || !targets}>Preview</button>
            <button type="button" className="btn btn-small" onClick={onClose}>Cancel</button>
          </div>
        </form>
      )}
      {step.kind === "preview" && (
        <div aria-label="Confirm accomplishment" role="group">
          <dl className="facts">
            <dt>{source === "experience" ? "Employer" : "Project"}</dt><dd>{step.preview.record_name}</dd>
            {step.preview.group && <><dt>Client/context</dt><dd>{step.preview.group}</dd></>}
          </dl>
          <p className="small"><strong>Proposed accomplishment:</strong></p>
          <blockquote className="proposed">{step.preview.text}</blockquote>
          {step.preview.issues.length > 0 && (
            <ul className="reasons">{step.preview.issues.map((i) => (
              <li key={i.code} role={i.severity === "blocking" ? "alert" : undefined}>
                <strong>{i.severity === "blocking" ? "Can't save" : "Check"}:</strong> {i.message}</li>
            ))}</ul>
          )}
          {!step.preview.blocked && (
            <label className="small"><input type="checkbox" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />{" "}
              This is accurate, it's my own work, and it should be added to My Profile.</label>
          )}
          <div className="actions">
            <button type="button" className="btn btn-small btn-primary" disabled={busy || !confirmed || step.preview.blocked}
              onClick={() => void save(step.preview)}>Confirm and save</button>
            <button type="button" className="btn btn-small" disabled={busy} onClick={() => setStep({ kind: "form" })}>Edit</button>
            <button type="button" className="btn btn-small" disabled={busy} onClick={onClose}>Cancel</button>
          </div>
        </div>
      )}
      {step.kind === "saved" && (
        <div>
          <p className="small" role="status"><strong>Experience saved to My Profile.</strong>{" "}
            {step.saved.saved ? "" : "(It was already there.) "}It will be available to future resume drafts; this draft keeps
            the evidence it was generated from. <Link to="/profile">View in My Profile</Link></p>
          <p className="muted small">Create a new resume version to use this experience.</p>
          {step.skills.length > 0 && (
            <p className="small">Not in your Skills yet:{" "}
              {step.skills.map((s) => added.includes(s) ? <span key={s} className="muted">{s} (added) </span> : (
                <button key={s} type="button" className="btn btn-small" disabled={busy} onClick={() => void addSkill(s)}>Add {s} to Skills</button>
              ))}
            </p>
          )}
          <button type="button" className="btn btn-small" onClick={onClose}>Close</button>
        </div>
      )}
    </div>
  );
}
