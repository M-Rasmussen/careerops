// The résumé workspace: one place to prepare, discuss, edit and download an application's résumé and cover letter. The
// action bar holds what's needed to apply (employer link, Mark as applied); tabs hold the résumé (the conversation,
// collapsible, above the preview and its downloads), the manual editor, the revision history and the cover letter (the
// same conversation moves there). Every tab stays mounted (hidden when not selected), so a
// conversation, its polling and unsaved edits survive switching tabs; nothing here calls a model by itself: résumé
// work starts only from an explicit Prepare / Generate / Retry click (or a chat message the applicant sends).
import { useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { PdfPages } from "../components/PdfPages";
import { Link, useSearchParams } from "react-router";
import { useData } from "../api/context";
import { ExternalLink, saveBlob } from "../components/ui";
import { formatDateTime } from "../dates";
import { useAsync } from "../hooks/useAsync";
import type { DocumentDraftSummary, DraftVerification, GenerationStatus, PreparationTask, ResumeReviewSummary, RenderFormat, ResumePreparation, VerifiedChange } from "../types";
import { ApplicationAssistant } from "./ApplicationAssistant";
import { CoverLetterTab } from "./CoverLetterTab";
import { DeleteDraft } from "./DeleteDraft";
import { MarkApplied } from "./MarkApplied";
import { ResumeDraftSection } from "./ResumeDraftSection";
import { isWorking, progressText, revisionHistory, startPreparation, stateLabel, type Revision } from "./resumePreparation";

export { revisionHistory, type Revision } from "./resumePreparation";
import { modelLabel, taskModel } from "./aiModel";

const TABS = [
  { id: "resume", label: "Résumé" },
  { id: "edit", label: "Edit résumé" },
  { id: "history", label: "Revision history" },
  { id: "cover-letter", label: "Cover letter" },
] as const;
type Tab = (typeof TABS)[number]["id"];

export function ResumeWorkspace({ applicationId, jobId, title, preparing, employer, onApplied, onDeleted }: {
  applicationId: string; jobId: string; title: string; preparing: boolean;
  employer: { label: string; url: string; note?: string } | null; // where the applicant applies (never opened automatically)
  onApplied: () => void; onDeleted: () => void;
}) {
  const data = useData();
  const [params, setParams] = useSearchParams();
  // ?tab=assistant (older links, the dashboard) opens the résumé tab with the conversation.
  const tab: Tab = TABS.some((t) => t.id === params.get("tab")) ? (params.get("tab") as Tab) : "resume";
  const [chatOpen, setChatOpen] = useState(true);
  const chatRef = useRef<HTMLDetailsElement>(null);
  const openChat = () => {
    setChatOpen(true);
    if (tab !== "resume" && tab !== "cover-letter") setTab("resume");
    setTimeout(() => chatRef.current?.scrollIntoView?.({ behavior: "smooth", block: "start" }), 0);
  };
  const setTab = (t: Tab) => {
    const next = new URLSearchParams(params);
    if (t === "resume") next.delete("tab"); else next.set("tab", t);
    setParams(next, { replace: true });
  };
  const [prep, setPrep] = useState<ResumePreparation | null>(null);
  const [messages, setMessages] = useState(0); // the conversation's length: the cover letter reloads when it changes
  // One conversation for both tabs: rendered once into `chatHost`, which moves into the visible tab's slot.
  const [chatHost] = useState(() => document.createElement("div"));
  const chatSlot = (k: "resume" | "cover-letter") => (el: HTMLDivElement | null) => { // called when a slot mounts
    if (el && k === (tab === "cover-letter" ? "cover-letter" : "resume") && chatHost.parentElement !== el) el.appendChild(chatHost);
  };
  const [saved, setSaved] = useState(0); // a saved manual edit: the preview, page count and history follow it
  const [dirty, setDirty] = useState(false); // unsaved edits in the editor: downloads use the saved text, so wait
  const revisions = useAsync(() => data.listDocumentDrafts(applicationId), [data, applicationId, prep?.draft_id, prep?.status, saved]);
  // The current résumé: the preparation's, else (older applications) the newest ready draft, like the server's rule.
  const newestReady = [...(revisions.data ?? [])].filter((d) => d.status === "ready")
    .sort((a, b) => b.created_at.localeCompare(a.created_at))[0]?.id ?? null;
  const draftId = prep?.draft_id ?? newestReady;
  const history = revisionHistory(revisions.data ?? [], draftId);
  const current = history.find((r) => r.draft.id === draftId) ?? null;
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pages, setPages] = useState<number | null>(null);

  const run = async (label: string, fn: () => Promise<void>) => {
    setBusy(label);
    setError(null);
    try { await fn(); } catch (e) { setError((e as Error).message); } finally { setBusy(null); }
  };
  const start = (task: PreparationTask) => run(task, async () => {
    setPrep(await startPreparation(data, applicationId, task));
  });
  const download = (format: RenderFormat) => run(format, async () => {
    const draft = await data.getDocumentDraft(applicationId, draftId!);
    const { blob, filename } = await data.downloadDocumentDraft(applicationId, draft.id, draft.version, format);
    saveBlob(blob, filename);
  });
  const restore = (d: DocumentDraftSummary) => run(`restore-${d.id}`, async () => {
    setPrep(await data.restoreResumeRevision(applicationId, d.id));
  });

  const tabRefs = useRef<Record<string, HTMLButtonElement | null>>({});
  const onTabKey = (e: KeyboardEvent) => { // arrow keys move between tabs (WAI-ARIA tabs pattern)
    const i = TABS.findIndex((t) => t.id === tab);
    const next = e.key === "ArrowRight" ? (i + 1) % TABS.length : e.key === "ArrowLeft" ? (i + TABS.length - 1) % TABS.length
      : e.key === "Home" ? 0 : e.key === "End" ? TABS.length - 1 : -1;
    if (next < 0) return;
    e.preventDefault();
    setTab(TABS[next].id);
    tabRefs.current[TABS[next].id]?.focus();
  };
  const generation = useAsync(() => data.getGenerationStatus(), [data]);
  const status = prep?.status ?? "not_started";
  const canDownload = preparing && draftId !== null && data.mode !== "demo";
  const pending = prep?.pending_requests ?? 0;
  const panel = (id: Tab, children: ReactNode) => (
    <div role="tabpanel" id={`panel-${id}`} aria-labelledby={`tab-${id}`} hidden={tab !== id} className="workspace-panel">
      {children}
    </div>
  );

  return (
    <section className="workspace" id="workspace" aria-label="Résumé workspace">
      <div className="workspace-bar" role="group" aria-label="Application actions">
        {employer ? (
          <ExternalLink href={employer.url} className="btn btn-primary">{employer.label}</ExternalLink>
        ) : <span className="muted small">No employer application or posting link for this job.</span>}
        {preparing && <MarkApplied jobId={jobId} applicationId={applicationId} title={title} onDone={onApplied} />}
        <span className={`prep-status prep-${status} workspace-state${(pages ?? 0) > 1 ? " warn-text" : ""}`} role="status">
          {stateLabel(prep, pages)}
        </span>
        {preparing && <span className="workspace-bar-end"><DeleteDraft applicationId={applicationId} title={title} onDeleted={onDeleted} /></span>}
      </div>
      {employer?.note && <p className="muted small">{employer.note}</p>}
      {preparing && data.mode !== "demo" && generation.data && <AiModels status={generation.data} />}
      {dirty && <p className="muted small" role="status">You have unsaved edits in Edit résumé. Downloads use the last saved version.</p>}
      {error && <p className="error small" role="alert">{error}</p>}

      <div className="tabs" role="tablist" aria-label="Workspace sections" onKeyDown={onTabKey}>
        {TABS.map((t) => (
          <button key={t.id} type="button" role="tab" id={`tab-${t.id}`} aria-controls={`panel-${t.id}`}
            aria-selected={tab === t.id} tabIndex={tab === t.id ? 0 : -1} ref={(el) => { tabRefs.current[t.id] = el; }}
            className={tab === t.id ? "tab tab-active" : "tab"} onClick={() => setTab(t.id)}>
            {t.label}
            {t.id === "history" && history.length > 0 && <span className="tab-count"> ({history.length})</span>}
          </button>
        ))}
      </div>

      {panel("resume", (
        <ResumePane applicationId={applicationId} preparing={preparing} prep={prep} draftId={draftId} current={current}
          busy={busy} savedKey={saved} onStart={start} onPages={setPages} onTab={setTab} onChat={openChat}
          onRemoveRequest={(id) => void run(`remove-${id}`, async () => setPrep(await data.removeResumeRequest(applicationId, id)))}
          conversation={<div ref={chatSlot("resume")} />}
          downloads={canDownload && (<>
            {(["pdf", "docx"] as const).map((f) => (
              <button key={f} type="button" className="btn btn-small" disabled={busy !== null || dirty}
                title={dirty ? "Save or undo your edits in Edit résumé first: downloads use the saved text." : undefined}
                onClick={() => void download(f)}>
                {busy === f ? "Preparing…" : `Download ${f.toUpperCase()}`}
              </button>
            ))}
            <button type="button" className="btn btn-small" disabled={busy !== null || isWorking(prep)}
              title={`Writes a new résumé from your current My Profile and the job${pending
                ? `, including your ${pending === 1 ? "pending change" : `${pending} pending changes`}` : ""}. The current résumé stays until it's ready.`}
              onClick={() => void start("fresh")}>
              {busy === "fresh" ? "Starting…" : "Generate new résumé"}
            </button>
          </>)} />
      ))}
      {panel("edit", (
        <ResumeDraftSection applicationId={applicationId} preparing={preparing} currentDraftId={draftId}
          revision={current} onSaved={() => setSaved((n) => n + 1)} onDirty={setDirty} />
      ))}
      {panel("history", (
        <RevisionHistory history={history} draftId={draftId} prep={prep} preparing={preparing} busy={busy} onRestore={(d) => void restore(d)} />
      ))}
      {panel("cover-letter", (
        <CoverLetterTab applicationId={applicationId} preparing={preparing} active={tab === "cover-letter"}
          refreshKey={messages} onChat={openChat}
          conversation={<div ref={chatSlot("cover-letter")} />} />
      ))}
      {createPortal(
        <details ref={chatRef} className="card conversation" open={chatOpen}
          onToggle={(e) => setChatOpen((e.currentTarget as HTMLDetailsElement).open)}>
          <summary>Career assistant</summary>
          <ApplicationAssistant applicationId={applicationId} onPreparation={setPrep} onMessages={setMessages} />
        </details>, chatHost)}
    </section>
  );
}

