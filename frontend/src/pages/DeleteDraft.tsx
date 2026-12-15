import { useId, useState } from "react";
import { useData } from "../api/context";

/** "Delete draft" for a Preparing application (never a submitted one: the API refuses those). An explicit confirmation
 * says what goes and what stays; documents created for the application are kept in the library unless the applicant
 * chooses otherwise. The saved job itself is untouched, so it returns to Saved jobs as not started. */
export function DeleteDraft({ applicationId, title, onDeleted }: { applicationId: string; title: string; onDeleted: () => void }) {
  const data = useData();
  const id = useId();
  const [open, setOpen] = useState(false);
  const [owned, setOwned] = useState<number | null>(null); // documents this application owns (null = still checking)
  const [documents, setDocuments] = useState<"keep" | "delete">("keep");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function begin() {
    setOpen(true);
    setError(null);
    setDocuments("keep");
    setOwned(null);
    try {
      setOwned((await data.getApplicationDocuments(applicationId)).own_documents.length);
    } catch (e) {
      setError(`Couldn't check this application's documents: ${(e as Error).message}`);
    }
  }

  async function confirm() {
    setBusy(true);
    setError(null);
    try {
      await data.deleteApplication(applicationId, owned ? documents : undefined);
      setOpen(false);
      onDeleted();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  if (!open) {
    return (
      <button type="button" className="btn btn-small btn-ghost btn-danger" onClick={() => void begin()}>
        Delete draft<span className="sr-only"> for {title}</span>
      </button>
    );
  }
  return (
    <div className="card confirm-panel" role="dialog" aria-labelledby={`${id}-h`} aria-describedby={`${id}-d`}>
      <h3 id={`${id}-h`}>Delete the draft for “{title}”?</h3>
      <div id={`${id}-d`} className="small">
        <p><strong>Deleted:</strong> this draft's résumé revisions and manual edits, its career-assistant conversation, pending
          résumé changes, details marked “only for this résumé”, and learned details from this conversation still waiting for
          your decision.</p>
        <p><strong>Kept:</strong> the job (it stays in Saved jobs, ready to prepare again), everything already saved to My
          Profile, and your document library.</p>
      </div>
      {owned === null && !error && <p className="muted small" role="status">Checking this application's documents…</p>}
      {owned !== null && owned > 0 && (
        <fieldset className="checks">
          <legend>{owned === 1 ? "1 document was created for this application" : `${owned} documents were created for this application`}</legend>
          <label className="inline-check">
            <input type="radio" name={`${id}-docs`} checked={documents === "keep"} onChange={() => setDocuments("keep")} />
            Keep {owned === 1 ? "it" : "them"} in Documents
          </label>
          <label className="inline-check">
            <input type="radio" name={`${id}-docs`} checked={documents === "delete"} onChange={() => setDocuments("delete")} />
            Delete {owned === 1 ? "it" : "them"} too
          </label>
        </fieldset>
      )}
      {error && <p className="error" role="alert">{error}</p>}
      <div className="actions">
        <button type="button" className="btn btn-small btn-danger-solid" disabled={busy || owned === null} onClick={() => void confirm()}>
          {busy ? "Deleting…" : "Delete draft"}
        </button>
        <button type="button" className="btn btn-small btn-ghost" disabled={busy} onClick={() => setOpen(false)}>Cancel</button>
      </div>
    </div>
  );
}
