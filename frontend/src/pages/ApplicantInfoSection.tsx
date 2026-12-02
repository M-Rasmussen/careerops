// Applicant information on the Application Preparation page: this application's own copy of My Profile. Edits are
// saved to this application only (explicit Save buttons, like My Profile); "Refresh from My Profile" copies only
// the values the user selects.
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { Link } from "react-router";
import { useData } from "../api/context";
import { useAsync } from "../hooks/useAsync";
import { ErrorBox, Loading } from "../components/ui";
import { CONTACT_FIELDS, FieldsForm, QUESTION_FIELDS, SECTION_LABELS, type Payload } from "../components/ProfileFields";
import { CompletenessList, RecordSection, SPECS, useUnsavedWarning } from "../components/ProfileSections";
import { formatTimestamp } from "../dates";
import type {
  ApplicantInfo, ApplicantInfoComparison, ApplicantInfoUpdate, ApplicantSnapshot, ProfileCollection, RecordDifference, SnapshotRecord,
} from "../types";

const COLLECTIONS: ProfileCollection[] = ["links", "education", "experience", "projects", "skills"];
const FIELD_LABELS = Object.fromEntries([...CONTACT_FIELDS, ...QUESTION_FIELDS].map((f) => [f.key, f.label]));

function show(v: unknown): string {
  if (v === null || v === undefined || v === "" || (Array.isArray(v) && v.length === 0)) return "Not provided";
  if (v === true) return "Yes";
  if (v === false) return "No";
  return Array.isArray(v) ? v.join("; ") : String(v);
}

const recordName = (c: ProfileCollection, r: Record<string, unknown>) =>
  (SPECS[c].name as (x: Record<string, unknown>) => string)(r);

