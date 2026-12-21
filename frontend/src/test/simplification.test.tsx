// Frontend simplification: navigation, the one résumé workspace, Delete draft, Discovery's default view, and My
// Profile's professional knowledge (statements, history, decisions waiting across applications). Fictional data only.
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { liveAdapter } from "../api/live";
import type { DataAdapter, LearnedItem, PendingKnowledge, ProfileStatement } from "../types";
import { renderAt, spiedAdapter } from "./render";

afterEach(() => vi.unstubAllGlobals());
const nav = () => within(screen.getByRole("navigation", { name: "Main" }));

describe("navigation", () => {
  it("groups the pages by job search and career resources, without AI matching or the company directory", async () => {
    renderAt("/", spiedAdapter());
    const search = await screen.findByRole("group", { name: "Job Search" });
    expect(within(search).getAllByRole("link").map((l) => l.textContent)).toEqual(["Dashboard", "Discover jobs", "Saved jobs", "Applications"]);
    expect(within(screen.getByRole("group", { name: "Career Resources" })).getAllByRole("link").map((l) => l.textContent))
      .toEqual(["Documents", "My profile", "AI settings", "Gmail"]);
    expect(nav().queryByRole("link", { name: /AI matching|Company directory/ })).not.toBeInTheDocument();
    expect(nav().getByRole("link", { name: "Dashboard" })).toHaveAttribute("aria-current", "page");
  });

  it("keeps old routes and deep links working", async () => {
    renderAt("/matching", spiedAdapter());
    expect(await screen.findByRole("heading", { name: "AI matching" })).toBeInTheDocument();
    renderAt("/companies", spiedAdapter());
    expect(await screen.findByRole("heading", { name: "Manage sources" })).toBeInTheDocument();
  });
});

describe("Discover jobs default view", () => {
  it("asks for jobs matching your preferences or undecided, and All jobs shows every result", async () => {
    const adapter = spiedAdapter();
    renderAt("/discovery", adapter);
    await screen.findByRole("heading", { name: "Backend Developer (Python)", level: 3 });
    expect(adapter.listDiscoveredJobs).toHaveBeenLastCalledWith(expect.objectContaining({ filter_result: ["match", "unknown"] }), 21, 0);
    expect(screen.getByRole("button", { name: /My preferences/ })).toHaveAttribute("aria-pressed", "true");
    await userEvent.click(screen.getByRole("button", { name: /All jobs/ }));
    await waitFor(() => expect(adapter.listDiscoveredJobs).toHaveBeenLastCalledWith(expect.objectContaining({ filter_result: [] }), 21, 0));
    expect(new URLSearchParams(window.location.search).get("filter_result")).toBe("all");
    expect(await screen.findByRole("heading", { name: "Sales Engineer", level: 3 })).toBeInTheDocument();
  });

  it("respects a saved link's preference filter, including an older single value", async () => {
    const adapter = spiedAdapter();
    renderAt("/discovery?filter_result=rejected", adapter);
    await screen.findByRole("heading", { name: "Sales Engineer", level: 3 });
    expect(adapter.listDiscoveredJobs).toHaveBeenLastCalledWith(expect.objectContaining({ filter_result: ["rejected"] }), 21, 0);
  });

  it("sends the preference results as repeated parameters", async () => {
    const fetch = vi.fn(async () => new Response("[]", { status: 200 }));
    vi.stubGlobal("fetch", fetch);
    await liveAdapter.listDiscoveredJobs({ filter_result: ["match", "unknown"] }, 21, 0);
    expect(fetch).toHaveBeenLastCalledWith("/api/discovery/jobs?filter_result=match&filter_result=unknown&limit=21&offset=0", expect.anything());
  });
});

