import { useEffect, useState, type ReactNode } from "react";
import { Link, Navigate, useParams } from "react-router";
import { useData } from "../api/context";
import { useAsync } from "../hooks/useAsync";
import { ErrorBox, ExternalLink, Loading, StatusBadge, safeExternalUrl, saveBlob } from "../components/ui";
import { PdfPages } from "../components/PdfPages";
import { CATEGORIES, Conversation, type Run } from "../components/GmailConversation";
import { formatDate, formatDateTime, today } from "../dates";
import type { DocumentKind, GmailConversation, SubmittedDocument, SubmittedDocuments } from "../types";
import { EditApplicationForm } from "./ApplicationsPage";

const KIND_LABELS: Record<DocumentKind, string> = { resume: "Résumé", cover_letter: "Cover letter" };
const BASIS: Record<NonNullable<SubmittedDocument["basis"]>, string> = {
  selected: "the version selected for this application",
  application_document: "the latest document of this application",
  master: "your master document",
};

const format = (mediaType: string) => (mediaType === "application/pdf" ? "PDF" : "DOCX");

/** Tracking for a submitted application: the record, what was sent, the employer's email and what's due. Résumé work
 * (generation, editing, revision history) stays in the résumé workspace, linked at the bottom. */
export function SubmittedApplicationPage() {
  const { applicationId = "" } = useParams();
  const data = useData();
  const prep = useAsync(() => data.getApplicationPreparation(applicationId), [data, applicationId]);
  const jobId = prep.data?.job_id;
  const email = useAsync(async () => (jobId ? data.listGmailConversations([], { jobId }) : []), [data, jobId]);
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const back = <Link className="btn btn-small btn-ghost" to="/applications?view=submitted">← Applications</Link>;

  const run: Run = async (work) => {
    setBusy(true);
    setError(null);
    try {
      await work();
      email.reload();
      return true;
    } catch (e) {
      setError((e as Error).message);
      return false;
    } finally {
      setBusy(false);
    }
  };

  if (prep.loading) return <>{back}<Loading what="application" /></>;
  if (prep.error || !prep.data) {
    return <>{back}<h1>Application</h1><ErrorBox message={`Couldn't load this application: ${prep.error ?? "not found"}`} onRetry={prep.reload} /></>;
  }
  const app = prep.data;
  if (app.status === "preparing") return <Navigate to={`/applications/drafts/${app.id}`} replace />;
  const { job, posting: p } = app;
  const postingUrl = safeExternalUrl(p?.posting_link?.url ?? job.posting_url);
  const description = p?.description ?? job.description;
  const conversations = email.data ?? [];
  const linked = conversations.filter((c) => c.link?.target.job_id === app.job_id);
  const suggested = conversations.filter((c) => c.link?.target.job_id !== app.job_id);

  return (
    <>
      {back}
      <div className="page-head">
        <div>
          <p className="page-sub">{job.company}</p>
          <h1>{job.title}</h1>
          <p className="page-sub">
            <StatusBadge status={app.status} /> · applied {formatDate(app.applied_date)}
            {postingUrl && <> · <ExternalLink href={postingUrl}>Original job posting</ExternalLink></>}
          </p>
        </div>
      </div>
      {p?.closed_at && <p className="notice notice-warn">The employer stopped listing this posting on {formatDate(p.closed_at)}.</p>}
      {error && <ErrorBox message={error} />}

      <section className="card" aria-labelledby="standing-h">
        <h2 id="standing-h">Where it stands</h2>
        <Standing linked={linked} followUp={app.follow_up_date} loading={email.loading} />
      </section>

      <section className="card" aria-labelledby="record-h">
        <h2 id="record-h">Application record</h2>
        {editing ? (
          <EditApplicationForm app={app} onDone={(changed) => { setEditing(false); if (changed) prep.reload(); }} />
        ) : (
          <>
            <dl className="facts">
              <dt>Status</dt><dd><StatusBadge status={app.status} /></dd>
              <dt>Submitted</dt><dd>{formatDate(app.applied_date)}</dd>
              <dt>Follow-up</dt><dd>{app.follow_up_date ? formatDate(app.follow_up_date) : "Not set"}</dd>
              <dt>Notes</dt><dd className="notes">{app.notes ?? "—"}</dd>
            </dl>
            <button type="button" className="btn btn-small" onClick={() => setEditing(true)}>Edit status, follow-up and notes</button>
          </>
        )}
      </section>

      <SubmittedDocumentsSection applicationId={app.id} />

      <section className="card" aria-labelledby="email-h">
        <h2 id="email-h">Email</h2>
        <p className="muted small">Read-only from Gmail, sorted by fixed rules. CareerOps never sends email or changes the status by itself.</p>
        {email.error && <ErrorBox message={email.error} onRetry={email.reload} />}
        {email.data && linked.length === 0 && <p className="muted">No email is linked to this application.</p>}
        {linked.length > 0 && (
          <ul className="gmail-messages">{linked.map((c) => <Conversation key={c.id} c={c} busy={busy} run={run} />)}</ul>
        )}
        {suggested.length > 0 && (
          <>
            <h3>Possible matches</h3>
            <p className="muted small">Not linked: the evidence isn't conclusive. Link the ones that belong to this application.</p>
            <ul className="gmail-messages">{suggested.map((c) => <Conversation key={c.id} c={c} busy={busy} run={run} />)}</ul>
          </>
        )}
        <FindConversation jobId={app.job_id} busy={busy} run={run} />
      </section>

      {description && (
        <details className="card job-info">
          <summary><h2>Job description</h2></summary>
          <div className="description">{description}</div>
        </details>
      )}

      <p className="small">
        <Link to={`/applications/drafts/${app.id}`}>Résumé workspace</Link>{" "}
        <span className="muted">— the résumé and cover letter drafts, the career assistant conversation and revision history (read-only).</span>
      </p>
    </>
  );
}

