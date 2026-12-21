// The workspace's Cover letter tab: write a cover letter (only on a click, with the résumé writer's model), review its
// PDF preview (the file a download gives), edit the body, apply changes asked for in the conversation, download the
// PDF and restore earlier letters. Nothing here writes a letter by itself, and nothing here changes the résumé.
import { useCallback, useEffect, useState, type ReactNode } from "react";
import { useData } from "../api/context";
import { PdfPages } from "../components/PdfPages";
import { saveBlob } from "../components/ui";
import { formatDateTime, today } from "../dates";
import type { CoverLetterState } from "../types";
import { modelLabel } from "./aiModel";
import { revisionHistory } from "./resumePreparation";

const POLL_MS = 3000;

export function CoverLetterTab({ applicationId, preparing, active, refreshKey, conversation, onChat }: {
  applicationId: string; preparing: boolean;
  active: boolean; // the tab is shown: its state is reloaded (changes may have been asked for in the conversation)
  refreshKey: number; // bumped when the conversation changes
  conversation: ReactNode; onChat: () => void;
}) {
  const data = useData();
  const demo = data.mode === "demo";
  const [state, setState] = useState<CoverLetterState | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState<string | null>(null); // the body being edited (paragraphs, blank lines between)
  const [preview, setPreview] = useState<{ url: string; pages: number } | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);

  const load = useCallback(() => data.getCoverLetter(applicationId).then(setState)
    .catch((e: Error) => setError(e.message)), [data, applicationId]);
  useEffect(() => { if (active) void load(); }, [active, refreshKey, load]);
  useEffect(() => { // while a letter is being written (it continues if the page is left)
    if (!state?.generating) return;
    const t = window.setInterval(() => void load(), POLL_MS);
    return () => window.clearInterval(t);
  }, [state?.generating, load]);

  const current = state?.current ?? null;
  useEffect(() => { // the preview follows the current letter's saved revision (rendered by the server; no AI call)
    if (!current || demo) { setPreview(null); return; }
    let url: string | null = null;
    let live = true;
    setPreviewError(null);
    data.previewCoverLetter(applicationId, current.id, today()).then(({ blob, pages }) => {
      if (!live) return;
      url = URL.createObjectURL(blob);
      setPreview({ url, pages });
    }).catch((e: Error) => { if (live) setPreviewError(e.message); });
    return () => { live = false; if (url) URL.revokeObjectURL(url); };
  }, [data, applicationId, current?.id, current?.version, demo]); // eslint-disable-line react-hooks/exhaustive-deps

  const run = async (label: string, fn: () => Promise<void>) => {
    setBusy(label);
    setError(null);
    try { await fn(); } catch (e) { setError((e as Error).message); } finally { setBusy(null); }
  };
  const write = (task: "generate" | "revise") => run(task, async () => {
    setState(await data.writeCoverLetter(applicationId, task, crypto.randomUUID())); // one key per click
  });
  const save = () => run("save", async () => {
    setState(await data.editCoverLetter(applicationId, current!.id, current!.version, editing!));
    setEditing(null);
  });
  const download = () => run("download", async () => {
    const { blob, filename } = await data.downloadCoverLetter(applicationId, current!.id, current!.version, today());
    saveBlob(blob, filename);
  });

  if (!state) return <div className="cover-letter-pane">{error ? <p className="error" role="alert">{error}</p> : <p className="muted">Loading…</p>}{conversation}</div>;
  const writing = state.generating !== null;
  const locked = busy !== null || writing || editing !== null;
  const requests = state.requests;
  const history = revisionHistory(state.history, current?.id ?? null);
  const revision = history.find((r) => r.draft.id === current?.id) ?? null;
  const findings = current?.report.issues ?? [];

  return (
    <div className="cover-letter-pane">
      {demo && <p className="notice">The demo doesn't write cover letters: no AI provider is contacted.</p>}
      {error && <p className="error small" role="alert">{error}</p>}
      {!current && !writing && preparing && !demo && (
        <div className="empty">
          <p>No cover letter yet for this application.</p>
          <button type="button" className="btn btn-primary" disabled={locked} onClick={() => void write("generate")}>
            {busy === "generate" ? "Starting…" : "Generate cover letter"}
          </button>
          <p className="muted small">Written by the résumé writer from the job, My Profile and your current résumé (not required).
            {requests.length > 0 && ` Your ${requests.length === 1 ? "pending change is" : `${requests.length} pending changes are`} included.`}</p>
        </div>
      )}
      {writing && (
        <p className="notice" role="status">
          Writing the cover letter… This continues if you leave the page.{current && " The current letter stays until the new one is ready."}
        </p>
      )}
      {state.failed && !writing && (
        <p className="error" role="alert">
          {state.failed.error ?? "The cover letter couldn't be written."}{" "}
          {current ? "Your current cover letter is unchanged. " : ""}
          {requests.length > 0 && `${requests.length === 1 ? "Your change is" : `Your ${requests.length} changes are`} kept. `}
          {preparing && (
            <button type="button" className="btn btn-small" disabled={locked}
              onClick={() => void write(current && requests.length ? "revise" : "generate")}>Try again</button>
          )}
        </p>
      )}
      {requests.length > 0 && (
        <div className="pending-changes" role="region" aria-label="Pending cover letter changes">
          <p className="small"><strong>Pending cover letter changes ({requests.length})</strong>: applied together in one new revision.</p>
          <ol className="small">
            {requests.map((r, i) => (
              <li key={r.id}>
                {r.instruction || r.verbatim}{" "}
                {preparing && (
                  <button type="button" className="btn btn-small btn-ghost" disabled={locked}
                    onClick={() => void run(`remove-${r.id}`, async () => setState(await data.removeCoverLetterRequest(applicationId, r.id)))}>
                    Remove<span className="sr-only"> change {i + 1}</span>
                  </button>
                )}
              </li>
            ))}
          </ol>
          {preparing && current && (
            <button type="button" className="btn btn-small btn-primary" disabled={locked} onClick={() => void write("revise")}>
              {busy === "revise" ? "Starting…" : "Update cover letter"}
            </button>
          )}
        </div>
      )}
      {conversation}
      {!preparing && <p className="muted small">This application is submitted: its cover letter is shown as it was prepared.</p>}
      {current && (
        <>
          <div className="preview-head">
            {revision && (
              <p className="revision-current">
                Current: <strong>Revision {revision.number}</strong> <span className="muted">· {revision.what} with {modelLabel(current.model_id)} {formatDateTime(current.created_at)}
                {revision.edited && <> · edited manually {formatDateTime(current.updated_at)}</>}
                {revision.restored && " · restored"}</span>
              </p>
            )}
            {preview && (
              <span className={`small${preview.pages > 1 ? " warn-text" : " ok-text"}`} role="status">
                {preview.pages === 1 ? "✓ Fits on one page." : `${preview.pages} pages: ask for a shorter letter, or edit it.`}
              </span>
            )}
            <span className="preview-tools">
              {preparing && !demo && (<>
                <button type="button" className="btn btn-small" disabled={locked || !current.editable}
                  onClick={() => setEditing(current.paragraphs.join("\n\n"))}>Edit</button>
                <button type="button" className="btn btn-small" disabled={locked}
                  title={`Writes a new letter from the job and your current My Profile${requests.length ? ", including your pending changes" : ""}. The current letter stays until it's ready.`}
                  onClick={() => void write("generate")}>
                  {busy === "generate" ? "Starting…" : "Generate new cover letter"}
                </button>
                <button type="button" className="btn btn-small" disabled={locked} onClick={() => void download()}>
                  {busy === "download" ? "Preparing…" : "Download PDF"}
                </button>
              </>)}
              <button type="button" className="btn btn-small" disabled={!preview} onClick={() => preview && window.open(preview.url, "_blank")}>Open PDF</button>
            </span>
          </div>
          {findings.length > 0 && (
            <details className="change-checks small">
              <summary>Checks ({findings.length} to review)</summary>
              <ul>{findings.map((f, i) => <li key={i}>Paragraph {Number(/\d+/.exec(f.location)?.[0] ?? 0) + 1}: {f.message}</li>)}</ul>
            </details>
          )}
          {editing !== null ? (
            <div className="cover-letter-edit">
              <label htmlFor="cover-letter-body" className="small">Body of the letter (separate paragraphs with a blank line; the header, date, greeting and closing are added for you)</label>
              <textarea id="cover-letter-body" value={editing} rows={18} onChange={(e) => setEditing(e.target.value)} />
              <span className="actions">
                <button type="button" className="btn btn-small btn-primary" disabled={busy !== null || !editing.trim()} onClick={() => void save()}>
                  {busy === "save" ? "Saving…" : "Save"}
                </button>
                <button type="button" className="btn btn-small btn-ghost" disabled={busy !== null} onClick={() => setEditing(null)}>Cancel</button>
              </span>
            </div>
          ) : (<>
            {previewError && <p className="error small" role="alert">Couldn't render the preview: {previewError}</p>}
            {preview ? <PdfPages url={preview.url} label="Cover letter preview" />
              : !previewError && !demo && <p className="muted" role="status">Rendering the preview…</p>}
          </>)}
          {preparing && (
            <p className="muted small">
              Ask for changes in the <button type="button" className="btn-link" onClick={onChat}>conversation</button> (say
              it's for the cover letter; they wait here until you choose Update cover letter), or use Edit.
            </p>
          )}
        </>
      )}
      {history.length > 0 && (
        <details className="revisions">
          <summary>Cover letter history ({history.length})</summary>
          <p className="muted small">Every letter is kept. Restore makes an earlier one current again (nothing is deleted or rewritten).</p>
          <ol className="list revisions" reversed>
            {history.map((r) => (
              <li key={r.draft.id}>
                <span className="list-main">
                  <span><strong>Revision {r.number}</strong> · {r.label}</span>
                  {r.draft.instruction && <span className="small">“{r.draft.instruction}”</span>}
                  <span className="muted small"><time dateTime={r.draft.created_at}>{formatDateTime(r.draft.created_at)}</time>
                    {r.edited && <> · edited manually {formatDateTime(r.draft.updated_at)}</>}</span>
                </span>
                {r.draft.id === current?.id ? <span className="badge badge-offer">Current</span> : preparing && (
                  <button type="button" className="btn btn-small" disabled={locked}
                    onClick={() => void run(`restore-${r.draft.id}`, async () => setState(await data.restoreCoverLetter(applicationId, r.draft.id)))}>
                    Restore<span className="sr-only"> revision {r.number}</span>
                  </button>
                )}
              </li>
            ))}
          </ol>
        </details>
      )}
    </div>
  );
}
