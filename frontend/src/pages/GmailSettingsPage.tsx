import { useEffect, useState } from "react";
import { useSearchParams } from "react-router";
import { useData } from "../api/context";
import { useAsync } from "../hooks/useAsync";
import { ErrorBox, Loading } from "../components/ui";
import { formatDateTime } from "../dates";
import { Conversation, type Run } from "../components/GmailConversation";
import type { GmailState, GmailStatus, GmailSync, GmailTracking } from "../types";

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

const VIEWS: { id: string; label: string; states: GmailState[]; hidden?: true }[] = [
  { id: "open", label: "Open", states: ["needs_action", "reply_sent", "upcoming", "uncertain"] },
  { id: "waiting", label: "Waiting for employer", states: ["waiting_for_employer"] },
  { id: "informational", label: "Informational", states: ["informational"] },
  { id: "closed", label: "Handled or dismissed", states: ["handled", "dismissed"] },
  { id: "hidden", label: "Hidden from the Dashboard", states: [], hidden: true },
];

function Conversations({ tracking, onChange }: { tracking: GmailTracking; onChange: () => void }) {
  const data = useData();
  const [view, setView] = useState("open");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const { states, hidden } = VIEWS.find((v) => v.id === view)!;
  const counts = JSON.stringify([tracking.states, tracking.hidden]);
  const list = useAsync(() => (hidden ? data.listGmailConversations([], { hidden: true, limit: 200 })
    : data.listGmailConversations(states)), [data, view, counts]);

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
            {v.label} <span className="tab-count">({v.hidden ? tracking.hidden : v.states.reduce((n, s) => n + tracking.states[s], 0)})</span>
          </button>
        ))}
      </div>
      {hidden && <p className="muted small">Hidden conversations keep their state, link and history. A new message from
        them shows the conversation on the Dashboard again.</p>}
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