function ResumePane({ applicationId, preparing, prep, draftId, current, busy, savedKey, onStart, onPages, onTab, onChat, onRemoveRequest, conversation, downloads }: {
  applicationId: string; preparing: boolean; prep: ResumePreparation | null; draftId: string | null; current: Revision | null;
  busy: string | null; savedKey: number; onStart: (task: PreparationTask) => void; onPages: (n: number | null) => void;
  onTab: (t: Tab) => void; onChat: () => void; onRemoveRequest: (id: string) => void; conversation: ReactNode; downloads: ReactNode;
}) {
  const data = useData();
  const [preview, setPreview] = useState<{ url: string; pages: number } | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [refresh, setRefresh] = useState(0);
  const openPdf = () => { if (preview) window.open(preview.url, "_blank"); }; // the browser's own viewer (zoom, print)

  useEffect(() => { // the preview follows the current revision (rendered in memory by the server; no AI call)
    if (!draftId || data.mode === "demo") { setPreview(null); onPages(null); return; }
    let url: string | null = null;
    let live = true;
    setPreviewError(null);
    data.previewDocumentDraft(applicationId, draftId).then(({ blob, pages }) => {
      if (!live) return;
      url = URL.createObjectURL(blob);
      setPreview({ url, pages });
      onPages(pages);
    }).catch((e: Error) => { if (live) setPreviewError(e.message); });
    return () => { live = false; if (url) URL.revokeObjectURL(url); };
  }, [data, applicationId, draftId, refresh, savedKey]); // eslint-disable-line react-hooks/exhaustive-deps

  const status = prep?.status ?? "not_started";
  return (
    <div className="resume-pane">
      {data.mode === "demo" && <p className="notice">The demo doesn't prepare résumés: no AI provider is contacted.</p>}
      {status === "not_started" && !draftId && preparing && data.mode !== "demo" && (
        <div className="empty">
          <p>No résumé yet for this application.</p>
          <button type="button" className="btn btn-primary" disabled={busy !== null} onClick={() => onStart("prepare")}>
            Prepare résumé
          </button>
          <p className="muted small">The assistant writes it straight away from the job and My Profile, then an
            independent review checks it and, if needed, it's optimized once.</p>
        </div>
      )}
      {isWorking(prep) && (
        <p className="notice" role="status">
          {progressText(prep)}{" "}
          This continues if you leave the page.{draftId && <> The current résumé stays until the new one is ready.</>}
        </p>
      )}
      {status === "ready_to_generate" && preparing && (
        <p className="notice" role="note">
          No résumé yet: your requests are included when it's written.{" "}
          <button type="button" className="btn btn-small btn-primary" disabled={busy !== null} onClick={() => onStart("generate")}>
            Generate résumé
          </button>
        </p>
      )}
      {!isWorking(prep) && preparing && (prep?.requests?.length ?? 0) > 0 && status !== "failed" && (
        <PendingChanges prep={prep!} busy={busy !== null} hasResume={draftId !== null} onRemove={onRemoveRequest}
          onGenerate={() => onStart("generate")} />
      )}
      {status === "failed" && (
        <p className="error" role="alert">
          {prep?.error ?? "The résumé couldn't be prepared."}{" "}
          {draftId && <>Your current résumé is unchanged. </>}
          {(prep?.pending_requests ?? 0) > 0 && (
            <>{prep!.pending_requests === 1 ? "Your request is kept" : `Your ${prep!.pending_requests} requests are kept`}: Retry applies {prep!.pending_requests === 1 ? "it" : "them"}. </>
          )}
          {preparing && <button type="button" className="btn btn-small" disabled={busy !== null} onClick={() => onStart(draftId ? "generate" : "prepare")}>Retry</button>}
        </p>
      )}
      {conversation}
      {!preparing && <p className="muted small">This application is submitted: its résumé is shown as it was prepared. Files you downloaded are under Application documents below.</p>}
      {draftId && (
        <>
          <div className="preview-head">
            {current && (
              <p className="revision-current">
                Current: <strong>Revision {current.number}</strong> <span className="muted">· {current.what} with {modelLabel(current.draft.model_id)} {formatDateTime(current.draft.created_at)}
                {current.edited && <> · edited manually {formatDateTime(current.draft.updated_at)}</>}
                {current.restored && prep?.updated_at && <> · restored {formatDateTime(prep.updated_at)}</>}</span>
              </p>
            )}
            {preview && (
              <span className={`small${preview.pages > 1 ? " warn-text" : " ok-text"}`} role="status">
                {preview.pages === 1 ? "✓ Fits on one page." :
                  `Formatting issue: ${preview.pages} pages, so the one-page check failed. Ask the assistant to shorten it, or edit it in Edit résumé.`}
                {preview.pages === 1 && current?.draft.verification?.page?.corrected && " (shortened automatically)"}
              </span>
            )}
            <span className="preview-tools">
              {downloads}
              <button type="button" className="btn btn-small" disabled={!preview} onClick={openPdf}>Open PDF</button>
              <button type="button" className="btn btn-small btn-ghost" onClick={() => setRefresh((n) => n + 1)}>Refresh preview</button>
            </span>
          </div>
          {current?.draft.verification?.review && <ReviewSummary review={current.draft.verification.review} />}
          {current?.draft.verification && <ChangeChecks verification={current.draft.verification} />}
          {previewError && <p className="error small" role="alert">Couldn't render the preview: {previewError}</p>}
          {preview ? <PdfPages url={preview.url} label="Résumé preview" />
            : !previewError && <p className="muted" role="status">Rendering the preview…</p>}
          {preparing && (
            <p className="muted small">
              Ask for changes in the <button type="button" className="btn-link" onClick={onChat}>conversation</button> (each
              set of changes becomes a new revision), or change the text yourself in{" "}
              <button type="button" className="btn-link" onClick={() => onTab("edit")}>Edit résumé</button>.
            </p>
          )}
        </>
      )}
    </div>
  );
}

function RevisionHistory({ history, draftId, prep, preparing, busy, onRestore }: {
  history: Revision[]; draftId: string | null; prep: ResumePreparation | null; preparing: boolean; busy: string | null;
  onRestore: (d: DocumentDraftSummary) => void;
}) {
  if (!history.length) return <p className="muted">No revisions yet. Each generated or revised résumé is kept here.</p>;
  return (
    <>
      <p className="muted small">Every revision is kept. Restore makes an earlier one current again (nothing is deleted or regenerated).</p>
      <ol className="list revisions" reversed>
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
            {r.draft.id === draftId ? <span className="badge badge-offer">Current</span> : preparing && (
              <button type="button" className="btn btn-small" disabled={busy !== null || isWorking(prep)}
                onClick={() => onRestore(r.draft)}>Restore<span className="sr-only"> revision {r.number}</span></button>
            )}
          </li>
        ))}
      </ol>
    </>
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
      {prep.status !== "ready_to_generate" && (
        <button type="button" className="btn btn-small btn-primary" disabled={busy} onClick={onGenerate}>
          {hasResume ? "Generate updated résumé" : "Generate résumé"}
        </button>
      )}
    </div>
  );
}

