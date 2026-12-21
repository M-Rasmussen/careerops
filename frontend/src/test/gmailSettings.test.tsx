import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { GmailStatus } from "../types";
import { renderAt, spiedAdapter } from "./render";

const BASE: GmailStatus = {
  state: "not_connected", configured: true, problem: null, account: null, connected_at: null, checked_at: null,
  last_error: null, error: null, pending_sign_in: false, sign_in_error: null, access: "read_only",
  redirect_uri: "http://localhost:8001/auth/google/callback", manage_access_url: "https://myaccount.google.com/connections",
  sync_enabled: false, privacy: "CareerOps asks Google for read-only access (gmail.readonly).",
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
    expect(screen.getByText(/doesn't read your email in this version/)).toBeInTheDocument();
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
      disconnectGmail: async () => { status = BASE; return { revocation: "confirmed" as const }; },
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
    expect(await screen.findByText("Disconnected. CareerOps no longer holds Gmail access.")).toBeInTheDocument();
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
});
