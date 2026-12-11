// The résumé workspace (Stage 4): the conversation full width, the current résumé full width below it. The preview follows the current revision automatically; revisions are listed newest first and
// any earlier one can be made current again. Downloads use the existing draft download (nothing is selected).
import { useEffect, useRef, useState } from "react";
import { useData } from "../api/context";
import { saveBlob } from "../components/ui";
import { formatDateTime } from "../dates";
import { useAsync } from "../hooks/useAsync";
import type { DocumentDraftSummary, DraftVerification, RenderFormat, ResumePreparation, VerifiedChange } from "../types";
import { ApplicationAssistant } from "./ApplicationAssistant";
import { isWorking, startPreparation, stateLabel } from "./resumePreparation";

export function ResumeWorkspace({ applicationId, preparing, onCurrent, savedKey = 0 }: {
  applicationId: string; preparing: boolean; onCurrent?: (draftId: string | null) => void;
  savedKey?: number; // changes when a manual edit is saved: the preview and page count are re-rendered
}) {
  const [prep, setPrep] = useState<ResumePreparation | null>(null);
  const update = (p: ResumePreparation) => {
    setPrep(p);
    onCurrent?.(p.draft_id);
  };
  return (
    <section className="workspace" id="workspace" aria-label="Résumé workspace">
      <div className="workspace-chat"><ApplicationAssistant applicationId={applicationId} onPreparation={update} /></div>
      <div className="workspace-resume">
        <ResumePane applicationId={applicationId} preparing={preparing} prep={prep} onPrep={update} savedKey={savedKey} />
      </div>
    </section>
  );
}

