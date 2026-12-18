import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { liveAdapter } from "../api/live";
import { createDemoAdapter } from "../demo/adapter";
import type { DataAdapter } from "../types";
import { renderAt, spiedAdapter } from "./render";

// Stage 2D.0: structured Projects in My Profile and in an application's applicant information. Fictional data only.
const region = (name: string) => screen.getByRole("region", { name });
const SEEDED = "Trail Conditions Tracker";

async function openProfile(adapter = spiedAdapter()) {
  renderAt("/profile", adapter);
  await screen.findByRole("form", { name: "Contact information" });
  return adapter;
}

async function draft(adapter: DataAdapter) {
  const job = (await adapter.listJobs(50, 0)).find((j) => j.title === "Python Developer")!;
  return (await adapter.startApplicationDraft(job.id)).application.id;
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("Projects in My Profile", () => {
  it("shows projects with their own technologies, and they don't change completeness", async () => {
    await openProfile();
    const projects = region("Personal projects");
    expect(within(projects).getByText(SEEDED, { selector: "strong" })).toBeInTheDocument();
    expect(within(projects).getByText(/Apr 2023 – Ongoing/)).toBeInTheDocument();
    expect(within(within(projects).getByRole("list", { name: "Technologies used" })).getByText("Leaflet")).toBeInTheDocument();
    expect(screen.getByText("Your profile has 6 of 6 sections completed.")).toBeInTheDocument();
  });

  it("adds a project with only a name, then edits it with dates and technologies", async () => {
    const adapter = await openProfile();
    const projects = region("Personal projects");
    await userEvent.click(within(projects).getByRole("button", { name: "Add project" }));
    const form = within(projects).getByRole("form", { name: "Add project" });
    await userEvent.click(within(form).getByRole("button", { name: "Add project" }));
    expect(within(form).getByRole("alert")).toHaveTextContent("Project name is required.");
    await userEvent.type(within(form).getByLabelText("Project name *"), "Sample Budget CLI");
    await userEvent.click(within(form).getByRole("button", { name: "Add project" }));
    expect(await within(projects).findByText("Sample Budget CLI", { selector: "strong" })).toBeInTheDocument();
    expect(adapter.createProfileRecord).toHaveBeenCalledWith("projects", expect.objectContaining({
      name: "Sample Budget CLI", start_year: null, end_year: null, is_ongoing: false, technologies: [] }));

    await userEvent.click(within(projects).getByRole("button", { name: "Edit Sample Budget CLI" }));
    const edit = within(projects).getByRole("form", { name: "Edit Sample Budget CLI" });
    await userEvent.type(within(edit).getByLabelText("Start year"), "2024");
    await userEvent.type(within(edit).getByLabelText("End year"), "2025");
    await userEvent.click(within(edit).getByLabelText("Ongoing"));
    await userEvent.type(within(edit).getByLabelText(/^Technologies used on this project/), "Rust, clap");
    await userEvent.click(within(edit).getByRole("button", { name: "Save changes" }));
    expect(within(edit).getByRole("alert")).toHaveTextContent("An ongoing project has no end date");
    await userEvent.click(within(edit).getByLabelText("Ongoing"));
    await userEvent.click(within(edit).getByRole("button", { name: "Save changes" }));
    expect(await within(projects).findByText("2024 – 2025")).toBeInTheDocument();
    expect(adapter.updateProfileRecord).toHaveBeenCalledWith("projects", expect.any(String), expect.objectContaining({
      start_year: 2024, end_year: 2025, is_ongoing: false, technologies: ["Rust", "clap"] }));
    // Project technologies stay with the project: the global skills list is unchanged.
    expect((await adapter.getApplicantProfile()).skills.map((s) => s.name)).not.toContain("Rust");
  });

  it("keeps a GitHub repository and a live demo as separately labelled links", async () => {
    const adapter = await openProfile();
    const projects = region("Personal projects");
    expect(within(projects).getByText(/GitHub repository:/)).toHaveTextContent("https://github.com/jordan-sample-demo/trails");
    await expect(adapter.createProfileRecord("projects", { name: "X", repository_url: "https://gitlab.com/a/b" }))
      .rejects.toThrow(/GitHub repository link/);
    await expect(adapter.createProfileRecord("projects", { name: "X", demo_url: "javascript:alert(1)" })).rejects.toThrow(/valid URL/);

    await userEvent.click(within(projects).getByRole("button", { name: `Edit ${SEEDED}` }));
    const edit = within(projects).getByRole("form", { name: `Edit ${SEEDED}` });
    await userEvent.type(within(edit).getByLabelText("Live demo"), "https://trails.example.com/");
    await userEvent.click(within(edit).getByRole("button", { name: "Save changes" }));
    expect(await within(projects).findByText(/Live demo:/)).toHaveTextContent("https://trails.example.com/");
    expect(adapter.updateProfileRecord).toHaveBeenCalledWith("projects", expect.any(String), expect.objectContaining({
      demo_url: "https://trails.example.com/", repository_url: "https://github.com/jordan-sample-demo/trails" }));
    expect(within(projects).queryByText(/^Link:/)).not.toBeInTheDocument(); // the unlabelled link stays empty
  });

  it("refuses unsafe links and removes projects after confirming", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const adapter = await openProfile();
    const projects = region("Personal projects");
    await expect(adapter.createProfileRecord("projects", { name: "X", url: "javascript:alert(1)" })).rejects.toThrow(/valid URL/);
    await userEvent.click(within(projects).getByRole("button", { name: `Remove ${SEEDED}` }));
    await waitFor(() => expect(within(projects).getByText("No projects added yet.")).toBeInTheDocument());
    expect(window.confirm).toHaveBeenCalledWith(`Remove ${SEEDED} from your profile?`);
  });

  it("uses the projects endpoints", async () => {
    const fetch = vi.fn(async (_url: string, _init?: RequestInit) => new Response("{}", { status: 200 }));
    vi.stubGlobal("fetch", fetch);
    await liveAdapter.createProfileRecord("projects", { name: "P" });
    await liveAdapter.updateProfileRecord("projects", "p1", { name: "Q" });
    await liveAdapter.reorderProfileRecords("projects", ["p2", "p1"]);
    await liveAdapter.deleteProfileRecord("projects", "p1");
    expect(fetch.mock.calls.map((c) => [c[0], c[1]?.method])).toEqual([
      ["/api/applicant-profile/projects", "POST"], ["/api/applicant-profile/projects/p1", "PATCH"],
      ["/api/applicant-profile/projects/order", "PUT"], ["/api/applicant-profile/projects/p1", "DELETE"],
    ]);
    expect(new Headers(fetch.mock.calls[0][1]?.headers).get("X-CareerOps-Request")).toBe("1");
  });
});

