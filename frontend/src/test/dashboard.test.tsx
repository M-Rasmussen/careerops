import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { GmailConversation, GmailStatus } from "../types";
import { formatDateTime, formatMoment } from "../dates";
import { daysSince, sectionOf, sections, statusText } from "../pages/dashboardSections";
import { gmailConversation, renderAt, spiedAdapter } from "./render";

const NOW = Date.parse("2026-12-21T12:00:00Z");
const days = (n: number) => new Date(NOW - n * 86_400_000).toISOString();
const TARGET = { kind: "submitted_application" as const, company: "Acme Robotics", title: "QA Lead", job_id: "j1",
  discovered_job_id: null, application_id: "a1", application_status: "applied", closed: false };
const c = (over: Partial<GmailConversation>) => gmailConversation({ last_message_at: days(1), ...over });
const linked = { target: TARGET, source: "auto" as const, evidence: ["employer", "title"] };
const MAIL: GmailConversation[] = [
  c({ id: "assess", category: "assessment", state: "needs_action", subject: "Your coding test", deadline_on: "2026-12-28",
    deadline_text: "Please complete the coding test by December 28.", excerpt: "Please complete the coding test.", link: linked }),
  c({ id: "offer", category: "offer", state: "needs_action", subject: "Offer letter", link: linked }),
  c({ id: "task-dated", category: "request", state: "reply_sent", deadline_on: "2026-12-24", deadline_relative: true, link: linked }),
  c({ id: "interview", category: "interview", state: "upcoming", interview_on: "2026-12-30", subject: "Interview confirmed", link: linked }),
  c({ id: "wait", category: "follow_up", state: "waiting_for_employer", replied_at: days(6), last_direction: "outgoing", link: linked }),
  c({ id: "outreach", category: "outreach", state: "needs_action", subject: "Contract SDET role", excerpt: "Are you open to it?" }),
  c({ id: "linked-outreach", category: "outreach", state: "waiting_for_employer", replied_at: days(2), link: linked }),
  c({ id: "lead", category: "outreach", state: "needs_action", last_message_at: days(3),
    link: { ...linked, source: "manual", target: { ...TARGET, kind: "saved_job", application_id: null, application_status: null } } }),
  c({ id: "received", category: "confirmation", state: "informational", subject: "Application received", link: linked }),
  c({ id: "old", category: "rejection", state: "informational", last_message_at: days(45) }),
  c({ id: "unsure", category: "uncertain", state: "uncertain", subject: "Welcome" }),
  c({ id: "done", category: "assessment", state: "handled", decision: "handled" }),
];

describe("Dashboard sections", () => {
  it("puts every conversation in at most one section", () => {
    const by = sections(MAIL, NOW);
    const ids = Object.values(by).flat().map((x) => x.id);
    expect(new Set(ids).size).toBe(ids.length); // never twice
    expect(Object.fromEntries(Object.entries(by).map(([k, v]) => [k, v.map((x) => x.id)]))).toEqual({
      attention: ["offer", "assess"], upcoming: ["task-dated", "interview"], waiting: ["wait", "linked-outreach"],
      outreach: ["outreach", "lead"], activity: ["received"], review: ["unsure"],
    });
    expect(sectionOf(MAIL.find((x) => x.id === "old")!, NOW)).toBeNull(); // older than 30 days
    expect(sectionOf(MAIL.find((x) => x.id === "done")!, NOW)).toBeNull(); // you decided
  });

  it("leaves out what is hidden, completed or repeated elsewhere, or advertising", () => {
    const task = { category: "assessment", state: "needs_action" } as const;
    expect(sectionOf(c(task), NOW)).toBe("attention");
    expect(sectionOf(c({ ...task, hidden: true }), NOW)).toBeNull();
    expect(sectionOf(c({ ...task, repeated: true }), NOW)).toBeNull();
    expect(sectionOf(c({ category: "assessment", resolved: true }), NOW)).toBeNull();
    expect(sectionOf(c({ category: "uncertain", marketing: true }), NOW)).toBeNull();
    expect(sectionOf(c({ category: "assessment", completed: true }), NOW)).toBe("activity");
  });

  it("orders by time and survives a malformed timestamp", () => {
    const wait = { category: "outreach", state: "waiting_for_employer", link: linked } as const;
    const by = sections([c({ ...wait, id: "2d", replied_at: days(2) }), c({ ...wait, id: "9d", replied_at: days(9) }),
      c({ id: "older", last_message_at: days(3) }), c({ id: "newer", last_message_at: days(1) }), c({ id: "bad", last_message_at: "?" })], NOW);
    expect(by.waiting.map((x) => x.id)).toEqual(["9d", "2d"]); // longest first
    expect(by.activity.map((x) => x.id).filter((x) => x !== "bad")).toEqual(["newer", "older"]);
    expect(by.activity).toHaveLength(3); // the unreadable one is still shown
    expect(statusText(c({ ...wait, replied_at: days(3) }), NOW)).toBe("Waiting for employer · 3 days");
    expect(statusText(c({ ...wait, replied_at: "?" }), NOW)).toBe("Waiting for employer");
    expect(daysSince("?", NOW)).toBeNull();
    expect(statusText(c({ category: "assessment", completed: true }), NOW)).toBe("Assessment completed");
  });
});

