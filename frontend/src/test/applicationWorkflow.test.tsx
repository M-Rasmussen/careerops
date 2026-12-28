import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { liveAdapter } from "../api/live";
import { createDemoAdapter } from "../demo/adapter";
import { employerLink } from "../pages/ApplicationPreparationPage";
import type { ApplicationPreparation, DataAdapter, DiscoveredJobDetail } from "../types";
import { renderAt, spiedAdapter } from "./render";

const row = (company: string) => screen.getByText(company, { selector: "strong" }).closest("tr")!;

async function savedJobId(adapter: DataAdapter, title: string): Promise<string> {
  return (await adapter.listJobs(50, 0)).find((j) => j.title === title)!.id;
}

/** Saves the fictional "Backend Developer (Python)" Lever lead (it has an apply URL) and starts its draft. */
async function atsDraft(adapter: DataAdapter): Promise<string> {
  const [lead] = await adapter.listDiscoveredJobs({ q: "Backend Developer (Python)" } as never, 1, 0);
  const saved = await adapter.saveDiscoveredJob(lead.id);
  return (await adapter.startApplicationDraft(saved.saved_job_id!)).application.id;
}

afterEach(() => vi.unstubAllGlobals());

describe("Saved Jobs application actions", () => {
  it("starts an application, shows progress, and opens the preparation page", async () => {
    let finish!: () => void;
    const gate = new Promise<void>((r) => (finish = r));
    const base = createDemoAdapter();
    const adapter = spiedAdapter({
      startApplicationDraft: async (id) => { await gate; return base.startApplicationDraft(id); },
      getApplicationPreparation: (id) => base.getApplicationPreparation(id),
    });
    renderAt("/jobs", adapter);
    await screen.findByText("Kestrel Data Co.", { selector: "strong" });
    const start = within(row("Kestrel Data Co.")).getByRole("button", { name: /Prepare application for Python Developer/ });
    await userEvent.click(start);
    expect(start).toHaveTextContent("Starting…");
    expect(start).toBeDisabled();
    await userEvent.click(start); // repeated clicks don't send another request
    expect(adapter.startApplicationDraft).toHaveBeenCalledTimes(1);
    finish();

    expect(await screen.findByRole("heading", { name: "Python Developer" })).toBeInTheDocument();
    expect(window.location.pathname).toMatch(/^\/applications\/drafts\/[\w-]+$/);
    expect(screen.getByText("Preparing", { selector: ".badge" })).toBeInTheDocument();
    expect(screen.getByText(/started /)).toBeInTheDocument();
    expect(adapter.createApplication).not.toHaveBeenCalled();
  });

  it("shows Continue application for an existing draft, without creating another", async () => {
    const adapter = spiedAdapter();
    renderAt("/jobs?show=preparing", adapter);
    await screen.findByText("Quarry Lane Studio", { selector: "strong" });
    const r = row("Quarry Lane Studio");
    expect(within(r).queryByText("Preparing", { selector: ".badge" })).not.toBeInTheDocument(); // the view says so already
    expect(within(r).queryByRole("button", { name: /Prepare application/ })).not.toBeInTheDocument();
    await userEvent.click(within(r).getByRole("link", { name: /Continue application for Junior Developer/ }));
    expect(await screen.findByRole("heading", { name: "Junior Developer" })).toBeInTheDocument();
    expect(adapter.startApplicationDraft).not.toHaveBeenCalled();
    // No posting link was ever saved for this fictional job: an honest unavailable state.
    expect(screen.getByText(/No employer application or posting link for this job/)).toBeInTheDocument();
    expect(screen.getByText("No job description was saved for this job.")).toBeInTheDocument();
  });

  it("shows submitted applications as such, with no way to start another draft", async () => {
    renderAt("/jobs?show=submitted", spiedAdapter());
    await screen.findByText("Lumen Harbor Labs", { selector: "strong" });
    const r = row("Lumen Harbor Labs");
    expect(within(r).getByText("Interviewing", { selector: ".badge" })).toBeInTheDocument();
    expect(within(r).getByRole("link", { name: /View application/ })).toHaveAttribute("href", expect.stringMatching(/^\/applications\/(?!drafts)[^/]+$/));
    expect(within(r).queryByRole("button", { name: /Prepare application|Mark as applied/ })).not.toBeInTheDocument();
  });

  it("reports a failed start and lets the user try again", async () => {
    const adapter = spiedAdapter({ startApplicationDraft: async () => { throw new Error("Cannot reach the CareerOps API."); } });
    renderAt("/jobs", adapter);
    await screen.findByText("Kestrel Data Co.", { selector: "strong" });
    await userEvent.click(within(row("Kestrel Data Co.")).getByRole("button", { name: /Prepare application/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/Couldn't start the application for “Python Developer”: Cannot reach/);
    await waitFor(() => expect(within(row("Kestrel Data Co.")).getByRole("button", { name: /Prepare application/ })).toBeEnabled());
    expect(window.location.pathname).toBe("/jobs");
  });

  it("removing a job with a draft keeps the draft", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const adapter = spiedAdapter();
    renderAt("/jobs?show=preparing", adapter);
    await screen.findByText("Quarry Lane Studio", { selector: "strong" });
    await userEvent.click(within(row("Quarry Lane Studio")).getByRole("button", { name: /^Remove .* from saved jobs$/ }));
    expect(window.confirm).toHaveBeenCalledWith(expect.stringContaining("Your application draft is kept"));
    await waitFor(() => expect(screen.queryByText("Quarry Lane Studio", { selector: "strong" })).not.toBeInTheDocument());
    const drafts = await adapter.listApplications({ status: "preparing" }, 50, 0);
    expect(drafts.map((d) => d.job.company)).toEqual(["Quarry Lane Studio"]);
  });
});

describe("Application preparation page", () => {
  it("shows the job information and the ATS apply link, and survives a reload", async () => {
    const first = createDemoAdapter();
    const id = await atsDraft(first);
    // A fresh adapter reads the persisted state, as after a browser refresh or a later visit.
    renderAt(`/applications/drafts/${id}`, spiedAdapter());
    expect(await screen.findByRole("heading", { name: "Backend Developer (Python)" })).toBeInTheDocument();
    expect(screen.getByText("Kestrel Data Co.")).toBeInTheDocument();
    const facts = screen.getByText("Job details").closest("details")!;
    expect(facts).not.toHaveAttribute("open"); // the description is one click away
    const detail = await first.getApplicationPreparation(id);
    expect(within(facts).getByText(detail.posting!.employment_type ?? "Not stated", { selector: "dd" })).toBeInTheDocument();
    expect(within(facts).getByRole("heading", { name: "Job description", hidden: true })).toBeInTheDocument();
    const apply = within(screen.getByRole("group", { name: "Application actions" })).getByRole("link", { name: /Open employer application/ });
    expect(apply).toHaveAttribute("href", detail.posting!.application_url);
    expect(apply).toHaveAttribute("target", "_blank");
    expect(apply).toHaveAttribute("rel", "noopener noreferrer");
    expect(screen.queryByRole("region", { name: "Applicant profile" })).not.toBeInTheDocument(); // My Profile is the source
    expect(screen.queryByRole("button", { name: /Generate/ })).not.toBeInTheDocument(); // one generation path: Prepare résumé
    await userEvent.click(screen.getByText("Application documents", { exact: false, selector: "summary" }));
    const docs = await screen.findByRole("region", { name: "Application documents" });
    expect(await within(docs).findByText("No resume selected.")).toBeInTheDocument(); // nothing is chosen automatically
    expect(within(docs).getByText("No cover letter selected.")).toBeInTheDocument();
    await userEvent.click(apply);
    expect((await first.getApplicationPreparation(id)).status).toBe("preparing"); // opening the link changes nothing
    expect(screen.getByRole("link", { name: /← Applications/ })).toHaveAttribute("href", "/applications");
  });

  it("shows a useful error with retry when the draft can't be loaded", async () => {
    renderAt("/applications/drafts/missing", spiedAdapter());
    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't load this application: Application not found");
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /← Applications/ })).toBeInTheDocument();
  });
});