/** Compare with My Profile, pick what to copy, confirm. Unselected values stay as they are in this application. */
function RefreshFromProfile({ applicationId, onApplied, onClose }: { applicationId: string; onApplied: (i: ApplicantInfo) => void; onClose: () => void }) {
  const data = useData();
  const diff = useAsync(() => data.compareApplicantInfo(applicationId), [data, applicationId]);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const toggle = (key: string) => setPicked((s) => { const n = new Set(s); if (n.has(key)) n.delete(key); else n.add(key); return n; });

  async function apply(d: ApplicantInfoComparison) {
    if (!window.confirm(`Copy ${picked.size} selected ${picked.size === 1 ? "item" : "items"} from My Profile into this application? Everything else stays as it is.`)) return;
    const of = (prefix: string) => [...picked].filter((k) => k.startsWith(`${prefix}:`)).map((k) => k.slice(prefix.length + 1));
    setBusy(true);
    setError(null);
    try {
      onApplied(await data.refreshApplicantInfo(applicationId, {
        version: d.version, fields: of("field"), links: of("links"), education: of("education"), experience: of("experience"),
        skills: of("skills"), projects: of("projects"),
      }));
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const box = (key: string, label: ReactNode) => (
    <label className="check" key={key}><input type="checkbox" checked={picked.has(key)} onChange={() => toggle(key)} /><span>{label}</span></label>
  );
  const recordLine = (c: ProfileCollection, d: RecordDifference) => {
    if (d.change === "not_in_profile") {
      return <li key={d.source_id} className="muted small">{recordName(c, d.application!)}: no longer in My Profile (kept here).</li>;
    }
    const name = recordName(c, d.profile!);
    return (
      <li key={d.source_id}>
        {box(`${c}:${d.source_id}`, d.change === "new" ? <>Add <strong>{name}</strong> from My Profile</> : <>Replace this application's <strong>{recordName(c, d.application!)}</strong> with My Profile's version</>)}
        {d.change === "changed" && (
          <details className="evidence">
            <summary>Compare</summary>
            <div className="compare-grid">
              <div><strong>This application</strong>{(SPECS[c].summary as (x: Record<string, unknown>) => ReactNode)(d.application!)}</div>
              <div><strong>My Profile</strong>{(SPECS[c].summary as (x: Record<string, unknown>) => ReactNode)(d.profile!)}</div>
            </div>
          </details>
        )}
      </li>
    );
  };

  return (
    <section className="card" aria-labelledby="refresh-h">
      <h2 id="refresh-h">Refresh from My Profile</h2>
      {diff.loading && <Loading what="the comparison" />}
      {diff.error && <ErrorBox message={`Couldn't compare with My Profile: ${diff.error}`} onRetry={diff.reload} />}
      {diff.data && (() => {
        const d = diff.data;
        const total = d.fields.length + COLLECTIONS.reduce((n, c) => n + d[c].length, 0);
        if (total === 0) return <p role="status">Everything here matches My Profile.</p>;
        return (
          <>
            <p className="muted small">Choose what to copy from My Profile. Anything you don't select, including edits made for this application, stays as it is.</p>
            {d.fields.length > 0 && (
              <>
                <h3>Details and answers</h3>
                <ul className="refresh-list">
                  {d.fields.map((f) => (
                    <li key={f.field}>{box(`field:${f.field}`, <><strong>{FIELD_LABELS[f.field] ?? f.field}</strong>: {show(f.application)} → {show(f.profile)}</>)}</li>
                  ))}
                </ul>
              </>
            )}
            {COLLECTIONS.filter((c) => d[c].length > 0).map((c) => (
              <div key={c}>
                <h3>{SPECS[c].title}</h3>
                <ul className="refresh-list">{d[c].map((r) => recordLine(c, r))}</ul>
              </div>
            ))}
            {error && <ErrorBox message={error} />}
          </>
        );
      })()}
      <div className="form-actions">
        {diff.data && <button type="button" className="btn btn-primary" disabled={busy || picked.size === 0} onClick={() => void apply(diff.data!)}>
          {busy ? "Copying…" : `Copy ${picked.size} selected`}
        </button>}
        <button type="button" className="btn btn-ghost" disabled={busy} onClick={onClose}>Close</button>
      </div>
    </section>
  );
}

export function ApplicantInfoSection({ applicationId }: { applicationId: string }) {
  const data = useData();
  const loaded = useAsync(() => data.getApplicantInfo(applicationId), [data, applicationId]);
  const [info, setInfo] = useState<ApplicantInfo | null>(null);
  const latest = useRef<ApplicantInfo | null>(null); // the version to send with the next save
  const queue = useRef<Promise<unknown>>(Promise.resolve()); // saves on this page run one at a time
  const [formsVersion, setFormsVersion] = useState(0); // remounts the field forms after a refresh
  const [refreshing, setRefreshing] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [dirty, setDirty] = useState<Record<string, boolean>>({});
  const onDirty = useCallback((id: string, d: boolean) => setDirty((m) => (Boolean(m[id]) === d ? m : { ...m, [id]: d })), []);
  useUnsavedWarning(Object.values(dirty).some(Boolean), "this application");

  const accept = useCallback((next: ApplicantInfo) => { latest.current = next; setInfo(next); }, []);
  useEffect(() => { if (loaded.data) accept(loaded.data); }, [loaded.data, accept]);

  if (!info) {
    return (
      <section className="card" aria-labelledby="applicant-h">
        <h2 id="applicant-h">Applicant information</h2>
        {loaded.error ? <ErrorBox message={`Couldn't load the applicant information: ${loaded.error}`} onRetry={loaded.reload} /> : <Loading what="applicant information" />}
      </section>
    );
  }

  // Saves are queued: each runs after the previous one finished and builds its change from the latest saved copy and
  // version, so quick saves of different sections don't conflict with each other. A change from another tab still
  // gets a 409 (nothing is overwritten); the form keeps the user's unsaved values and shows the error.
  const save = (build: (s: ApplicantSnapshot) => Omit<ApplicantInfoUpdate, "version">) => {
    const run = queue.current.catch(() => undefined).then(async () => {
      const current = latest.current!;
      accept(await data.updateApplicantInfo(applicationId, { version: current.version, ...build(current.snapshot) }));
    });
    queue.current = run;
    return run;
  };
  const ops = (c: ProfileCollection) => {
    const rows = (s: ApplicantSnapshot) => s[c] as SnapshotRecord[];
    return {
      onDirty, owner: "this application", readOnly: !info.editable,
      onSave: (r: SnapshotRecord | null, payload: Payload) => save((s) => ({
        [c]: r ? rows(s).map((x) => (x.id === r.id ? { ...x, ...payload } : x)) : [...rows(s), { ...payload, source_id: null }],
      })),
      onRemove: (r: SnapshotRecord) => save((s) => ({ [c]: rows(s).filter((x) => x.id !== r.id) })),
      onReorder: c === "skills" ? undefined
        : (ids: string[]) => save((s) => ({ [c]: ids.flatMap((id) => rows(s).filter((x) => x.id === id)) })),
    };
  };
  const snap = info.snapshot;
  const c = info.completeness;

  return (
    <>
      <section className="card" aria-labelledby="applicant-h">
        <div className="card-head">
          <h2 id="applicant-h">Applicant information</h2>
          {info.editable && !refreshing && (
            <button type="button" className="btn" onClick={() => { setNotice(null); setRefreshing(true); }}>Refresh from My Profile</button>
          )}
        </div>
        <p>Applicant information: {c.completed} of {c.total} sections completed.</p>
        <CompletenessList completeness={c} />
        <p className="muted small">
          This application's own copy of <Link to="/profile">My Profile</Link>
          {info.copied_from_profile_at ? `, copied from the version saved ${formatTimestamp(info.copied_from_profile_at)}` : ""}. Changes here
          apply to this application only; My Profile and other applications don't change, and later edits to My Profile reach
          this application only if you refresh. The count only shows what's filled in: it doesn't mean you're eligible for the
          job or that the employer's form is complete.
        </p>
        {!info.editable && <p className="notice">This application is recorded as submitted, so its applicant information is read-only.</p>}
        {notice && <p className="saved small" role="status">{notice}</p>}
      </section>

      {refreshing && (
        <RefreshFromProfile applicationId={applicationId} onClose={() => setRefreshing(false)}
          onApplied={(next) => { accept(next); setFormsVersion((v) => v + 1); setRefreshing(false); setNotice("Copied the selected information from My Profile."); }} />
      )}

      <section className="card" aria-labelledby="contact-h">
        <h2 id="contact-h">{SECTION_LABELS.contact}</h2>
        <fieldset disabled={!info.editable} className="plain">
          <FieldsForm key={`c${formsVersion}`} id="app-contact" label="Contact information" fields={CONTACT_FIELDS}
            initial={snap.profile as unknown as Payload} onSave={(p) => save(() => ({ profile: p }))} onDirty={onDirty} />
        </fieldset>
      </section>
      <RecordSection {...SPECS.links} items={snap.links} {...ops("links")} />
      <RecordSection {...SPECS.education} items={snap.education} {...ops("education")} />
      <RecordSection {...SPECS.experience} items={snap.experience} {...ops("experience")} />
      <RecordSection {...SPECS.projects} items={snap.projects} {...ops("projects")} />
      <RecordSection {...SPECS.skills} items={snap.skills} {...ops("skills")} />
      <section className="card" aria-labelledby="questions-h">
        <h2 id="questions-h">{SECTION_LABELS.questions}</h2>
        <p className="muted small">Answers for this application. Nothing is assumed: leave a question as “Not answered” until you decide.</p>
        <fieldset disabled={!info.editable} className="plain">
          <FieldsForm key={`q${formsVersion}`} id="app-questions" label="Common application questions" fields={QUESTION_FIELDS}
            initial={snap.profile as unknown as Payload} onSave={(p) => save(() => ({ profile: p }))} onDirty={onDirty} />
        </fieldset>
      </section>
    </>
  );
}
