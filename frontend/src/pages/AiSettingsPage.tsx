import { useEffect, useState } from "react";
import { useSearchParams } from "react-router";
import { useData } from "../api/context";
import { useAsync } from "../hooks/useAsync";
import { ErrorBox, Loading } from "../components/ui";
import chatgptLogo from "../assets/chatgpt-logo-white.svg";
import type { ChatGPTStatus } from "../types";

const WELCOME_SEEN = "careerops-chatgpt-welcome-seen";

/** "Continue with ChatGPT": OpenAI's sign-in label and logo (black button, white mark, as in the guidelines). */
function ContinueWithChatGPT({ busy, onClick }: { busy: boolean; onClick: () => void }) {
  return (
    <button type="button" className="btn chatgpt-button" data-oai-siwc-button="" disabled={busy} onClick={onClick}>
      <img src={chatgptLogo} alt="" width={18} height={18} />
      <span>{busy ? "Opening ChatGPT…" : "Continue with ChatGPT"}</span>
    </button>
  );
}

function stateLabel(s: ChatGPTStatus): string {
  if (s.state === "needs_reauth") return "Sign in again";
  if (s.state === "not_connected") return "Not connected";
  return s.paused ? "Connected · paused (usage limit)" : "Connected";
}

/** AI settings: the ChatGPT account connection. Tokens never reach the browser; the page only shows their effect. */
export function AiSettingsPage() {
  const data = useData();
  const [params, setParams] = useSearchParams();
  const { data: status, error, loading, reload } = useAsync(() => data.getChatGPTStatus(), [data]);
  const [busy, setBusy] = useState<"connect" | "disconnect" | "forget" | "resume" | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [welcome, setWelcome] = useState(false);
  const outcome = params.get("chatgpt");

  useEffect(() => {
    if (outcome === "connected" && !localStorage.getItem(WELCOME_SEEN)) setWelcome(true);
  }, [outcome]);

  async function act(kind: "connect" | "disconnect" | "forget" | "resume") {
    setBusy(kind);
    setActionError(null);
    setMessage(null);
    try {
      if (kind === "connect") {
        const { authorization_url } = await data.connectChatGPT();
        window.location.assign(authorization_url);
        return; // the page is leaving; the callback brings the browser back here
      }
      if (kind === "forget") {
        await data.disconnectChatGPT(true);
        setMessage("CareerOps forgot the ChatGPT account. You can connect any account now.");
      } else if (kind === "disconnect") {
        const { revocation } = await data.disconnectChatGPT();
        setMessage(revocation === "not_confirmed"
          ? "Disconnected here. OpenAI didn't confirm the revocation; you can also remove CareerOps from your ChatGPT settings."
          : "Disconnected. CareerOps no longer holds a ChatGPT session.");
        setParams({}, { replace: true });
      } else {
        await data.resumeChatGPT();
      }
      reload();
    } catch (e) {
      setActionError((e as Error).message);
    }
    setBusy(null);
  }

  function dismissWelcome() {
    localStorage.setItem(WELCOME_SEEN, "1");
    setWelcome(false);
  }

  return (
    <div>
      <div className="page-head">
        <div>
          <h1>AI settings</h1>
          <p className="page-sub">Connect your ChatGPT account. Your sign-in stays on this computer's CareerOps server and is never shown in the browser.</p>
        </div>
      </div>

      {welcome && (
        <div className="notice" role="status">
          <strong>You’re using your ChatGPT plan</strong>
          <p>Eligible usage in this app uses your ChatGPT plan. Manage usage in your ChatGPT settings.</p>
          <button type="button" className="btn btn-small" onClick={dismissWelcome}>Got it</button>
        </div>
      )}
      {outcome === "failed" && status?.sign_in_error && <ErrorBox message={status.sign_in_error} />}
      {message && <p className="notice" role="status">{message}</p>}
      {actionError && <ErrorBox message={actionError} />}

      {loading && !status && <Loading what="the ChatGPT connection" />}
      {error && <ErrorBox message={error} onRetry={reload} />}
      {status && (
        <>
          <section className="card" aria-labelledby="chatgpt-heading">
            <div className="card-head">
              <h2 id="chatgpt-heading">ChatGPT</h2>
              <a className="card-link" href={status.manage_usage_url} target="_blank" rel="noreferrer">Manage usage</a>
            </div>
            <dl className="facts">
              <dt>Connection</dt>
              <dd>{stateLabel(status)}</dd>
              <dt>Account</dt>
              <dd>{status.account ? (status.account.email ?? status.account.name ?? "Connected account") : "—"}</dd>
              <dt>ChatGPT plan usage</dt>
              <dd>{status.plan_usage_authorized ? "Authorized" : status.state === "connected" ? "Not authorized: connect again and allow plan usage" : "—"}</dd>
              <dt>Requests today</dt>
              <dd>{status.requests_today} of {status.max_requests_per_day} (CareerOps' own daily limit)</dd>
            </dl>

            <p className="muted">
              CareerOps never switches to OpenRouter or a paid OpenAI API. Whether ChatGPT itself uses purchased credits after
              your plan's limit is reached is controlled in your ChatGPT account (Manage usage), not by CareerOps.
            </p>

            {status.state === "needs_reauth" && (
              <p className="notice notice-warn">The ChatGPT session ended. Sign in again to keep using your plan.</p>
            )}
            {status.paused && (
              <div className="notice notice-warn">
                <p>Your ChatGPT plan's usage limit was reached, so CareerOps paused plan usage. Check Manage usage, then resume when your allowance is available again.</p>
                <button type="button" className="btn btn-small" disabled={busy !== null} onClick={() => void act("resume")}>
                  {busy === "resume" ? "Resuming…" : "Resume plan usage"}
                </button>
              </div>
            )}

            <div className="chatgpt-actions">
              {status.state !== "connected" && <ContinueWithChatGPT busy={busy === "connect"} onClick={() => void act("connect")} />}
              {status.state !== "not_connected" && (
                <button type="button" className="btn btn-danger" disabled={busy !== null} onClick={() => void act("disconnect")}>
                  {busy === "disconnect" ? "Disconnecting…" : "Disconnect"}
                </button>
              )}
              {status.state === "not_connected" && status.account && (
                <button type="button" className="btn btn-ghost" disabled={busy !== null} onClick={() => void act("forget")}
                  title={`Forget ${status.account.email ?? "the previous account"} so another ChatGPT account can connect`}>
                  {busy === "forget" ? "Forgetting…" : "Forget account"}
                </button>
              )}
            </div>
          </section>

          {status.plan_usage_authorized && (
            <section className="card" aria-labelledby="chatgpt-models">
              <h2 id="chatgpt-models">Available models</h2>
              {status.models_error && <ErrorBox message={status.models_error} />}
              {status.models.length > 0 && (
                <ul className="chatgpt-models">
                  {status.models.map((m) => (
                    <li key={m.slug}>
                      <strong>{m.display_name}</strong> <code>{m.slug}</code>
                      {m.reasoning_levels.length > 0 && <span className="muted"> · reasoning: {m.reasoning_levels.join(", ")}</span>}
                      {status.configured_models.some((c) => c.model === m.slug) && <span className="badge">Allowed in CareerOps</span>}
                    </li>
                  ))}
                </ul>
              )}
              <p className="muted">Models are used only when allowed on the server (<code>chatgpt:&lt;model&gt;</code> in GENERATION_MODELS).</p>
            </section>
          )}

          <section className="card" aria-labelledby="chatgpt-privacy">
            <h2 id="chatgpt-privacy">Privacy</h2>
            <p>{status.privacy}</p>
            <p className={status.applicant_data_enabled ? "notice notice-warn" : "muted"}>
              {status.applicant_data_enabled
                ? "Plan usage is enabled for applicant data on this server."
                : "Résumés, the Career assistant and other applicant data never use your ChatGPT plan yet: existing providers stay as they are."}
            </p>
          </section>
        </>
      )}
    </div>
  );
}