function Standing({ linked, followUp, loading }: { linked: GmailConversation[]; followUp: string | null; loading: boolean }) {
  const now = today();
  const action = linked.filter((c) => !c.repeated && (c.state === "needs_action" || c.state === "reply_sent" || c.state === "uncertain"));
  const waiting = linked.filter((c) => c.state === "waiting_for_employer");
  const events = linked.filter((c) => !c.repeated && (c.interview_at || c.interview_on || c.deadline_on || c.deadline_text));
  const items: ReactNode[] = [];
  for (const c of action) {
    const what = c.state === "uncertain" ? "Check this email" : c.state === "reply_sent"
      ? "You replied, but the task isn't done by replying" : `Needs your action${c.category ? ` (${CATEGORIES[c.category]})` : ""}`;
    items.push(<li key={`a-${c.id}`}><strong>{what}:</strong> {c.subject || "(no subject)"}</li>);
  }
  for (const c of events) {
    if (c.interview_at || c.interview_on) {
      items.push(<li key={`i-${c.id}`}><strong>Interview: {c.interview_at ? formatDateTime(c.interview_at) : `${formatDate(c.interview_on)} (time not stated)`}</strong>
        {c.interview_text && <span className="muted"> — {c.interview_text}</span>}</li>);
    }
    if (c.deadline_on || c.deadline_text) {
      items.push(<li key={`d-${c.id}`}><strong>Deadline: {c.deadline_on ? formatDate(c.deadline_on) : "see the email"}</strong>
        {c.deadline_relative && " (computed from the message date)"}
        {c.deadline_text && <span className="muted"> — as written: “{c.deadline_text}”</span>}</li>);
    }
  }
  if (followUp) {
    items.push(<li key="follow-up" className={followUp < now ? "warn-text" : undefined}>
      <strong>Follow up {followUp < now ? "was due" : "on"} {formatDate(followUp)}</strong></li>);
  }
  const waitingSince = waiting.length ? waiting.map((c) => c.replied_at ?? c.last_message_at).sort().at(-1)! : null;
  return (
    <>
      {action.length === 0 && waitingSince && <p><strong>Waiting for the employer</strong> since your message of {formatDateTime(waitingSince)}.</p>}
      {action.length === 0 && !waitingSince && !loading && <p className="muted">Nothing needs your action in the linked email.</p>}
      {items.length > 0 && <ul className="reasons">{items}</ul>}
    </>
  );
}

