import { useState } from "react";
import { useSearchParams } from "react-router";
import { useData } from "../api/context";
import { useAsync } from "../hooks/useAsync";
import { ErrorBox, Loading } from "../components/ui";
import { formatDateTime } from "../dates";
import type { GmailStatus } from "../types";

const STATE_LABELS: Record<GmailStatus["state"], string> = {
  not_configured: "Not set up on the server",
  not_connected: "Not connected",
  connected: "Connected",
  needs_reauth: "Connect again",
  unreadable: "Stored connection can't be read",
};

type Action = "connect" | "check" | "disconnect";

/** Gmail settings: the read-only Gmail connection. Tokens never reach the browser; the page only shows their effect. */
export function GmailSettingsPage() {
  const data = useData();
  const [params, setParams] = useSearchParams();
  const { data: status, error, loading, reload } = useAsync(() => data.getGmailStatus(), [data]);
  const [busy, setBusy] = useState<Action | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const outcome = params.get("gmail");

  async function act(kind: Action) {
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
      } else {
        const { revocation } = await data.disconnectGmail();
        setMessage(revocation === "not_confirmed"
          ? "Disconnected here. Google didn't confirm the revocation; you can also remove CareerOps in your Google Account."
          : "Disconnected. CareerOps no longer holds Gmail access.");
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

  return (
    <div>
      <div className="page-head">
        <div>
          <h1>Gmail</h1>
          <p className="page-sub">Read-only access to your Gmail, so CareerOps can later track employer correspondence. Your sign-in stays on this computer's CareerOps server and is never shown in the browser.</p>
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
              <dt>Email sync</dt>
              <dd>{status.sync_enabled ? "On" : "Not enabled yet: CareerOps doesn't read your email in this version."}</dd>
            </dl>

            {status.state === "not_configured" && status.problem && <p className="notice notice-warn">{status.problem}</p>}
            {status.state === "unreadable" && status.error && <p className="notice notice-warn">{status.error}</p>}
            {status.state === "needs_reauth" && (
              <p className="notice notice-warn">Google ended the Gmail authorization (revoked, expired or your password changed). Connect again.</p>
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
            </div>
          </section>

          <section className="card" aria-labelledby="gmail-privacy">
            <h2 id="gmail-privacy">Privacy</h2>
            <p>{status.privacy}</p>
          </section>
        </>
      )}
    </div>
  );
}
