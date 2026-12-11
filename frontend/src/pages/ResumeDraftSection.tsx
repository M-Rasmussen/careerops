import { RequirementsToVerify } from "./RequirementsToVerify";
import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router";
import { useData } from "../api/context";
import { ApiError } from "../api/errors";
import { useAsync } from "../hooks/useAsync";
import { ErrorBox, Loading, saveBlob } from "../components/ui";
import { useUnsavedWarning } from "../components/ProfileSections";
import { formatTimestamp } from "../dates";
import { Checks, DraftLine, recordFor, recordHeading } from "./DraftParts";
import { V5DraftContent, isV5 } from "./ResumeDraftV5";
import { ErrorBoundary } from "../components/ErrorBoundary";
import type {
  CitedText, DocumentDraft, DocumentDraftSummary, GenerationStatus,
  RenderFormat, AnyDraftContent, ResumeDraftContent, ResumeDraftV5Content,
} from "../types";

const POLL_MS = 3000;

const STATUS_LABELS: Record<DocumentDraftSummary["status"], string> = {
  generating: "Generating", ready: "Ready for review", failed: "Failed", discarded: "Discarded",
};

/** AI resume drafts of one application (Preparation page). Everything shown comes from the draft itself: the evidence
 * recorded when it was generated (this application's applicant information at the time, never My Profile), the
 * model's original output and the editable version. A draft is not a document: nothing here saves it to Documents or
 * selects it for the application. */
export function ResumeDraftSection({ applicationId, preparing, onDocumentCreated, currentDraftId, onSaved }: {
  applicationId: string; preparing: boolean; onDocumentCreated?: () => void;
  onSaved?: () => void; // a saved manual edit: the workspace preview and page count follow it (no AI call)
  currentDraftId?: string | null; // the résumé workspace's current revision: shown first
}) {
  const data = useData();
  const drafts = useAsync(() => data.listDocumentDrafts(applicationId), [data, applicationId]);
  const generation = useAsync(() => data.getGenerationStatus(), [data]);
  const [chosen, setChosen] = useState<string | null>(currentDraftId ?? null);

  const list = drafts.data ?? [];
  // The chosen draft, else the newest active one, else the newest (a discarded draft stays viewable, read-only).
  const current = list.find((d) => d.id === chosen) ?? list.find((d) => d.status !== "discarded") ?? list[0] ?? null;
  const generating = list.some((d) => d.status === "generating");

  const started = (draft: DocumentDraft) => {
    setChosen(draft.id);
    drafts.reload();
  };

  return (
    <section className="card" aria-labelledby="draft-h">
      <h2 id="draft-h">Resume draft (AI)</h2>
      <p className="muted small">
        A draft is written only from your saved My Profile as it was when you generated it; later profile changes reach
        the next draft, never an existing one. Review every line against its evidence before using any of it. A draft isn't a document: it isn't saved to
        Documents or selected for this application.
      </p>
      <GenerateControls applicationId={applicationId} preparing={preparing} status={generation.data}
        statusError={generation.error} busy={generating} hasDraft={!!current && current.status !== "discarded"} onStarted={started} />
      {drafts.loading && !drafts.data ? <Loading what="resume drafts" />
        : drafts.error ? <ErrorBox message={`Couldn't load resume drafts: ${drafts.error}`} onRetry={drafts.reload} />
        : list.length === 0 ? <p className="muted">No resume draft yet.</p>
        : (
          <>
            {list.length > 1 && (
              <label>
                <span>Draft</span>
                <select value={current?.id ?? ""} onChange={(e) => setChosen(e.target.value)}>
                  {!current && <option value="">Choose a draft</option>}
                  {list.map((d) => (
                    <option key={d.id} value={d.id}>{formatTimestamp(d.created_at)} · {STATUS_LABELS[d.status]}</option>
                  ))}
                </select>
              </label>
            )}
            {current && <DraftView key={current.id} applicationId={applicationId} preparing={preparing} summary={current}
              onChanged={() => { drafts.reload(); onSaved?.(); }} onDocumentCreated={onDocumentCreated} />}
          </>
        )}
    </section>
  );
}

