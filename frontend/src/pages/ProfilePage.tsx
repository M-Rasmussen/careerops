import { useCallback, useEffect, useState, type ReactNode } from "react";
import { ResumeImport } from "./ResumeImport";
import { useData } from "../api/context";
import { useAsync } from "../hooks/useAsync";
import { ErrorBox, ExternalLink, Loading, safeExternalUrl } from "../components/ui";
import {
  CONTACT_FIELDS, EDUCATION_FIELDS, EXPERIENCE_FIELDS, FieldsForm, LINK_FIELDS, LINK_KINDS, QUESTION_FIELDS, SECTION_LABELS,
  SKILL_FIELDS, dateError, dateRange, type Field, type Payload,
} from "../components/ProfileFields";
import {
  PROFILE_SECTIONS, type ApplicantProfile, type ProfileCollection, type ProfileEducation, type ProfileExperience, type ProfileLink,
  type ProfileRecord, type ProfileSkill, type ResumeImportResult,
} from "../types";

interface SectionProps<T extends ProfileRecord> {
  collection: ProfileCollection;
  title: string;
  intro: string;
  items: T[];
  fields: Field[];
  check?: (p: Payload) => string | null;
  name: (r: T) => string;
  summary: (r: T) => ReactNode;
  addLabel: string;
  emptyText: string;
  groupBy?: (r: T) => string;
  onChanged: () => Promise<void>;
  onDirty: (id: string, dirty: boolean) => void;
}

