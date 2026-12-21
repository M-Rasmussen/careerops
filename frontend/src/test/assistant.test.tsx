import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ApiError } from "../api/errors";
import type { Conversation, DataAdapter, GenerationStatus, LearnedItem, ResumePreparation, VerifiedChange } from "../types";
import { renderAt, spiedAdapter } from "./render";
import { formatDateTime, formatTime } from "../dates";
import { ChangeChecks } from "../pages/ResumeWorkspace";

const OFF: GenerationStatus = {
  cloud_configured: false, default_model: null, models: [], max_output_tokens: 4000,
  budget: { month: "2026-12", monthly_budget_usd: "5", max_cost_per_generation_usd: "0.25", reported_spent_usd: "0",
    estimated_spent_usd: "0", reserved_usd: "0", remaining_usd: "5" },
  privacy: { data_collection: "deny", zdr_required: false, disclosure: "Fictional disclosure text." },
};
const CLOUD: GenerationStatus = { ...OFF, cloud_configured: true, default_model: "openrouter:anthropic/claude-haiku-5.5",
  models: [{ id: "openrouter:anthropic/claude-haiku-5.5", provider: "openrouter", model: "anthropic/claude-haiku-5.5", local: false, available: true }] };

const PLAN: GenerationStatus = { ...CLOUD, writer_model: "chatgpt:gpt-6.2-sol", assistant_model: "chatgpt:gpt-6-luna",
  models: [...CLOUD.models,
    { id: "chatgpt:gpt-6.2-sol", provider: "chatgpt", model: "gpt-6.2-sol", local: false, available: true },
    { id: "chatgpt:gpt-6-luna", provider: "chatgpt", model: "gpt-6-luna", local: false, available: true }] };

const msg = (id: string, role: "user" | "assistant", content: string) =>
  ({ id, role, content, model_id: role === "assistant" ? CLOUD.default_model : null, created_at: "2026-12-10T10:00:00Z" });

const prep = (status: ResumePreparation["status"], draft: string | null = null): ResumePreparation =>
  ({ application_id: "x", status, task: "prepare", draft_id: draft, error: null, instruction: null, updated_at: null });

/** A live-mode adapter whose conversation endpoints keep messages in memory; `fail` makes the next reply fail. */
function adapterWith(status: GenerationStatus, over: Partial<DataAdapter> = {}, start: Partial<Conversation> = {}) {
  const convo: Conversation = { messages: [], learned: [], preparation: prep("not_started"), projects: [], ...start };
  const state = { fail: false };
  const snapshot = () => ({ ...convo, messages: [...convo.messages], learned: [...convo.learned] });
  const adapter = spiedAdapter({
    getGenerationStatus: async () => status,
    getConversation: async () => snapshot(),
    sendConversationMessage: async (_id, _model, content) => {
      if (content) convo.messages.push(msg(`u${convo.messages.length}`, "user", content));
      if (state.fail) {
        state.fail = false;
        throw new ApiError(502, "The assistant couldn't reply: The provider is rate limiting requests. Your message is saved; try again.");
      }
      convo.messages.push(msg(`a${convo.messages.length}`, "assistant", "Lead with your API work.\n- Mention the mentoring."));
      return snapshot();
    },
    updateLearnedGroup: async (_id, messageId, body) => {
      convo.learned = convo.learned.map((l) => l.message_id !== messageId ? l : body.action === "undo"
        ? (l.status === "accepted" ? { ...l, status: "undone" } : l)
        : l.status === "pending" ? { ...l, status: body.action === "confirm" ? "accepted" : "dismissed" } : l);
      return snapshot();
    },
    updateLearned: async (_id, itemId, action) => {
      convo.learned = convo.learned.map((l) => l.id !== itemId ? l :
        { ...l, status: action === "confirm" ? "accepted" : action === "dismiss" ? "dismissed" : "undone" });
      return snapshot();
    },
    ...over,
  });
  return { adapter, state };
}

/** Opens the workspace on the career assistant (or, with tab "", on the résumé preview). */
async function open(adapter: DataAdapter, tab = "?tab=assistant") {
  const [app] = await adapter.listApplications({ status: "preparing" }, 50, 0);
  renderAt(`/applications/drafts/${app.id}${tab}`, adapter);
  const section = await screen.findByRole("region", tab ? { name: "Career assistant" } : { name: "Résumé workspace" });
  return { id: app.id, section };
}

