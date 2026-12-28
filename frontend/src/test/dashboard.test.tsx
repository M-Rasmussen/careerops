import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { GmailConversation, GmailStatus } from "../types";
import { sectionOf, sections } from "../pages/dashboardSections";
import { renderAt, spiedAdapter } from "./render";

const NOW = Date.parse("2026-12-21T12:00:00Z");
const days = (n: number) => new Date(NOW - n * 86_400_000).toISOString();
const TARGET = { kind: "submitted_application" as const, company: "Acme Robotics", title: "QA Lead", job_id: "j1",
  discovered_job_id: null, application_id: "a1", application_status: "applied", closed: false };
const c = (over: Partial<GmailConversation>): GmailConversation => ({
  id: "x", category: "confirmation", state: "informational", decision: null, message_count: 1, last_message_at: days(1),
  last_direction: "incoming", in_spam: false, replied_at: null, subject: "S", counterpart: { name: "Sam Recruiter", address: "sam@staffing.example" },
  excerpt: null, deadline_on: null, deadline_relative: false, deadline_text: null, interview_at: null, interview_on: null,
  interview_text: null, gmail_url: "https://mail.google.com/mail/u/#all/1", unreadable: false, link: null, suggestions: [],
  rejected: [], ...over,
});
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
});

describe("Dashboard", () => {
  const status = { state: "connected", sync: { enabled: true } } as unknown as GmailStatus;

  it("shows employer email first, by section, with links, dates as stated and review controls", async () => {
    const adapter = spiedAdapter({
      getGmailStatus: async () => status,
      listGmailConversations: async () => MAIL,
      decideGmailConversation: async () => ({ state: "handled" as const }),
    });
    renderAt("/", adapter);
    const attention = await screen.findByRole("region", { name: "Needs your attention" });
    expect(adapter.listGmailConversations).toHaveBeenCalledWith(
      ["needs_action", "reply_sent", "upcoming", "waiting_for_employer", "informational", "uncertain"], { limit: 200 });
    const items = within(attention).getAllByRole("listitem");
    expect(items[0]).toHaveTextContent("Review the offer"); // offers first
    expect(items[1]).toHaveTextContent("Acme Robotics — QA Lead");
    expect(items[1]).toHaveTextContent("Complete the assessment");
    expect(items[1]).toHaveTextContent(/Due .*\(as stated\)/);
    expect(items[1]).toHaveTextContent("Deadline as written: “Please complete the coding test by December 28.”");
    expect(within(items[1]).getByRole("link", { name: "Open application" })).toHaveAttribute("href", "/applications/a1");
    expect(within(items[1]).getByRole("link", { name: "Open in Gmail" })).toHaveAttribute("href", expect.stringContaining("mail.google.com"));

    const upcoming = screen.getByRole("region", { name: "Upcoming interviews and follow-ups" });
    const more = within(upcoming).queryByRole("button", { name: /Show all/ });  // the demo's follow-up dates come too
    if (more) await userEvent.click(more);
    expect(within(upcoming).getByText(/computed from the message date/)).toBeInTheDocument(); // inferred, labelled
    expect(within(upcoming).getByText(/Interview .*\(time not stated\)/)).toBeInTheDocument();

    const waiting = screen.getByRole("region", { name: "Waiting for employer" });
    expect(within(waiting).getAllByRole("listitem")[0]).toHaveTextContent("Waiting 6 days");

    const outreach = screen.getByRole("region", { name: "Recruiter outreach" });
    expect(within(outreach).getByText("From Sam Recruiter")).toBeInTheDocument();
    await userEvent.click(within(outreach).getByRole("button", { name: /Review Contract SDET role/ }));
    expect(within(outreach).getByRole("button", { name: "Link to a job" })).toBeInTheDocument();
    expect(within(outreach).getByRole("button", { name: "Save as job lead" })).toBeInTheDocument();
    await userEvent.click(within(outreach).getByRole("button", { name: "Mark handled: Contract SDET role" }));
    expect(adapter.decideGmailConversation).toHaveBeenCalledWith("outreach", "handled");

    expect(within(screen.getByRole("region", { name: "Recent application activity" })).getByText("Application received", { selector: "strong" })).toBeInTheDocument();
    const review = screen.getByRole("region", { name: "To review" });
    expect(within(review).getByText("Unclassified: check this email")).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Job search and preparation" })).toBeInTheDocument();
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
