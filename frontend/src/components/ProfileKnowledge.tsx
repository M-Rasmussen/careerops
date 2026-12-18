// My Profile's professional knowledge: the statements behind each job and project (grouped by client/context), where
// each came from, and its history. Corrections and removals use the statement endpoints, so nothing is ever erased:
// a correction supersedes the old wording and a removal retracts it, and both can be restored.
import { useId, useState } from "react";
import { Link } from "react-router";
import { useData } from "../api/context";
import { useAsync } from "../hooks/useAsync";
import { formatTimestamp } from "../dates";
import { ErrorBox, Loading } from "./ui";
import { PendingCard } from "../pages/ApplicationAssistant";
import type { ProfileStatement, StatementSource } from "../types";

const SOURCE_LABELS: Record<StatementSource, string> = {
  profile: "Entered in My Profile", resume_import: "Imported from your résumé", detailed_experience: "Added as detailed experience",
  conversation: "Learned in a conversation",
};

function sourceText(s: ProfileStatement): string {
  const via = s.source_detail?.via;
  return via === "resume_edit" ? "Written in a résumé edit" : via === "my_profile" ? "Corrected in My Profile" : SOURCE_LABELS[s.source];
}

/** Earlier wordings of a statement, newest first (follows its corrections back). */
function earlier(s: ProfileStatement, all: ProfileStatement[]): ProfileStatement[] {
  const out: ProfileStatement[] = [];
  for (let id = s.supersedes_id; id; ) {
    const prev = all.find((x) => x.id === id);
    if (!prev) break;
    out.push(prev);
    id = prev.supersedes_id;
  }
  return out;
}

export type StatementsState = { list: ProfileStatement[]; set: (list: ProfileStatement[]) => void };

/** A job's or project's statements, grouped by client/context, with Edit / Remove / History. */
export function RecordStatements({ recordId, state, readOnly = false }: { recordId: string; state: StatementsState; readOnly?: boolean }) {
  const mine = state.list.filter((s) => s.owner.record_id === recordId);
  const active = mine.filter((s) => s.status === "active");
  const removed = mine.filter((s) => s.status === "retracted");
  const groups = new Map<string, ProfileStatement[]>();
  for (const s of active) groups.set(s.context?.name ?? "", [...(groups.get(s.context?.name ?? "") ?? []), s]);
  if (!mine.length) return <p className="muted small">No accomplishments yet. Use Edit to add them.</p>;
  return (
    <details className="statements">
      <summary>Accomplishments and details ({active.length})</summary>
      {[...groups].map(([group, rows]) => (
        <div key={group} className="statement-group">
          {group && <h4 className="statement-context">{group}</h4>}
          <ul className="statement-list">
            {rows.map((s) => <Statement key={s.id} s={s} state={state} readOnly={readOnly} />)}
          </ul>
        </div>
      ))}
      {removed.length > 0 && (
        <details className="statement-removed small">
          <summary>Removed ({removed.length})</summary>
          <ul className="statement-list">
            {removed.map((s) => <Statement key={s.id} s={s} state={state} readOnly={readOnly} />)}
          </ul>
        </details>
      )}
    </details>
  );
}

