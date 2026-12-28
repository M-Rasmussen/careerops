import { useCallback, useEffect, useState } from "react";
import { ResumeImport } from "./ResumeImport";
import { useData } from "../api/context";
import { useAsync } from "../hooks/useAsync";
import { ErrorBox, Loading } from "../components/ui";
import { CONTACT_FIELDS, FieldsForm, QUESTION_FIELDS, SECTION_LABELS, type Payload } from "../components/ProfileFields";
import { CompletenessList, RecordSection, SPECS, useUnsavedWarning } from "../components/ProfileSections";
import { OtherKnowledge, PendingDecisions, RecordStatements, type StatementsState } from "../components/ProfileKnowledge";
import type { ApplicantProfile, ProfileCollection, ProfileRecord, ProfileStatement, ResumeImportResult } from "../types";

const SECTIONS: [string, string][] = [
  ["experience-h", "Experience"], ["projects-h", "Projects"], ["skills-h", "Skills"], ["education-h", "Education"],
  ["contact-h", "Contact and links"], ["questions-h", "Application questions"], ["resume-prefs-h", "Résumé preferences"],
];

export function ProfilePage() {
  const data = useData();
  const initial = useAsync(() => data.getApplicantProfile(), [data]);
  const [profile, setProfile] = useState<ApplicantProfile | null>(null);
  const [dirty, setDirty] = useState<Record<string, boolean>>({});
  const onDirty = useCallback((id: string, d: boolean) => setDirty((m) => (Boolean(m[id]) === d ? m : { ...m, [id]: d })), []);
  useUnsavedWarning(Object.values(dirty).some(Boolean), "My Profile");
  useEffect(() => { if (initial.data) setProfile(initial.data); }, [initial.data]);
  // Refreshing replaces only the data; open forms keep their unsaved edits.
  const [statements, setStatements] = useState<ProfileStatement[]>([]);
  const loadStatements = useCallback(() => data.listStatements(true).then(setStatements).catch(() => undefined), [data]);
  useEffect(() => { void loadStatements(); }, [loadStatements]);
  const knowledge: StatementsState = {
    list: statements,
    set: (list) => { setStatements(list); void data.getApplicantProfile().then(setProfile); }, // descriptions follow statements
  };
  const refresh = useCallback(async () => {
    setProfile(await data.getApplicantProfile());
    void loadStatements(); // editing a description changes its statements
  }, [data, loadStatements]);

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
        <p className="page-sub">Your professional knowledge, reused for every application. Nothing is added unless you enter it, confirm an import or save what the career assistant learned.</p>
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
  // Record changes go to the master profile.
  const ops = (c: ProfileCollection) => ({
    onDirty,
    onSave: async (r: ProfileRecord | null, payload: Payload) => {
      if (r) await data.updateProfileRecord(c, r.id, payload);
      else await data.createProfileRecord(c, payload);
      await refresh();
    },
    onRemove: async (r: ProfileRecord) => { await data.deleteProfileRecord(c, r.id); await refresh(); },
    onReorder: c === "skills" ? undefined : async (ids: string[]) => { await data.reorderProfileRecords(c, ids); await refresh(); },
  });

  return (
    <>
      {head}
      {imported && <p className="notice" role="status">{imported}</p>}
      {importing && <ResumeImport onImported={onImported} onClose={() => setImporting(false)} onDirty={onDirty} otherDirty={otherDirty} />}

      {data.mode === "live" && (
        <p className="muted small">
          Stored on this computer. When you ask for AI help (résumé writing or the career assistant), the relevant parts of
          this profile are sent to the AI provider configured for that task, which may be a cloud service; contact details
          and application answers are not. CareerOps has no sign-in: anyone who can open this app on your computer can see
          this page.
        </p>
      )}
      <nav className="jump-links small" aria-label="Profile sections">
        {SECTIONS.map(([id, label]) => <a key={id} href={`#${id}`}>{label}</a>)}
      </nav>

      <PendingDecisions onResolved={() => void refresh()} />

      <RecordSection {...SPECS.experience} items={profile.experience} {...ops("experience")}
        details={(r) => <RecordStatements recordId={r.id} state={knowledge} />} />
      <RecordSection {...SPECS.projects} items={profile.projects} {...ops("projects")}
        details={(r) => <RecordStatements recordId={r.id} state={knowledge} />} />
      <RecordSection {...SPECS.skills} items={profile.skills} {...ops("skills")} chips />
      <RecordSection {...SPECS.education} items={profile.education} {...ops("education")} />
      <OtherKnowledge state={knowledge} />

      <section className="card" aria-labelledby="contact-h">
        <h2 id="contact-h">{SECTION_LABELS.contact}</h2>
        <FieldsForm key={formsVersion} id="contact" label="Contact information" fields={CONTACT_FIELDS} initial={profile as unknown as Payload} onSave={saveFields} onDirty={onDirty} />
      </section>
      <RecordSection {...SPECS.links} items={profile.links} {...ops("links")} />

      <section className="card" aria-labelledby="questions-h">
        <h2 id="questions-h">{SECTION_LABELS.questions}</h2>
        <p className="muted small">Answers employers often ask for. Nothing is assumed: leave a question as “Not answered” until you decide.</p>
        <FieldsForm key={formsVersion} id="questions" label="Common application questions" fields={QUESTION_FIELDS} initial={profile as unknown as Payload} onSave={saveFields} onDirty={onDirty} />
      </section>

      <ResumePreferences onDirty={onDirty} />

      <details className="card" aria-labelledby="completeness-h">
        <summary><h2 id="completeness-h">Profile completeness: {c.completed} of {c.total}</h2></summary>
        <p>Your profile has {c.completed} of {c.total} sections completed.</p>
        <CompletenessList completeness={c} />
        <p className="muted small">Informational only. Incomplete sections never block saving.</p>
      </details>
    </>
  );
}