/** Which model writes and discusses résumés here (configured on the server); a missing one is never replaced. */
function AiModels({ status }: { status: GenerationStatus }) {
  const roles = [["Résumé writer", taskModel(status, "writer")], ["Career assistant", taskModel(status, "assistant")]] as const;
  return (
    <p className="muted small workspace-ai">
      {roles.map(([role, m], i) => (
        <span key={role}>{i > 0 && " · "}{role}: {m ? modelLabel(m.id) : "none configured"}
          {m && !m.available && <span className="warn-text"> (not available right now)</span>}</span>
      ))}
      {" · "}<Link to="/settings/ai">AI settings</Link>
    </p>
  );
}

const CORRECTION: Record<ResumeReviewSummary["correction"], string> = {
  not_needed: "no changes were needed",
  accepted: "one optimization was applied",
  rejected: "its suggested optimization wasn't used",
  failed: "the optimization couldn't be completed",
  not_attempted: "no model calls were left to apply its suggestions",
};

const AUTOMATIC: Record<ResumeReviewSummary["correction"], string> = {
  not_needed: "",
  accepted: "One automatic optimization was applied",
  rejected: "An automatic optimization wasn't used",
  failed: "An automatic optimization couldn't be completed, so this is the first version",
  not_attempted: "No model calls were left for an automatic optimization",
};