function GenerateControls({ applicationId, preparing, status, statusError, busy, hasDraft, onStarted }: {
  applicationId: string; preparing: boolean; status: GenerationStatus | null; statusError: string | null; busy: boolean;
  hasDraft: boolean; onStarted: (d: DocumentDraft) => void;
}) {
  const data = useData();
  const available = status?.models.filter((m) => m.available) ?? [];
  const [model, setModel] = useState("");
  const [sending, setSending] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const chosen = available.find((m) => m.id === (model || status?.default_model)) ?? null;

  if (!preparing) return <p className="notice">This application is recorded as submitted, so its drafts are read-only.</p>;
  if (data.mode === "demo") return <p className="notice">The demo doesn't generate resumes; no AI provider is contacted.</p>;
  if (statusError) return <p className="notice notice-warn">Couldn't check whether resume generation is set up: {statusError}</p>;
  if (!status) return null;
  if (available.length === 0) {
    return (
      <p className="notice" role="note">
        Resume generation isn't set up. It needs a generation model configured on the server
        (<code>GENERATION_MODELS</code>{status.models.some((m) => !m.local) && <>, and an OpenRouter API key for cloud models</>}).
        Nothing is sent to any AI provider until then.
      </p>
    );
  }

  const generate = async () => {
    if (!chosen) return setProblem("Choose a model.");
    if (!chosen.local && !window.confirm(`Generate with ${chosen.model}? This sends the evidence in this application's applicant ` +
      `information (no contact details) to OpenRouter and may cost money.\n\n${status.privacy.disclosure}`)) return;
    if (hasDraft && !window.confirm("Generate a new draft? The current draft stays available in the draft list.")) return;
    setSending(true);
    setProblem(null);
    try {
      onStarted(await data.createDocumentDraft(applicationId, chosen.id, crypto.randomUUID())); // one key per deliberate click
    } catch (e) {
      setProblem((e as Error).message);
    } finally {
      setSending(false);
    }
  };

  return (
    <div className="draft-generate">
      <label>
        <span>Model</span>
        <select value={chosen?.id ?? ""} onChange={(e) => setModel(e.target.value)}>
          {!chosen && <option value="">Choose a model</option>}
          {available.map((m) => <option key={m.id} value={m.id}>{m.model} ({m.local ? "local" : "cloud, paid"})</option>)}
        </select>
      </label>
      <button type="button" className="btn btn-primary" disabled={sending || busy || !chosen} onClick={() => void generate()}>
        {sending ? "Starting…" : hasDraft ? "Generate a new draft" : "Generate draft"}
      </button>
      {busy && <p className="muted small">A draft is being generated; you can start another once it finishes.</p>}
      {problem && (
        <div className="error" role="alert">
          <span>{problem}</span> <Link to="/profile" className="btn btn-small">Open My Profile</Link>
        </div>
      )}
    </div>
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

function DraftView({ applicationId, preparing, summary, onChanged, onDocumentCreated }: {
  applicationId: string; preparing: boolean; summary: DocumentDraftSummary; onChanged: () => void;
  onDocumentCreated?: () => void;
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
  useUnsavedWarning(dirty, "this resume draft"); // in-app links and closing/reloading the tab ask first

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

  const discard = async () => {
    if (!window.confirm("Discard this draft? It stays in the draft list as discarded and can't be edited again.")) return;
    try {
      const discarded = await data.discardDocumentDraft(applicationId, draft.id);
      setDraft(discarded);
      setEdits({});
      setWork(v5Content(discarded));
      setState({ kind: "idle" });
      onChanged();
    } catch (e) {
      setState({ kind: e instanceof ApiError && e.status === 409 ? "conflict" : "error", message: (e as Error).message });
    }
  };

  const reloadLatest = () => {
    setState({ kind: "idle" });
    loaded.reload();
  };

  const canDiscard = preparing && (draft.status === "ready" || draft.status === "failed");

  return (
    <div className="draft">
      <p className="muted small">
        {STATUS_LABELS[draft.status]} · {draft.model_id} · prompt {draft.prompt_version} · generated {formatTimestamp(draft.created_at)}
        {draft.usage?.reported_cost_usd != null && <> · cost ${draft.usage.reported_cost_usd}</>}
        {draft.usage?.input_tokens != null && <> · {draft.usage.input_tokens} in / {draft.usage.output_tokens ?? "?"} out tokens</>}
      </p>

      {draft.status === "generating" && <p role="status">Generating… This checks again every few seconds.</p>}
      {draft.status === "failed" && (
        <div className="error" role="alert">
          <span>Generation failed{draft.error_type ? ` (${draft.error_type})` : ""}: {draft.error ?? "no details were recorded."} It isn't retried automatically.</span>
        </div>
      )}
      {draft.status === "discarded" && <p className="notice">This draft was discarded. It's shown read-only.</p>}

      {draft.status === "ready" && draft.content && (
        <DraftActions applicationId={applicationId} draft={draft} dirty={dirty} preparing={preparing}
          onDownloaded={() => { loaded.reload(); onDocumentCreated?.(); }} />
      )}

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
        {canDiscard && <button type="button" className="btn btn-danger" onClick={() => void discard()}>Discard draft</button>}
      </div>
    </div>
  );
}

const FORMAT_LABELS: Record<RenderFormat, string> = { pdf: "PDF", docx: "DOCX" };

/** Generate -> Review/Edit -> Download. Preview renders the saved revision in memory (nothing stored). Download keeps
 * the saved revision as this application's own document (the server records the revision and its advisory checks
 * automatically) and saves the file; nothing is selected for the application. */
function DraftActions({ applicationId, draft, dirty, preparing, onDownloaded }: {
  applicationId: string; draft: DocumentDraft; dirty: boolean; preparing: boolean; onDownloaded: () => void;
}) {
  const data = useData();
  const [busy, setBusy] = useState<"preview" | RenderFormat | null>(null);
  const [pages, setPages] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  const preview = async () => {
    setBusy("preview");
    setError(null);
    const tab = window.open("", "_blank"); // opened during the click, so it isn't blocked as a pop-up
    try {
      const { blob, pages: n } = await data.previewDocumentDraft(applicationId, draft.id);
      setPages(n);
      const href = URL.createObjectURL(blob);
      if (tab) tab.location.href = href;
      else window.open(href, "_blank");
      window.setTimeout(() => URL.revokeObjectURL(href), 60_000);
    } catch (e) {
      tab?.close();
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  const download = async (format: RenderFormat) => {
    setBusy(format);
    setError(null);
    try {
      const { blob, filename } = await data.downloadDocumentDraft(applicationId, draft.id, draft.version, format);
      saveBlob(blob, filename);
      onDownloaded();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="draft-download" role="group" aria-label="Preview and download">
      <button type="button" className="btn btn-small" disabled={busy !== null || dirty} onClick={() => void preview()}>
        {busy === "preview" ? "Rendering…" : "Preview PDF"}
      </button>
      {preparing && (["pdf", "docx"] as const).map((format) => (
        <button key={format} type="button" className={`btn btn-small${format === "pdf" ? " btn-primary" : ""}`}
          disabled={busy !== null || dirty} onClick={() => void download(format)}>
          {busy === format ? "Preparing…" : `Download ${FORMAT_LABELS[format]}`}
        </button>
      ))}
      {dirty && <span className="muted small"> Save your changes first: preview and download use the saved text.</span>}
      {pages !== null && !dirty && (
        <span className={`small${pages > 1 ? " warn-text" : ""}`} role="status">
          {" "}{pages === 1 ? "Fits on one page." : `Runs to ${pages} pages: remove a bullet, a project or some skills to fit one page.`}
        </span>
      )}
      {error && <p className="error small" role="alert">{error}</p>}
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
