import { RequirementsToVerify } from "./RequirementsToVerify";
import { useEffect, useMemo, useState } from "react";
import { useData } from "../api/context";
import { ApiError } from "../api/errors";
import { useAsync } from "../hooks/useAsync";
import { ErrorBox, Loading } from "../components/ui";
import type { Revision } from "./ResumeWorkspace";
import { useUnsavedWarning } from "../components/ProfileSections";
import { formatTimestamp } from "../dates";
import { Checks, DraftLine, recordFor, recordHeading } from "./DraftParts";
import { V5DraftContent, isV5 } from "./ResumeDraftV5";
import { ErrorBoundary } from "../components/ErrorBoundary";
import type {
  CitedText, DocumentDraft, DocumentDraftSummary, AnyDraftContent, ResumeDraftContent, ResumeDraftV5Content,
} from "../types";

const POLL_MS = 3000;

const STATUS_LABELS: Record<DocumentDraftSummary["status"], string> = {
  generating: "Generating", ready: "Ready for review", failed: "Failed", discarded: "Discarded",
};

/** Manual editing of the application's current résumé revision (the workspace's "Edit résumé" tab). Everything shown
 * comes from the draft itself: the evidence recorded when it was written, the model's original output and the
 * editable version. Saving re-runs the deterministic checks on the server; it never calls a model. New résumés and
 * revisions come only from the workspace (consultation, writer model, retries, one-page fitting). */
export function ResumeDraftSection({ applicationId, preparing, currentDraftId, revision, onSaved, onDirty }: {
  applicationId: string; preparing: boolean;
  currentDraftId: string | null; // the workspace's current revision: the one edited here
  revision?: Revision | null;
  onSaved?: () => void; // a saved manual edit: the workspace preview and page count follow it (no AI call)
  onDirty?: (dirty: boolean) => void;
}) {
  const data = useData();
  const drafts = useAsync(() => data.listDocumentDrafts(applicationId), [data, applicationId, currentDraftId]);
  const current = (drafts.data ?? []).find((d) => d.id === currentDraftId) ?? null;
  useEffect(() => () => onDirty?.(false), []); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <section className="card" aria-labelledby="draft-h">
      <h2 id="draft-h">Edit résumé</h2>
      <p className="muted small">
        Each résumé is written only from your saved My Profile as it was when it was generated; later profile changes reach
        the next revision, never an existing one. Review every line against its evidence before using it.
      </p>
      {!currentDraftId ? (
        <p className="muted">No résumé yet. Prepare one in the Résumé tab; you can then edit it here.{!preparing && " This application is recorded as submitted, so its résumés are read-only."}</p>
      ) : drafts.loading && !drafts.data ? <Loading what="the résumé" />
        : drafts.error ? <ErrorBox message={`Couldn't load the résumé: ${drafts.error}`} onRetry={drafts.reload} />
        : !current ? <p className="muted">This revision is no longer available. Choose another in Revision history.</p>
        : (
          <>
            <p className="muted small editing-target">
              Editing {revision ? <strong>Revision {revision.number}</strong> : "the current revision"}
              {revision && <> ({revision.what} {formatTimestamp(revision.draft.created_at)})</>}, the résumé shown in the
              preview. {preparing ? "Saving keeps your wording exactly; the assistant never rewrites lines you wrote." : ""}
            </p>
            <DraftView key={current.id} applicationId={applicationId} preparing={preparing} summary={current}
              onChanged={() => { drafts.reload(); onSaved?.(); }} onDirty={onDirty} />
          </>
        )}
    </section>
  );
}

// --- One draft ---

type Edits = Record<string, string>; // location ("summary[0]", "experience[1].bullets[2]") -> edited text

function textAt(content: AnyDraftContent | null, at: string): string | undefined {
  const m = /^(summary)\[(\d+)\]$|^(experience|projects)\[(\d+)\]\.bullets\[(\d+)\]$/.exec(at);
  if (!content || !m) return undefined;
  return m[1] ? content.summary[+m[2]]?.text : content[m[3] as "experience" | "projects"][+m[4]]?.bullets[+m[5]]?.text;
}

function withEdits(content: ResumeDraftContent, edits: Edits): ResumeDraftContent {
  const text = (at: string, item: CitedText) => ({ ...item, text: edits[at] ?? item.text });
  return {
    ...content,
    summary: content.summary.map((s, i) => text(`summary[${i}]`, s)),
    experience: content.experience.map((s, i) => ({ ...s, bullets: s.bullets.map((b, j) => text(`experience[${i}].bullets[${j}]`, b)) })),
    projects: content.projects.map((s, i) => ({ ...s, bullets: s.bullets.map((b, j) => text(`projects[${i}].bullets[${j}]`, b)) })),
  };
}