/** Standing résumé-writing preferences: the writer follows them for every application, within its factual limits. */
function ResumePreferences({ onDirty }: { onDirty: (id: string, dirty: boolean) => void }) {
  const data = useData();
  const saved = useAsync(() => data.getResumePreferences(), [data]);
  const [text, setText] = useState<string | null>(null);
  const [state, setState] = useState<"idle" | "saving" | "saved" | string>("idle");
  const value = text ?? saved.data?.text ?? "";
  const dirty = text !== null && text !== (saved.data?.text ?? "");
  useEffect(() => onDirty("resume-preferences", dirty), [dirty, onDirty]);
  const save = async () => {
    setState("saving");
    try {
      const r = await data.saveResumePreferences(value);
      setText(r.text);
      saved.reload();
      setState("saved");
    } catch (e) {
      setState((e as Error).message);
    }
  };
  return (
    <section className="card" aria-labelledby="resume-prefs-h">
      <h2 id="resume-prefs-h">Résumé preferences</h2>
      <p className="muted small">
        Lasting instructions for every résumé the assistant writes, for example “Lead with test automation for QA roles” or
        “Never use the word ‘leveraged’”. Your requests in a conversation take priority for that résumé, and nothing here
        can add experience you haven't described.
      </p>
      <label htmlFor="resume-prefs" className="sr-only">Résumé preferences</label>
      <textarea id="resume-prefs" rows={5} maxLength={4000} value={value} disabled={saved.loading}
        onChange={(e) => { setText(e.target.value); setState("idle"); }} />
      <div className="actions">
        <button type="button" className="btn btn-primary btn-small" disabled={!dirty || state === "saving"} onClick={() => void save()}>
          {state === "saving" ? "Saving…" : "Save preferences"}
        </button>
        {state === "saved" && <span className="muted small" role="status">Saved.</span>}
        {!["idle", "saving", "saved"].includes(state) && <span className="error small" role="alert">{state}</span>}
      </div>
    </section>
  );
}
