// The résumé workspace (Stage 4): the conversation full width, the current résumé full width below it. The preview follows the current revision automatically; revisions are listed newest first and
// any earlier one can be made current again. Downloads use the existing draft download (nothing is selected).
import { useEffect, useRef, useState } from "react";
import { useData } from "../api/context";
import { saveBlob } from "../components/ui";
import { formatDateTime } from "../dates";
import { useAsync } from "../hooks/useAsync";
import type { DocumentDraftSummary, DraftVerification, RenderFormat, ResumePreparation, VerifiedChange } from "../types";
import { ApplicationAssistant } from "./ApplicationAssistant";
import { PREP_LABELS, isWorking, startPreparation } from "./resumePreparation";

export function ResumeWorkspace({ applicationId, preparing, onCurrent }: {
  applicationId: string; preparing: boolean; onCurrent?: (draftId: string | null) => void;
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
        <ResumePane applicationId={applicationId} preparing={preparing} prep={prep} onPrep={update} />
      </div>
    </section>
  );
}

function ResumePane({ applicationId, preparing, prep, onPrep }: {
  applicationId: string; preparing: boolean; prep: ResumePreparation | null; onPrep: (p: ResumePreparation) => void;
}) {
  const data = useData();
  const generation = useAsync(() => data.getGenerationStatus(), [data]);
  const draftId = prep?.draft_id ?? null;
  const revisions = useAsync(() => data.listDocumentDrafts(applicationId), [data, applicationId, draftId, prep?.status]);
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
  }, [data, applicationId, draftId, refresh]);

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
          {isWorking(prep) && prep?.task === "revise" ? "Updating résumé" : PREP_LABELS[status]}
        </span>
      </div>
      {data.mode === "demo" && <p className="notice">The demo doesn't prepare résumés: no AI provider is contacted.</p>}
      {status === "not_started" && preparing && data.mode !== "demo" && (
        <p>
          <button type="button" className="btn btn-primary" disabled={busy !== null} onClick={() => void start("prepare")}>
            Prepare résumé
          </button>{" "}
          <span className="muted small">The assistant writes it in the background; it may ask a question or two first.</span>
        </p>
      )}
      {isWorking(prep) && (
        <p className="muted" role="status">
          {prep?.task === "revise" ? `Applying “${prep.instruction ?? "your change"}”…` : "Writing your résumé…"} This
          continues if you leave the page.
          {(prep?.pending_requests ?? 0) > 1 && <> Your {prep!.pending_requests} requests are kept in order and applied in turn.</>}
        </p>
      )}
      {status === "needs_attention" && <p className="muted">Waiting for your answers in the conversation (or skip them there).</p>}
      {status === "failed" && (
        <p className="error" role="alert">
          {prep?.error ?? "The résumé couldn't be prepared."}{" "}
          {draftId && <>Your current résumé is unchanged. </>}
          {(prep?.pending_requests ?? 0) > 0 && (
            <>{prep!.pending_requests === 1 ? "Your request is kept" : `Your ${prep!.pending_requests} requests are kept`}: Retry applies {prep!.pending_requests === 1 ? "it" : "them"}. </>
          )}
          <button type="button" className="btn btn-small" disabled={busy !== null} onClick={() => void start("prepare")}>Retry</button>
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
              <span className={`small${preview.pages > 1 ? " warn-text" : ""}`}>
                {" "}{preview.pages === 1 ? "One page." : `${preview.pages} pages: ask the assistant to make it fit one page.`}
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
  const missed = changes.filter((c) => c.status === "not_applied");
  const applied = changes.filter((c) => c.status === "applied").length;
  const unchecked = changes.length - applied - missed.length;
  const label = (c: VerifiedChange) => `${c.action} ${c.new || c.old}`.trim() + (c.where ? ` (${c.where})` : "");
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