function ResumePane({ applicationId, preparing, prep, onPrep, savedKey }: {
  applicationId: string; preparing: boolean; prep: ResumePreparation | null; onPrep: (p: ResumePreparation) => void;
  savedKey: number;
}) {
  const data = useData();
  const generation = useAsync(() => data.getGenerationStatus(), [data]);
  const draftId = prep?.draft_id ?? null;
  const revisions = useAsync(() => data.listDocumentDrafts(applicationId), [data, applicationId, draftId, prep?.status, savedKey]);
  const [preview, setPreview] = useState<{ url: string; pages: number } | null>(null);
  const [refresh, setRefresh] = useState(0);
  const frame = useRef<HTMLIFrameElement>(null);
  // Browser PDF viewers: no thumbnail sidebar, page fitted to the width (ignored where unsupported).
  const viewerUrl = preview ? `${preview.url}#navpanes=0&view=FitH&zoom=page-width` : "";
  const fullScreen = () => {
    const el = frame.current;
    if (el?.requestFullscreen) void el.requestFullscreen().catch(() => window.open(viewerUrl, "_blank"));
    else window.open(viewerUrl, "_blank");
  };
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => { // the preview follows the current revision
    if (!draftId || data.mode === "demo") { setPreview(null); return; }
    let url: string | null = null;
    let live = true;
    data.previewDocumentDraft(applicationId, draftId).then(({ blob, pages }) => {
      if (!live) return;
      url = URL.createObjectURL(blob);
      setPreview({ url, pages });
    }).catch((e: Error) => { if (live) setError(e.message); });
    return () => { live = false; if (url) URL.revokeObjectURL(url); };
  }, [data, applicationId, draftId, refresh, savedKey]);

  const run = async (label: string, fn: () => Promise<void>) => {
    setBusy(label);
    setError(null);
    try { await fn(); } catch (e) { setError((e as Error).message); } finally { setBusy(null); }
  };
  const start = (task: "prepare" | "generate") => run(task, async () => {
    const p = await startPreparation(data, generation.data, applicationId, task);
    if (p) onPrep(p);
  });
  const download = (format: RenderFormat) => run(format, async () => {
    const draft = await data.getDocumentDraft(applicationId, draftId!);
    const { blob, filename } = await data.downloadDocumentDraft(applicationId, draft.id, draft.version, format);
    saveBlob(blob, filename);
  });
  const restore = (d: DocumentDraftSummary) => run(`restore-${d.id}`, async () => {
    onPrep(await data.restoreResumeRevision(applicationId, d.id));
  });

  const history = revisionHistory(revisions.data ?? [], draftId);
  const current = history.find((r) => r.draft.id === draftId) ?? null;
  const status = prep?.status ?? "not_started";
  return (
    <section className="card resume-pane" aria-labelledby="resume-pane-h">
      <div className="card-head">
        <h2 id="resume-pane-h">Résumé</h2>
        <span className={`prep-status prep-${status}`} role="status">
          {status === "needs_attention" && <span aria-hidden="true">! </span>}
          {stateLabel(prep, preview?.pages)}
        </span>
      </div>
      {data.mode === "demo" && <p className="notice">The demo doesn't prepare résumés: no AI provider is contacted.</p>}
      {status === "not_started" && preparing && data.mode !== "demo" && (
        <p>
          <button type="button" className="btn btn-primary" disabled={busy !== null} onClick={() => void start("prepare")}>
            Prepare résumé
          </button>{" "}
          <span className="muted small">The assistant reviews the job and your profile, asks only if something would
            materially strengthen the résumé, and otherwise writes it straight away.</span>
        </p>
      )}
      {isWorking(prep) && (
        <p className="muted" role="status">
          {prep?.task === "revise" ? `Applying your ${(prep.pending_requests ?? 0) > 1 ? `${prep.pending_requests} changes` : "change"}…`
            : prep?.task === "prepare" ? "Reviewing the job and your experience…" : "Writing your résumé…"}{" "}
          This continues if you leave the page.{draftId && <> The current résumé stays until the new one is ready.</>}
        </p>
      )}
      {status === "needs_attention" && (
        <p className="notice" role="note">
          Consulting: the assistant asked a few questions in the conversation. No résumé is written until you choose to
          generate it.{" "}
          <button type="button" className="btn btn-small" disabled={busy !== null} onClick={() => void start("generate")}>
            Skip and generate résumé
          </button>
        </p>
      )}
      {status === "ready_to_generate" && preparing && (
        <p className="notice" role="note">
          The assistant has what it needs.{" "}
          <button type="button" className="btn btn-small btn-primary" disabled={busy !== null} onClick={() => void start("generate")}>
            Generate résumé
          </button>
        </p>
      )}
      {!isWorking(prep) && preparing && (prep?.requests?.length ?? 0) > 0 && status !== "failed" && (
        <PendingChanges prep={prep!} busy={busy !== null} hasResume={draftId !== null}
          onRemove={(id) => void run(`remove-${id}`, async () => onPrep(await data.removeResumeRequest(applicationId, id)))}
          onGenerate={() => void start("generate")} />
      )}
      {status === "failed" && (
        <p className="error" role="alert">
          {prep?.error ?? "The résumé couldn't be prepared."}{" "}
          {draftId && <>Your current résumé is unchanged. </>}
          {(prep?.pending_requests ?? 0) > 0 && (
            <>{prep!.pending_requests === 1 ? "Your request is kept" : `Your ${prep!.pending_requests} requests are kept`}: Retry applies {prep!.pending_requests === 1 ? "it" : "them"}. </>
          )}
          <button type="button" className="btn btn-small" disabled={busy !== null} onClick={() => void start(draftId ? "generate" : "prepare")}>Retry</button>
        </p>
      )}
      {error && <p className="error small" role="alert">{error}</p>}
      {draftId && (
        <>
          <div className="draft-download" role="group" aria-label="Download">
            {preparing && (["pdf", "docx"] as const).map((f) => (
              <button key={f} type="button" className={`btn btn-small${f === "pdf" ? " btn-primary" : ""}`}
                disabled={busy !== null} onClick={() => void download(f)}>
                {busy === f ? "Preparing…" : `Download ${f.toUpperCase()}`}
              </button>
            ))}
            <button type="button" className="btn btn-small" disabled={!preview} onClick={fullScreen}>Open full screen</button>
            <button type="button" className="btn btn-small btn-ghost" onClick={() => setRefresh((n) => n + 1)}>Refresh preview</button>
            {preview && (
              <span className={`small${preview.pages > 1 ? " warn-text" : ""}`} role="status">
                {" "}{preview.pages === 1 ? "✓ Fits on one page." :
                  `Formatting issue: ${preview.pages} pages, so the one-page check failed. Ask the assistant to shorten it, or edit it below.`}
                {preview.pages === 1 && current?.draft.verification?.page?.corrected && " (shortened automatically)"}
              </span>
            )}
          </div>
          {current && (
            <p className="revision-current muted">
              Current: <strong>Revision {current.number}</strong> · {current.what} {formatDateTime(current.draft.created_at)}
              {current.edited && <> · edited manually {formatDateTime(current.draft.updated_at)}</>}
              {current.restored && prep?.updated_at && <> · restored {formatDateTime(prep.updated_at)}</>}
            </p>
          )}
          {current?.draft.verification && <ChangeChecks verification={current.draft.verification} />}
          {history.length > 1 && (
            <details className="revisions">
              <summary>Revision history ({history.length})</summary>
              <ol className="list" reversed>
                {history.map((r) => (
                  <li key={r.draft.id}>
                    <span className="list-main">
                      <span><strong>Revision {r.number}</strong> · {r.label}</span>
                      {r.draft.instruction && <span className="small">“{r.draft.instruction}”</span>}
                      {r.draft.verification && <ChangeChecks verification={r.draft.verification} compact />}
                      <span className="muted small">
                        <time dateTime={r.draft.created_at}>{formatDateTime(r.draft.created_at)}</time>
                        {r.edited && <> · edited manually {formatDateTime(r.draft.updated_at)}</>}
                        {r.restored && prep?.updated_at && <> · restored {formatDateTime(prep.updated_at)}</>}
                      </span>
                    </span>
                    {r.draft.id === draftId ? <span className="badge">Current</span> : (
                      <button type="button" className="btn btn-small" disabled={busy !== null || isWorking(prep)}
                        onClick={() => void restore(r.draft)}>Restore<span className="sr-only"> revision {r.number}</span></button>
                    )}
                  </li>
                ))}
              </ol>
            </details>
          )}
          {preview ? <iframe ref={frame} className="resume-preview" title="Résumé preview" src={viewerUrl} allowFullScreen />
            : <p className="muted">Rendering the preview…</p>}
          <p className="muted small">
            Ask for changes in the conversation; each change is saved as a new revision. To edit text yourself, use{" "}
            <a href="#draft-h">Resume draft</a> below.
          </p>
        </>
      )}
    </section>
  );
}