function DraftView({ applicationId, preparing, summary, onChanged, onDirty }: {
  applicationId: string; preparing: boolean; summary: DocumentDraftSummary; onChanged: () => void;
  onDirty?: (dirty: boolean) => void;
}) {
  const data = useData();
  const loaded = useAsync(() => data.getDocumentDraft(applicationId, summary.id), [data, applicationId, summary.id, summary.status]);
  const [draft, setDraft] = useState<DocumentDraft | null>(null);
  const [edits, setEdits] = useState<Edits>({}); // v4: edited text by location
  const [work, setWork] = useState<ResumeDraftV5Content | null>(null); // v5: the whole unsaved working copy
  const [state, setState] = useState<{ kind: "idle" | "saving" | "saved" | "error" | "conflict"; message?: string }>({ kind: "idle" });

  useEffect(() => {
    if (loaded.data) {
      setDraft(loaded.data);
      setEdits({});
      setWork(v5Content(loaded.data));
    }
  }, [loaded.data]);

  // A generating draft is checked again every few seconds until it finishes (nothing is retried or restarted).
  useEffect(() => {
    if (draft?.status !== "generating") return;
    const timer = window.setTimeout(() => {
      loaded.reload();
      onChanged();
    }, POLL_MS);
    return () => window.clearTimeout(timer);
  }, [draft, loaded.reload, onChanged]);

  const dirty = useMemo(() => work
    ? JSON.stringify(work) !== JSON.stringify(draft?.content)
    : Object.entries(edits).some(([at, t]) => t !== textAt(draft?.content ?? null, at)), [edits, work, draft]);
  useUnsavedWarning(dirty, "this résumé"); // in-app links and closing/reloading the tab ask first
  useEffect(() => onDirty?.(dirty), [dirty, onDirty]);

  if (!draft) {
    return loaded.error ? <ErrorBox message={`Couldn't load this draft: ${loaded.error}`} onRetry={loaded.reload} /> : <Loading what="draft" />;
  }

  const save = async () => {
    if (!draft.content) return;
    const texts = work ? [...work.summary, ...work.experience.flatMap((x) => x.bullets), ...work.projects.flatMap((x) => x.bullets)]
      .map((x) => x.text) : Object.values(edits);
    if (texts.some((t) => !t.trim())) {
      return setState({ kind: "error", message: "A summary sentence or bullet can't be empty." });
    }
    setState({ kind: "saving" });
    try {
      const content = work ?? withEdits(draft.content as ResumeDraftContent, edits);
      const saved = await data.updateDocumentDraft(applicationId, draft.id, draft.version, content);
      setDraft(saved);
      setEdits({});
      setWork(v5Content(saved));
      const issues = saved.report?.issues ?? [];
      setState({ kind: "saved", message: `Saved. Checks re-run: ${issues.length ? `${issues.length} to review (advisory)` : "nothing to review"}.` });
      onChanged();
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) setState({ kind: "conflict", message: e.message });
      else setState({ kind: "error", message: (e as Error).message });
    }
  };

  const reloadLatest = () => {
    setState({ kind: "idle" });
    loaded.reload();
  };

  return (
    <div className="draft">
      <details className="technical small">
        <summary>Technical details</summary>
        <p className="muted">
          {STATUS_LABELS[draft.status]} · {draft.model_id} · prompt {draft.prompt_version} · generated {formatTimestamp(draft.created_at)}
          {draft.usage?.reported_cost_usd != null && <> · cost ${draft.usage.reported_cost_usd}</>}
          {draft.usage?.input_tokens != null && <> · {draft.usage.input_tokens} in / {draft.usage.output_tokens ?? "?"} out tokens</>}
        </p>
      </details>

      {draft.status === "generating" && <p role="status">Generating… This checks again every few seconds.</p>}
      {draft.status === "failed" && (
        <div className="error" role="alert">
          <span>Generation failed{draft.error_type ? ` (${draft.error_type})` : ""}: {draft.error ?? "no details were recorded."} It isn't retried automatically.</span>
        </div>
      )}
      {draft.status === "discarded" && <p className="notice">This draft was discarded. It's shown read-only.</p>}

      {draft.content && (
        <ErrorBoundary label="This résumé draft" resetKey={`${draft.id}:${draft.version}`}>
          {work ? (
            <V5DraftContent draft={draft} work={work} editable={draft.editable} dirty={dirty}
              onChange={(next) => { setWork(next); setState({ kind: "idle" }); }} />
          ) : isV5(draft) ? (
            <p className="error" role="alert">This draft's content is incomplete, so it can't be shown for editing. Preview and download still use the saved revision.</p>
          ) : (
            <DraftContent draft={draft} edits={edits} editable={draft.editable}
              onEdit={(at, text) => { setEdits((e) => ({ ...e, [at]: text })); setState({ kind: "idle" }); }} />
          )}
        </ErrorBoundary>
      )}

      {state.kind === "conflict" && (
        <div className="error" role="alert">
          <span>{state.message} Your edits are still here and weren't saved. Copy anything you need, then reload the latest draft.</span>
          <button type="button" className="btn btn-small" onClick={reloadLatest}>Reload latest draft</button>
        </div>
      )}
      {state.kind === "error" && <ErrorBox message={`Not saved: ${state.message}`} />}
      {state.kind === "saved" && <p className="saved small" role="status">{state.message}</p>}

      <div className="form-actions draft-actions">
        {!draft.editable && <span className="muted small">{preparing ? "This revision can't be edited." : "This application is submitted, so its résumé is read-only."}</span>}
        {draft.editable && (
          <>
            <button type="button" className="btn btn-primary" disabled={!dirty || state.kind === "saving"} onClick={() => void save()}>
              {state.kind === "saving" ? "Saving…" : "Save changes"}
            </button>
            <button type="button" className="btn btn-ghost" disabled={!dirty || state.kind === "saving"}
              onClick={() => { setEdits({}); setWork(v5Content(draft)); setState({ kind: "idle" }); }}>Undo unsaved changes</button>
            {dirty && <span className="muted small" role="status">Unsaved changes</span>}
          </>
        )}
      </div>
    </div>
  );
}