function SubmittedDocumentsSection({ applicationId }: { applicationId: string }) {
  const data = useData();
  const docs = useAsync(() => data.getSubmittedDocuments(applicationId), [data, applicationId]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function confirm(kind: DocumentKind, versionId: string | null) {
    setBusy(true);
    setError(null);
    try {
      await data.confirmSubmittedDocument(applicationId, kind, versionId);
      docs.reload();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="card" aria-labelledby="sent-h">
      <h2 id="sent-h">Documents sent</h2>
      <p className="muted small">The exact versions sent with this application. Newer versions and résumé revisions never replace them.</p>
      {error && <ErrorBox message={error} />}
      {docs.error && <ErrorBox message={docs.error} onRetry={docs.reload} />}
      {docs.data?.items.map((item) => (
        <SentDocument key={item.kind} item={item} choices={docs.data!.choices[item.kind]} busy={busy}
          confirm={(versionId) => void confirm(item.kind, versionId)} />
      ))}
    </section>
  );
}

function SentDocument({ item, choices, busy, confirm }: {
  item: SubmittedDocument; choices: SubmittedDocuments["choices"][DocumentKind]; busy: boolean;
  confirm: (versionId: string | null) => void;
}) {
  const data = useData();
  const label = KIND_LABELS[item.kind];
  const [changing, setChanging] = useState(false);
  const [choice, setChoice] = useState(item.version?.id ?? "none");
  const [preview, setPreview] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const v = item.version;
  useEffect(() => () => { if (preview) URL.revokeObjectURL(preview); }, [preview]);
  useEffect(() => { setPreview(null); setChoice(item.version?.id ?? "none"); }, [item.version?.id]);

  async function togglePreview() {
    if (preview) return setPreview(null);
    try {
      const { blob } = await data.downloadDocumentVersion(v!.id);
      setPreview(URL.createObjectURL(blob));
    } catch (e) {
      setError((e as Error).message);
    }
  }

  async function download() {
    try {
      const { blob, filename } = await data.downloadDocumentVersion(v!.id);
      saveBlob(blob, filename);
    } catch (e) {
      setError((e as Error).message);
    }
  }

  const confirmed = item.state === "confirmed";
  return (
    <div className="sent-document">
      <h3>
        {label}{" "}
        <span className={confirmed ? "badge badge-confirmed" : "badge badge-unconfirmed"}>{confirmed ? "Confirmed" : "Unconfirmed"}</span>
      </h3>
      {item.document && v ? (
        <p>
          <strong>{item.document.title}</strong> · version {v.version_no} · {format(v.media_type)} · {formatDate(v.created_at)}
          <br />
          <span className="muted small">
            {confirmed
              ? item.recorded === "at_submission" ? "Recorded when you marked it as applied." : `Confirmed ${formatDate(item.confirmed_at)}.`
              : `Not confirmed. Proposed: ${BASIS[item.basis!]}. Confirm it, or choose the one you sent.`}
          </span>
        </p>
      ) : confirmed ? (
        <p className="muted">You confirmed that no {label.toLowerCase()} was sent.</p>
      ) : (
        <p className="muted">Not recorded, and there's no {label.toLowerCase()} to propose. Choose the one you sent, if any.</p>
      )}
      {error && <ErrorBox message={error} />}
      <div className="gmail-row">
        {v && v.media_type === "application/pdf" && (
          <button type="button" className="btn btn-small" aria-expanded={preview !== null} onClick={() => void togglePreview()}>
            {preview ? "Hide preview" : "Preview PDF"}<span className="sr-only"> of the {label.toLowerCase()}</span></button>
        )}
        {v && <button type="button" className="btn btn-small" onClick={() => void download()}>Download {format(v.media_type)}<span className="sr-only"> {label.toLowerCase()}</span></button>}
        {!confirmed && v && (
          <button type="button" className="btn btn-small btn-primary" disabled={busy} onClick={() => confirm(v.id)}>
            Confirm this {label.toLowerCase()} was sent</button>
        )}
        <button type="button" className="btn btn-small btn-ghost" aria-expanded={changing} onClick={() => setChanging(!changing)}>
          {confirmed ? "Correct" : "Choose another"}<span className="sr-only"> {label.toLowerCase()}</span></button>
      </div>
      {changing && (
        <div className="gmail-row gmail-panel">
          <label>{label} sent{" "}
            <select value={choice} onChange={(e) => setChoice(e.target.value)}>
              {choices.map((c) => (
                <option key={c.version.id} value={c.version.id}>
                  {c.document.title} · v{c.version.version_no} · {format(c.version.media_type)} · {formatDate(c.version.created_at)}
                  {c.document.application_id ? " (this application)" : c.document.is_master ? " (master)" : " (library)"}
                </option>
              ))}
              <option value="none">None was sent</option>
            </select>
          </label>
          <button type="button" className="btn btn-small btn-primary" disabled={busy}
            onClick={() => { confirm(choice === "none" ? null : choice); setChanging(false); }}>Save</button>
        </div>
      )}
      {preview && <PdfPages url={preview} label={`${label} sent: ${item.document?.title ?? ""}`} />}
    </div>
  );
}

function FindConversation({ jobId, busy, run }: { jobId: string; busy: boolean; run: Run }) {
  const data = useData();
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const [query, setQuery] = useState("");
  const found = useAsync(async () => (query ? data.listGmailConversations([], { q: query }) : null), [data, query]);
  const results = (found.data ?? []).filter((c) => c.link?.target.job_id !== jobId);
  return (
    <div>
      <button type="button" className="btn btn-small btn-ghost" aria-expanded={open} onClick={() => setOpen(!open)}>
        Link another conversation</button>
      {open && (
        <div className="gmail-panel">
          <form className="gmail-row" onSubmit={(e) => { e.preventDefault(); setQuery(text.trim()); }}>
            <label>Find a conversation <input value={text} onChange={(e) => setText(e.target.value)} placeholder="Subject or sender" /></label>
            <button type="submit" className="btn btn-small">Search</button>
          </form>
          {found.error && <ErrorBox message={found.error} onRetry={found.reload} />}
          {found.data && results.length === 0 && <p className="muted small">No other conversations found.</p>}
          {results.length > 0 && (
            <ul className="gmail-targets">
              {results.map((c) => (
                <li key={c.id}>
                  <strong>{c.subject || "(no subject)"}</strong>{" "}
                  <span className="muted small">{formatDateTime(c.last_message_at)}
                    {c.link && ` · linked to ${c.link.target.company} — ${c.link.target.title}`}</span>{" "}
                  <button type="button" className="btn btn-small" disabled={busy}
                    aria-label={`Link to this application: ${c.subject || "conversation"}`}
                    onClick={() => void run(() => data.linkGmailConversation(c.id, { job_id: jobId })).then((ok) => ok && found.reload())}>
                    Link to this application</button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
