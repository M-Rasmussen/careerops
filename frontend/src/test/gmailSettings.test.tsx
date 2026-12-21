import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { GmailMessageItem, GmailStatus, GmailSync } from "../types";
import { renderAt, spiedAdapter } from "./render";

const SYNC: GmailSync = {
  enabled: false, running: false, requested: false, initial_import_done: false, last_success_at: null,
  last_attempt_at: null, next_run_at: null, retry_at: null, last_error: null, warning: null, scan: null, progress: null,
  counts: { threads: 0, messages: 0, incoming: 0, outgoing: 0, spam: 0 }, skipped: { digest: 0, unrelated: 0 },
  interval_minutes: 15, lookback_days: 30,
};
const BASE: GmailStatus = {
  state: "not_connected", configured: true, problem: null, account: null, connected_at: null, checked_at: null,
  last_error: null, error: null, pending_sign_in: false, sign_in_error: null, access: "read_only",
  redirect_uri: "http://localhost:8001/auth/google/callback", manage_access_url: "https://myaccount.google.com/connections",
  privacy: "CareerOps asks Google for read-only access (gmail.readonly).", sync: SYNC,
};
const CONNECTED: GmailStatus = {
  ...BASE, state: "connected", account: { email: "jordan.sample@example.com" },
  connected_at: "2026-12-21T15:00:00+00:00", checked_at: "2026-12-21T15:00:00+00:00",
};