/** What the preparation did after writing, in one line plus what is still open: never a score, never a promise. The
 * independent review is optional and off by default: when none was requested, nothing is said about a review. */
export function ReviewSummary({ review }: { review: ResumeReviewSummary }) {
  if (review.status === "not_requested") {
    const line = AUTOMATIC[review.correction];
    if (!line && !review.unresolved.length) return null;
    return (
      <div className={`change-checks small${review.unresolved.length || review.correction !== "accepted" ? " warn-text" : ""}`} role="note">
        {line && <span>{line}{review.correction === "rejected" && review.selection ? ` (${review.selection})` : ""}.</span>}
        {review.unresolved.length > 0 && <ul>{review.unresolved.map((u) => <li key={u}>{u}</li>)}</ul>}
      </div>
    );
  }
  const done = review.status === "completed";
  return (
    <div className={`change-checks small${done && !review.unresolved.length ? "" : " warn-text"}`} role="note">
      <span>
        {done ? `Independent review completed: ${CORRECTION[review.correction]}`
          : `Independent review didn't complete${review.reason ? ` (${review.reason})` : ""}: this résumé hasn't been independently reviewed`}
        {review.correction === "rejected" && review.selection ? ` (${review.selection})` : ""}
        {!done && review.correction === "accepted" ? "; a layout optimization was applied" : ""}.
      </span>
      {review.unresolved.length > 0 && <ul>{review.unresolved.map((u) => <li key={u}>{u}</li>)}</ul>}
      {review.gaps.length > 0 && (
        <span className="muted">Experience the posting asks for that your profile doesn't show: {review.gaps.join("; ")}.</span>
      )}
    </div>
  );
}