describe("Dashboard", () => {
  const status = { state: "connected", sync: { enabled: true } } as unknown as GmailStatus;

  const connectedWith = (mail: () => GmailConversation[], over: Parameters<typeof spiedAdapter>[0] = {}) =>
    spiedAdapter({ getGmailStatus: async () => status, listGmailConversations: async () => mail(), ...over });
  const SUBJECT = { selector: "div.small" };
  const card = (text: string) => screen.getByText(text, SUBJECT).closest("li") as HTMLElement;
  // "Due" and "Deadline passed" depend on the day, so the page runs on the day its data is from. Only the date is replaced.
  beforeEach(() => { vi.useFakeTimers({ toFake: ["Date"], now: NOW }); });
  afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); });

  it("shows employer email first, by section, each card with its date, status and direct actions", async () => {
    const adapter = connectedWith(() => MAIL);
    renderAt("/", adapter);
    const attention = await screen.findByRole("region", { name: "Needs your attention" });
    expect(adapter.listGmailConversations).toHaveBeenCalledWith(
      ["needs_action", "reply_sent", "upcoming", "waiting_for_employer", "informational", "uncertain"], { limit: 200, hidden: false });
    const items = within(attention).getAllByRole("listitem");
    expect(items[0]).toHaveTextContent("Review the offer"); // offers first
    expect(items[1]).toHaveTextContent("Acme Robotics — QA Lead");
    expect(items[1]).toHaveTextContent("Complete the assessment");
    expect(items[1]).toHaveTextContent(/Due Dec 28, 2026 \(as stated\)/);
    expect(items[1]).toHaveTextContent(`Received ${formatDateTime(days(1))}`); // the message's own time, next to a deadline
    expect(within(items[1]).getByRole("link", { name: "View application" })).toHaveAttribute("href", "/applications/a1");
    expect(within(items[1]).getByRole("link", { name: /^Open in Gmail/ })).toHaveAttribute("href", expect.stringContaining("mail.google.com"));
    expect(within(items[1]).getByRole("button", { name: /^Hide/ })).toBeInTheDocument();
    expect(within(items[1]).queryByRole("button", { name: /Link to job/ })).not.toBeInTheDocument(); // already linked

    const upcoming = screen.getByRole("region", { name: "Upcoming interviews and follow-ups" });
    const more = within(upcoming).queryByRole("button", { name: /Show all/ });  // the demo's follow-up dates come too
    if (more) await userEvent.click(more);
    expect(within(upcoming).getByText(/computed from the message date/)).toBeInTheDocument(); // inferred, labelled
    expect(within(upcoming).getByText("Interview Dec 30, 2026 (time not stated)")).toBeInTheDocument();
    for (const item of within(upcoming).getAllByRole("listitem").filter((x) => within(x).queryByRole("button", { name: /^Hide/ }))) {
      expect(item).toHaveTextContent(/Received \w+ \d+, 2026 · \d+:\d\d [AP]M/);
    }

    const outreach = screen.getByRole("region", { name: "Recruiter outreach" });
    const [first, lead] = within(outreach).getAllByRole("listitem");
    expect(first).toHaveTextContent("Sam Recruiter");
    expect(within(first).getAllByRole("button").map((b) => b.textContent)).toEqual(
      ["Link to job Contract SDET role", "Save as job lead Contract SDET role", "Hide Contract SDET role"]);
    expect(within(lead).getByRole("link", { name: "View saved job" })).toHaveAttribute("href", "/jobs?job=j1");

    expect(within(screen.getByRole("region", { name: "Recent application activity" })).getByText("Application received", { selector: "strong" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Conversations requiring review" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Job search and preparation" })).toBeInTheDocument();
    // no second inbox: reviewing, handling, dismissing and correcting live in Gmail settings
    expect(screen.queryByRole("button", { name: /Review|Mark handled|Dismiss/ })).not.toBeInTheDocument();
    expect(screen.queryByLabelText(/Correct the state/)).not.toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/Invalid Date|NaN/);
  });

  it("shows who replied and when, and never claims a reply is missing unless one was asked for", async () => {
    renderAt("/", connectedWith(() => [
      c({ id: "asked", category: "interview", state: "needs_action", asks: "reply", subject: "Phone interview" }),
      c({ id: "task", category: "assessment", state: "needs_action", asks: "task", subject: "Coding test" }),
      c({ id: "waiting", category: "interview", state: "waiting_for_employer", subject: "Availability", you_replied: true, replied_at: days(3) }),
      c({ id: "answered", category: "follow_up", subject: "Thanks", you_replied: true, replied_at: days(4), employer_responded_at: days(2) }),
      c({ id: "nodate", subject: "Broken", last_message_at: "garbage" }),
      c({ id: "hint", category: "assessment", state: "needs_action", asks: "task", subject: "Reminder", completion_hint_at: days(1) }),
    ]));
    expect(await screen.findByText("No reply sent")).toBeInTheDocument();
    expect(card("Phone interview")).toHaveTextContent("Interview reply requested");
    expect(card("Coding test")).not.toHaveTextContent(/reply/i);
    expect(card("Availability")).toHaveTextContent(`You replied ${formatMoment(days(3))}`);
    expect(card("Availability")).toHaveTextContent(/Waiting for employer · \d+ days/);
    expect(card("Thanks")).toHaveTextContent(`You replied ${formatMoment(days(4))} · Employer responded ${formatMoment(days(2))}`);
    expect(card("Broken")).toHaveTextContent("Received Date unavailable");
    expect(card("Reminder")).toHaveTextContent(/confirmed a completed assessment .* without naming the position/);
  });

  it("hides in one click, offers Undo and keeps the section count right", async () => {
    const confirm = vi.spyOn(window, "confirm");
    let mail = [c({ id: "a", category: "request", state: "needs_action", subject: "First" }), c({ id: "b", category: "request", state: "needs_action", subject: "Second" })];
    const all = mail;
    const adapter = connectedWith(() => mail, {
      hideGmailConversation: async (id) => { mail = mail.filter((x) => x.id !== id); return { hidden: true }; },
      unhideGmailConversation: async () => { mail = all; return { hidden: false }; },
    });
    renderAt("/", adapter);
    await userEvent.click(await screen.findByRole("button", { name: "Hide First" }));
    expect(screen.queryByText("First", SUBJECT)).not.toBeInTheDocument();
    expect(screen.getByLabelText("1 items")).toBeInTheDocument();
    expect(adapter.hideGmailConversation).toHaveBeenCalledWith("a", all[0].last_message_at);
    expect(confirm).not.toHaveBeenCalled();
    await userEvent.click(await screen.findByRole("button", { name: "Undo" }));
    expect(await screen.findByText("First", SUBJECT)).toBeInTheDocument();
    expect(adapter.unhideGmailConversation).toHaveBeenCalledWith("a");
    expect(screen.getByLabelText("2 items")).toBeInTheDocument();
  });

  it("puts the card back when hiding fails, or when a newer message arrived meanwhile", async () => {
    const answers = [() => Promise.reject(new Error("Server error")), () => Promise.resolve({ hidden: false })];
    renderAt("/", connectedWith(() => [c({ id: "a", category: "request", state: "needs_action", subject: "First" })],
      { hideGmailConversation: () => answers.shift()!() }));
    await userEvent.click(await screen.findByRole("button", { name: "Hide First" }));
    expect(await screen.findByText(/Couldn't hide the conversation: Server error/)).toBeInTheDocument();
    expect(screen.getByText("First", SUBJECT)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Hide First" }));
    expect(await screen.findByText("First", SUBJECT)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Undo" })).not.toBeInTheDocument();
  });

  it("links to a job and saves a job lead from the card", async () => {
    const adapter = connectedWith(() => [c({ id: "o", category: "outreach", state: "needs_action", subject: "Contract role" })], {
      searchGmailLinkTargets: async () => [TARGET],
      linkGmailConversation: async () => ({ link: null, suggestions: [], rejected: [] }),
      saveGmailLead: async () => ({ job_id: "j2" }),
    });
    renderAt("/", adapter);
    await userEvent.click(await screen.findByRole("button", { name: "Link to job Contract role" }));
    await userEvent.click(await screen.findByRole("button", { name: "Link to Acme Robotics — QA Lead" }));
    expect(adapter.linkGmailConversation).toHaveBeenCalledWith("o", { job_id: "j1" });
    await waitFor(() => expect(screen.queryByLabelText("Find a job")).not.toBeInTheDocument());
    await userEvent.click(screen.getByRole("button", { name: "Save as job lead Contract role" }));
    await userEvent.type(screen.getByLabelText("Company"), "Gamma Labs");
    await userEvent.type(screen.getByLabelText("Position"), "SDET");
    await userEvent.click(screen.getByRole("button", { name: "Save job lead" }));
    expect(adapter.saveGmailLead).toHaveBeenCalledWith("o", { company: "Gamma Labs", title: "SDET", posting_url: null });
  });

  it("refreshes on returning to the tab, never syncs Gmail, and leaves open forms and lists alone", async () => {
    let now = Date.now();
    vi.spyOn(Date, "now").mockImplementation(() => now);
    let mail = Array.from({ length: 6 }, (_, i) => c({ id: `n${i}`, category: "outreach", state: "needs_action", subject: `Role ${i}` }));
    let fail = false;
    const adapter = spiedAdapter({ getGmailStatus: async () => status,
      listGmailConversations: async () => { if (fail) throw new Error("offline"); return mail; } });
    renderAt("/", adapter);
    await userEvent.click(await screen.findByRole("button", { name: "Show all 6" }));
    const back = () => { now += 10_000; fireEvent.focus(window); };

    await userEvent.click(screen.getByRole("button", { name: "Save as job lead Role 5" }));
    await userEvent.type(screen.getByLabelText("Company"), "Gam");
    back(); // a form is open: nothing reloads
    expect(adapter.listGmailConversations).toHaveBeenCalledTimes(1);
    expect(screen.getByLabelText("Company")).toHaveValue("Gam");
    await userEvent.click(screen.getByRole("button", { name: "Save as job lead Role 5" }));

    mail = [...mail, c({ id: "new", category: "outreach", state: "needs_action", subject: "Brand new" })];
    back();
    expect(await screen.findByText("Brand new", SUBJECT)).toBeInTheDocument(); // without a browser reload
    expect(screen.getByRole("button", { name: "Show fewer" })).toBeInTheDocument(); // still expanded
    fail = true;
    back();
    await waitFor(() => expect(adapter.listGmailConversations).toHaveBeenCalledTimes(3));
    expect(screen.getByText("Brand new", SUBJECT)).toBeInTheDocument(); // a failed refresh keeps what's shown
    expect(adapter.syncGmail).not.toHaveBeenCalled();
  });

  it("checks once a minute whether a sync finished and loads the conversations only then", async () => {
    let tick = () => {};
    const real = window.setInterval.bind(window);
    vi.spyOn(globalThis, "setInterval").mockImplementation(((f: () => void, ms?: number) => {
      if (ms === 60_000) { tick = f; return 0; }
      return real(f, ms);
    }) as never);
    let synced = "2026-12-21T12:00:00+00:00";
    const adapter = connectedWith(() => MAIL, { getGmailStatus: async () => ({ ...status, sync: { ...status.sync, last_success_at: synced } }) });
    renderAt("/", adapter);
    await screen.findByRole("region", { name: "Needs your attention" });
    await waitFor(() => expect(adapter.getGmailStatus).toHaveBeenCalledTimes(1));
    tick();
    await waitFor(() => expect(adapter.getGmailStatus).toHaveBeenCalledTimes(2));
    expect(adapter.listGmailConversations).toHaveBeenCalledTimes(1);
    synced = "2026-12-21T12:15:00+00:00";
    tick();
    await waitFor(() => expect(adapter.listGmailConversations).toHaveBeenCalledTimes(2));
  });

  it("explains when Gmail isn't connected and keeps the rest", async () => {
    renderAt("/", spiedAdapter());
    expect(await screen.findByText(/Employer email isn't shown here: Gmail isn't connected/)).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("region", { name: "Job search and preparation" })).toBeInTheDocument());
    expect(screen.queryByRole("region", { name: "Recruiter outreach" })).not.toBeInTheDocument(); // empty sections hidden
  });

  it("shows long lists in part", async () => {
    const many = Array.from({ length: 8 }, (_, i) => c({ id: `n${i}`, category: "request", state: "needs_action", subject: `Request ${i}`, link: linked }));
    renderAt("/", spiedAdapter({ getGmailStatus: async () => status, listGmailConversations: async () => many }));
    const attention = await screen.findByRole("region", { name: "Needs your attention" });
    expect(within(attention).getAllByText("Respond to the employer's request")).toHaveLength(5);
    await userEvent.click(within(attention).getByRole("button", { name: "Show all 8" }));
    expect(within(attention).getAllByText("Respond to the employer's request")).toHaveLength(8);
  });
});
