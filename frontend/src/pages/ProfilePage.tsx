import { useCallback, useEffect, useState } from "react";
import { ResumeImport } from "./ResumeImport";
import { useData } from "../api/context";
import { useAsync } from "../hooks/useAsync";
import { ErrorBox, Loading } from "../components/ui";
import { CONTACT_FIELDS, FieldsForm, QUESTION_FIELDS, SECTION_LABELS, type Payload } from "../components/ProfileFields";
import { CompletenessList, RecordSection, SPECS, useUnsavedWarning } from "../components/ProfileSections";
import type { ApplicantProfile, ProfileCollection, ProfileRecord, ResumeImportResult } from "../types";

export function ProfilePage() {
  const data = useData();
  const initial = useAsync(() => data.getApplicantProfile(), [data]);
  const [profile, setProfile] = useState<ApplicantProfile | null>(null);
  const [dirty, setDirty] = useState<Record<string, boolean>>({});
  const onDirty = useCallback((id: string, d: boolean) => setDirty((m) => (Boolean(m[id]) === d ? m : { ...m, [id]: d })), []);
  useUnsavedWarning(Object.values(dirty).some(Boolean), "My Profile");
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
      {data.mode === "live" && <p className="muted small">CareerOps has no sign-in: anyone who can open this app on your computer can see this page.</p>}
      {imported && <p className="notice" role="status">{imported}</p>}
      {importing && <ResumeImport onImported={onImported} onClose={() => setImporting(false)} onDirty={onDirty} otherDirty={otherDirty} />}

      <section className="card" aria-labelledby="completeness-h">
        <h2 id="completeness-h">Profile completeness</h2>
        <p>Your profile has {c.completed} of {c.total} sections completed.</p>
        <CompletenessList completeness={c} />
        <p className="muted small">Informational only. Incomplete sections never block saving.</p>
      </section>

      <section className="card" aria-labelledby="contact-h">
        <h2 id="contact-h">{SECTION_LABELS.contact}</h2>
        <FieldsForm key={formsVersion} id="contact" label="Contact information" fields={CONTACT_FIELDS} initial={profile as unknown as Payload} onSave={saveFields} onDirty={onDirty} />
      </section>

      <RecordSection {...SPECS.links} items={profile.links} {...ops("links")} />
      <RecordSection {...SPECS.education} items={profile.education} {...ops("education")} />
      <RecordSection {...SPECS.experience} items={profile.experience} {...ops("experience")} />
      <RecordSection {...SPECS.projects} items={profile.projects} {...ops("projects")} />
      <RecordSection {...SPECS.skills} items={profile.skills} {...ops("skills")} />

      <section className="card" aria-labelledby="questions-h">
        <h2 id="questions-h">{SECTION_LABELS.questions}</h2>
        <p className="muted small">Answers employers often ask for. Nothing is assumed: leave a question as “Not answered” until you decide.</p>
        <FieldsForm key={formsVersion} id="questions" label="Common application questions" fields={QUESTION_FIELDS} initial={profile as unknown as Payload} onSave={saveFields} onDirty={onDirty} />
      </section>
    </>
  );
}