/** A list of records with Add / Edit / Remove (and Move up/down for ordered collections). */
function RecordSection<T extends ProfileRecord>(p: SectionProps<T>) {
  const data = useData();
  const [editing, setEditing] = useState<string | null>(null); // record id, or "new"
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const ordered = p.collection !== "skills";
  const headingId = `${p.collection}-h`;

  async function act(fn: () => Promise<unknown>, done: string) {
    setError(null);
    setNotice(null);
    setBusy(true);
    try {
      await fn();
      await p.onChanged();
      setNotice(done);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  function remove(r: T) {
    if (!window.confirm(`Remove ${p.name(r)} from your profile?`)) return;
    void act(() => data.deleteProfileRecord(p.collection, r.id), "Removed.");
  }

  function move(i: number, by: -1 | 1) {
    const ids = p.items.map((r) => r.id);
    [ids[i], ids[i + by]] = [ids[i + by], ids[i]];
    void act(() => data.reorderProfileRecords(p.collection as Exclude<ProfileCollection, "skills">, ids), "Order saved.");
  }

  const groups = new Map<string, T[]>();
  for (const r of p.items) groups.set(p.groupBy?.(r) ?? "", [...(groups.get(p.groupBy?.(r) ?? "") ?? []), r]);

  const form = (r: T | null) => (
    <FieldsForm
      id={`${p.collection}-${r?.id ?? "new"}`} fields={p.fields} initial={(r ?? {}) as unknown as Payload} check={p.check}
      label={r ? `Edit ${p.name(r)}` : p.addLabel} submitLabel={r ? "Save changes" : p.addLabel} onDirty={p.onDirty}
      onCancel={() => setEditing(null)}
      onSave={async (payload) => {
        if (r) await data.updateProfileRecord(p.collection, r.id, payload);
        else await data.createProfileRecord(p.collection, payload);
        await p.onChanged();
        setEditing(null);
        setNotice(r ? "Saved." : "Added.");
      }}
    />
  );

  return (
    <section className="card" aria-labelledby={headingId}>
      <div className="card-head"><h2 id={headingId}>{p.title}</h2></div>
      <p className="muted small">{p.intro}</p>
      {error && <ErrorBox message={error} />}
      {notice && <p className="saved small" role="status">{notice}</p>}
      {p.items.length === 0 && editing !== "new" && <p className="muted">{p.emptyText}</p>}
      {[...groups].map(([group, rows]) => (
        <div key={group}>
          {group && <h3 className="record-group">{group}</h3>}
          <ul className="records">
            {rows.map((r) => {
              const i = p.items.indexOf(r);
              const sr = <span className="sr-only"> {p.name(r)}</span>;
              return (
                <li key={r.id} className="record">
                  {editing === r.id ? form(r) : (
                    <>
                      <div className="record-main">{p.summary(r)}</div>
                      <div className="record-actions">
                        {ordered && <button type="button" className="btn btn-small btn-ghost" aria-label={`Move up ${p.name(r)}`} disabled={busy || i === 0} onClick={() => move(i, -1)}>↑</button>}
                        {ordered && <button type="button" className="btn btn-small btn-ghost" aria-label={`Move down ${p.name(r)}`} disabled={busy || i === p.items.length - 1} onClick={() => move(i, 1)}>↓</button>}
                        <button type="button" className="btn btn-small" disabled={busy || editing !== null} onClick={() => setEditing(r.id)}>Edit{sr}</button>
                        <button type="button" className="btn btn-small btn-danger" disabled={busy} onClick={() => remove(r)}>Remove{sr}</button>
                      </div>
                    </>
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      ))}
      {editing === "new" ? <div className="record">{form(null)}</div> : (
        <button type="button" className="btn" disabled={editing !== null} onClick={() => { setNotice(null); setEditing("new"); }}>{p.addLabel}</button>
      )}
    </section>
  );
}

/** Warns before leaving with unsaved edits: closing/reloading the tab, and in-app links (BrowserRouter has no blocker). */
function useUnsavedWarning(active: boolean) {
  useEffect(() => {
    if (!active) return;
    const beforeUnload = (e: BeforeUnloadEvent) => e.preventDefault();
    const click = (e: MouseEvent) => {
      const a = (e.target as Element | null)?.closest?.("a[href]");
      if (!a || a.getAttribute("target") === "_blank" || !a.getAttribute("href")?.startsWith("/")) return;
      if (!window.confirm("You have unsaved changes on My Profile. Leave without saving them?")) {
        e.preventDefault();
        e.stopPropagation();
      }
    };
    window.addEventListener("beforeunload", beforeUnload);
    document.addEventListener("click", click, true);
    return () => {
      window.removeEventListener("beforeunload", beforeUnload);
      document.removeEventListener("click", click, true);
    };
  }, [active]);
}

export function ProfilePage() {
  const data = useData();
  const initial = useAsync(() => data.getApplicantProfile(), [data]);
  const [profile, setProfile] = useState<ApplicantProfile | null>(null);
  const [dirty, setDirty] = useState<Record<string, boolean>>({});
  const onDirty = useCallback((id: string, d: boolean) => setDirty((m) => (Boolean(m[id]) === d ? m : { ...m, [id]: d })), []);
  useUnsavedWarning(Object.values(dirty).some(Boolean));
  useEffect(() => { if (initial.data) setProfile(initial.data); }, [initial.data]);
  // Refreshing replaces only the data; open forms keep their unsaved edits.
  const refresh = useCallback(async () => setProfile(await data.getApplicantProfile()), [data]);

  const [importing, setImporting] = useState(false);
  const [imported, setImported] = useState<string | null>(null);
  const [formsVersion, setFormsVersion] = useState(0); // remounts the contact/questions forms after an import
  const otherDirty = Object.entries(dirty).some(([id, d]) => d && id !== "resume-import" && !id.startsWith("import-"));

  function onImported(result: ResumeImportResult) {
    const sum = (r: Record<string, number>) => Object.values(r).reduce((a, b) => a + b, 0);
    const changed = result.contact_fields.length + sum(result.added) + sum(result.updated);
    const skipped = sum(result.skipped_duplicates);
    setProfile(result.profile);
    setFormsVersion((v) => v + 1);
    setImporting(false);
    setImported(result.replayed
      ? "This import had already been saved; nothing was changed again."
      : `Imported ${changed} ${changed === 1 ? "item" : "items"} from your resume` +
        (skipped ? ` (${skipped} already in your profile, skipped).` : "."));
  }

  const head = (
    <div className="page-head">
      <div>
        <h1>My profile</h1>
        <p className="page-sub">Details you enter once and reuse when preparing applications. Nothing is filled in unless you enter it or confirm an import, and nothing is sent anywhere.</p>
      </div>
      {profile && !importing && (
        <button type="button" className="btn btn-primary" onClick={() => { setImported(null); setImporting(true); }}>Import resume</button>
      )}
    </div>
  );
  if (!profile) {
    return <>{head}{initial.error ? <ErrorBox message={`Couldn't load your profile: ${initial.error}`} onRetry={initial.reload} /> : <Loading what="your profile" />}</>;
  }

  const c = profile.completeness;
  const saveFields = async (payload: Payload) => setProfile(await data.updateApplicantProfile(payload));
  const shared = { onChanged: refresh, onDirty };

  return (
    <>
      {head}
      {data.mode === "live" && <p className="muted small">CareerOps has no sign-in: anyone who can open this app on your computer can see this page.</p>}
      {imported && <p className="notice" role="status">{imported}</p>}
      {importing && <ResumeImport onImported={onImported} onClose={() => setImporting(false)} onDirty={onDirty} otherDirty={otherDirty} />}

      <section className="card" aria-labelledby="completeness-h">
        <h2 id="completeness-h">Profile completeness</h2>
        <p>Your profile has {c.completed} of {c.total} sections completed.</p>
        <ul className="completeness">
          {PROFILE_SECTIONS.map((s) => (
            <li key={s} className={c.sections[s] ? "done" : undefined}>
              <span aria-hidden="true">{c.sections[s] ? "✓" : "○"}</span> {SECTION_LABELS[s]}
              <span className="sr-only">{c.sections[s] ? " (complete)" : " (incomplete)"}</span>
            </li>
          ))}
        </ul>
        <p className="muted small">Informational only. Incomplete sections never block saving.</p>
      </section>

      <section className="card" aria-labelledby="contact-h">
        <h2 id="contact-h">{SECTION_LABELS.contact}</h2>
        <FieldsForm key={formsVersion} id="contact" label="Contact information" fields={CONTACT_FIELDS} initial={profile as unknown as Payload} onSave={saveFields} onDirty={onDirty} />
      </section>

      <RecordSection<ProfileLink>
        {...shared} collection="links" title={SECTION_LABELS.links} items={profile.links} fields={LINK_FIELDS}
        intro="LinkedIn, GitHub, portfolio, or any other professional page. Only http(s) links; one LinkedIn and one GitHub profile."
        name={(r) => `${LINK_KINDS.find(([k]) => k === r.kind)?.[1]} link`} addLabel="Add link" emptyText="No links yet."
        summary={(r) => {
          const url = safeExternalUrl(r.url);
          return <><strong>{LINK_KINDS.find(([k]) => k === r.kind)?.[1]}</strong>{r.label && <> · {r.label}</>}<div className="small">{url ? <ExternalLink href={url}>{r.url}</ExternalLink> : r.url}</div></>;
        }}
      />

      <RecordSection<ProfileEducation>
        {...shared} collection="education" title={SECTION_LABELS.education} items={profile.education} fields={EDUCATION_FIELDS}
        intro="Dates are optional; a graduation year alone is fine." check={(x) => dateError(x)}
        name={(r) => r.institution} addLabel="Add education" emptyText="No education added yet."
        summary={(r) => (
          <>
            <strong>{r.institution}</strong>
            <div>{[r.degree, r.field_of_study].filter(Boolean).join(", ") || <span className="muted">Degree not stated</span>}</div>
            <div className="muted small">{dateRange(r, r.currently_attending, "Attending")}{r.location && ` · ${r.location}`}</div>
            {r.notes && <div className="multiline small">{r.notes}</div>}
          </>
        )}
      />

      <RecordSection<ProfileExperience>
        {...shared} collection="experience" title={SECTION_LABELS.experience} items={profile.experience} fields={EXPERIENCE_FIELDS}
        intro="Most recent first is common; use ↑ ↓ to reorder. Overlapping dates are fine (concurrent jobs or contracts)."
        check={(x) => dateError(x, "is_current")}
        name={(r) => `${r.title} at ${r.employer}`} addLabel="Add experience" emptyText="No employment history added yet."
        summary={(r) => (
          <>
            <strong>{r.title}</strong> · {r.employer}
            <div className="muted small">
              {dateRange(r, r.is_current, "Present")}
              {[r.employment_type, r.workplace_type && { remote: "Remote", hybrid: "Hybrid", onsite: "On-site" }[r.workplace_type], r.location]
                .filter(Boolean).map((x) => ` · ${x}`)}
            </div>
            {(r.description || r.technologies.length > 0) && (
              <details>
                <summary>Responsibilities and accomplishments</summary>
                {r.description ? <div className="multiline">{r.description}</div> : <p className="muted small">None added.</p>}
                {r.technologies.length > 0 && <ul className="chips">{r.technologies.map((t) => <li key={t}>{t}</li>)}</ul>}
              </details>
            )}
          </>
        )}
      />

      <RecordSection<ProfileSkill>
        {...shared} collection="skills" title={SECTION_LABELS.skills} items={profile.skills} fields={SKILL_FIELDS}
        intro="Proficiency and years are optional and only shown if you enter them." groupBy={(r) => r.category}
        name={(r) => r.name} addLabel="Add skill" emptyText="No skills added yet."
        summary={(r) => (
          <><strong>{r.name}</strong>{r.proficiency && <span className="muted"> · {r.proficiency[0].toUpperCase() + r.proficiency.slice(1)}</span>}
            {r.years_experience != null && <span className="muted"> · {r.years_experience} {r.years_experience === 1 ? "year" : "years"}</span>}</>
        )}
      />

      <section className="card" aria-labelledby="questions-h">
        <h2 id="questions-h">{SECTION_LABELS.questions}</h2>
        <p className="muted small">Answers employers often ask for. Nothing is assumed: leave a question as “Not answered” until you decide.</p>
        <FieldsForm key={formsVersion} id="questions" label="Common application questions" fields={QUESTION_FIELDS} initial={profile as unknown as Payload} onSave={saveFields} onDirty={onDirty} />
      </section>
    </>
  );
}