let confirm: ReturnType<typeof vi.fn>;
beforeEach(() => { confirm = vi.fn(() => true); vi.stubGlobal("confirm", confirm); sessionStorage.clear(); });
afterEach(() => { vi.unstubAllGlobals(); });

describe("Career assistant", () => {
  it("explains when no model is set up and offers no chat", async () => {
    const { adapter } = adapterWith(OFF);
    const { section } = await open(adapter);
    expect(await within(section).findByText(/needs a generation model configured/)).toBeInTheDocument();
    expect(within(section).queryByRole("button", { name: "Send" })).not.toBeInTheDocument();
  });

  it("sends messages to the cloud model without asking for confirmation", async () => {
    const { adapter } = adapterWith(CLOUD);
    const { id, section } = await open(adapter);
    const box = await within(section).findByRole("textbox", { name: "Message" });
    await userEvent.type(box, "How should I position myself?{Enter}");
    expect(await within(section).findByText(/Lead with your API work/)).toBeInTheDocument();
    expect(within(section).getByText("How should I position myself?")).toBeInTheDocument();
    expect(adapter.sendConversationMessage).toHaveBeenCalledWith(id, "openrouter:anthropic/claude-haiku-5.5", "How should I position myself?");
    await userEvent.type(box, "Anything else?");
    await userEvent.click(within(section).getByRole("button", { name: "Send" }));
    await waitFor(() => expect(adapter.sendConversationMessage).toHaveBeenCalledTimes(2));
    expect(confirm).not.toHaveBeenCalled(); // configuring the model on the server is the authorization
  });

  it("names its configured ChatGPT model and sends to it, never another provider", async () => {
    const { adapter } = adapterWith(PLAN);
    const { id, section } = await open(adapter);
    expect(await within(section).findByText(/Replies come from gpt-6-luna through your ChatGPT plan\./)).toBeInTheDocument();
    expect(within(section).queryByText(/OpenRouter/)).not.toBeInTheDocument();
    expect(within(section).queryByRole("combobox", { name: "Model" })).not.toBeInTheDocument(); // fixed on the server
    await userEvent.type(within(section).getByRole("textbox", { name: "Message" }), "Shorter summary?{Enter}");
    await waitFor(() => expect(adapter.sendConversationMessage).toHaveBeenCalledWith(id, "chatgpt:gpt-6-luna", "Shorter summary?"));
  });

  it("says when its configured model isn't available instead of naming another one", async () => {
    const paused = { ...PLAN, models: PLAN.models.map((m) => m.provider === "chatgpt" ? { ...m, available: false } : m) };
    const { adapter } = adapterWith(paused);
    const { section } = await open(adapter);
    expect(await within(section).findByText(/uses gpt-6-luna \(ChatGPT plan\), which isn't available/)).toBeInTheDocument();
    expect(within(section).getByText(/no other provider is used instead/)).toBeInTheDocument();
    expect(within(section).queryByText(/through OpenRouter/)).not.toBeInTheDocument();
  });

  it("the workspace names the résumé writer and the assistant it uses", async () => {
    const { adapter } = adapterWith(PLAN);
    await open(adapter, "");
    const workspace = screen.getByRole("region", { name: "Résumé workspace" });
    expect((await within(workspace).findByText(/Résumé writer: gpt-6\.2-sol \(ChatGPT plan\)/)).closest("p")).toHaveTextContent(
      "Résumé writer: gpt-6.2-sol (ChatGPT plan) · Career assistant: gpt-6-luna (ChatGPT plan) · AI settings");
  });

  it("keeps a message whose reply failed and retries it", async () => {
    const { adapter, state } = adapterWith(CLOUD);
    state.fail = true;
    const { id, section } = await open(adapter);
    await userEvent.type(await within(section).findByRole("textbox", { name: "Message" }), "Which projects help?{Enter}");
    expect(await within(section).findByRole("alert")).toHaveTextContent("Your message is saved");
    expect(within(section).getByText("Which projects help?")).toBeInTheDocument();
    await userEvent.click(within(section).getByRole("button", { name: "Try again" }));
    expect(await within(section).findByText(/Lead with your API work/)).toBeInTheDocument();
    expect(adapter.sendConversationMessage).toHaveBeenLastCalledWith(id, "openrouter:anthropic/claude-haiku-5.5", null);
  });

  it("gives the text back when the message wasn't saved", async () => {
    const { adapter } = adapterWith(CLOUD, {
      sendConversationMessage: async () => { throw new ApiError(422, "This month's AI budget is used up."); },
    });
    const { section } = await open(adapter);
    const box = await within(section).findByRole("textbox", { name: "Message" });
    await userEvent.type(box, "Hello{Enter}");
    expect(await within(section).findByRole("alert")).toHaveTextContent("budget is used up");
    expect(box).toHaveValue("Hello");
    expect(within(section).queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
  });
});

const learned = (id: string, status: LearnedItem["status"], text: string, reason: string | null = null,
  where = "Example Corp — Engineer"): LearnedItem =>
  ({ id, message_id: "u0", action: "add", status, auto: status === "accepted", payload: { text, nature: "experience", where },
     reason, created_at: "2026-12-10T10:00:00Z" });

describe("Résumé assistant", () => {
  it("shows what it learned under the message, with Undo, and asks before saving unclear facts", async () => {
    const { adapter } = adapterWith(CLOUD, {}, {
      messages: [msg("u0", "user", "I migrated 3 services to Kubernetes."), msg("a1", "assistant", "Great."),
                 msg("u2", "user", "I think I built a Kafka consumer.")],
      learned: [learned("l1", "accepted", "Migrated 3 services to Kubernetes"),
                { ...learned("l2", "pending", "Built a Kafka consumer", "You sounded unsure, so I didn't save it automatically."),
                  message_id: "u2" }],
    });
    const { id, section } = await open(adapter);
    expect(await within(section).findByText(/Saved to My Profile: Example Corp — Engineer: experience: “Migrated 3 services/)).toBeInTheDocument();
    await userEvent.click(within(section).getByRole("button", { name: "Undo" }));
    expect(adapter.updateLearnedGroup).toHaveBeenCalledWith(id, "u0", { action: "undo" });
    expect(within(section).getByText(/You sounded unsure/)).toBeInTheDocument();
    await userEvent.click(within(section).getByRole("button", { name: "Save" }));
    expect(adapter.updateLearnedGroup).toHaveBeenCalledWith(id, "u2", { action: "confirm", scope: "profile" });
  });

  it("summarizes a new project and its details in one line", async () => {
    const project: LearnedItem = { ...learned("p1", "accepted", ""), action: "project",
      payload: { name: "Java Test Automation Framework", new: true, fields: { technologies: ["Selenium WebDriver", "TestNG"] } } };
    const { adapter } = adapterWith(CLOUD, {}, {
      messages: [msg("u0", "user", "I built a Java Test Automation Framework.")],
      learned: [project, learned("l1", "accepted", "Implemented parallel test execution", null, "Java Test Automation Framework"),
                learned("l2", "accepted", "Implemented automated screenshot capture", null, "Java Test Automation Framework")],
    });
    const { section } = await open(adapter);
    expect(await within(section).findByText(
      /Saved to My Profile: Java Test Automation Framework: new project, 2 details, Selenium WebDriver, TestNG/)).toBeInTheDocument();
    expect(within(section).queryByText(/“Implemented parallel test execution”/)).not.toBeInTheDocument();
    await userEvent.click(within(section).getByRole("button", { name: "Details" }));
    expect(within(section).getByText(/“Implemented parallel test execution”/)).toBeInTheDocument();
  });

  it("keeps each detail with its own job, client or project (one message, several places)", async () => {
    const at = (id: string, text: string, where: string, technologies: string[]): LearnedItem =>
      ({ ...learned(id, "accepted", text, null, where), payload: { text, nature: "experience", where, technologies } });
    const { adapter } = adapterWith(CLOUD, {}, {
      messages: [msg("u0", "user", "Apex and an LWC component at AT&T; React and Vite on CareerOps.")],
      learned: [at("l1", "Developed a custom LWC component", "Example Consulting — Engineer · Client: AT&T", ["Lightning Web Components"]),
                at("l2", "Tested it in Chrome and Edge", "Example Consulting — Engineer · Client: AT&T", []),
                at("l3", "Built the frontend with React", "CareerOps", ["React"])],
    });
    const { section } = await open(adapter);
    const line = await within(section).findByText(/Saved to My Profile/);
    expect(line).toHaveTextContent(
      "Example Consulting — Engineer · Client: AT&T: 2 details, Lightning Web Components · CareerOps: experience: “Built the frontend with React”, React");
  });

  it("offers My Profile's jobs as well as projects, so a detail can always be saved", async () => {
    const need: LearnedItem = { ...learned("l1", "pending", "Used Vite for builds", "Which job or project is this part of?"),
      payload: { text: "Used Vite for builds", nature: "experience", needs_record: "experience", where: null } };
    const { adapter } = adapterWith(CLOUD, {}, {
      messages: [msg("u0", "user", "I used Vite for builds.")], learned: [need],
      projects: [{ id: "p1", name: "CareerOps" }], jobs: [{ id: "j1", name: "Example Consulting — Engineer" }],
    });
    const { id, section } = await open(adapter);
    const save = await within(section).findByRole("button", { name: "Save" });
    expect(save).toBeDisabled();
    await userEvent.selectOptions(within(section).getByRole("combobox", { name: "Where does this belong?" }), "Example Consulting — Engineer");
    await userEvent.click(save);
    expect(adapter.updateLearnedGroup).toHaveBeenCalledWith(id, "u0", { action: "confirm", scope: "profile", experience_id: "j1" });
  });

  it("keeps a detail for this résumé only without saving it to My Profile", async () => {
    const need: LearnedItem = { ...learned("l1", "pending", "Wrote test plans for QA", "You sounded unsure, so I didn't save it automatically.") };
    const { adapter } = adapterWith(CLOUD, {}, { messages: [msg("u0", "user", "I think I wrote test plans for QA.")], learned: [need] });
    const { id, section } = await open(adapter);
    await userEvent.click(await within(section).findByRole("button", { name: "Only for this résumé" }));
    expect(adapter.updateLearnedGroup).toHaveBeenCalledWith(id, "u0", { action: "confirm", scope: "application" });
  });

  it("asks once for the project of details that need one", async () => {
    const need = (id: string, text: string): LearnedItem =>
      ({ ...learned(id, "pending", text, "Which job or project is this part of?"),
         payload: { text, nature: "project", needs_record: "projects", where: null } });
    const { adapter } = adapterWith(CLOUD, {}, {
      messages: [msg("u0", "user", "I implemented parallel test execution and screenshot capture.")],
      learned: [need("l1", "Implemented parallel test execution"), need("l2", "Implemented screenshot capture")],
      projects: [{ id: "p1", name: "CareerOps" }],
    });
    const { id, section } = await open(adapter);
    const save = await within(section).findByRole("button", { name: "Save" });
    expect(within(section).getAllByRole("combobox", { name: "Where does this belong?" })).toHaveLength(1); // one choice for the message
    expect(save).toBeDisabled();
    await userEvent.selectOptions(within(section).getByRole("combobox", { name: "Where does this belong?" }), "New project…");
    await userEvent.type(within(section).getByRole("textbox", { name: "New project name" }), "Java Test Automation Framework");
    await userEvent.click(save);
    expect(adapter.updateLearnedGroup).toHaveBeenCalledWith(id, "u0", { action: "confirm", scope: "profile", new_project: "Java Test Automation Framework" });
  });

  it("an application with no résumé yet shows Generate résumé, never questions to answer first", async () => {
    // The server reports a row the removed consultation left waiting as ready_to_generate.
    const { adapter } = adapterWith(CLOUD, {
      startResumePreparation: async () => prep("queued"),
    }, { messages: [msg("a0", "assistant", "Before I write your résumé, a quick question")], preparation: prep("ready_to_generate") });
    const { id } = await open(adapter, "");
    const workspace = screen.getByRole("region", { name: "Résumé workspace" });
    await userEvent.click((await within(workspace).findAllByRole("button", { name: "Generate résumé" }))[0]);
    expect(adapter.startResumePreparation).toHaveBeenCalledWith(id, "generate");
    expect(within(workspace).queryByText(/Consulting|Skip and generate/)).toBeNull();
  });

  it("shows the current résumé with downloads, and its revision history in its own tab", async () => {
    const drafts = [
      { id: "d2", application_id: "x", kind: "resume", status: "ready" as const, model_id: "chatgpt:gpt-6.2-sol", created_at: "2026-12-10T11:00:00Z",
        updated_at: "2026-12-10T11:00:00Z", error_type: null, error: null, blocking_issues: 0, warnings: 0,
        revision_of: "d1", instruction: "Shorten the summary" },
      { id: "d1", application_id: "x", kind: "resume", status: "ready" as const, model_id: "m", created_at: "2026-12-10T10:00:00Z",
        updated_at: "2026-12-10T10:30:00Z", error_type: null, error: null, blocking_issues: 0, warnings: 0, version: 2 },
    ];
    URL.createObjectURL = vi.fn(() => "blob:preview");
    URL.revokeObjectURL = vi.fn();
    const { adapter } = adapterWith(CLOUD, {
      listDocumentDrafts: async () => drafts,
      previewDocumentDraft: async () => ({ blob: new Blob(["%PDF"]), pages: 1 }),
      restoreResumeRevision: async () => prep("ready", "d1"),
    }, { preparation: prep("ready", "d2") });
    const { id } = await open(adapter, "");
    const workspace = screen.getByRole("region", { name: "Résumé workspace" });
    expect(await within(workspace).findByRole("document", { name: "Résumé preview" })).toHaveAttribute("data-src", "blob:preview");
    expect(within(workspace).getByRole("button", { name: "Open PDF" })).toBeEnabled();
    expect(within(workspace).getByRole("region", { name: "Career assistant" })).toBeVisible(); // the conversation, open above it
    expect(within(workspace).getByRole("button", { name: "Download PDF" })).toBeInTheDocument();
    expect(within(workspace).getByText("✓ Fits on one page.")).toBeInTheDocument();
    expect(adapter.previewDocumentDraft).toHaveBeenCalledWith(id, "d2");
    expect(within(workspace).getByText(/^Current:/)).toHaveTextContent(
      `Revision 2 · revised with gpt-6.2-sol (ChatGPT plan) ${formatDateTime("2026-12-10T11:00:00Z")}`);
    await userEvent.click(within(workspace).getByRole("tab", { name: /Revision history/ }));
    expect(within(workspace).getByText("“Shorten the summary”")).toBeInTheDocument();
    expect(within(workspace).getByText(/Conversational revision/)).toBeInTheDocument();
    expect(within(workspace).getByText(/Initial generation/)).toBeInTheDocument();
    expect(within(workspace).getByText(`· edited manually ${formatDateTime("2026-12-10T10:30:00Z")}`, { exact: false })).toBeInTheDocument();
    const items = within(within(workspace).getByRole("tabpanel", { name: /Revision history/ })).getAllByRole("listitem");
    expect(items[0]).toHaveTextContent("Revision 2"); // newest first
    await userEvent.click(within(workspace).getByRole("button", { name: "Restore revision 1" }));
    expect(adapter.restoreResumeRevision).toHaveBeenCalledWith(id, "d1");
    await waitFor(() => expect(adapter.previewDocumentDraft).toHaveBeenCalledWith(id, "d1"));
  });
});

describe("Requested changes after a revision", () => {
  it("says which requested changes were confirmed and which to check", async () => {
    const verification = {
      checked_at: "2026-12-10T11:00:00Z", retried: true, unrelated_kept: { unchanged: 5, of: 5 },
      requests: [
        { action: "remove" as const, where: "TIAA", old: "SQL", new: "", status: "applied" as const },
        { action: "add" as const, where: "Java Test Automation Framework", old: "", new: "REST Assured", status: "not_applied" as const },
        { action: "edit" as const, where: "summary", old: "", new: "", status: "unverified" as const }],
    };
    const drafts = [{ id: "d2", application_id: "x", kind: "resume", status: "ready" as const, model_id: "m",
      created_at: "2026-12-10T11:00:00Z", updated_at: "2026-12-10T11:00:00Z", error_type: null, error: null,
      blocking_issues: 0, warnings: 0, revision_of: null, instruction: "Remove SQL from TIAA", verification }];
    URL.createObjectURL = vi.fn(() => "blob:preview");
    URL.revokeObjectURL = vi.fn();
    const { adapter } = adapterWith(CLOUD, {
      listDocumentDrafts: async () => drafts,
      previewDocumentDraft: async () => ({ blob: new Blob(["%PDF"]), pages: 1 }),
    }, { preparation: prep("ready", "d2") });
    await open(adapter, "");
    const workspace = screen.getByRole("region", { name: "Résumé workspace" });
    const preview = await within(workspace).findByRole("tabpanel", { name: /Résumé/ });
    expect(await within(preview).findByText(/Couldn't confirm this change/)).toBeInTheDocument();
    expect(within(preview).getByText("add REST Assured (Java Test Automation Framework)")).toBeInTheDocument();
    expect(within(preview).getByText(/Couldn't be verified automatically/)).toBeInTheDocument();
    expect(within(preview).getByText("1 requested change confirmed.")).toBeInTheDocument();
    const checks = within(preview).getByText("1 requested change confirmed.").closest(".change-checks")!;
    expect(checks).not.toHaveTextContent("✓"); // not presented as a success
  });

  it("lists unverified, unsupported and optional changes instead of counting them as done", () => {
    const v = (requests: VerifiedChange[]) => ({ checked_at: "", retried: false, unrelated_kept: null, requests });
    const { rerender } = render(<ChangeChecks verification={v([
      { action: "edit", where: "Example Robotics", old: "", new: "React", status: "unverified" },
      { action: "heading", where: "Example Contracting", old: "", new: "contract", status: "unsupported" },
      { action: "add", where: "Example Bank", old: "", new: "stakeholder collaboration", status: "not_applied", optional: true },
      { action: "remove", where: "", old: "SQL", new: "", status: "applied" }])} />);
    expect(screen.getByText(/Couldn't be verified automatically/).parentElement).toHaveTextContent("edit React (Example Robotics)");
    expect(screen.getByText(/Not supported by the current template/).parentElement).toHaveTextContent("heading contract (Example Contracting)");
    expect(screen.getByText("Optional, not included:").parentElement).toHaveTextContent("add stakeholder collaboration (Example Bank)");
    expect(screen.queryByText(/Couldn't confirm/)).not.toBeInTheDocument(); // the optional one isn't a failed change
    expect(screen.queryByText(/✓/)).not.toBeInTheDocument();
    rerender(<ChangeChecks verification={v([{ action: "remove", where: "", old: "SQL", new: "", status: "applied" }])} />);
    expect(screen.getByText("✓ 1 requested change confirmed.")).toBeInTheDocument();
  });

  it("after a failed change, says the résumé is unchanged and the requests are kept", async () => {
    URL.createObjectURL = vi.fn(() => "blob:preview");
    URL.revokeObjectURL = vi.fn();
    const failed = { ...prep("failed", "d2"), task: "revise" as const, error: "The model's answer was cut off.", pending_requests: 2 };
    const { adapter } = adapterWith(CLOUD, {
      previewDocumentDraft: async () => ({ blob: new Blob(["%PDF"]), pages: 1 }),
    }, { preparation: failed });
    await open(adapter, "");
    const workspace = screen.getByRole("region", { name: "Résumé workspace" });
    const alert = await within(workspace).findByRole("alert");
    expect(alert).toHaveTextContent("Your current résumé is unchanged.");
    expect(alert).toHaveTextContent("Your 2 requests are kept: Retry applies them.");
  });
});

describe("Consultation, pending changes and the one-page check", () => {
  const pdf = (pages: number) => async () => ({ blob: new Blob(["%PDF"]), pages });
  beforeEach(() => {
    URL.createObjectURL = vi.fn(() => "blob:preview");
    URL.revokeObjectURL = vi.fn();
  });

  it("offers Generate résumé once the consultation has what it needs", async () => {
    const { adapter } = adapterWith(CLOUD, { startResumePreparation: async () => prep("queued") },
      { preparation: prep("ready_to_generate") });
    const { id } = await open(adapter, "");
    const workspace = screen.getByRole("region", { name: "Résumé workspace" });
    expect(await within(workspace).findAllByText(/Ready to generate/)).not.toHaveLength(0);
    await userEvent.click(within(workspace).getAllByRole("button", { name: "Generate résumé" })[0]);
    expect(adapter.startResumePreparation).toHaveBeenCalledWith(id, "generate");
  });

  it("lists pending changes, removes one and applies the rest together", async () => {
    const pending = { ...prep("ready", "d1"), pending_requests: 2, requests: [
      { id: "r1", instruction: "Shorten the summary", at: null }, { id: "r2", instruction: "Mention flows", at: null }] };
    const { adapter } = adapterWith(CLOUD, {
      previewDocumentDraft: pdf(1),
      removeResumeRequest: async () => ({ ...pending, pending_requests: 1, requests: [pending.requests[1]] }),
      startResumePreparation: async () => ({ ...pending, status: "queued", task: "revise" }),
    }, { preparation: pending });
    const { id } = await open(adapter, "");
    const box = await screen.findByRole("region", { name: "Pending changes" });
    expect(within(box).getByText(/Shorten the summary/)).toBeInTheDocument();
    expect(screen.getAllByText("Pending changes (2)").length).toBeGreaterThan(0);
    await userEvent.click(within(box).getByRole("button", { name: "Remove change 1" }));
    expect(adapter.removeResumeRequest).toHaveBeenCalledWith(id, "r1");
    await waitFor(() => expect(within(box).queryByText(/Shorten the summary/)).not.toBeInTheDocument());
    await userEvent.click(within(box).getByRole("button", { name: "Generate updated résumé" }));
    expect(adapter.startResumePreparation).toHaveBeenCalledWith(id, "generate");
  });

  it("offers Generate new résumé beside the downloads: one fresh request, disabled while it starts and runs", async () => {
    let release: (p: ResumePreparation) => void = () => {};
    const { adapter } = adapterWith(CLOUD, {
      previewDocumentDraft: pdf(1),
      startResumePreparation: vi.fn(() => new Promise<ResumePreparation>((r) => { release = r; })),
    }, { preparation: { ...prep("ready", "d1"), pending_requests: 1 } });
    const { id } = await open(adapter, "");
    const workspace = screen.getByRole("region", { name: "Résumé workspace" });
    const button = await within(workspace).findByRole("button", { name: "Generate new résumé" });
    expect(button).toBeEnabled();
    expect(button).toHaveAttribute("title", expect.stringContaining("including your pending change"));
    expect(within(workspace).getByRole("button", { name: "Download PDF" }).parentElement).toBe(button.parentElement);
    await userEvent.click(button);
    expect(adapter.startResumePreparation).toHaveBeenCalledWith(id, "fresh");
    const starting = within(workspace).getByRole("button", { name: "Starting…" });
    expect(starting).toBeDisabled();
    await userEvent.click(starting); // a second click while the first is in flight does nothing
    release({ ...prep("queued", "d1"), task: "generate" });
    const again = await within(workspace).findByRole("button", { name: "Generate new résumé" });
    expect(again).toBeDisabled(); // queued: disabled until the work ends
    expect(adapter.startResumePreparation).toHaveBeenCalledTimes(1);
    expect(confirm).not.toHaveBeenCalled(); // no confirmation popup
    expect(within(workspace).getByText("Download PDF").closest("button")).toBeEnabled(); // the current résumé stays
  });

  it("disables Generate new résumé while preparing and hides it without a résumé", async () => {
    const { adapter } = adapterWith(CLOUD, { previewDocumentDraft: pdf(1) }, { preparation: prep("preparing", "d1") });
    await open(adapter, "");
    const workspace = screen.getByRole("region", { name: "Résumé workspace" });
    expect(await within(workspace).findByRole("button", { name: "Generate new résumé" })).toBeDisabled();
    cleanup();
    const { adapter: empty } = adapterWith(CLOUD, {}, { preparation: prep("not_started") });
    await open(empty, "");
    expect(await screen.findByRole("button", { name: "Prepare résumé" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Generate new résumé" })).not.toBeInTheDocument();
  });

  it("says when the résumé doesn't fit one page", async () => {
    const { adapter } = adapterWith(CLOUD, { previewDocumentDraft: pdf(2) }, { preparation: prep("ready", "d1") });
    await open(adapter, "");
    const workspace = screen.getByRole("region", { name: "Résumé workspace" });
    expect(await within(workspace).findByText(/Formatting issue: 2 pages, so the one-page check failed/)).toBeInTheDocument();
    expect(within(workspace).getAllByText("Formatting issue").length).toBeGreaterThan(0);
  });

  it("reports a partly applied change for checking", () => {
    render(<ChangeChecks verification={{ checked_at: "", retried: false, unrelated_kept: null, requests: [
      { action: "add", where: "AT&T", old: "", new: "Test plans and collaboration with testers", status: "partial" }] }} />);
    expect(screen.getByText(/add Test plans and collaboration with testers \(AT&T\) \(partly found\)/)).toBeInTheDocument();
  });
});

describe("Applications: résumé preparation", () => {
  it("prepares a résumé per application and shows its status", async () => {
    const started: string[] = [];
    const adapter = spiedAdapter({
      getGenerationStatus: async () => CLOUD,
      listResumePreparations: async () => [],
      startResumePreparation: async (id) => { started.push(id); return { ...prep("queued"), application_id: id }; },
    });
    renderAt("/applications", adapter);
    const card = await screen.findByRole("region", { name: "Preparing" });
    const buttons = await within(card).findAllByRole("button", { name: /^Prepare résumé/ });
    await userEvent.click(buttons[0]);
    expect(await within(card).findByText("Queued…")).toBeInTheDocument();
    expect(started).toHaveLength(1);
    expect(confirm).not.toHaveBeenCalled(); // no cloud confirmation
  });

  it("links to the workspace when a résumé is waiting to be generated or is ready", async () => {
    const adapter = spiedAdapter({ getGenerationStatus: async () => CLOUD });
    const apps = await adapter.listApplications({ status: "preparing" }, 50, 0);
    adapter.listResumePreparations = vi.fn(async () => [
      { ...prep("ready_to_generate"), application_id: apps[0].id },
      ...(apps[1] ? [{ ...prep("ready", "d1"), application_id: apps[1].id }] : []),
    ]);
    renderAt("/applications", adapter);
    const card = await screen.findByRole("region", { name: "Preparing" });
    const attention = await within(card).findByRole("link", { name: /Ready to generate/ });
    expect(attention).toHaveAttribute("href", `/applications/drafts/${apps[0].id}#workspace`);
    if (apps[1]) expect(within(card).getByRole("link", { name: /Résumé ready/ })).toBeInTheDocument();
  });
});

describe("Conversation timestamps", () => {
  it("shows a local 12-hour time on every message and day separators across days", async () => {
    const { adapter } = adapterWith(CLOUD, {}, {
      messages: [{ ...msg("u0", "user", "First day"), created_at: "2026-12-08T15:00:00Z" },
                 { ...msg("a1", "assistant", "Second day"), created_at: "2026-12-10T15:05:00Z" }],
    });
    const { section } = await open(adapter);
    await within(section).findByText("First day");
    expect(within(section).getByText(`· ${formatTime("2026-12-08T15:00:00Z")}`)).toBeInTheDocument();
    expect(formatTime("2026-12-08T15:00:00Z")).toMatch(/(AM|PM)/i);
    expect(within(section).getAllByRole("separator")).toHaveLength(2);
  });

  it("shows no separator when everything is on one day", async () => {
    const { adapter } = adapterWith(CLOUD, {}, { messages: [msg("u0", "user", "Hi"), msg("a1", "assistant", "Hello")] });
    const { section } = await open(adapter);
    await within(section).findByText("Hello");
    expect(within(section).queryAllByRole("separator")).toHaveLength(0);
  });
});

describe("Cloud AI actions never ask for confirmation", () => {
  // `confirm` answers No here: any remaining prompt would block the action and fail the test.
  beforeEach(() => { confirm.mockReturnValue(false); });

  it("Prepare all queues every application without a prompt or a remembered consent", async () => {
    const started: string[] = [];
    const adapter = spiedAdapter({
      getGenerationStatus: async () => CLOUD,
      listResumePreparations: async () => [],
      startResumePreparation: async (id) => { started.push(id); return { ...prep("queued"), application_id: id }; },
    });
    const [existing] = await adapter.listApplications({ status: "preparing" }, 50, 0);
    const job = (await adapter.listJobs(50, 0)).find((j) => j.id !== existing.job_id)!;
    await adapter.startApplicationDraft(job.id); // two applications in preparation: Prepare all is offered
    const drafts = await adapter.listApplications({ status: "preparing" }, 50, 0);
    expect(drafts.length).toBeGreaterThan(1);
    renderAt("/applications", adapter);
    await userEvent.click(await screen.findByRole("button", { name: /Prepare all résumés/ }));
    await waitFor(() => expect(started).toHaveLength(drafts.length));
    expect(confirm).not.toHaveBeenCalled();
    expect(sessionStorage.length).toBe(0);
  });

  it.each([
    ["Retry", prep("failed", "d1"), "generate"],
    ["Generate résumé", prep("ready_to_generate"), "generate"],
  ] as const)("%s in the workspace starts the work directly", async (label, state, task) => {
    const { adapter } = adapterWith(CLOUD, {
      listDocumentDrafts: async () => [],
      startResumePreparation: vi.fn(async () => prep("queued")),
    }, { preparation: state });
    const { id } = await open(adapter, "");
    const workspace = screen.getByRole("region", { name: "Résumé workspace" });
    const buttons = await within(workspace).findAllByRole("button", { name: label });
    await userEvent.click(buttons[0]);
    await waitFor(() => expect(adapter.startResumePreparation).toHaveBeenCalledWith(id, task));
    expect(confirm).not.toHaveBeenCalled();
  });

  it("revisiting the workspace and chatting again never brings a prompt back", async () => {
    const { adapter } = adapterWith(CLOUD);
    for (const text of ["First visit", "Second visit"]) {
      const view = await open(adapter);
      const box = await within(view.section).findByRole("textbox", { name: "Message" });
      await userEvent.type(box, `${text}{Enter}`);
      await waitFor(() => expect(adapter.sendConversationMessage).toHaveBeenLastCalledWith(view.id, CLOUD.default_model, text));
      cleanup();
    }
    expect(confirm).not.toHaveBeenCalled();
    expect(sessionStorage.length).toBe(0);
  });
});