function Statement({ s, state, readOnly }: { s: ProfileStatement; state: StatementsState; readOnly: boolean }) {
  const data = useData();
  const id = useId();
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(s.text);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const history = earlier(s, state.list);
  const short = s.text.length > 50 ? `${s.text.slice(0, 47)}…` : s.text;

  const run = async (fn: () => Promise<ProfileStatement[]>) => {
    setBusy(true);
    setError(null);
    try {
      state.set(await fn());
      setEditing(false);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const remove = () => {
    if (window.confirm(`Remove this from My Profile?\n\n“${s.text}”\n\nIt's kept in its history and can be restored.`)) {
      void run(() => data.retractStatement(s.id));
    }
  };

  return (
    <li className={`statement${s.kind === "context" ? " statement-kind-context" : ""}`}>
      {editing ? (
        <form className="statement-edit" onSubmit={(e) => { e.preventDefault(); if (text.trim() && text.trim() !== s.text) void run(() => data.correctStatement(s.id, text.trim())); }}>
          <label htmlFor={`${id}-t`} className="sr-only">Corrected wording</label>
          <textarea id={`${id}-t`} rows={2} maxLength={2000} value={text} onChange={(e) => setText(e.target.value)} />
          <span className="actions">
            <button type="submit" className="btn btn-small btn-primary" disabled={busy || !text.trim() || text.trim() === s.text}>Save correction</button>
            <button type="button" className="btn btn-small btn-ghost" disabled={busy} onClick={() => { setEditing(false); setText(s.text); }}>Cancel</button>
          </span>
          <span className="muted small">The current wording is kept in this statement's history.</span>
        </form>
      ) : (
        <>
          <span className="statement-text">{s.text}</span>
          <span className="statement-meta muted small">
            {sourceText(s)} · {formatTimestamp(s.created_at)}
            {s.status === "retracted" && <> · removed {formatTimestamp(s.updated_at)}</>}
          </span>
          {!readOnly && (
            <span className="statement-actions">
              {s.status === "active" ? (
                <>
                  <button type="button" className="btn btn-small btn-ghost" disabled={busy} onClick={() => { setText(s.text); setEditing(true); }}
                    aria-label={`Edit: ${short}`}>Edit</button>
                  <button type="button" className="btn btn-small btn-ghost" disabled={busy} onClick={remove} aria-label={`Remove: ${short}`}>Remove</button>
                </>
              ) : (
                <button type="button" className="btn btn-small" disabled={busy} onClick={() => void run(() => data.restoreStatement(s.id))}
                  aria-label={`Restore: ${short}`}>Restore</button>
              )}
            </span>
          )}
        </>
      )}
      {error && <p className="error small" role="alert">{error}</p>}
      {history.length > 0 && (
        <details className="statement-history small">
          <summary>History ({history.length} earlier {history.length === 1 ? "wording" : "wordings"})</summary>
          <ul>
            {history.map((h) => (
              <li key={h.id}>
                <span className="muted">“{h.text}”</span> <span className="muted">· {sourceText(h)}, {formatTimestamp(h.created_at)}</span>
                {!readOnly && (
                  <button type="button" className="btn btn-small btn-ghost" disabled={busy} onClick={() => void run(() => data.restoreStatement(h.id))}>
                    Restore this wording
                  </button>
                )}
              </li>
            ))}
          </ul>
        </details>
      )}
    </li>
  );
}

/** Statements that belong to no job or project (things learned, familiarity, education notes). */
export function OtherKnowledge({ state }: { state: StatementsState }) {
  const other = state.list.filter((s) => s.status !== "superseded" && (s.owner.source === "general" || s.owner.source === "education"));
  if (!other.length) return null;
  const active = other.filter((s) => s.status === "active");
  return (
    <section className="card" aria-labelledby="other-knowledge-h">
      <h2 id="other-knowledge-h">Other knowledge</h2>
      <p className="muted small">Things you're learning or familiar with, not tied to a job or project. They're kept for the assistant's context.</p>
      <ul className="statement-list">
        {active.map((s) => (
          <Statement key={s.id} s={{ ...s, text: s.owner.source === "education" && s.owner.name ? `${s.text} (${s.owner.name})` : s.text }} state={state} readOnly={false} />
        ))}
      </ul>
      {other.length > active.length && (
        <details className="statement-removed small">
          <summary>Removed ({other.length - active.length})</summary>
          <ul className="statement-list">
            {other.filter((s) => s.status === "retracted").map((s) => <Statement key={s.id} s={s} state={state} readOnly={false} />)}
          </ul>
        </details>
      )}
    </section>
  );
}

/** Learned details from résumé conversations that wait for a decision, across applications. Resolving one here is the
 * same Save / Not now / association as in the conversation; nothing here ever blocks résumé generation. */
export function PendingDecisions({ onResolved }: { onResolved: () => void }) {
  const data = useData();
  const { data: pending, error, loading, reload } = useAsync(() => data.getPendingKnowledge(), [data]);
  const [actionError, setActionError] = useState<string | null>(null);
  if (loading && !pending) return <Loading what="details waiting for your decision" />;
  if (error) return <ErrorBox message={`Couldn't load details waiting for your decision: ${error}`} onRetry={reload} />;
  if (!pending?.groups.length) return null;
  return (
    <section className="card pending-decisions" id="pending" aria-labelledby="pending-h">
      <h2 id="pending-h">Waiting for your decision</h2>
      <p className="muted small">Details the career assistant noticed but didn't save on its own. Résumés never wait for these.</p>
      {actionError && <ErrorBox message={actionError} />}
      {pending.groups.map((g) => (
        <div key={g.message_id} className="pending-group">
          <p className="small">
            <Link to={`/applications/drafts/${g.application_id}?tab=assistant#workspace`}>{g.company} — {g.title}</Link>
            <span className="muted"> · {formatTimestamp(g.created_at)}</span>
          </p>
          <blockquote className="small muted">{g.message}</blockquote>
          <PendingCard items={g.learned.filter((l) => l.status === "pending")} projects={pending.projects} jobs={pending.jobs}
            onGroup={async (body) => {
              setActionError(null);
              try {
                await data.updateLearnedGroup(g.application_id, g.message_id, body);
                reload();
                onResolved();
              } catch (e) {
                setActionError((e as Error).message);
              }
            }} />
        </div>
      ))}
    </section>
  );
}
