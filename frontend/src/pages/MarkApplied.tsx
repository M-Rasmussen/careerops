import { useId, useState, type FormEvent } from "react";
import { useData } from "../api/context";
import { addDays, today } from "../dates";

/** "Mark as applied" for a saved job or its Preparing draft: after you've submitted on the employer's site, the draft becomes the
 * Applied record (same application; the server keeps its résumés, conversation and documents). */
export function MarkApplied({ jobId, title, onDone }: { jobId: string; title: string; onDone: () => void }) {
  const data = useData();
  const id = useId();
  const [open, setOpen] = useState(false);
  const [applied, setApplied] = useState(today());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function confirm(e: FormEvent) {
    e.preventDefault();
    if (!applied) return setError("Application date is required.");
    if (applied > addDays(today(), 1)) return setError("Application date cannot be in the future.");
    setBusy(true);
    setError(null);
    try {
      await data.createApplication({ job_id: jobId, submission_confirmed: true, status: "applied", applied_date: applied,
        follow_up_date: null, notes: null });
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
      {error && <p className="error" role="alert">{error}</p>}
      <div className="actions">
        <button type="submit" className="btn btn-primary btn-small" disabled={busy}>{busy ? "Saving…" : "Confirm applied"}</button>
        <button type="button" className="btn btn-small btn-ghost" disabled={busy} onClick={() => setOpen(false)}>Cancel</button>
      </div>
    </form>
  );
}