describe("employer link choice", () => {
  const prep = (posting: Partial<DiscoveredJobDetail> | null, posting_url: string | null = null) =>
    ({ job: { posting_url }, posting: posting && { posting_link: null, application_url: null, ...posting } }) as unknown as ApplicationPreparation;

  it("prefers the ATS apply form, then the employer posting, then any posting, else nothing", () => {
    expect(employerLink(prep({ provider: "lever", application_url: "https://jobs.lever.co/x/1/apply",
      posting_link: { url: "https://jobs.lever.co/x/1", kind: "employer", via: "lever" } }))).toEqual(
      { label: "Open employer application", url: "https://jobs.lever.co/x/1/apply" });
    expect(employerLink(prep({ provider: "greenhouse", posting_link: { url: "https://boards.greenhouse.io/x/jobs/1", kind: "employer", via: "greenhouse" } }))?.label)
      .toBe("Open employer job posting");
    // An aggregator's link is never presented as the employer's application.
    const viaFeed = employerLink(prep({ provider: "himalayas", application_url: "https://himalayas.app/apply/1",
      posting_link: { url: "https://himalayas.app/jobs/1", kind: "aggregator", via: "himalayas" } }));
    expect(viaFeed).toEqual({ label: "Open job posting", url: "https://himalayas.app/jobs/1", note: "Listed via himalayas, not the employer's own site." });
    expect(employerLink(prep(null, "https://example.com/job"))?.label).toBe("Open job posting");
    expect(employerLink(prep(null))).toBeNull();
    expect(employerLink(prep({ provider: "lever", application_url: "javascript:alert(1)" }, "data:text/html,x"))).toBeNull();
  });
});

