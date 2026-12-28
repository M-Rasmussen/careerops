// Record lists and section definitions shared by My Profile and an application's applicant information. The caller
// decides where changes go (the master profile or one application's copy) through onSave / onRemove / onReorder.
import { useEffect, useState, type ReactNode } from "react";
import { ErrorBox, ExternalLink, safeExternalUrl } from "./ui";
import {
  EDUCATION_FIELDS, EXPERIENCE_FIELDS, FieldsForm, LINK_FIELDS, LINK_KINDS, PROJECT_DATE_ERROR, PROJECT_FIELDS, SECTION_LABELS,
  SKILL_FIELDS, dateError, dateRange,
  type Field, type Payload,
} from "./ProfileFields";
import {
  PROFILE_SECTIONS, type ApplicantProfile, type ProfileCollection, type ProfileEducation, type ProfileExperience, type ProfileLink,
  type ProfileProject, type ProfileSkill,
} from "../types";

type Content<T> = Omit<T, "id" | "created_at" | "updated_at" | "position">;

export interface SectionSpec<T> {
  collection: ProfileCollection;
  title: string;
  intro: string;
  fields: Field[];
  check?: (p: Payload) => string | null;
  name: (r: T) => string;
  summary: (r: T) => ReactNode;
  addLabel: string;
  emptyText: string;
  groupBy?: (r: T) => string;
}

const linkKind = (kind: string) => LINK_KINDS.find(([k]) => k === kind)?.[1] ?? "Link";

export const LINK_SPEC: SectionSpec<Content<ProfileLink>> = {
  collection: "links", title: SECTION_LABELS.links, fields: LINK_FIELDS, addLabel: "Add link", emptyText: "No links yet.",
  intro: "LinkedIn, GitHub, portfolio, or any other professional page. Only http(s) links; one LinkedIn and one GitHub profile.",
  name: (r) => `${linkKind(r.kind)} link`,
  summary: (r) => {
    const url = safeExternalUrl(r.url);
    return <><strong>{linkKind(r.kind)}</strong>{r.label && <> · {r.label}</>}<div className="small">{url ? <ExternalLink href={url}>{r.url}</ExternalLink> : r.url}</div></>;
  },
};

export const EDUCATION_SPEC: SectionSpec<Content<ProfileEducation>> = {
  collection: "education", title: SECTION_LABELS.education, fields: EDUCATION_FIELDS, addLabel: "Add education",
  emptyText: "No education added yet.", intro: "Dates are optional; a graduation year alone is fine.", check: (x) => dateError(x),
  name: (r) => r.institution,
  summary: (r) => (
    <>
      <strong>{r.institution}</strong>
      <div>{[r.degree, r.field_of_study].filter(Boolean).join(", ") || <span className="muted">Degree not stated</span>}</div>
      <div className="muted small">{dateRange(r, r.currently_attending, "Attending")}{r.location && ` · ${r.location}`}</div>
      {r.notes && <div className="multiline small">{r.notes}</div>}
    </>
  ),
};

export const EXPERIENCE_SPEC: SectionSpec<Content<ProfileExperience>> = {
  collection: "experience", title: SECTION_LABELS.experience, fields: EXPERIENCE_FIELDS, addLabel: "Add experience",
  emptyText: "No employment history added yet.", check: (x) => dateError(x, "is_current"),
  intro: "Most recent first is common; use ↑ ↓ to reorder. Each job's accomplishments are listed under it, grouped by client; Edit changes the job and its accomplishments together.",
  name: (r) => `${r.title} at ${r.employer}`,
  summary: (r) => (
    <>
      <strong>{r.title}</strong> · {r.employer}
      <div className="muted small">
        {dateRange(r, r.is_current, "Present")}
        {[r.employment_type, r.workplace_type && { remote: "Remote", hybrid: "Hybrid", onsite: "On-site" }[r.workplace_type], r.location]
          .filter(Boolean).map((x) => ` · ${x}`)}
      </div>
      {r.technologies.length > 0 && <ul className="chips" aria-label="Technologies used">{r.technologies.map((t) => <li key={t}>{t}</li>)}</ul>}
    </>
  ),
};

