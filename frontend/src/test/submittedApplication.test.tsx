import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ApplicationPreparation, GmailConversation, LibraryDocument, SubmittedDocuments } from "../types";
import { renderAt, spiedAdapter } from "./render";

const AT = "2026-12-01T10:00:00+00:00";
const VERSION = { id: "v1", version_no: 1, original_filename: "resume.pdf", media_type: "application/pdf", size_bytes: 9,
  page_count: 1, sha256: "x", source: "generated" as const, copied_from_version_id: null, created_at: AT };
const DOC: LibraryDocument = { id: "d1", kind: "resume", title: "Résumé for Acme", application_id: "a1", is_master: false,
  created_at: AT, updated_at: AT, latest_version: VERSION };
const MASTER: LibraryDocument = { ...DOC, id: "d2", title: "Master résumé", application_id: null, is_master: true,
  latest_version: { ...VERSION, id: "v2" } };
const APP = {
  id: "a1", job_id: "j1", status: "interviewing", applied_date: "2026-12-01", preparation_started_at: AT,
  follow_up_date: "2026-12-08", notes: "Spoke with the recruiter.", created_at: AT, updated_at: AT,
  job: { id: "j1", company: "Acme Robotics", title: "QA Lead", location: null, posting_url: "https://jobs.example.com/qa-lead",
    description: "Lead QA.", notes: null, created_at: AT, updated_at: AT, unsaved_at: null },
  posting: null, experience_required: [],
} as unknown as ApplicationPreparation;
const SENT: SubmittedDocuments = {
  application_id: "a1", submitted: true,
  items: [
    { kind: "resume", state: "unconfirmed", basis: "application_document", recorded: null, confirmed_at: null, document: DOC, version: VERSION },
    { kind: "cover_letter", state: "confirmed", basis: null, recorded: "at_submission", confirmed_at: AT, document: null, version: null },
  ],
  choices: { resume: [{ document: DOC, version: VERSION }, { document: MASTER, version: MASTER.latest_version }], cover_letter: [] },
};
const conversation = (over: Partial<GmailConversation>): GmailConversation => ({
  id: "c", category: "assessment", state: "needs_action", decision: null, message_count: 1, last_message_at: AT,
  last_direction: "incoming", in_spam: false, replied_at: null, subject: "S", counterpart: { name: "Acme Talent", address: "talent@acme.example" },
  excerpt: null, deadline_on: null, deadline_relative: false, deadline_text: null, interview_at: null, interview_on: null,
  interview_text: null, gmail_url: "https://mail.google.com/mail/u/#all/1", unreadable: false, link: null, suggestions: [],
  rejected: [], ...over,
});
const TARGET = { kind: "submitted_application" as const, company: "Acme Robotics", title: "QA Lead", job_id: "j1",
  discovered_job_id: null, application_id: "a1", application_status: "interviewing", closed: false };

