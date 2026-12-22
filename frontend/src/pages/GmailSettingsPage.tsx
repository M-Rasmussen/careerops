import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router";
import { useData } from "../api/context";
import { useAsync } from "../hooks/useAsync";
import { ErrorBox, Loading } from "../components/ui";
import { formatDate, formatDateTime } from "../dates";
import type {
  GmailCategory, GmailConversation, GmailLink, GmailLinkTarget, GmailMessageItem, GmailState, GmailStateChoice,
  GmailStatus, GmailSync, GmailTargetRef, GmailTracking,
} from "../types";

const STATE_LABELS: Record<GmailStatus["state"], string> = {
  not_configured: "Not set up on the server",
  not_connected: "Not connected",
  connected: "Connected",
  needs_reauth: "Connect again",
  unreadable: "Stored connection can't be read",
};

type Action = "connect" | "check" | "disconnect" | "delete" | "start" | "sync" | "pause" | "dismiss";

function syncLabel(s: GmailSync): string {
  if (s.running && s.scan?.reason === "initial") return "Importing the last 30 days…";
  if (s.running && s.scan) return `Catching up on mail since ${formatDateTime(s.scan.after)}…`;
  if (s.running) return "Syncing…";
  if (s.requested) return "Starting…";
  if (s.retry_at) return `Waiting to retry at ${formatDateTime(s.retry_at)}`;
  if (s.scan) return "Import in progress (continues at the next sync)";
  return s.initial_import_done ? "Up to date" : "Waiting to start";
}

const CONVERSATION_STATES: Record<GmailState, string> = {
  needs_action: "Needs your action",
  reply_sent: "Reply sent — still open",
  waiting_for_employer: "Waiting for employer",
  upcoming: "Upcoming",
  informational: "Informational",
  uncertain: "Needs review",
  handled: "Handled",
  dismissed: "Dismissed",
};

const CATEGORIES: Record<GmailCategory, string> = {
  offer: "Offer",
  interview: "Interview",
  assessment: "Assessment",
  request: "Employer request",
  rejection: "Rejection",
  confirmation: "Application confirmation",
  outreach: "Recruiter outreach",
  follow_up: "Follow-up",
  reply: "Your reply",
  uncertain: "Uncertain",
};

const VIEWS: { id: string; label: string; states: GmailState[] }[] = [
  { id: "open", label: "Open", states: ["needs_action", "reply_sent", "upcoming", "uncertain"] },
  { id: "waiting", label: "Waiting for employer", states: ["waiting_for_employer"] },
  { id: "informational", label: "Informational", states: ["informational"] },
  { id: "closed", label: "Handled or dismissed", states: ["handled", "dismissed"] },
];

const OPEN_WORK: Partial<Record<GmailCategory, string>> = {
  assessment: "the assessment", request: "the request", offer: "the offer", interview: "booking the time",
};

const STATE_CHOICES: GmailStateChoice[] =
  ["needs_action", "reply_sent", "waiting_for_employer", "informational", "handled", "dismissed"];
const MANUAL_CATEGORIES = (Object.keys(CATEGORIES) as GmailCategory[]).filter((c) => c !== "reply");
const NATURAL_ACTION: Partial<Record<GmailCategory, "reply" | "task">> = {
  offer: "task", assessment: "task", request: "task", interview: "reply", outreach: "reply",
};

const TARGET_KINDS: Record<GmailLinkTarget["kind"], string> = {
  submitted_application: "Application",
  preparing_application: "Application in preparation",
  saved_job: "Saved job",
  discovered_job: "Discovered job",
};

const EVIDENCE: Record<string, string> = {
  url: "posting link", requisition: "requisition ID", employer: "employer", title: "position title",
  correspondent: "earlier conversation with this person",
};

type Run = (work: () => Promise<unknown>) => Promise<boolean>;

function person(who: { name: string; address: string } | null): string {
  if (!who) return "—";
  return who.name ? `${who.name} <${who.address}>` : who.address;
}

