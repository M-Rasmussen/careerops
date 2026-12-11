import { useEffect, useState } from "react";
import { Link } from "react-router";
import { useData } from "../api/context";
import { ApiError } from "../api/errors";
import type {
  AccomplishmentSource, AccomplishmentTarget, DraftGap, DraftRequirement, EvidenceEntryInput, EvidenceEntryPreview,
  RequirementStatus,
} from "../types";

// Stage 2D.7A/2D.8A: the draft's gaps, classified against its own evidence, with "Add my experience": detailed experience
// in the applicant's own words (long-form), confirmed, saved to My Profile. Never changes this draft: new evidence
// reaches later drafts and job matching.

const LABELS: Record<RequirementStatus, string> = {
  partially_supported: "Partially supported", not_documented: "Not documented", not_demonstrated: "Not demonstrated",
  uncertain: "Needs review", supported_by_dates: "Dates support it",
};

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

type Step = { kind: "form" } | { kind: "preview"; preview: EvidenceEntryPreview } | { kind: "saved"; created: boolean; skills: string[] };

const MAX_BODY = 20_000;
const MAX_EXTRA = 5_000;

function AddExperience({ requirement, onClose }: { requirement: DraftRequirement; onClose: () => void }) {
  const adapter = useData();
  const [targets, setTargets] = useState<AccomplishmentTarget[] | null>(null);
  const [source, setSource] = useState<AccomplishmentSource>("experience");
  const [recordId, setRecordId] = useState("");
  const [group, setGroup] = useState("");
  const [body, setBody] = useState("");
  const [technologies, setTechnologies] = useState("");
  const [result, setResult] = useState("");
  const [context, setContext] = useState("");
  const [step, setStep] = useState<Step>({ kind: "form" });
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [added, setAdded] = useState<string[]>([]);
  const [key] = useState(() => crypto.randomUUID()); // one entry per opened form: a repeated click saves it once

  useEffect(() => {
    adapter.evidenceTargets().then(setTargets, (e: Error) => setError(e.message));
  }, [adapter]);

  const records = (targets ?? []).filter((t) => t.source === source);
  const record = records.find((t) => t.id === recordId);
  const techList = technologies.split(",").map((t) => t.trim()).filter(Boolean);
  const input = (): EvidenceEntryInput => ({
    source, record_id: recordId, group: group || null, body, requirement: requirement.requirement,
    technologies: techList, result: result.trim() ? result : null, context: context.trim() ? context : null,
  });

  async function run(fn: () => Promise<void>) {
    setBusy(true);
    setError(null);
    try { await fn(); } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }

  const preview = () => run(async () => {
    if (!recordId) throw new Error(`Choose ${source === "experience" ? "an employer" : "a project"}.`);
    if (!body.trim()) throw new Error("Describe your experience.");
    setConfirmed(false);
    setStep({ kind: "preview", preview: await adapter.previewEvidence(input()) });
  });

  const save = (p: EvidenceEntryPreview) => run(async () => {
    try {
      const saved = await adapter.saveEvidence({ ...input(), base_sha256: p.base_sha256, idempotency_key: key, confirmed: true });
      setStep({ kind: "saved", created: saved.saved, skills: p.new_skills });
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
          <label>Describe your experience *
            <span className="muted small" id="describe-help">Describe what you worked on, what you personally contributed, the
              technologies involved, technical decisions, and the results. Include as much detail as needed. CareerOps will
              select relevant information when preparing resumes and matching jobs.</span>
            <textarea value={body} maxLength={MAX_BODY} rows={10} aria-describedby="describe-help"
              onChange={(e) => setBody(e.target.value)} />
            <span className="muted small">{body.length.toLocaleString()} / {MAX_BODY.toLocaleString()} characters</span>
          </label>
          <label>Technologies used <span className="muted small">(optional, comma-separated)</span>
            <input value={technologies} onChange={(e) => setTechnologies(e.target.value)} />
          </label>
          <label>Result or impact <span className="muted small">(optional; numbers aren't required)</span>
            <textarea value={result} maxLength={MAX_EXTRA} rows={3} onChange={(e) => setResult(e.target.value)} />
          </label>
          <label>Additional context <span className="muted small">(optional, such as approximate dates)</span>
            <textarea value={context} maxLength={MAX_EXTRA} rows={2} onChange={(e) => setContext(e.target.value)} />
          </label>
          <div className="actions">
            <button type="submit" className="btn btn-small" disabled={busy || !targets}>Preview</button>
            <button type="button" className="btn btn-small" onClick={onClose}>Cancel</button>
          </div>
        </form>
      )}
      {step.kind === "preview" && (
        <div aria-label="Confirm experience" role="group">
          <dl className="facts">
            <dt>{source === "experience" ? "Employer" : "Project"}</dt><dd>{step.preview.record_name}</dd>
            {step.preview.group && <><dt>Client/context</dt><dd>{step.preview.group}</dd></>}
          </dl>
          <p className="small"><strong>Your experience, as it will be saved:</strong></p>
          <blockquote className="proposed" aria-label="Experience to save">{body.trim()}</blockquote>
          {(techList.length > 0 || result.trim() || context.trim()) && (
            <dl className="facts">
              {techList.length > 0 && <><dt>Technologies</dt><dd>{techList.join(", ")}</dd></>}
              {result.trim() && <><dt>Result</dt><dd className="proposed-text">{result.trim()}</dd></>}
              {context.trim() && <><dt>Context</dt><dd className="proposed-text">{context.trim()}</dd></>}
            </dl>
          )}
          <details className="small">
            <summary>How resumes and matching will read it ({step.preview.statements.length} statements)</summary>
            <ol className="reasons statements">{step.preview.statements.map((t, i) => <li key={i}>{t}</li>)}</ol>
          </details>
          {step.preview.issues.length > 0 && (
            <ul className="reasons">{step.preview.issues.map((i) => (
              <li key={i.code} role={i.severity === "blocking" ? "alert" : undefined}>
                <strong>{i.severity === "blocking" ? "Can't save" : "Check"}:</strong> {i.message}</li>
            ))}</ul>
          )}
          {!step.preview.blocked && (
            <label className="small"><input type="checkbox" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />{" "}
              This is accurate, it's my own work, and it should be added to My Profile. (CareerOps saves it as written and
              doesn't verify it.)</label>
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
            {step.created ? "" : "(It was already saved.) "}It will be available to future resume drafts and job matching;
            this draft keeps the evidence it was generated from. <Link to="/profile">View in My Profile</Link></p>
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