describe("résumé workspace", () => {
  async function openWorkspace(adapter: DataAdapter) {
    const [app] = await adapter.listApplications({ status: "preparing" }, 50, 0);
    renderAt(`/applications/drafts/${app.id}`, adapter);
    await screen.findByRole("tablist", { name: "Workspace sections" });
    return app.id;
  }

  it("has four tabs with arrow-key navigation, the conversation in the Résumé tab, and switching tabs never starts AI work", async () => {
    const adapter = spiedAdapter();
    await openWorkspace(adapter);
    const tabs = screen.getAllByRole("tab").map((t) => t.textContent);
    expect(tabs).toEqual(["Résumé", "Edit résumé", "Revision history", "Cover letter"]);
    const first = screen.getByRole("tab", { name: "Résumé" });
    expect(first).toHaveAttribute("aria-selected", "true");
    expect(within(screen.getByRole("tabpanel", { name: "Résumé" })).getByRole("region", { name: "Career assistant" })).toBeVisible();
    const actions = within(screen.getByRole("group", { name: "Application actions" }));
    expect(actions.getByRole("button", { name: /Mark as applied/ })).toBeInTheDocument();
    expect(actions.queryByRole("button", { name: /Download/ })).not.toBeInTheDocument(); // downloads live with the résumé
    first.focus();
    await userEvent.keyboard("{ArrowRight}");
    expect(screen.getByRole("tab", { name: "Edit résumé" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("tab", { name: "Edit résumé" })).toHaveFocus();
    expect(window.location.search).toBe("?tab=edit");
    await userEvent.click(screen.getByRole("tab", { name: /Revision history/ }));
    expect(screen.getByRole("tabpanel", { name: /Revision history/ })).toBeVisible();
    await userEvent.click(screen.getByRole("tab", { name: "Cover letter" }));
    expect(screen.getByRole("tabpanel", { name: "Cover letter" })).toBeVisible();
    for (const call of [adapter.createDocumentDraft, adapter.startResumePreparation, adapter.sendConversationMessage,
      adapter.writeCoverLetter]) {
      expect(call).not.toHaveBeenCalled();
    }
  });
});

describe("Delete draft", () => {
  it("explains what goes and what stays, keeps documents by default, and returns the job to Saved jobs", async () => {
    const adapter = spiedAdapter({
      getApplicationDocuments: async (id) => ({ ...(await spiedAdapter().getApplicationDocuments(id)),
        own_documents: [{ id: "doc-1" }] as never }),
      deleteApplication: vi.fn(async () => undefined),
    });
    const [app] = await adapter.listApplications({ status: "preparing" }, 50, 0);
    renderAt(`/applications/drafts/${app.id}`, adapter);
    await userEvent.click(await screen.findByRole("button", { name: /^Delete draft for/ }));
    const dialog = screen.getByRole("dialog", { name: /Delete the draft for/ });
    expect(dialog).toHaveTextContent(/Deleted:.*résumé revisions.*conversation.*pending résumé changes.*only for this résumé/);
    expect(dialog).toHaveTextContent(/Kept:.*the job \(it stays in Saved jobs.*everything already saved to My Profile/);
    expect(await within(dialog).findByRole("radio", { name: /Keep it in Documents/ })).toBeChecked();
    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(adapter.deleteApplication).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: /^Delete draft for/ }));
    const again = screen.getByRole("dialog", { name: /Delete the draft for/ });
    await waitFor(() => expect(within(again).getByRole("button", { name: "Delete draft" })).toBeEnabled());
    await userEvent.click(within(again).getByRole("button", { name: "Delete draft" }));
    expect(adapter.deleteApplication).toHaveBeenCalledWith(app.id, "keep");
    expect(await screen.findByText(/The job is back in Saved jobs/)).toBeInTheDocument();
    expect(window.location.pathname).toBe("/jobs");
  });

  it("deletes a demo draft and the job is not started again", async () => {
    const adapter = spiedAdapter();
    renderAt("/applications", adapter);
    const preparing = await screen.findByRole("region", { name: "Preparing" });
    await userEvent.click(within(preparing).getByRole("button", { name: /^Delete draft for Junior Developer/ }));
    const dialog = screen.getByRole("dialog");
    await waitFor(() => expect(within(dialog).getByRole("button", { name: "Delete draft" })).toBeEnabled());
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete draft" }));
    await waitFor(() => expect(screen.queryByText("Quarry Lane Studio")).not.toBeInTheDocument());
    expect(adapter.deleteApplication).toHaveBeenCalledWith(expect.any(String), undefined); // no documents to decide about
    expect((await adapter.listJobs(50, 0)).some((j) => j.company === "Quarry Lane Studio")).toBe(true); // the job stays saved
  });

  it("sends the documents choice to the API", async () => {
    const fetch = vi.fn(async () => new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetch);
    await liveAdapter.deleteApplication("a 1", "delete");
    expect(fetch).toHaveBeenLastCalledWith("/api/applications/a%201?documents=delete", expect.objectContaining({ method: "DELETE" }));
  });
});