describe("Gmail settings", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("offers Connect Gmail and sends the browser to Google's sign-in", async () => {
    const adapter = spiedAdapter({
      getGmailStatus: async () => BASE,
      connectGmail: async () => ({ authorization_url: "https://accounts.google.com/o/oauth2/v2/auth?x=1" }),
    });
    renderAt("/settings/gmail", adapter);
    expect(await screen.findByText("Not connected")).toBeInTheDocument();
    expect(screen.getByText("Read-only (gmail.readonly)")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Start Gmail import" })).toBeDisabled();  // not connected yet
    expect(screen.queryByRole("button", { name: "Disconnect" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Check connection" })).not.toBeInTheDocument();
    const assign = vi.fn();
    vi.stubGlobal("location", { href: window.location.href, assign });
    await userEvent.click(screen.getByRole("button", { name: "Connect Gmail" }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith("https://accounts.google.com/o/oauth2/v2/auth?x=1"));
  });

  it("shows the connected account, checks the connection and disconnects", async () => {
    let status = CONNECTED;
    const adapter = spiedAdapter({
      getGmailStatus: async () => status,
      checkGmail: async () => status,
      disconnectGmail: async () => { status = BASE; return { revocation: "confirmed" as const, deleted: false }; },
    });
    renderAt("/settings/gmail?gmail=connected", adapter);
    expect(await screen.findByText("jordan.sample@example.com")).toBeInTheDocument();
    expect(screen.getByText("Gmail connected with read-only access.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Manage access in your Google Account" }))
      .toHaveAttribute("href", "https://myaccount.google.com/connections");
    await userEvent.click(screen.getByRole("button", { name: "Check connection" }));
    expect(await screen.findByText("The Gmail connection works.")).toBeInTheDocument();
    expect(adapter.checkGmail).toHaveBeenCalledTimes(1);
    await userEvent.click(screen.getByRole("button", { name: "Disconnect" }));
    expect(await screen.findByText("Disconnected. Stored email is kept; syncing stops.")).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Connect Gmail" })).toBeInTheDocument();
  });

  it("explains a server that isn't set up, an ended authorization and a failed sign-in", async () => {
    const { unmount } = renderAt("/settings/gmail", spiedAdapter({
      getGmailStatus: async () => ({ ...BASE, state: "not_configured", configured: false,
        problem: "Gmail isn't set up on this server: GMAIL_CLIENT_ID missing in .env." }),
    }));
    expect(await screen.findByText(/GMAIL_CLIENT_ID missing/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Connect Gmail" })).not.toBeInTheDocument();
    unmount();

    const ended = renderAt("/settings/gmail", spiedAdapter({ getGmailStatus: async () => ({ ...CONNECTED, state: "needs_reauth" }) }));
    expect(await screen.findByText(/Google ended the Gmail authorization/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Connect Gmail again" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Disconnect" })).toBeInTheDocument();
    ended.unmount();

    renderAt("/settings/gmail?gmail=failed", spiedAdapter({
      getGmailStatus: async () => ({ ...BASE, sign_in_error: "Google didn't grant read access to Gmail. Nothing was saved." }),
    }));
    expect(await screen.findByText(/didn't grant read access/)).toBeInTheDocument();
  });

  it("is listed in the navigation", async () => {
    renderAt("/settings/gmail", spiedAdapter({ getGmailStatus: async () => BASE }));
    expect(await screen.findByRole("link", { name: /Gmail/ })).toHaveAttribute("href", "/settings/gmail");
  });

  it("starts the import only when asked, then shows progress, counts and Sync now", async () => {
    let status: GmailStatus = CONNECTED;
    const adapter = spiedAdapter({
      getGmailStatus: async () => status,
      startGmailSync: async () => {
        status = { ...CONNECTED, sync: { ...SYNC, enabled: true, running: true, scan: { reason: "initial", after: "2026-11-21T12:00:00+00:00" } } };
        return status;
      },
      syncGmail: async () => status,
    });
    renderAt("/settings/gmail", adapter);
    expect(await screen.findByText(/imports employment-related email from the last 30 days/)).toBeInTheDocument();
    expect(screen.getByText(/including Spam \(shown with a warning\), but never Trash/)).toBeInTheDocument();
    expect(adapter.startGmailSync).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Start Gmail import" }));
    expect(await screen.findByText("Importing the last 30 days…")).toBeInTheDocument();
    expect(adapter.startGmailSync).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("button", { name: "Sync now" })).toBeDisabled();  // already running
  });

  it("lists stored email with Spam warnings, the downtime gap and pause", async () => {
    const synced: GmailStatus = { ...CONNECTED, sync: { ...SYNC, enabled: true, initial_import_done: true,
      last_success_at: "2026-12-21T15:00:00+00:00", next_run_at: "2026-12-21T15:15:00+00:00",
      warning: { from: "2026-10-01T12:00:00+00:00", to: "2026-11-21T12:00:00+00:00" },
      counts: { threads: 2, messages: 3, incoming: 2, outgoing: 1, spam: 1 }, skipped: { digest: 4, unrelated: 9 } } };
    const items: GmailMessageItem[] = [
      { id: "1", thread_id: "t1", internal_date: "2026-12-20T10:00:00+00:00", direction: "incoming", in_spam: true,
        relevance: "content", from: { name: "Acme Hiring", address: "recruiting@acme.example" }, to: [],
        subject: "Interview invitation", snippet: "Please book", gmail_url: "https://mail.google.com/mail/u/#spam/1", unreadable: false },
      { id: "2", thread_id: "t2", internal_date: "2026-12-19T10:00:00+00:00", direction: "outgoing", in_spam: false,
        relevance: "thread", from: null, to: [{ name: "", address: "jane@talentpartners.example" }],
        subject: "Re: Senior SDET role", snippet: null, gmail_url: "https://mail.google.com/mail/u/#all/2", unreadable: false },
    ];
    let status = synced;
    const adapter = spiedAdapter({
      getGmailStatus: async () => status,
      listGmailMessages: async () => items,
      pauseGmailSync: async () => { status = { ...synced, sync: { ...synced.sync, enabled: false } }; return status; },
      dismissGmailWarning: async () => { status = { ...status, sync: { ...status.sync, warning: null } }; return status; },
    });
    renderAt("/settings/gmail", adapter);
    expect(await screen.findByText("Interview invitation")).toBeInTheDocument();
    expect(screen.getByText("From Spam — may be unsafe")).toBeInTheDocument();
    expect(screen.getByText(/Don't open links or attachments unless you trust the sender/)).toBeInTheDocument();
    expect(screen.getByText("To jane@talentpartners.example")).toBeInTheDocument();
    expect(screen.getByText(/2 conversations, 3 messages \(2 received, 1 sent, 1 from Spam\)/)).toBeInTheDocument();
    expect(screen.getByText(/4 job-alert digests, 9 unrelated messages/)).toBeInTheDocument();
    expect(screen.getByText(/offline for more than 30 days/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    await waitFor(() => expect(screen.queryByText(/offline for more than 30 days/)).not.toBeInTheDocument());
    await userEvent.click(screen.getByRole("button", { name: "Pause sync" }));
    expect(await screen.findByRole("button", { name: "Resume sync" })).toBeInTheDocument();
  });

  it("asks before deleting Gmail data", async () => {
    const adapter = spiedAdapter({
      getGmailStatus: async () => CONNECTED,
      disconnectGmail: async () => ({ revocation: "confirmed" as const, deleted: true }),
    });
    const confirm = vi.fn(() => false);
    vi.stubGlobal("confirm", confirm);
    renderAt("/settings/gmail", adapter);
    await userEvent.click(await screen.findByRole("button", { name: "Disconnect and delete Gmail data" }));
    expect(confirm).toHaveBeenCalled();
    expect(adapter.disconnectGmail).not.toHaveBeenCalled();
    confirm.mockReturnValue(true);
    await userEvent.click(screen.getByRole("button", { name: "Disconnect and delete Gmail data" }));
    expect(await screen.findByText("Disconnected, and all stored Gmail data was deleted.")).toBeInTheDocument();
    expect(adapter.disconnectGmail).toHaveBeenCalledWith(true);
  });
});
