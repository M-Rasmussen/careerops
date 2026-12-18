import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { liveAdapter } from "../api/live";
import { createDemoAdapter } from "../demo/adapter";
import { renderAt, spiedAdapter } from "./render";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("the Preparation page uses My Profile (Stage 2D.6B)", () => {
  it("shows a compact applicant profile card that opens My Profile, not a second editor", async () => {
    const adapter = spiedAdapter();
    const [app] = await adapter.listApplications({ status: "preparing" }, 50, 0);
    renderAt(`/applications/drafts/${app.id}`, adapter);
    await screen.findByRole("region", { name: "Résumé workspace" });
    // No second profile editor or card: every new résumé reads the saved My Profile.
    expect(screen.queryByRole("region", { name: "Applicant profile" })).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: /Applicant information/i })).not.toBeInTheDocument();
    expect(adapter.getApplicantInfo).not.toHaveBeenCalled(); // the application's own copy isn't read or edited here
    await userEvent.click(within(screen.getByRole("navigation", { name: "Main" })).getByRole("link", { name: "My profile" }));
    expect(await screen.findByRole("form", { name: "Contact information" })).toBeInTheDocument();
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