const AT = "2026-12-01T10:00:00Z";
function statement(over: Partial<ProfileStatement>): ProfileStatement {
  return { id: "s1", owner: { source: "experience", record_id: "", name: "Fictional Analytics Co." }, context: null,
    kind: "accomplishment", text: "Moved nightly batch jobs to a task queue", technologies: [], skills: [], status: "active",
    supersedes_id: null, source: "profile", source_detail: {}, created_at: AT, updated_at: AT, ...over };
}

describe("My Profile professional knowledge", () => {
  it("shows a job's statements grouped by client, with their source, and corrects one keeping its history", async () => {
    const base = spiedAdapter();
    const job = (await base.getApplicantProfile()).experience[0];
    let list: ProfileStatement[] = [
      statement({ id: "s1", owner: { source: "experience", record_id: job.id, name: job.employer }, context: { id: "c1", name: "Client: Harbor Bank" },
        source: "conversation" }),
      statement({ id: "s2", owner: { source: "experience", record_id: job.id, name: job.employer }, text: "Wrote billing export tests",
        source: "resume_import" }),
    ];
    const adapter = spiedAdapter({
      listStatements: async () => list,
      correctStatement: async (id, text) => {
        const old = list.find((s) => s.id === id)!;
        list = [...list.map((s) => (s.id === id ? { ...s, status: "superseded" as const } : s)),
          { ...old, id: "s3", text, supersedes_id: id, source: "profile", source_detail: { via: "my_profile" } }];
        return list;
      },
      retractStatement: async (id) => (list = list.map((s) => (s.id === id ? { ...s, status: "retracted" as const } : s))),
      restoreStatement: async (id) => (list = list.map((s) => (s.id === id ? { ...s, status: "active" as const } : s))),
    });
    renderAt("/profile", adapter);
    const experience = await screen.findByRole("region", { name: "Professional experience" });
    await userEvent.click(await within(experience).findByText(/Accomplishments and details \(2\)/));
    expect(within(experience).getByRole("heading", { name: "Client: Harbor Bank" })).toBeInTheDocument();
    expect(within(experience).getByText(/Learned in a conversation/)).toBeInTheDocument();
    expect(within(experience).getByText(/Imported from your résumé/)).toBeInTheDocument();

    await userEvent.click(within(experience).getByRole("button", { name: "Edit: Moved nightly batch jobs to a task queue" }));
    const box = within(experience).getByRole("textbox", { name: "Corrected wording" });
    await userEvent.clear(box);
    await userEvent.type(box, "Moved nightly batch jobs to a Celery task queue");
    await userEvent.click(within(experience).getByRole("button", { name: "Save correction" }));
    expect(adapter.correctStatement).toHaveBeenCalledWith("s1", "Moved nightly batch jobs to a Celery task queue");
    expect(await within(experience).findByText("Moved nightly batch jobs to a Celery task queue")).toBeInTheDocument();
    expect(within(experience).getByText(/Corrected in My Profile/)).toBeInTheDocument();
    await userEvent.click(within(experience).getByText(/History \(1 earlier wording\)/));
    expect(within(experience).getByText("“Moved nightly batch jobs to a task queue”")).toBeInTheDocument();

    vi.spyOn(window, "confirm").mockReturnValueOnce(true);
    await userEvent.click(within(experience).getByRole("button", { name: "Remove: Wrote billing export tests" }));
    expect(window.confirm).toHaveBeenCalledWith(expect.stringContaining("can be restored"));
    await userEvent.click(await within(experience).findByText("Removed (1)"));
    await userEvent.click(within(experience).getByRole("button", { name: "Restore: Wrote billing export tests" }));
    expect(adapter.restoreStatement).toHaveBeenCalledWith("s2");
    expect(adapter.deleteProfileRecord).not.toHaveBeenCalled(); // never a permanent deletion
  });

  it("lists learned details waiting for a decision across applications and resolves them with the same actions", async () => {
    const pendingItem: LearnedItem = { id: "p1", message_id: "m1", action: "add", status: "pending", auto: false,
      payload: { text: "Led a migration of nightly reports", nature: "experience", where: "Fictional Analytics Co. — Software Engineer" },
      reason: "uncertain", created_at: AT };
    let pending: PendingKnowledge = { groups: [{ application_id: "app-1", company: "Kestrel Data Co.", title: "Python Developer",
      application_status: "preparing", message_id: "m1", message: "I think I led the report migration", created_at: AT,
      learned: [pendingItem] }], projects: [], jobs: [{ id: "j1", name: "Fictional Analytics Co. — Software Engineer" }] };
    const adapter = spiedAdapter({
      getPendingKnowledge: async () => pending,
      updateLearnedGroup: vi.fn(async () => { pending = { ...pending, groups: [] }; return {} as never; }),
    });
    renderAt("/profile", adapter);
    const box = await screen.findByRole("region", { name: "Waiting for your decision" });
    expect(within(box).getByRole("link", { name: "Kestrel Data Co. — Python Developer" }))
      .toHaveAttribute("href", "/applications/drafts/app-1?tab=assistant#workspace");
    expect(within(box).getAllByText(/Led a migration of nightly reports/)[0]).toBeInTheDocument();
    await userEvent.click(within(box).getByRole("button", { name: "Not now" }));
    expect(adapter.updateLearnedGroup).toHaveBeenCalledWith("app-1", "m1", { action: "dismiss" });
    await waitFor(() => expect(screen.queryByRole("region", { name: "Waiting for your decision" })).not.toBeInTheDocument());
  });

  it("shows skills as compact chips by category, with the full controls behind Edit", async () => {
    renderAt("/profile", spiedAdapter());
    const skills = await screen.findByRole("region", { name: "Technical skills" });
    expect(within(skills).getByRole("heading", { name: "Databases" })).toBeInTheDocument();
    expect(within(skills).getByText("PostgreSQL", { selector: ".chips li" })).toBeInTheDocument();
    expect(within(skills).queryByRole("button", { name: /^Remove/ })).not.toBeInTheDocument();
    await userEvent.click(within(skills).getByRole("button", { name: "Edit technical skills" }));
    expect(within(skills).getByRole("button", { name: "Remove PostgreSQL" })).toBeInTheDocument();
    await userEvent.click(within(skills).getByRole("button", { name: "Done" }));
    expect(within(skills).queryByRole("button", { name: /^Remove/ })).not.toBeInTheDocument();
  });

  it("says plainly what may be sent to an AI provider", async () => {
    renderAt("/profile", spiedAdapter());
    expect(await screen.findByText(/relevant parts of\s+this profile are sent to the AI provider configured for that task/)).toBeInTheDocument();
    expect(screen.queryByText(/nothing is sent anywhere/)).not.toBeInTheDocument();
  });

  it("calls the statement and pending-knowledge endpoints", async () => {
    const fetch = vi.fn(async () => new Response("[]", { status: 200 }));
    vi.stubGlobal("fetch", fetch);
    await liveAdapter.listStatements(true);
    expect(fetch).toHaveBeenLastCalledWith("/api/applicant-profile/statements?history=true", expect.anything());
    await liveAdapter.correctStatement("s 1", "New wording");
    const [url, init] = (fetch.mock.calls as unknown as [string, RequestInit][]).at(-1)!;
    expect(url).toBe("/api/applicant-profile/statements/s%201/correct");
    expect(JSON.parse(init.body as string)).toEqual({ text: "New wording" });
    expect(init.headers).toMatchObject({ "X-CareerOps-Request": "1" });
    await liveAdapter.retractStatement("s1");
    expect(fetch).toHaveBeenLastCalledWith("/api/applicant-profile/statements/s1/retract", expect.objectContaining({ method: "POST" }));
    await liveAdapter.restoreStatement("s1");
    expect(fetch).toHaveBeenLastCalledWith("/api/applicant-profile/statements/s1/restore", expect.objectContaining({ method: "POST" }));
    await liveAdapter.getPendingKnowledge();
    expect(fetch).toHaveBeenLastCalledWith("/api/learned/pending", expect.anything());
  });
});