export const SKILL_SPEC: SectionSpec<Content<ProfileSkill>> = {
  collection: "skills", title: SECTION_LABELS.skills, fields: SKILL_FIELDS, addLabel: "Add skill", emptyText: "No skills added yet.",
  intro: "Proficiency and years are optional and only shown if you enter them.", groupBy: (r) => r.category, name: (r) => r.name,
  summary: (r) => (
    <><strong>{r.name}</strong>{r.proficiency && <span className="muted"> · {r.proficiency[0].toUpperCase() + r.proficiency.slice(1)}</span>}
      {r.years_experience != null && <span className="muted"> · {r.years_experience} {r.years_experience === 1 ? "year" : "years"}</span>}</>
  ),
};

export const PROJECT_SPEC: SectionSpec<Content<ProfileProject>> = {
  collection: "projects", title: "Personal projects", fields: PROJECT_FIELDS, addLabel: "Add project", emptyText: "No projects added yet.",
  check: (x) => dateError(x, "is_ongoing", PROJECT_DATE_ERROR),
  intro: "Optional. List the technologies you used on each project there, so they're credited to that project and not to a job.",
  name: (r) => r.name,
  summary: (r) => {
    const links = ([["GitHub repository", r.repository_url], ["Live demo", r.demo_url], ["Link", r.url]] as [string, string | null][])
      .filter((l): l is [string, string] => Boolean(l[1]));
    const dates = r.start_year != null || r.end_year != null || r.is_ongoing ? dateRange(r, r.is_ongoing, "Ongoing") : null;
    return (
      <>
        <strong>{r.name}</strong>{r.role && <> · {r.role}</>}
        {dates && <div className="muted small">{dates}</div>}
        {links.map(([label, href]) => {
          const safe = safeExternalUrl(href);
          return <div key={label} className="small">{label}: {safe ? <ExternalLink href={safe}>{href}</ExternalLink> : href}</div>;
        })}
        {r.technologies.length > 0 && <ul className="chips" aria-label="Technologies used">{r.technologies.map((t) => <li key={t}>{t}</li>)}</ul>}
      </>
    );
  },
};

export const SPECS = { links: LINK_SPEC, education: EDUCATION_SPEC, experience: EXPERIENCE_SPEC, skills: SKILL_SPEC, projects: PROJECT_SPEC } as const;

interface SectionProps<T extends { id: string }> extends SectionSpec<T> {
  items: T[];
  onSave: (record: T | null, payload: Payload) => Promise<unknown>;
  onRemove: (record: T) => Promise<unknown>;
  onReorder?: (ids: string[]) => Promise<unknown>;
  onDirty: (id: string, dirty: boolean) => void;
  /** Where a removal applies, for the confirmation ("your profile", "this application"). */
  owner?: string;
  readOnly?: boolean;
  /** Shown under each record's summary (e.g. its statements). */
  details?: (record: T) => ReactNode;
  /** Compact chips (with a Manage toggle for the full controls) instead of one row per record. */
  chips?: boolean;
}