describe("Submitted application page", () => {
  it("tracks the record, the documents sent and the email, with the résumé workspace one link away", async () => {
    const adapter = spiedAdapter({
      getApplicationPreparation: async () => APP,
      getSubmittedDocuments: async () => SENT,
      confirmSubmittedDocument: async () => SENT,
      downloadDocumentVersion: async () => ({ blob: new Blob(["%PDF-1.4"], { type: "application/pdf" }), filename: "resume.pdf" }),
      listGmailConversations: async (_states, filter) => filter?.q ? [conversation({ id: "other", subject: "Contract role", category: "outreach" })]
        : [
          conversation({ id: "linked", subject: "Your coding test", deadline_on: "2026-12-28",
            deadline_text: "Please complete the coding test by December 28.", link: { target: TARGET, source: "auto", evidence: ["employer", "title"] } }),
          conversation({ id: "maybe", subject: "Thanks for applying", category: "confirmation", state: "informational",
            suggestions: [{ target: TARGET, source: "auto", evidence: ["employer"] }] }),
        ],
      linkGmailConversation: async () => ({ link: null, suggestions: [], rejected: [] }),
    });
    URL.createObjectURL = vi.fn(() => "blob:preview");
    URL.revokeObjectURL = vi.fn();
    renderAt("/applications/a1", adapter);
    expect(await screen.findByRole("heading", { name: "QA Lead" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Original job posting/ })).toHaveAttribute("href", "https://jobs.example.com/qa-lead");
    expect(screen.getAllByText("Interviewing", { selector: ".badge" }).length).toBeGreaterThan(0);
    await waitFor(() => expect(adapter.listGmailConversations).toHaveBeenCalledWith([], { jobId: "j1" }));

    const standing = screen.getByRole("region", { name: "Where it stands" });
    expect(await within(standing).findByText(/Needs your action \(Assessment\):/)).toBeInTheDocument();
    expect(within(standing).getByText(/as written: “Please complete the coding test by December 28.”/)).toBeInTheDocument();
    expect(within(standing).getByText(/Follow up/)).toBeInTheDocument();

    const record = screen.getByRole("region", { name: "Application record" });
    expect(within(record).getByText("Spoke with the recruiter.")).toBeInTheDocument();
    await userEvent.click(within(record).getByRole("button", { name: "Edit status, follow-up and notes" }));
    expect(within(record).getByRole("form", { name: /Edit application for QA Lead at Acme Robotics/ })).toBeInTheDocument();

    const sent = screen.getByRole("region", { name: "Documents sent" });
    expect(await within(sent).findByText("Unconfirmed")).toBeInTheDocument();
    expect(within(sent).getByText(/Proposed: the latest document of this application/)).toBeInTheDocument();
    expect(within(sent).getByText("You confirmed that no cover letter was sent.")).toBeInTheDocument();
    await userEvent.click(within(sent).getByRole("button", { name: /Preview PDF/ }));
    expect(adapter.downloadDocumentVersion).toHaveBeenCalledWith("v1");
    expect(await within(sent).findByLabelText("Résumé sent: Résumé for Acme")).toBeInTheDocument();
    await userEvent.click(within(sent).getByRole("button", { name: "Confirm this résumé was sent" }));
    expect(adapter.confirmSubmittedDocument).toHaveBeenCalledWith("a1", "resume", "v1");
    await userEvent.click(within(sent).getByRole("button", { name: /Correct cover letter/ }));
    await userEvent.click(within(sent).getByRole("button", { name: /Choose another résumé/ }));
    await userEvent.selectOptions(within(sent).getByLabelText("Résumé sent"), "v2");
    await userEvent.click(within(within(sent).getByLabelText("Résumé sent").closest(".gmail-panel") as HTMLElement)
      .getByRole("button", { name: "Save" }));
    expect(adapter.confirmSubmittedDocument).toHaveBeenLastCalledWith("a1", "resume", "v2");

    const email = screen.getByRole("region", { name: "Email" });
    expect(within(email).getByText("Your coding test")).toBeInTheDocument();
    expect(within(email).getByRole("heading", { name: "Possible matches" })).toBeInTheDocument();
    expect(within(email).getByText("Thanks for applying")).toBeInTheDocument();
    await userEvent.click(within(email).getByRole("button", { name: "Link another conversation" }));
    await userEvent.type(within(email).getByLabelText("Find a conversation"), "contract");
    await userEvent.click(within(email).getByRole("button", { name: "Search" }));
    await userEvent.click(await within(email).findByRole("button", { name: "Link to this application: Contract role" }));
    expect(adapter.linkGmailConversation).toHaveBeenCalledWith("other", { job_id: "j1" });

    expect(screen.getByRole("link", { name: "Résumé workspace" })).toHaveAttribute("href", "/applications/drafts/a1");
  });

  it("sends a draft to its workspace", async () => {
    const adapter = spiedAdapter({ getApplicationPreparation: async () => ({ ...APP, status: "preparing", applied_date: null }) });
    renderAt("/applications/a1", adapter);
    await waitFor(() => expect(window.location.pathname).toBe("/applications/drafts/a1"));
  });

  it("records the exact versions sent when marking a draft as applied", async () => {
    const adapter = spiedAdapter({
      getSubmittedDocuments: async () => ({ ...SENT, submitted: false,
        items: [SENT.items[0], { ...SENT.items[1], state: "unconfirmed", recorded: null, confirmed_at: null }] }),
    });
    renderAt("/applications", adapter);
    await screen.findByText("Quarry Lane Studio", { selector: "strong" });
    const row = screen.getByText("Quarry Lane Studio", { selector: "strong" }).closest("tr")!;
    await userEvent.click(within(row).getByRole("button", { name: /Mark as applied for Junior Developer/ }));
    const dialog = screen.getByRole("dialog");
    await waitFor(() => expect(within(dialog).getByLabelText("Résumé sent")).toHaveValue("v1"));  // the proposal
    expect(within(dialog).getByLabelText("Cover letter sent")).toHaveValue("later");
    await userEvent.click(within(dialog).getByRole("button", { name: "Confirm applied" }));
    await waitFor(() => expect(adapter.createApplication).toHaveBeenCalledWith(expect.objectContaining({
      submission_confirmed: true, documents: { resume: "v1" } })));  // "Decide later" stays unconfirmed
  });
});