/** Change requests collected from the conversation, waiting to be applied together in one revision. */
function PendingChanges({ prep, busy, hasResume, onRemove, onGenerate }: {
  prep: ResumePreparation; busy: boolean; hasResume: boolean; onRemove: (id: string) => void; onGenerate: () => void;
}) {
  const requests = prep.requests ?? [];
  return (
    <div className="pending-changes" role="region" aria-label="Pending changes">
      <p className="small"><strong>Pending changes ({requests.length})</strong>: applied together in one new revision.</p>
      <ol className="small">
        {requests.map((r, i) => (
          <li key={r.id ?? i}>
            {r.instruction}{" "}
            {r.unapplied && <span className="warn-text">(not applied last time: reword it or try again) </span>}
            {r.id && (
              <button type="button" className="btn btn-small btn-ghost" disabled={busy} onClick={() => onRemove(r.id!)}>
                Remove<span className="sr-only"> change {i + 1}</span>
              </button>
            )}
          </li>
        ))}
      </ol>
      {prep.status !== "needs_attention" && prep.status !== "ready_to_generate" && (
        <button type="button" className="btn btn-small btn-primary" disabled={busy} onClick={onGenerate}>
          {hasResume ? "Generate updated résumé" : "Generate résumé"}
        </button>
      )}
    </div>
  );
}

interface Revision {
  draft: DocumentDraftSummary;
  number: number; // 1 = the oldest ready draft
  label: string; // how it was made
  what: string; // "generated" / "revised", for the current line
  edited: boolean; // changed by hand after it was written
  restored: boolean; // the current résumé, but not the newest revision: made current again with Restore
}

/** Ready drafts as numbered revisions, newest first (from stored timestamps and revision metadata only). */
export function revisionHistory(drafts: DocumentDraftSummary[], currentId: string | null): Revision[] {
  const ready = drafts.filter((d) => d.status === "ready").sort((a, b) => a.created_at.localeCompare(b.created_at));
  const newest = ready[ready.length - 1]?.id;
  return ready.map((d, i) => ({
    draft: d, number: i + 1,
    label: d.revision_of ? "Conversational revision" : i === 0 ? "Initial generation" : "Generated again",
    what: d.revision_of ? "revised" : "generated",
    edited: (d.version ?? 1) > 1,
    restored: d.id === currentId && d.id !== newest,
  })).reverse();
}

/** What was checked after a revision: each requested change applied, not confirmed, or not checkable by the app. */
export function ChangeChecks({ verification, compact = false }: { verification: DraftVerification; compact?: boolean }) {
  const changes = verification.requests;
  if (!changes.length) return null;
  const missed = changes.filter((c) => c.status === "not_applied" || c.status === "partial");
  const applied = changes.filter((c) => c.status === "applied").length;
  const unchecked = changes.length - applied - missed.length;
  const label = (c: VerifiedChange) => `${c.action} ${c.new || c.old}`.trim() + (c.where ? ` (${c.where})` : "") +
    (c.status === "partial" ? " (partly found)" : "");
  const counts = [applied && `${applied} confirmed`, unchecked && `${unchecked} not checkable automatically`]
    .filter(Boolean).join(", ");
  return (
    <div className={`change-checks small${missed.length ? " warn-text" : ""}`}>
      {missed.length ? (
        <>
          <span>Couldn't confirm {missed.length === 1 ? "this change" : "these changes"}: check the preview{compact ? "" : ", or ask again"}.</span>
          <ul>{missed.map((c, i) => <li key={i}>{label(c)}</li>)}</ul>
        </>
      ) : <span>✓ Requested changes: {counts}.</span>}
      {missed.length > 0 && counts && <span className="muted"> Others: {counts}.</span>}
    </div>
  );
}