function targetRef(t: GmailLinkTarget): GmailTargetRef {
  return t.job_id ? { job_id: t.job_id } : { discovered_job_id: t.discovered_job_id! };
}

function targetLabel(t: GmailLinkTarget): string {
  return `${t.company} — ${t.title}`;
}

function Target({ t }: { t: GmailLinkTarget }) {
  const label = `${TARGET_KINDS[t.kind]}: ${targetLabel(t)}${t.closed ? " (closed)" : ""}`;
  return t.application_id ? <Link to={`/applications/drafts/${t.application_id}`}>{label}</Link> : <span>{label}</span>;
}

function evidence(l: GmailLink): string {
  return l.evidence.map((e) => EVIDENCE[e] ?? e).join(" + ");
}

function LinkPicker({ busy, onPick }: { busy: boolean; onPick: (t: GmailLinkTarget) => void }) {
  const data = useData();
  const [text, setText] = useState("");
  const [query, setQuery] = useState("");
  const found = useAsync(() => data.searchGmailLinkTargets(query), [data, query]);
  return (
    <div className="gmail-panel">
      <form className="gmail-row" onSubmit={(e) => { e.preventDefault(); setQuery(text.trim()); }}>
        <label>Find a job <input value={text} onChange={(e) => setText(e.target.value)} placeholder="Company or title" /></label>
        <button type="submit" className="btn btn-small">Search</button>
      </form>
      <p className="muted small">Your applications and saved jobs are listed; search to include discovered jobs.</p>
      {found.error && <ErrorBox message={found.error} onRetry={found.reload} />}
      {found.data && found.data.length === 0 && <p className="muted small">No matching jobs.</p>}
      {found.data && found.data.length > 0 && (
        <ul className="gmail-targets">
          {found.data.map((t) => (
            <li key={t.job_id ?? t.discovered_job_id}>
              <Target t={t} />{" "}
              <button type="button" className="btn btn-small" disabled={busy} aria-label={`Link to ${targetLabel(t)}`}
                onClick={() => onPick(t)}>Link</button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function LeadForm({ busy, onSave }: {
  busy: boolean; onSave: (lead: { company: string; title: string; posting_url: string | null }) => void;
}) {
  const [company, setCompany] = useState("");
  const [title, setTitle] = useState("");
  const [url, setUrl] = useState("");
  return (
    <form className="gmail-panel" onSubmit={(e) => {
      e.preventDefault();
      onSave({ company: company.trim(), title: title.trim(), posting_url: url.trim() || null });
    }}>
      <p className="muted small">Adds the job to Saved jobs and links this conversation. No application is created.</p>
      <div className="gmail-row">
        <label>Company <input required maxLength={200} value={company} onChange={(e) => setCompany(e.target.value)} /></label>
        <label>Position <input required maxLength={300} value={title} onChange={(e) => setTitle(e.target.value)} /></label>
        <label>Posting link (optional) <input type="url" value={url} onChange={(e) => setUrl(e.target.value)} /></label>
        <button type="submit" className="btn btn-small" disabled={busy || !company.trim() || !title.trim()}>Save job lead</button>
      </div>
    </form>
  );
}

function JobLink({ c, busy, run }: { c: GmailConversation; busy: boolean; run: Run }) {
  const data = useData();
  const [mode, setMode] = useState<"pick" | "lead" | null>(null);
  const done = (ok: boolean) => { if (ok) setMode(null); };
  return (
    <div className="gmail-link small">
      {c.link ? (
        <p>
          <strong>Linked to</strong> <Target t={c.link.target} />
          <span className="muted"> · {c.link.source === "manual" ? "by you" : `automatically, by ${evidence(c.link)}`}</span>
        </p>
      ) : c.suggestions.length > 0 ? (
        <>
          <p><strong>Possible {c.suggestions.length === 1 ? "match" : "matches"}</strong>
            <span className="muted"> — not linked: the evidence isn't conclusive</span></p>
          <ul className="gmail-targets">
            {c.suggestions.map((s) => (
              <li key={s.target.job_id ?? s.target.discovered_job_id}>
                <Target t={s.target} /> <span className="muted">({evidence(s)})</span>{" "}
                <button type="button" className="btn btn-small" disabled={busy} aria-label={`Link to ${targetLabel(s.target)}`}
                  onClick={() => void run(() => data.linkGmailConversation(c.id, targetRef(s.target)))}>Link</button>{" "}
                <button type="button" className="btn btn-small btn-ghost" disabled={busy}
                  aria-label={`Not ${targetLabel(s.target)}`}
                  onClick={() => void run(() => data.rejectGmailSuggestion(c.id, targetRef(s.target)))}>Not this one</button>
              </li>
            ))}
          </ul>
        </>
      ) : (
        <p className="muted">Not linked to a job.</p>
      )}
      <div className="gmail-row">
        <button type="button" className="btn btn-small btn-ghost" aria-expanded={mode === "pick"}
          onClick={() => setMode(mode === "pick" ? null : "pick")}>{c.link ? "Link to another job" : "Link to a job"}</button>
        {c.link && (
          <button type="button" className="btn btn-small btn-ghost" disabled={busy}
            title="This job won't be linked or suggested again for this conversation."
            onClick={() => void run(() => data.unlinkGmailConversation(c.id))}>Unlink</button>
        )}
        {!c.link && (
          <button type="button" className="btn btn-small btn-ghost" aria-expanded={mode === "lead"}
            onClick={() => setMode(mode === "lead" ? null : "lead")}>Save as job lead</button>
        )}
      </div>
      {mode === "pick" && (
        <LinkPicker busy={busy} onPick={(t) => void run(() => data.linkGmailConversation(c.id, targetRef(t))).then(done)} />
      )}
      {mode === "lead" && <LeadForm busy={busy} onSave={(lead) => void run(() => data.saveGmailLead(c.id, lead)).then(done)} />}
    </div>
  );
}

function Correction({ m, busy, save }: {
  m: GmailMessageItem; busy: boolean; save: (category: GmailCategory | null, action: "reply" | "task" | null) => void;
}) {
  const [category, setCategory] = useState<GmailCategory | "">(m.corrected ? m.category ?? "" : "");
  const [action, setAction] = useState<"reply" | "task" | "">(m.corrected ? m.action ?? "" : "");
  return (
    <div className="gmail-row small">
      <label>Category{" "}
        <select value={category} onChange={(e) => {
          const next = e.target.value as GmailCategory | "";
          setCategory(next);
          setAction(next ? NATURAL_ACTION[next] ?? "" : "");
        }}>
          <option value="">Automatic{m.automatic_category ? ` (${CATEGORIES[m.automatic_category]})` : ""}</option>
          {MANUAL_CATEGORIES.map((k) => <option key={k} value={k}>{CATEGORIES[k]}</option>)}
        </select>
      </label>
      {category && (
        <label>Asks you for{" "}
          <select value={action} onChange={(e) => setAction(e.target.value as "reply" | "task" | "")}>
            <option value="">Nothing</option>
            <option value="reply">A reply</option>
            <option value="task">A task</option>
          </select>
        </label>
      )}
      <button type="button" className="btn btn-small" disabled={busy}
        onClick={() => save(category || null, category ? action || null : null)}>Save correction</button>
    </div>
  );
}

function Messages({ id, busy, run }: { id: string; busy: boolean; run: Run }) {
  const data = useData();
  const detail = useAsync(() => data.getGmailConversation(id), [data, id]);
  if (detail.error) return <ErrorBox message={detail.error} onRetry={detail.reload} />;
  if (!detail.data) return <Loading what="messages" />;
  return (
    <ul className="gmail-messages gmail-thread">
      {detail.data.messages.map((m) => (
        <li key={m.id}>
          <div className="gmail-message-head small">
            <span>{m.direction === "incoming" ? "Received" : "Sent"} {formatDateTime(m.internal_date)}</span>
            {m.category && <span className="badge">{CATEGORIES[m.category]}{m.corrected && " (corrected)"}</span>}
            {m.in_spam && <span className="badge badge-spam">From Spam — may be unsafe</span>}
            <a className="card-link" href={m.gmail_url} target="_blank" rel="noreferrer">Open in Gmail</a>
          </div>
          {m.unreadable ? <p className="muted small">This message can't be decrypted.</p> : (
            <>
              <div className="muted small">{m.direction === "incoming" ? "From " : "To "}{person(m.counterpart)}</div>
              {m.excerpt && <p className="small gmail-excerpt">{m.excerpt}</p>}
            </>
          )}
          {m.direction === "incoming" && (
            <Correction m={m} busy={busy} save={(category, action) =>
              void run(() => data.correctGmailMessage(m.id, category, action)).then((ok) => ok && detail.reload())} />
          )}
        </li>
      ))}
    </ul>
  );
}

function Conversation({ c, busy, run }: { c: GmailConversation; busy: boolean; run: Run }) {
  const data = useData();
  const [open, setOpen] = useState(false);
  const state = c.state ?? "uncertain";
  const name = c.subject || "conversation";
  const decide = (action: "handled" | "dismiss" | "reopen") => void run(() => data.decideGmailConversation(c.id, action));
  return (
    <li>
      <div className="gmail-message-head">
        <span className={`badge badge-gmail-${state}`}>{CONVERSATION_STATES[state]}</span>
        {c.category && <span className="badge">{CATEGORIES[c.category]}</span>}
        <span className="muted small">
          {formatDateTime(c.last_message_at)} · {c.message_count} {c.message_count === 1 ? "message" : "messages"}
        </span>
        {c.in_spam && <span className="badge badge-spam" title="Gmail put this in Spam">From Spam — may be unsafe</span>}
        <a className="card-link" href={c.gmail_url} target="_blank" rel="noreferrer">Open in Gmail</a>
      </div>
      {c.unreadable ? (
        <p className="muted">This conversation can't be decrypted (the encryption key changed).</p>
      ) : (
        <>
          <strong>{c.subject || "(no subject)"}</strong>
          <div className="muted small">
            {c.last_direction === "outgoing" ? "Your latest message, to " : "From "}{person(c.counterpart)}
          </div>
          {c.excerpt && <p className="small gmail-excerpt">{c.excerpt}</p>}
        </>
      )}
      {c.deadline_on && (
        <p className="small">
          <strong>Deadline: {formatDate(c.deadline_on)}</strong>
          {c.deadline_relative && " (computed from the message date)"}
          {c.deadline_text && <span className="muted"> — as written: “{c.deadline_text}”</span>}
        </p>
      )}
      {!c.deadline_on && c.deadline_text && <p className="small">Deadline as written: “{c.deadline_text}”</p>}
      {(c.interview_at || c.interview_on) && (
        <p className="small">
          <strong>Interview: {c.interview_at ? formatDateTime(c.interview_at) : `${formatDate(c.interview_on)} (time not stated)`}</strong>
          {c.interview_text && <span className="muted"> — {c.interview_text}</span>}
        </p>
      )}
      {state === "reply_sent" && (
        <p className="small muted">
          You replied, but {OPEN_WORK[c.category ?? "request"] ?? "the request"} isn't done by replying. Mark it handled
          when it is.
        </p>
      )}
      {state === "uncertain" && (
        <p className="small muted">CareerOps couldn't tell what this is. Check it in Gmail, then mark it handled or dismiss it.</p>
      )}
      {c.in_spam && <p className="small warn-text">Don't open links or attachments unless you trust the sender.</p>}
      <JobLink c={c} busy={busy} run={run} />
      <div className="chatgpt-actions">
        {c.decision ? (
          <button type="button" className="btn btn-small" disabled={busy} aria-label={`Reopen: ${name}`}
            onClick={() => decide("reopen")}>Reopen</button>
        ) : (
          <>
            <button type="button" className="btn btn-small" disabled={busy} aria-label={`Mark handled: ${name}`}
              onClick={() => decide("handled")}>Mark handled</button>
            <button type="button" className="btn btn-small btn-ghost" disabled={busy} aria-label={`Dismiss: ${name}`}
              onClick={() => decide("dismiss")}>Dismiss</button>
          </>
        )}
        <label className="small">Correct the state{" "}
          <select aria-label={`Correct the state: ${name}`} value="" disabled={busy} onChange={(e) => {
            const next = e.target.value as GmailStateChoice;
            if (next) void run(() => data.setGmailConversationState(c.id, next));
          }}>
            <option value="">Choose…</option>
            {STATE_CHOICES.map((k) => <option key={k} value={k}>{CONVERSATION_STATES[k]}</option>)}
          </select>
        </label>
      </div>
      <details onToggle={(e) => setOpen(e.currentTarget.open)}>
        <summary className="small">Messages ({c.message_count}) and corrections</summary>
        {open && <Messages id={c.id} busy={busy} run={run} />}
      </details>
    </li>
  );
}

function Conversations({ tracking, onChange }: { tracking: GmailTracking; onChange: () => void }) {
  const data = useData();
  const [view, setView] = useState("open");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const states = VIEWS.find((v) => v.id === view)!.states;
  const counts = JSON.stringify(tracking.states);
  const list = useAsync(() => data.listGmailConversations(states), [data, view, counts]);

  const links = tracking.links;

  const run: Run = async (work) => {
    setBusy(true);
    setError(null);
    try {
      await work();
      onChange();
      list.reload();
      return true;
    } catch (e) {
      setError((e as Error).message);
      return false;
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="card" aria-labelledby="gmail-conversations">
      <h2 id="gmail-conversations">Employment conversations</h2>
      <p className="muted small">
        Sorted by fixed rules on this server. Deadlines and interview times are only what the email states. Nothing here
        changes your applications.
      </p>
      <p className="small">
        Linked to jobs: {links.linked_auto + links.linked_manual} ({links.linked_auto} automatically, {links.linked_manual} by
        you) · Possible matches to review: {links.suggested} · Not linked: {links.unmatched}
      </p>
      <div className="tabs" role="group" aria-label="Conversations to show">
        {VIEWS.map((v) => (
          <button key={v.id} type="button" aria-pressed={view === v.id} className={view === v.id ? "tab tab-active" : "tab"}
            onClick={() => setView(v.id)}>
            {v.label} <span className="tab-count">({v.states.reduce((n, s) => n + tracking.states[s], 0)})</span>
          </button>
        ))}
      </div>
      {error && <ErrorBox message={error} />}
      {list.error && <ErrorBox message={list.error} onRetry={list.reload} />}
      {list.data && list.data.length === 0 && <p className="muted">Nothing here.</p>}
      {list.data && list.data.length > 0 && (
        <ul className="gmail-messages">
          {list.data.map((c) => <Conversation key={c.id} c={c} busy={busy} run={run} />)}
        </ul>
      )}
    </section>
  );
}

function SyncCard({ status, busy, act }: { status: GmailStatus; busy: Action | null; act: (a: Action) => void }) {
  const s = status.sync;
  const connected = status.state === "connected";
  return (
    <section className="card" aria-labelledby="gmail-sync">
      <h2 id="gmail-sync">Email sync</h2>
      {!s.enabled && !s.initial_import_done && (
        <>
          <p>
            CareerOps imports employment-related email from the last {s.lookback_days} days, then checks for new mail every{" "}
            {s.interval_minutes} minutes. It reads every label and archived mail, including Spam (shown with a warning), but
            never Trash. Only employment correspondence is kept, encrypted; job-alert digests and unrelated mail are passed over.
          </p>
          <button type="button" className="btn btn-primary" disabled={!connected || busy !== null} onClick={() => act("start")}>
            {busy === "start" ? "Starting…" : "Start Gmail import"}
          </button>
        </>
      )}
      {(s.enabled || s.initial_import_done) && (
        <dl className="facts">
          <dt>Status</dt>
          <dd>{s.enabled ? syncLabel(s) : "Paused"}</dd>
          <dt>Last successful sync</dt>
          <dd>{s.last_success_at ? formatDateTime(s.last_success_at) : "—"}</dd>
          <dt>Next sync</dt>
          <dd>{s.enabled && s.next_run_at ? formatDateTime(s.next_run_at) : "—"}</dd>
          <dt>Stored</dt>
          <dd>
            {s.counts.threads} conversations, {s.counts.messages} messages ({s.counts.incoming} received, {s.counts.outgoing} sent
            {s.counts.spam > 0 && <>, {s.counts.spam} from Spam</>})
          </dd>
          <dt>Passed over</dt>
          <dd>{s.skipped.digest} job-alert digests, {s.skipped.unrelated} unrelated messages <span className="muted">(last 35 days; nothing kept)</span></dd>
        </dl>
      )}
      {s.warning && (
        <div className="notice notice-warn" role="status">
          <p>
            CareerOps was offline for more than {s.lookback_days} days. It imported the most recent {s.lookback_days} days, so
            correspondence from {formatDateTime(s.warning.from)} to {formatDateTime(s.warning.to)} may be missing. Check Gmail
            directly for that period.
          </p>
          <button type="button" className="btn btn-small" disabled={busy !== null} onClick={() => act("dismiss")}>Dismiss</button>
        </div>
      )}
      {s.last_error && <p className="notice notice-warn">{s.last_error}</p>}
      {(s.enabled || s.initial_import_done) && (
        <div className="chatgpt-actions">
          {s.enabled ? (
            <>
              <button type="button" className="btn" disabled={!connected || busy !== null || s.running || s.requested} onClick={() => act("sync")}>
                {busy === "sync" ? "Requesting…" : "Sync now"}
              </button>
              <button type="button" className="btn btn-ghost" disabled={busy !== null} onClick={() => act("pause")}>
                {busy === "pause" ? "Pausing…" : "Pause sync"}
              </button>
            </>
          ) : (
            <button type="button" className="btn btn-primary" disabled={!connected || busy !== null} onClick={() => act("start")}>
              {busy === "start" ? "Resuming…" : "Resume sync"}
            </button>
          )}
        </div>
      )}
    </section>
  );
}

/** Gmail settings: the read-only Gmail connection and its sync. Tokens never reach the browser. */
export function GmailSettingsPage() {
  const data = useData();
  const [params, setParams] = useSearchParams();
  const { data: status, error, loading, reload } = useAsync(() => data.getGmailStatus(), [data]);
  const [busy, setBusy] = useState<Action | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const outcome = params.get("gmail");
  const active = !!status && (status.sync.running || status.sync.requested);

  useEffect(() => {
    if (!active) return;
    const timer = setInterval(reload, 5000); // follow a running import
    return () => clearInterval(timer);
  }, [active, reload]);

  async function act(kind: Action) {
    if (kind === "delete" && !window.confirm(
      "Disconnect Gmail and delete every stored Gmail message and the sync history? Applications, jobs and documents are not affected.")) return;
    setBusy(kind);
    setActionError(null);
    setMessage(null);
    try {
      if (kind === "connect") {
        const { authorization_url } = await data.connectGmail();
        window.location.assign(authorization_url);
        return; // the page is leaving; Google's callback brings the browser back here
      }
      if (kind === "check") {
        await data.checkGmail();
        setMessage("The Gmail connection works.");
      } else if (kind === "start") {
        await data.startGmailSync();
        setMessage("Gmail import started. It runs in the background; you can leave this page.");
      } else if (kind === "sync") {
        await data.syncGmail();
      } else if (kind === "pause") {
        await data.pauseGmailSync();
        setMessage("Sync paused. Stored email is kept.");
      } else if (kind === "dismiss") {
        await data.dismissGmailWarning();
      } else {
        const { revocation, deleted } = await data.disconnectGmail(kind === "delete");
        setMessage(revocation === "not_confirmed"
          ? "Disconnected here. Google didn't confirm the revocation; you can also remove CareerOps in your Google Account."
          : deleted ? "Disconnected, and all stored Gmail data was deleted." : "Disconnected. Stored email is kept; syncing stops.");
      }
      setParams({}, { replace: true });
      reload();
    } catch (e) {
      setActionError((e as Error).message);
      reload();
    }
    setBusy(null);
  }

  const canConnect = status && ["not_connected", "needs_reauth"].includes(status.state);
  const canDisconnect = status && ["connected", "needs_reauth", "unreadable"].includes(status.state);
  const hasData = !!status && (status.sync.counts.messages > 0 || status.sync.initial_import_done);

  return (
    <div>
      <div className="page-head">
        <div>
          <h1>Gmail</h1>
          <p className="page-sub">Read-only access to your Gmail, so CareerOps can track employer correspondence. Your sign-in stays on this computer's CareerOps server and is never shown in the browser.</p>
        </div>
      </div>

      {outcome === "connected" && status?.state === "connected" && !message && (
        <p className="notice" role="status">Gmail connected with read-only access.</p>
      )}
      {outcome === "failed" && status?.sign_in_error && <ErrorBox message={status.sign_in_error} />}
      {message && <p className="notice" role="status">{message}</p>}
      {actionError && <ErrorBox message={actionError} />}

      {loading && !status && <Loading what="the Gmail connection" />}
      {error && <ErrorBox message={error} onRetry={reload} />}
      {status && (
        <>
          <section className="card" aria-labelledby="gmail-heading">
            <div className="card-head">
              <h2 id="gmail-heading">Connection</h2>
              <a className="card-link" href={status.manage_access_url} target="_blank" rel="noreferrer">Manage access in your Google Account</a>
            </div>
            <dl className="facts">
              <dt>Status</dt>
              <dd>{STATE_LABELS[status.state]}</dd>
              <dt>Account</dt>
              <dd>{status.account?.email ?? "—"}</dd>
              <dt>Access</dt>
              <dd>Read-only (gmail.readonly)</dd>
              <dt>Connected</dt>
              <dd>{status.connected_at ? formatDateTime(status.connected_at) : "—"}</dd>
              <dt>Last checked</dt>
              <dd>{status.checked_at ? formatDateTime(status.checked_at) : "—"}</dd>
            </dl>

            {status.state === "not_configured" && status.problem && <p className="notice notice-warn">{status.problem}</p>}
            {status.state === "unreadable" && status.error && <p className="notice notice-warn">{status.error}</p>}
            {status.state === "needs_reauth" && (
              <p className="notice notice-warn">Google ended the Gmail authorization (revoked, expired or your password changed). Connect again; the sync catches up afterwards.</p>
            )}
            {status.state === "connected" && status.last_error && (
              <p className="notice notice-warn">The last request to Google failed ({status.last_error}). Check the connection to try again.</p>
            )}

            <div className="chatgpt-actions">
              {canConnect && (
                <button type="button" className="btn btn-primary" disabled={busy !== null} onClick={() => void act("connect")}>
                  {busy === "connect" ? "Opening Google…" : status.state === "needs_reauth" ? "Connect Gmail again" : "Connect Gmail"}
                </button>
              )}
              {status.state === "connected" && (
                <button type="button" className="btn" disabled={busy !== null} onClick={() => void act("check")}>
                  {busy === "check" ? "Checking…" : "Check connection"}
                </button>
              )}
              {canDisconnect && (
                <button type="button" className="btn btn-danger" disabled={busy !== null} onClick={() => void act("disconnect")}>
                  {busy === "disconnect" ? "Disconnecting…" : "Disconnect"}
                </button>
              )}
              {(canDisconnect || hasData) && (
                <button type="button" className="btn btn-ghost" disabled={busy !== null} onClick={() => void act("delete")}>
                  {busy === "delete" ? "Deleting…" : "Disconnect and delete Gmail data"}
                </button>
              )}
            </div>
          </section>

          {status.state !== "not_configured" && <SyncCard status={status} busy={busy} act={(a) => void act(a)} />}
          {status.sync.counts.messages > 0 && <Conversations tracking={status.tracking} onChange={reload} />}

          <section className="card" aria-labelledby="gmail-privacy">
            <h2 id="gmail-privacy">Privacy</h2>
            <p>{status.privacy}</p>
          </section>
        </>
      )}
    </div>
  );
}
