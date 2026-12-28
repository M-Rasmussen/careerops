import { useEffect, useId, useState, type FormEvent } from "react";
import { useData } from "../api/context";
import { addDays, formatDate, today } from "../dates";
import type { DocumentKind, SubmittedDocuments } from "../types";

const KINDS: [DocumentKind, string][] = [["resume", "Résumé sent"], ["cover_letter", "Cover letter sent"]];

/** "Mark as applied" for a saved job or its Preparing draft: after you've submitted on the employer's site, the draft becomes the
 * Applied record (same application; the server keeps its résumés, conversation and documents). With a draft, you also say
 * which exact résumé and cover-letter versions were sent (prefilled with the latest available; "Decide later" leaves them
 * unconfirmed); they're pinned, so later revisions never replace them. */
export function MarkApplied({ jobId, applicationId, title, onDone }: {
  jobId: string; applicationId?: string; title: string; onDone: () => void;
}) {
  const data = useData();
  const id = useId();
  const [open, setOpen] = useState(false);
  const [applied, setApplied] = useState(today());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [proposal, setProposal] = useState<SubmittedDocuments | null>(null);
  const [sent, setSent] = useState<Record<DocumentKind, string>>({ resume: "later", cover_letter: "later" });

  useEffect(() => {
    if (!open || !applicationId) return;
    let cancelled = false;
    data.getSubmittedDocuments(applicationId).then((p) => {
      if (cancelled) return;
      setProposal(p);
      const pick = (k: DocumentKind) => p.items.find((i) => i.kind === k)?.version?.id ?? "later";
      setSent({ resume: pick("resume"), cover_letter: pick("cover_letter") });
    }).catch(() => { /* the documents step is optional: without it they stay unconfirmed */ });
    return () => { cancelled = true; };
  }, [open, applicationId, data]);

  async function confirm(e: FormEvent) {
    e.preventDefault();
    if (!applied) return setError("Application date is required.");
    if (applied > addDays(today(), 1)) return setError("Application date cannot be in the future.");
    setBusy(true);
    setError(null);
    try {
      const documents = proposal ? Object.fromEntries(KINDS.filter(([k]) => sent[k] !== "later")
        .map(([k]) => [k, sent[k] === "none" ? null : sent[k]])) : {};
      await data.createApplication({ job_id: jobId, submission_confirmed: true, status: "applied", applied_date: applied,
        follow_up_date: null, notes: null, ...(Object.keys(documents).length ? { documents } : {}) });
      setOpen(false);
      onDone();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  if (!open) {
    return (
      <button type="button" className="btn btn-small" onClick={() => { setApplied(today()); setError(null); setOpen(true); }}>
        Mark as applied<span className="sr-only"> for {title}</span>
      </button>
    );
  }
  return (
    <form className="card mark-applied" role="dialog" aria-labelledby={`${id}-h`} onSubmit={confirm}>
      <h3 id={`${id}-h`}>Mark “{title}” as applied?</h3>
      <p className="muted small">Only if you've actually submitted the application. Your résumé versions, conversation and
        documents are kept.</p>
      <label htmlFor={`${id}-date`}>Application date</label>
      <input id={`${id}-date`} type="date" value={applied} max={addDays(today(), 1)} autoFocus required
        onChange={(e) => setApplied(e.target.value)} />
      {proposal && KINDS.map(([kind, label]) => (
        <div key={kind}>
          <label htmlFor={`${id}-${kind}`}>{label}</label>
          <select id={`${id}-${kind}`} value={sent[kind]} onChange={(e) => setSent({ ...sent, [kind]: e.target.value })}>
            {proposal.choices[kind].map((c) => (
              <option key={c.version.id} value={c.version.id}>
                {c.document.title} · v{c.version.version_no} · {c.version.media_type === "application/pdf" ? "PDF" : "DOCX"} · {formatDate(c.version.created_at)}
                {c.document.application_id ? "" : c.document.is_master ? " (master)" : " (library)"}
              </option>
            ))}
            <option value="none">None was sent</option>
            <option value="later">Decide later</option>
          </select>
        </div>
      ))}
      {proposal && <p className="muted small">The versions you choose are kept exactly as sent; later revisions never replace them.</p>}
      {error && <p className="error" role="alert">{error}</p>}
      <div className="actions">
        <button type="submit" className="btn btn-primary btn-small" disabled={busy}>{busy ? "Saving…" : "Confirm applied"}</button>
        <button type="button" className="btn btn-small btn-ghost" disabled={busy} onClick={() => setOpen(false)}>Cancel</button>
      </div>
    </form>
  );
}