describe("Applications page", () => {
  it("lists drafts under Preparing, separate from submitted applications", async () => {
    renderAt("/applications", spiedAdapter());
    const preparing = await screen.findByRole("region", { name: "Preparing" });
    expect(within(preparing).getByText("Quarry Lane Studio")).toBeInTheDocument();
    expect(within(preparing).getByRole("link", { name: /Continue application/ })).toHaveAttribute("href", expect.stringMatching(/^\/applications\/drafts\//));
    expect(within(preparing).queryByText("Preparing", { selector: ".badge" })).not.toBeInTheDocument();
    expect(within(preparing).getByRole("button", { name: /Mark as applied for Junior Developer/ })).toBeInTheDocument();
    expect(within(preparing).getByRole("button", { name: /Delete draft for Junior Developer/ })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("link", { name: "Submitted" }));
    await screen.findByText("Lumen Harbor Labs");
    expect(window.location.search).toBe("?view=submitted");
    const table = screen.getByRole("table");
    expect(within(table).queryByText("Quarry Lane Studio")).not.toBeInTheDocument();
    expect(within(table).getAllByRole("link", { name: /^Open .+ at / })[0]).toHaveAttribute("href", expect.stringMatching(/^\/applications\/(?!drafts)[^/]+$/));
  });
});

describe("demo application drafts", () => {
  it("never calls the network, is idempotent, and never counts drafts as submitted", async () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    const demo = createDemoAdapter();
    const jobId = await savedJobId(demo, "Python Developer");
    const a = await demo.startApplicationDraft(jobId);
    const b = await demo.startApplicationDraft(jobId);
    expect([a.created, b.created]).toEqual([true, false]);
    expect(b.application.id).toBe(a.application.id);
    expect(a.application).toMatchObject({ status: "preparing", applied_date: null });
    expect((await demo.listApplications({}, 50, 0)).some((x) => x.status === "preparing")).toBe(false);
    const lumen = await savedJobId(demo, "Backend Engineer (Python)");
    await expect(demo.startApplicationDraft(lumen)).rejects.toThrow("already recorded as submitted");
    await expect(demo.updateApplication(a.application.id, { status: "applied" })).rejects.toThrow("still being prepared");
    expect(fetch).not.toHaveBeenCalled();
  });
});

describe("live adapter drafts", () => {
  it("posts to the draft endpoint and reads structured conflict messages", async () => {
    const fetch = vi.fn(async () => new Response(JSON.stringify({ detail: { message: "An application for this job is already recorded as submitted.", application_id: "a1" } }), { status: 409 }));
    vi.stubGlobal("fetch", fetch);
    await expect(liveAdapter.startApplicationDraft("j 1")).rejects.toThrow("already recorded as submitted");
    expect(fetch).toHaveBeenCalledWith("/api/jobs/j%201/application-draft", expect.objectContaining({ method: "POST" }));
    await liveAdapter.getApplicationPreparation("d1").catch(() => undefined);
    expect(fetch).toHaveBeenLastCalledWith("/api/applications/d1/preparation", expect.anything());
  });
});

describe("Mark as applied", () => {
  it("marks a Preparing draft applied from Saved Jobs, on the date chosen, without a second record", async () => {
    const adapter = spiedAdapter();
    renderAt("/jobs?show=all", adapter);
    await screen.findByText("Quarry Lane Studio", { selector: "strong" });
    await userEvent.click(within(row("Quarry Lane Studio")).getByRole("button", { name: /Mark as applied for Junior Developer/ }));
    const dialog = screen.getByRole("dialog", { name: /Mark “Junior Developer at Quarry Lane Studio” as applied/ });
    const date = within(dialog).getByLabelText("Application date") as HTMLInputElement;
    expect(date.value).toBe(new Date().toLocaleDateString("en-CA")); // today, local
    await userEvent.clear(date);
    await userEvent.type(date, "2026-12-01");
    await userEvent.click(within(dialog).getByRole("button", { name: "Confirm applied" }));
    await waitFor(() => expect(within(row("Quarry Lane Studio")).getByText("Applied", { selector: ".badge" })).toBeInTheDocument());
    expect(within(row("Quarry Lane Studio")).queryByRole("button", { name: /Mark as applied/ })).not.toBeInTheDocument();
    const apps = await adapter.listApplications({ status: "", company: "Quarry Lane", applied_from: "", applied_to: "" }, 50, 0);
    expect(apps.map((a) => [a.status, a.applied_date])).toEqual([["applied", "2026-12-01"]]);
    expect(await adapter.listApplications({ status: "preparing" } as never, 50, 0)).not.toContainEqual(
      expect.objectContaining({ company: "Quarry Lane Studio" }));
  });

  it("marks it applied from the application workspace, and Cancel changes nothing", async () => {
    const base = createDemoAdapter();
    const id = await atsDraft(base);
    const adapter = spiedAdapter();
    renderAt(`/applications/drafts/${id}`, adapter);
    await screen.findByRole("heading", { name: "Backend Developer (Python)" });
    await userEvent.click(screen.getByRole("button", { name: /Mark as applied/ }));
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel" }));
    expect(adapter.createApplication).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: /Mark as applied/ }));
    expect(within(screen.getByRole("dialog")).getByLabelText("Résumé sent")).toHaveValue("later"); // nothing to propose in the demo
    await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Confirm applied" }));
    // The submitted application opens its tracking page; the résumé workspace stays one link away.
    expect(await screen.findByRole("heading", { name: "Documents sent" })).toBeInTheDocument();
    expect(window.location.pathname).toBe(`/applications/${id}`);
    expect(adapter.createApplication).toHaveBeenCalledWith(expect.not.objectContaining({ documents: expect.anything() }));
    await userEvent.click(screen.getByRole("link", { name: "Résumé workspace" }));
    expect(await screen.findByText(/This application is recorded as submitted\. Its résumé/)).toBeInTheDocument();
    expect(screen.getByText(/This application is submitted: its résumé is shown as it was prepared/)).toBeInTheDocument(); // kept
    expect(screen.queryByRole("button", { name: /Mark as applied/ })).not.toBeInTheDocument();
    expect((await adapter.getApplicationPreparation(id))).toMatchObject({ id, status: "applied" });
  });
});