describe("demo states saved before projects existed", () => {
  it("load with no projects; their copies read as version 1 and become version 2 when saved", async () => {
    const fresh = createDemoAdapter();
    const appId = await draft(fresh);
    const saved = JSON.parse(localStorage.getItem("careerops-demo-v1")!);
    delete saved.applicant.projects;
    const info = saved.applicantInfo[appId];
    delete info.snapshot.projects;
    info.snapshot.schema_version = 1;
    localStorage.setItem("careerops-demo-v1", JSON.stringify(saved));

    const demo = createDemoAdapter();
    expect((await demo.getApplicantProfile()).projects).toEqual([]);
    const before = await demo.getApplicantInfo(appId);
    expect([before.snapshot.schema_version, before.snapshot.projects]).toEqual([1, []]);
    const after = await demo.updateApplicantInfo(appId, { version: before.version, projects: [{ name: "Added later" }] });
    expect(after.snapshot.schema_version).toBe(2);
    expect(after.snapshot.projects[0]).toMatchObject({ name: "Added later", source_id: null });
  });
});

describe("Résumé preferences", () => {
  it("saves standing preferences for every résumé", async () => {
    const adapter = spiedAdapter();
    renderAt("/profile", adapter);
    const section = await screen.findByRole("region", { name: "Résumé preferences" });
    const box = within(section).getByLabelText("Résumé preferences");
    const save = within(section).getByRole("button", { name: "Save preferences" });
    expect(save).toBeDisabled();
    await userEvent.click(box);
    await userEvent.paste("Lead with test automation for QA roles."); // typing key by key was slow under suite load
    await userEvent.click(save);
    expect(await within(section).findByText("Saved.")).toBeInTheDocument();
    expect(adapter.saveResumePreferences).toHaveBeenCalledWith("Lead with test automation for QA roles.");
    expect((await adapter.getResumePreferences()).text).toBe("Lead with test automation for QA roles.");
  });
});
