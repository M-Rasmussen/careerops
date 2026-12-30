import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { GmailConversation, GmailLinkTarget, GmailStatus, GmailSync, GmailTracking } from "../types";
import { gmailConversation, renderAt, spiedAdapter } from "./render";

const SYNC: GmailSync = {
  enabled: false, running: false, requested: false, initial_import_done: false, last_success_at: null,
  last_attempt_at: null, next_run_at: null, retry_at: null, last_error: null, warning: null, scan: null, progress: null,
  counts: { threads: 0, messages: 0, incoming: 0, outgoing: 0, spam: 0 }, skipped: { digest: 0, unrelated: 0 },
  interval_minutes: 15, lookback_days: 30,
};
const TRACKING: GmailTracking = {
  states: { needs_action: 0, reply_sent: 0, waiting_for_employer: 0, upcoming: 0, informational: 0, uncertain: 0,
            handled: 0, dismissed: 0 },
  categories: { offer: 0, interview: 0, assessment: 0, request: 0, rejection: 0, confirmation: 0, outreach: 0,
                follow_up: 0, reply: 0, uncertain: 0 },
  open: 0, hidden: 0,
  links: { linked_auto: 0, linked_manual: 0, suggested: 0, unmatched: 0 },
};
const BASE: GmailStatus = {
  state: "not_connected", configured: true, problem: null, account: null, connected_at: null, checked_at: null,
  last_error: null, error: null, pending_sign_in: false, sign_in_error: null, access: "read_only",
  redirect_uri: "http://localhost:8001/auth/google/callback", manage_access_url: "https://myaccount.google.com/connections",
  privacy: "CareerOps asks Google for read-only access (gmail.readonly).", sync: SYNC, tracking: TRACKING,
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

  it("shows sync counts, the downtime gap and pause", async () => {
    const synced: GmailStatus = { ...CONNECTED, sync: { ...SYNC, enabled: true, initial_import_done: true,
      last_success_at: "2026-12-21T15:00:00+00:00", next_run_at: "2026-12-21T15:15:00+00:00",
      warning: { from: "2026-10-01T12:00:00+00:00", to: "2026-11-21T12:00:00+00:00" },
      counts: { threads: 2, messages: 3, incoming: 2, outgoing: 1, spam: 1 }, skipped: { digest: 4, unrelated: 9 } } };
    let status = synced;
    const adapter = spiedAdapter({
      getGmailStatus: async () => status,
      listGmailConversations: async () => [],
      pauseGmailSync: async () => { status = { ...synced, sync: { ...synced.sync, enabled: false } }; return status; },
      dismissGmailWarning: async () => { status = { ...status, sync: { ...status.sync, warning: null } }; return status; },
    });
    renderAt("/settings/gmail", adapter);
    expect(await screen.findByText(/2 conversations, 3 messages \(2 received, 1 sent, 1 from Spam\)/)).toBeInTheDocument();
    expect(screen.getByText(/4 job-alert digests, 9 unrelated messages/)).toBeInTheDocument();
    expect(screen.getByText(/offline for more than 30 days/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    await waitFor(() => expect(screen.queryByText(/offline for more than 30 days/)).not.toBeInTheDocument());
    await userEvent.click(screen.getByRole("button", { name: "Pause sync" }));
    expect(await screen.findByRole("button", { name: "Resume sync" })).toBeInTheDocument();
  });

  it("lists conversations by action state with deadlines, interviews and Spam warnings", async () => {
    const conversation = (over: Partial<GmailConversation>) => gmailConversation({ category: "outreach", state: "needs_action", ...over });
    const open = [
      conversation({ id: "a", category: "assessment", subject: "Your coding test", deadline_on: "2026-12-28",
        deadline_text: "Please complete the coding test by December 28.", excerpt: "<b>Please complete</b> the test" }),
      conversation({ id: "b", category: "request", state: "reply_sent", subject: "Documents", last_direction: "outgoing" }),
      conversation({ id: "c", category: "interview", state: "upcoming", subject: "Interview confirmed", in_spam: true,
        interview_on: "2026-12-30", interview_text: "Calendar invitation: Interview" }),
      conversation({ id: "d", category: "uncertain", state: "uncertain", subject: "Welcome" }),
    ];
    let tracking: GmailTracking = { ...TRACKING, states: { ...TRACKING.states, needs_action: 1, reply_sent: 1, upcoming: 1,
      uncertain: 1, waiting_for_employer: 2 }, open: 4 };
    const synced: GmailStatus = { ...CONNECTED, sync: { ...SYNC, enabled: true, initial_import_done: true,
      counts: { threads: 6, messages: 9, incoming: 7, outgoing: 2, spam: 1 } } };
    const adapter = spiedAdapter({
      getGmailStatus: async () => ({ ...synced, tracking }),
      listGmailConversations: async (states) => (states?.includes("needs_action") ? open : []),
      decideGmailConversation: async () => {
        tracking = { ...tracking, states: { ...tracking.states, needs_action: 0, handled: 1 } };
        return { state: "handled" as const };
      },
    });
    renderAt("/settings/gmail", adapter);
    expect(await screen.findByText("Your coding test")).toBeInTheDocument();
    expect(adapter.listGmailConversations).toHaveBeenCalledWith(["needs_action", "reply_sent", "upcoming", "uncertain"]);
    expect(screen.getByRole("button", { name: "Open (4)" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "Waiting for employer (2)" })).toBeInTheDocument();
    expect(screen.getByText("Needs your action", { selector: ".badge" })).toBeInTheDocument();
    expect(screen.getByText("Assessment")).toBeInTheDocument();
    expect(screen.getByText(/as written: “Please complete the coding test by December 28.”/)).toBeInTheDocument();
    expect(screen.getByText("<b>Please complete</b> the test")).toBeInTheDocument();  // email text is never markup
    expect(screen.getByText(/You replied, but the request isn't done by replying/)).toBeInTheDocument();
    expect(screen.getByText(/Interview: .*\(time not stated\)/)).toBeInTheDocument();
    expect(screen.getByText("From Spam — may be unsafe")).toBeInTheDocument();
    expect(screen.getByText(/couldn't tell what this is/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Mark handled: Your coding test" }));
    expect(adapter.decideGmailConversation).toHaveBeenCalledWith("a", "handled");
    expect(await screen.findByRole("button", { name: "Handled or dismissed (1)" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Waiting for employer (2)" }));
    await waitFor(() => expect(adapter.listGmailConversations).toHaveBeenLastCalledWith(["waiting_for_employer"]));
    expect(await screen.findByText("Nothing here.")).toBeInTheDocument();
  });

  it("links conversations to jobs, saves job leads and corrects classifications and states", async () => {
    const target = (over: Partial<GmailLinkTarget>): GmailLinkTarget => ({
      kind: "discovered_job", company: "Acme Robotics", title: "QA Engineer", job_id: null, discovered_job_id: "d1",
      application_id: null, application_status: null, closed: false, ...over,
    });
    const applied = target({ kind: "submitted_application", title: "SDET", job_id: "j1", discovered_job_id: null,
      application_id: "app1", application_status: "applied" });
    const base = gmailConversation({
      id: "t1", category: "outreach", state: "needs_action", message_count: 2, subject: "Contract role",
      counterpart: { name: "Sam", address: "sam@staffing.example" },
      suggestions: [{ target: target({}), source: "auto", evidence: ["employer"] }],
    });
    let current = base;
    const synced: GmailStatus = { ...CONNECTED, sync: { ...SYNC, enabled: true, initial_import_done: true,
      counts: { threads: 1, messages: 2, incoming: 1, outgoing: 1, spam: 0 } },
      tracking: { ...TRACKING, states: { ...TRACKING.states, needs_action: 1 }, open: 1,
        links: { linked_auto: 0, linked_manual: 0, suggested: 1, unmatched: 0 } } };
    const links = (c: GmailConversation) => ({ link: c.link, suggestions: c.suggestions, rejected: c.rejected });
    const adapter = spiedAdapter({
      getGmailStatus: async () => synced,
      listGmailConversations: async () => [current],
      rejectGmailSuggestion: async () => {
        current = { ...current, suggestions: [], rejected: base.suggestions };
        return links(current);
      },
      searchGmailLinkTargets: async () => [applied],
      linkGmailConversation: async () => {
        current = { ...current, link: { target: applied, source: "manual", evidence: [] } };
        return links(current);
      },
      unlinkGmailConversation: async () => { current = { ...current, link: null }; return links(current); },
      saveGmailLead: async () => {
        current = { ...current, link: { target: target({ kind: "saved_job", job_id: "j2", discovered_job_id: null,
          company: "Gamma Labs", title: "Contract SDET" }), source: "manual", evidence: [] } };
        return { job_id: "j2" };
      },
      setGmailConversationState: async () => ({ state: "waiting_for_employer" as const }),
      getGmailConversation: async () => ({ ...current, messages: [
        { id: "m1", internal_date: "2026-12-20T09:00:00+00:00", direction: "incoming" as const, in_spam: false,
          category: "outreach" as const, automatic_category: "outreach" as const, action: "reply" as const, corrected: false,
          subject: "Contract role", counterpart: { name: "Sam", address: "sam@staffing.example" }, excerpt: "Open to it?",
          deadline_on: null, deadline_text: null, interview_text: null, gmail_url: "https://mail.google.com/x", unreadable: false },
        { id: "m2", internal_date: "2026-12-20T10:00:00+00:00", direction: "outgoing" as const, in_spam: false,
          category: "reply" as const, automatic_category: "reply" as const, action: null, corrected: false,
          subject: "Re: Contract role", counterpart: { name: "", address: "sam@staffing.example" }, excerpt: "Yes",
          deadline_on: null, deadline_text: null, interview_text: null, gmail_url: "https://mail.google.com/y", unreadable: false },
      ] }),
      correctGmailMessage: async () => ({ ok: true as const }),
    });
    renderAt("/settings/gmail", adapter);
    expect(await screen.findByText(/Possible matches to review: 1/)).toBeInTheDocument();
    expect(await screen.findByText("Discovered job: Acme Robotics — QA Engineer")).toBeInTheDocument();
    expect(screen.getByText(/not linked: the evidence isn't conclusive/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Not Acme Robotics — QA Engineer" }));
    expect(adapter.rejectGmailSuggestion).toHaveBeenCalledWith("t1", { discovered_job_id: "d1" });
    expect(await screen.findByText("Not linked to a job.")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Link to a job" }));
    await userEvent.type(screen.getByLabelText("Find a job"), "SDET");
    await userEvent.click(screen.getByRole("button", { name: "Search" }));
    await waitFor(() => expect(adapter.searchGmailLinkTargets).toHaveBeenLastCalledWith("SDET"));
    await userEvent.click(await screen.findByRole("button", { name: "Link to Acme Robotics — SDET" }));
    expect(adapter.linkGmailConversation).toHaveBeenCalledWith("t1", { job_id: "j1" });
    expect(await screen.findByRole("link", { name: "Application: Acme Robotics — SDET" })).toHaveAttribute(
      "href", "/applications/app1");  // a submitted application opens its tracking page
    expect(screen.getByText("· by you")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Unlink" }));
    expect(await screen.findByRole("button", { name: "Save as job lead" })).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Save as job lead" }));
    expect(screen.getByText(/No application is created/)).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Company"), "Gamma Labs");
    await userEvent.type(screen.getByLabelText("Position"), "Contract SDET");
    await userEvent.click(screen.getByRole("button", { name: "Save job lead" }));
    expect(adapter.saveGmailLead).toHaveBeenCalledWith("t1", { company: "Gamma Labs", title: "Contract SDET", posting_url: null });
    expect(await screen.findByText("Saved job: Gamma Labs — Contract SDET")).toBeInTheDocument();

    await userEvent.selectOptions(screen.getByLabelText("Correct the state: Contract role"), "waiting_for_employer");
    expect(adapter.setGmailConversationState).toHaveBeenCalledWith("t1", "waiting_for_employer");

    await userEvent.click(screen.getByText("Messages (2) and corrections"));
    expect(await screen.findByText("Open to it?")).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "Save correction" })).toHaveLength(1);  // received messages only
    await userEvent.selectOptions(screen.getByLabelText("Category"), "assessment");
    expect(screen.getByLabelText("Asks you for")).toHaveValue("task");
    await userEvent.click(screen.getByRole("button", { name: "Save correction" }));
    expect(adapter.correctGmailMessage).toHaveBeenCalledWith("m1", "assessment", "task");
  });

  it("lists conversations hidden from the Dashboard and shows one there again", async () => {
    let hidden = [gmailConversation({ id: "h1", subject: "Contract role", hidden: true })];
    const adapter = spiedAdapter({
      getGmailStatus: async () => ({ ...CONNECTED, sync: { ...SYNC, enabled: true, initial_import_done: true,
        counts: { threads: 1, messages: 1, incoming: 1, outgoing: 0, spam: 0 } }, tracking: { ...TRACKING, hidden: hidden.length } }),
      listGmailConversations: async (_, filter) => (filter?.hidden ? hidden : []),
      unhideGmailConversation: async () => { hidden = []; return { hidden: false }; },
    });
    renderAt("/settings/gmail", adapter);
    await userEvent.click(await screen.findByRole("button", { name: "Hidden from the Dashboard (1)" }));
    expect(adapter.listGmailConversations).toHaveBeenLastCalledWith([], { hidden: true, limit: 200 });
    await userEvent.click(await screen.findByRole("button", { name: "Show on the Dashboard: Contract role" }));
    expect(adapter.unhideGmailConversation).toHaveBeenCalledWith("h1");
    expect(await screen.findByRole("button", { name: "Hidden from the Dashboard (0)" })).toBeInTheDocument();
    expect(await screen.findByText("Nothing here.")).toBeInTheDocument();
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
