import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { liveAdapter } from "../api/live";
import { createDemoAdapter } from "../demo/adapter";
import type { DataAdapter } from "../types";
import { renderAt, spiedAdapter } from "./render";

// "Live"-mode UI backed by the demo's fictional profile ("Jordan Sample") and fictional jobs.
const region = (name: string) => screen.getByRole("region", { name });
const contactForm = () => screen.getByRole("form", { name: "Contact information" });
const EXP = "Software Engineer at Fictional Analytics Co.";

async function startFromSavedJobs(adapter: DataAdapter) {
  renderAt("/jobs", adapter);
  await screen.findByText("Kestrel Data Co.", { selector: "strong" });
  const row = screen.getByText("Kestrel Data Co.", { selector: "strong" }).closest("tr")!;
  await userEvent.click(within(row).getByRole("button", { name: /Start application for Python Developer/ }));
  await screen.findByText(/^Applicant information: \d of 6 sections completed\.$/);
  return window.location.pathname.split("/").pop()!;
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("applicant information on the Preparation page", () => {
  it("starts an application with a copy of My Profile and its readiness", async () => {
    const adapter = spiedAdapter();
    await startFromSavedJobs(adapter);
    expect(screen.getByText("Applicant information: 6 of 6 sections completed.")).toBeInTheDocument();
    expect(within(contactForm()).getByLabelText("First name")).toHaveValue("Jordan");
    expect(within(region("Employment history")).getByText("Software Engineer")).toBeInTheDocument();
    expect(within(region("Technical skills")).getByText("Python", { selector: "strong" })).toBeInTheDocument();
    expect(screen.getByText(/doesn't mean you're eligible/)).toBeInTheDocument();
    expect(adapter.updateApplicantInfo).not.toHaveBeenCalled(); // opening changes nothing
  });

  it("saves edits to this application only and keeps them when the draft is reopened", async () => {
    const adapter = spiedAdapter();
    const appId = await startFromSavedJobs(adapter);
    const city = within(contactForm()).getByLabelText("City");
    await userEvent.clear(city);
    await userEvent.type(city, "Lakeside");
    expect(within(contactForm()).getByText("Unsaved changes")).toBeInTheDocument();
    await userEvent.click(within(contactForm()).getByRole("button", { name: "Save changes" }));
    expect(await within(contactForm()).findByText("Saved.")).toBeInTheDocument();
    expect(adapter.updateApplicantInfo).toHaveBeenCalledWith(appId, expect.objectContaining({ version: 1, profile: expect.objectContaining({ city: "Lakeside" }) }));

    // Rewrite one position's responsibilities for this employer.
    await userEvent.click(within(region("Employment history")).getByRole("button", { name: `Edit ${EXP}` }));
    const form = screen.getByRole("form", { name: `Edit ${EXP}` });
    const text = within(form).getByLabelText("Responsibilities and accomplishments");
    await userEvent.clear(text);
    await userEvent.type(text, "- Built backend services for data pipelines");
    await userEvent.click(within(form).getByRole("button", { name: "Save changes" }));
    expect(await within(region("Employment history")).findByText("- Built backend services for data pipelines")).toBeInTheDocument();
    expect(vi.mocked(adapter.updateApplicantInfo).mock.calls[1][1].version).toBe(2); // each save sends the latest version

    const master = await adapter.getApplicantProfile();
    expect(master.city).toBe("Springfield");
    expect(master.experience[0].description).toMatch(/^Maintain internal reporting APIs/);
    const other = (await adapter.listApplications({ status: "preparing" } as never, 50, 0)).find((a) => a.id !== appId)!;
    expect((await adapter.getApplicantInfo(other.id)).snapshot.profile.city).toBe("Springfield"); // other drafts unchanged

    renderAt(`/applications/drafts/${appId}`, adapter); // return later
    await screen.findAllByRole("heading", { name: "Applicant information" });
    const forms = await screen.findAllByRole("form", { name: "Contact information" });
    expect(within(forms[forms.length - 1]).getByLabelText("City")).toHaveValue("Lakeside");
  });

  it("adds and removes records, shows validation messages, and reports save errors", async () => {
    let fail = false;
    const adapter = spiedAdapter();
    const save = adapter.updateApplicantInfo;
    adapter.updateApplicantInfo = async (id, u) => {
      if (fail) throw new Error("This applicant information was changed elsewhere (for example in another tab). Reload to get the latest version.");
      return save(id, u);
    };
    await startFromSavedJobs(adapter);
    const skills = region("Technical skills");
    await userEvent.click(within(skills).getByRole("button", { name: "Add skill" }));
    await userEvent.click(within(skills).getByRole("button", { name: "Add skill" })); // submit the empty form
    expect(within(skills).getByRole("alert")).toHaveTextContent("Skill is required.");
    await userEvent.type(within(skills).getByLabelText("Skill *"), "Go");
    await userEvent.type(within(skills).getByLabelText("Category *"), "Programming Languages");
    await userEvent.click(within(skills).getByRole("button", { name: "Add skill" }));
    expect(await within(skills).findByText("Added.")).toBeInTheDocument();
    expect(within(skills).getByText("Go", { selector: "strong" })).toBeInTheDocument();

    vi.spyOn(window, "confirm").mockReturnValue(true);
    await userEvent.click(within(skills).getByRole("button", { name: "Remove Docker" }));
    expect(await within(skills).findByText("Removed.")).toBeInTheDocument();
    expect(within(skills).queryByText("Docker", { selector: "strong" })).not.toBeInTheDocument();
    expect(window.confirm).toHaveBeenCalledWith("Remove Docker from this application?");

    fail = true;
    await userEvent.click(within(skills).getByRole("button", { name: "Remove Python" }));
    expect(await within(skills).findByRole("alert")).toHaveTextContent("changed elsewhere");
    expect(within(skills).getByText("Python", { selector: "strong" })).toBeInTheDocument();
  });

  it("refreshes only the selected values from My Profile", async () => {
    const adapter = spiedAdapter();
    const job = (await adapter.listJobs(50, 0)).find((j) => j.title === "Python Developer")!;
    const appId = (await adapter.startApplicationDraft(job.id)).application.id;
    // A job-specific edit, then My Profile changes.
    const info = await adapter.getApplicantInfo(appId);
    const exp = info.snapshot.experience.map((e, i) => (i === 0 ? { ...e, description: "- Tailored for Kestrel" } : e));
    await adapter.updateApplicantInfo(appId, { version: info.version, experience: exp });
    const master = await adapter.getApplicantProfile();
    await adapter.updateApplicantProfile({ city: "Riverton", notice_period: "One month" });
    await adapter.updateProfileRecord("experience", master.experience[1].id, { title: "Web Developer" });

    renderAt(`/applications/drafts/${appId}`, adapter);
    await userEvent.click(await screen.findByRole("button", { name: "Refresh from My Profile" }));
    const panel = await screen.findByRole("region", { name: "Refresh from My Profile" });
    expect(await within(panel).findByText("City")).toBeInTheDocument();
    expect(within(panel).getByText(/Springfield → Riverton/)).toBeInTheDocument();
    expect(within(panel).getByText(/Two weeks → One month/)).toBeInTheDocument();
    expect(within(panel).getByRole("button", { name: "Copy 0 selected" })).toBeDisabled();
    await userEvent.click(within(panel).getByRole("checkbox", { name: /City/ }));
    await userEvent.click(within(panel).getByRole("checkbox", { name: /Replace this application's Junior Developer at Sample Web Studio/ }));
    vi.spyOn(window, "confirm").mockReturnValue(true);
    await userEvent.click(within(panel).getByRole("button", { name: "Copy 2 selected" }));

    expect(await screen.findByText("Copied the selected information from My Profile.")).toBeInTheDocument();
    expect(adapter.refreshApplicantInfo).toHaveBeenCalledWith(appId, expect.objectContaining({
      version: 2, fields: ["city"], experience: [master.experience[1].id], links: [], skills: [] }));
    expect(within(contactForm()).getByLabelText("City")).toHaveValue("Riverton");
    const qs = screen.getByRole("form", { name: "Common application questions" });
    expect(within(qs).getByLabelText("Notice period")).toHaveValue("Two weeks"); // not selected: kept
    const history = region("Employment history");
    expect(within(history).getByText("Web Developer")).toBeInTheDocument();
    expect(within(history).getByText("- Tailored for Kestrel")).toBeInTheDocument(); // job-specific edit kept
  });

  it("saves two sections in quick succession without a version conflict", async () => {
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    const adapter = spiedAdapter();
    const save = adapter.updateApplicantInfo;
    let calls = 0;
    adapter.updateApplicantInfo = vi.fn(async (id, u) => {
      if (++calls === 1) await gate; // the first save is still in flight when the second is clicked
      return save(id, u);
    });
    await startFromSavedJobs(adapter);
    const contact = contactForm();
    const questions = screen.getByRole("form", { name: "Common application questions" });
    await userEvent.clear(within(contact).getByLabelText("City"));
    await userEvent.type(within(contact).getByLabelText("City"), "Lakeside");
    await userEvent.type(within(questions).getByLabelText("Notice period"), " or less");
    await userEvent.click(within(contact).getByRole("button", { name: "Save changes" }));
    await userEvent.click(within(questions).getByRole("button", { name: "Save changes" }));
    release();
    expect(await within(contact).findByText("Saved.")).toBeInTheDocument();
    expect(await within(questions).findByText("Saved.")).toBeInTheDocument();
    expect(within(questions).queryByRole("alert")).not.toBeInTheDocument();
    expect(vi.mocked(adapter.updateApplicantInfo).mock.calls.map((c) => c[1].version)).toEqual([1, 2]);
    const saved = (await adapter.getApplicantInfo(window.location.pathname.split("/").pop()!)).snapshot.profile;
    expect([saved.city, saved.notice_period]).toEqual(["Lakeside", "Two weeks or less"]); // neither save lost the other
  });

  it("keeps unsaved edits and the server's data when another tab saved first", async () => {
    const adapter = spiedAdapter();
    const appId = await startFromSavedJobs(adapter);
    await adapter.updateApplicantInfo(appId, { version: 1, profile: { city: "Other Tab" } }); // a genuine conflict
    const city = within(contactForm()).getByLabelText("City");
    await userEvent.clear(city);
    await userEvent.type(city, "Lakeside");
    await userEvent.click(within(contactForm()).getByRole("button", { name: "Save changes" }));
    expect(await within(contactForm()).findByRole("alert")).toHaveTextContent("changed elsewhere");
    expect(city).toHaveValue("Lakeside"); // the user's edit is still there
    expect((await adapter.getApplicantInfo(appId)).snapshot.profile.city).toBe("Other Tab"); // not overwritten
  });

  it("is read-only once the application is recorded as submitted", async () => {
    const adapter = spiedAdapter();
    const job = (await adapter.listJobs(50, 0)).find((j) => j.title === "Python Developer")!;
    const appId = (await adapter.startApplicationDraft(job.id)).application.id;
    await adapter.createApplication({ job_id: job.id, status: "applied", applied_date: "2026-11-30", submission_confirmed: true } as never);
    renderAt(`/applications/drafts/${appId}`, adapter);
    expect(await screen.findByText(/recorded as submitted, so its applicant information is read-only/)).toBeInTheDocument();
    expect(within(contactForm()).getByLabelText("First name")).toBeDisabled();
    expect(within(contactForm()).getByRole("button", { name: "Save changes" })).toBeDisabled();
    expect(within(region("Employment history")).getByText("Software Engineer")).toBeInTheDocument();
    expect(within(region("Employment history")).queryByRole("button", { name: /Edit|Remove|Add experience/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Refresh from My Profile" })).not.toBeInTheDocument();
  });

  it("shows an incomplete readiness state for an empty profile", async () => {
    const base = createDemoAdapter();
    const p = await base.getApplicantProfile();
    for (const c of ["links", "education", "experience", "skills"] as const) for (const r of p[c]) await base.deleteProfileRecord(c, r.id);
    await base.updateApplicantProfile({ first_name: null, email: null, work_authorized_us: null });
    await startFromSavedJobs(spiedAdapter());
    expect(screen.getByText("Applicant information: 0 of 6 sections completed.")).toBeInTheDocument();
    expect(screen.getByText("Personal and contact information", { selector: "li.missing" })).toBeInTheDocument();
    expect(within(region("Employment history")).getByText("No employment history added yet.")).toBeInTheDocument();
  });
});

describe("demo applicant information", () => {
  it("copies the fictional profile into a new draft, keeps edits separate, refreshes on request, and stays offline", async () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    const demo = createDemoAdapter();
    const job = (await demo.listJobs(50, 0)).find((j) => j.title === "Python Developer")!;
    const { application, created } = await demo.startApplicationDraft(job.id);
    expect(created).toBe(true);
    const info = await demo.getApplicantInfo(application.id);
    expect(info.snapshot.profile.email).toMatch(/@example\.com$/);
    expect(info.snapshot.experience.every((e) => e.source_id)).toBe(true);

    const edited = await demo.updateApplicantInfo(application.id, { version: 1, profile: { city: "Lakeside" } });
    await expect(demo.updateApplicantInfo(application.id, { version: 1, profile: { city: "Stale" } })).rejects.toThrow("changed elsewhere");
    await expect(demo.updateApplicantInfo(application.id, { version: 2, skills: [{ name: "Go", category: "x" }, { name: "go", category: "y" }] }))
      .rejects.toThrow("already");
    expect((await demo.getApplicantProfile()).city).toBe("Springfield"); // master unchanged

    const again = await createDemoAdapter().startApplicationDraft(job.id); // reopen: same draft, edits kept
    expect(again.created).toBe(false);
    expect((await createDemoAdapter().getApplicantInfo(application.id)).snapshot.profile.city).toBe("Lakeside");

    await demo.updateApplicantProfile({ city: "Riverton" });
    const diff = await demo.compareApplicantInfo(application.id);
    expect(diff.fields).toEqual([{ field: "city", application: "Lakeside", profile: "Riverton" }]);
    const refreshed = await demo.refreshApplicantInfo(application.id, { version: edited.version, fields: ["city"], links: [], education: [], experience: [], skills: [], projects: [] });
    expect(refreshed.snapshot.profile.city).toBe("Riverton");

    await demo.createApplication({ job_id: job.id, status: "applied", applied_date: "2026-11-30", submission_confirmed: true } as never);
    expect((await demo.getApplicantInfo(application.id)).editable).toBe(false); // submitted: read-only
    await expect(demo.updateApplicantInfo(application.id, { version: refreshed.version, profile: { city: "X" } })).rejects.toThrow("submitted");
    expect(fetch).not.toHaveBeenCalled();
  });
});

describe("live applicant-info endpoints", () => {
  it("uses the application's applicant-info routes", async () => {
    const fetch = vi.fn(async (_url: string, _init?: RequestInit) => new Response("{}", { status: 200 }));
    vi.stubGlobal("fetch", fetch);
    await liveAdapter.getApplicantInfo("a 1");
    await liveAdapter.updateApplicantInfo("a1", { version: 3, profile: { city: "X" } });
    await liveAdapter.compareApplicantInfo("a1");
    await liveAdapter.refreshApplicantInfo("a1", { version: 3, fields: [], links: [], education: [], experience: [], skills: [], projects: [] });
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(4));
    expect(fetch.mock.calls.map((c) => [c[0], c[1]?.method])).toEqual([
      ["/api/applications/a%201/applicant-info", undefined], ["/api/applications/a1/applicant-info", "PATCH"],
      ["/api/applications/a1/applicant-info/compare", undefined], ["/api/applications/a1/applicant-info/refresh", "POST"],
    ]);
  });
});