/** The editable working copy of a v5 draft (null for v2-v4 drafts, which keep the text-only editor). */
function v5Content(d: DocumentDraft): ResumeDraftV5Content | null {
  return isV5(d) && d.content && "skill_groups" in d.content ? (JSON.parse(JSON.stringify(d.content)) as ResumeDraftV5Content) : null;
}

// --- v4 content ---

function DraftContent({ draft, edits, editable, onEdit }: {
  draft: DocumentDraft; edits: Edits; editable: boolean; onEdit: (at: string, text: string) => void;
}) {
  const c = draft.content as ResumeDraftContent;
  const ev = draft.evidence;
  const issuesAt = (at: string) => (draft.report?.issues ?? []).filter((i) => i.location === at);
  const line = (at: string, item: CitedText) => (
    <DraftLine key={at} at={at} item={item} evidence={ev} edited={edits[at]} original={textAt(draft.generated, at)}
      issues={issuesAt(at)} editable={editable} onEdit={onEdit} />
  );
  const sections = (part: "experience" | "projects", title: string) => c[part].length > 0 && (
    <section aria-label={title}>
      <h3>{title}</h3>
      {c[part].map((s, i) => {
        const record = recordFor(ev, s.ref);
        return (
          <article key={`${s.ref}-${i}`} className="draft-record">
            <h4>{record ? recordHeading(record) : <span className="error-text">Unknown record {s.ref} (not in this draft's evidence)</span>}</h4>
            {issuesAt(`${part}[${i}]`).map((x, n) => <p key={n} className="error-text small">{x.message}</p>)}
            <ul className="draft-lines">{s.bullets.map((b, j) => line(`${part}[${i}].bullets[${j}]`, b))}</ul>
          </article>
        );
      })}
    </section>
  );
  const omitted = c.omitted.map((ref) => recordFor(ev, ref)?.name ?? `${ref} (unknown record)`);
  const education = c.education.map((ref) => {
    const e = ev.education.find((x) => x.ref === ref);
    return e ? [e.degree, e.field_of_study, e.institution, e.dates].filter(Boolean).join(", ") : `${ref} (unknown record)`;
  });

  return (
    <>
      <Checks draft={draft} />
      {c.summary.length > 0 && (
        <section aria-label="Summary">
          <h3>Summary</h3>
          <ul className="draft-lines">{c.summary.map((s, i) => line(`summary[${i}]`, s))}</ul>
        </section>
      )}
      {sections("experience", "Experience")}
      {sections("projects", "Projects")}
      <dl className="facts">
        <dt>Skills</dt><dd>{c.skills.length ? c.skills.join(", ") : "None chosen"}</dd>
        <dt>Education</dt><dd>{education.length ? education.join("; ") : "None chosen"}</dd>
        <dt>Left out</dt><dd>{omitted.length ? omitted.join("; ") : "Nothing listed"}</dd>
      </dl>
      <RequirementsToVerify requirements={draft.requirements} gaps={c.gaps} />
    </>
  );
}