/** What was checked after a revision, from the stored draft's verification: confirmed changes are counted; every other
 * one is listed by what is known (not made, couldn't be verified, not supported by the template, optional and left out). */
export function ChangeChecks({ verification, compact = false }: { verification: DraftVerification; compact?: boolean }) {
  const changes = verification.requests;
  if (!changes.length) return null;
  const optional = changes.filter((c) => c.optional && c.status !== "applied" && c.status !== "unsupported");
  const required = changes.filter((c) => !optional.includes(c));
  const missed = required.filter((c) => c.status === "not_applied" || c.status === "partial");
  const unverified = required.filter((c) => c.status === "unverified");
  const unsupported = required.filter((c) => c.status === "unsupported");
  const applied = required.filter((c) => c.status === "applied").length;
  const label = (c: VerifiedChange) => `${c.action} ${c.new || c.old}`.trim() + (c.where ? ` (${c.where})` : "") +
    (c.status === "partial" ? " (partly found)" : "");
  const groups: [string, VerifiedChange[]][] = [
    [`Couldn't confirm ${missed.length === 1 ? "this change" : "these changes"}: check the preview${compact ? "" : ", or ask again"}.`, missed],
    ["Couldn't be verified automatically: check the preview.", unverified],
    ["Not supported by the current template (employment headings come from My Profile):", unsupported],
    ["Optional, not included:", optional],
  ];
  const attention = missed.length + unverified.length + unsupported.length;
  return (
    <div className={`change-checks small${attention ? " warn-text" : ""}`}>
      {groups.filter(([, xs]) => xs.length).map(([title, xs]) => (
        <div key={title}><span>{title}</span><ul>{xs.map((c, i) => <li key={i}>{label(c)}</li>)}</ul></div>
      ))}
      {applied > 0 && <span className={attention ? "muted" : undefined}>{attention ? "" : "✓ "}{applied} requested change{applied === 1 ? "" : "s"} confirmed.</span>}
    </div>
  );
}