/** A list of records with Add / Edit / Remove (and Move up/down when `onReorder` is given). */
export function RecordSection<T extends { id: string }>(p: SectionProps<T>) {
  const [editing, setEditing] = useState<string | null>(null); // record id, or "new"
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [managing, setManaging] = useState(false);
  const headingId = `${p.collection}-h`;
  const compact = p.chips && !managing && editing === null;

  async function act(fn: () => Promise<unknown>, done: string) {
    setError(null);
    setNotice(null);
    setBusy(true);
    try {
      await fn();
      setNotice(done);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  function remove(r: T) {
    if (!window.confirm(`Remove ${p.name(r)} from ${p.owner ?? "your profile"}?`)) return;
    void act(() => p.onRemove(r), "Removed.");
  }

  function move(i: number, by: -1 | 1) {
    const ids = p.items.map((r) => r.id);
    [ids[i], ids[i + by]] = [ids[i + by], ids[i]];
    void act(() => p.onReorder!(ids), "Order saved.");
  }

  // Groups by name, ignoring case and "&"/"and" (display only: "Cloud & DevOps" and "cloud and devops" show together).
  const groupKey = (r: T) => (p.groupBy?.(r) ?? "").trim().toLowerCase().replace(/\s*&\s*/g, " and ").replace(/\s+/g, " ");
  const groups = new Map<string, { label: string; rows: T[] }>();
  for (const r of p.items) {
    const g = groups.get(groupKey(r)) ?? { label: (p.groupBy?.(r) ?? "").trim(), rows: [] };
    g.rows.push(r);
    groups.set(groupKey(r), g);
  }

  const form = (r: T | null) => (
    <FieldsForm
      id={`${p.collection}-${r?.id ?? "new"}`} fields={p.fields} initial={(r ?? {}) as unknown as Payload} check={p.check}
      label={r ? `Edit ${p.name(r)}` : p.addLabel} submitLabel={r ? "Save changes" : p.addLabel} onDirty={p.onDirty}
      onCancel={() => setEditing(null)}
      onSave={async (payload) => {
        await p.onSave(r, payload);
        setEditing(null);
        setNotice(r ? "Saved." : "Added.");
      }}
    />
  );

  return (
    <section className="card" aria-labelledby={headingId}>
      <div className="card-head">
        <h2 id={headingId}>{p.title}</h2>
        {p.chips && !p.readOnly && p.items.length > 0 && (
          <button type="button" className="btn btn-small" aria-expanded={managing} disabled={editing !== null}
            onClick={() => setManaging(!managing)}>{managing ? "Done" : `Edit ${p.title.toLowerCase()}`}</button>
        )}
      </div>
      {!p.readOnly && !compact && <p className="muted small">{p.intro}</p>}
      {error && <ErrorBox message={error} />}
      {notice && <p className="saved small" role="status">{notice}</p>}
      {p.items.length === 0 && editing !== "new" && <p className="muted">{p.emptyText}</p>}
      {[...groups.values()].map(({ label: group, rows }) => compact ? (
        <div key={group} className="chip-group">
          <h3 className="record-group">{group || "Other"}</h3>
          <ul className="chips">{rows.map((r) => <li key={r.id}>{p.name(r)}</li>)}</ul>
        </div>
      ) : (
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
                      <div className="record-main">{p.summary(r)}{p.details?.(r)}</div>
                      {!p.readOnly && (
                        <div className="record-actions">
                          {p.onReorder && <button type="button" className="btn btn-small btn-ghost" aria-label={`Move up ${p.name(r)}`} disabled={busy || i === 0} onClick={() => move(i, -1)}>↑</button>}
                          {p.onReorder && <button type="button" className="btn btn-small btn-ghost" aria-label={`Move down ${p.name(r)}`} disabled={busy || i === p.items.length - 1} onClick={() => move(i, 1)}>↓</button>}
                          <button type="button" className="btn btn-small" disabled={busy || editing !== null} onClick={() => setEditing(r.id)}>Edit{sr}</button>
                          <button type="button" className="btn btn-small btn-danger" disabled={busy} onClick={() => remove(r)}>Remove{sr}</button>
                        </div>
                      )}
                    </>
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      ))}
      {p.readOnly || compact ? (compact && !p.readOnly && <button type="button" className="btn btn-small" onClick={() => { setNotice(null); setManaging(true); setEditing("new"); }}>{p.addLabel}</button>) : editing === "new" ? <div className="record">{form(null)}</div> : (
        <button type="button" className="btn" disabled={editing !== null} onClick={() => { setNotice(null); setEditing("new"); }}>{p.addLabel}</button>
      )}
    </section>
  );
}

/** ✓ / ○ per section, with screen-reader text. */
export function CompletenessList({ completeness: c }: { completeness: ApplicantProfile["completeness"] }) {
  return (
    <ul className="completeness">
      {PROFILE_SECTIONS.map((s) => (
        <li key={s} className={c.sections[s] ? "done" : "missing"}>
          <span aria-hidden="true">{c.sections[s] ? "✓" : "○"}</span> {SECTION_LABELS[s]}
          <span className="sr-only">{c.sections[s] ? " (complete)" : " (incomplete)"}</span>
        </li>
      ))}
    </ul>
  );
}

/** Warns before leaving with unsaved edits: closing/reloading the tab, and in-app links (BrowserRouter has no blocker). */
export function useUnsavedWarning(active: boolean, where: string) {
  useEffect(() => {
    if (!active) return;
    const beforeUnload = (e: BeforeUnloadEvent) => e.preventDefault();
    const click = (e: MouseEvent) => {
      const a = (e.target as Element | null)?.closest?.("a[href]");
      if (!a || a.getAttribute("target") === "_blank" || !a.getAttribute("href")?.startsWith("/")) return;
      if (!window.confirm(`You have unsaved changes on ${where}. Leave without saving them?`)) {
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
  }, [active, where]);
}
