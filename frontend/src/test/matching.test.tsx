import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { renderAt, spiedAdapter } from "./render";
import { createDemoAdapter } from "../demo/adapter";
import { liveAdapter } from "../api/live";

afterEach(() => vi.unstubAllGlobals());

const analyzeForm = () => screen.findByRole("form", { name: "Analyze a saved job" });

describe("AI matching page", () => {
  it("stays reachable by its link (not in the navigation) and never starts an analysis on load", async () => {
    const adapter = spiedAdapter();
    renderAt("/matching", adapter);
    expect(within(screen.getByRole("navigation", { name: "Main" })).queryByRole("link", { name: /AI matching/ })).toBeNull();
    expect(await screen.findByRole("heading", { name: "AI matching" })).toBeInTheDocument();
    await screen.findByText("Backend Engineer (Python) at Lumen Harbor Labs"); // seeded previous assessment
    expect(adapter.getAIStatus).toHaveBeenCalled();
    expect(adapter.requestMatch).not.toHaveBeenCalled();
  });

  it("reads My Profile (no separate profile to maintain), then analyzes a selected job", async () => {
    const adapter = spiedAdapter();
    renderAt("/matching", adapter);
    const source = await screen.findByRole("region", { name: "Your experience comes from My Profile" });
    expect(within(source).getByText(/reads your latest saved My Profile: \d+ jobs?, \d+ projects?/)).toBeInTheDocument();
    expect(within(source).getByRole("link", { name: "View My Profile" })).toHaveAttribute("href", "/profile");
    expect(screen.queryByRole("form", { name: "Your professional profile" })).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Resume / profile text")).not.toBeInTheDocument();

    const form = await analyzeForm();
    await userEvent.selectOptions(within(form).getByLabelText("Saved job *"), "Kestrel Data Co. — Python Developer");
    // Prefilled from the saved job; the user replaces it with the full description.
    const jd = within(form).getByLabelText("Job description *");
    expect(jd).toHaveValue("ETL tooling and internal APIs.");
    await userEvent.clear(jd);
    await userEvent.type(jd, "Required: Python, ETL, SQL.");
    await userEvent.click(within(form).getByRole("button", { name: "Analyze match" }));
    expect(adapter.requestMatch).toHaveBeenCalledWith({ job_id: expect.any(String), job_description: "Required: Python, ETL, SQL.", force: false });

    const result = await screen.findByRole("region", { name: "Python Developer at Kestrel Data Co." });
    expect(within(result).getByText("Moderate (older scale)")).toBeInTheDocument(); // recorded pre-v4 trace: its own scale
    expect(within(result).getByRole("heading", { name: "Clearly supported (2)" })).toBeInTheDocument();
    expect(within(result).getByRole("heading", { name: "Partially supported (1)" })).toBeInTheDocument();
    expect(within(result).getByRole("heading", { name: "Not shown in your profile (2)" })).toBeInTheDocument();
    expect(within(result).getByText(/Not shown doesn't mean you lack it/)).toBeInTheDocument();
    expect(within(result).getByText("“4 years of Python experience”")).toBeInTheDocument();
    expect(within(result).getByText(/Agent trace: 4 steps/)).toBeInTheDocument();
    expect(within(result).getByText(/rejected: Assessment rejected/)).toBeInTheDocument();
    // History refreshes with the new assessment.
    const history = screen.getByRole("region", { name: "Previous assessments" });
    await within(history).findByText("Python Developer at Kestrel Data Co.");
  });

  it("validates input before calling the AI and shows analysis errors", async () => {
    const adapter = spiedAdapter({ requestMatch: () => Promise.reject(new Error("AI analysis failed: Provider timed out after 60s")) });
    renderAt("/matching", adapter);
    const form = await analyzeForm();
    await userEvent.click(within(form).getByRole("button", { name: "Analyze match" }));
    expect(within(form).getByRole("alert")).toHaveTextContent("Select a job and paste its job description.");
    expect(adapter.requestMatch).not.toHaveBeenCalled();
    await userEvent.selectOptions(within(form).getByLabelText("Saved job *"), "Kestrel Data Co. — Python Developer");
    await userEvent.click(within(form).getByRole("button", { name: "Analyze match" }));
    expect(await within(form).findByRole("alert")).toHaveTextContent("Provider timed out");
  });

  it("explains a missing AI provider and disables analysis", async () => {
    const adapter = spiedAdapter({
      getAIStatus: async () => ({ configured: false, provider: null, model: null, max_steps: 6, max_runs_per_day: 20 }),
    });
    renderAt("/matching", adapter);
    expect(await screen.findByText("No AI provider configured.")).toBeInTheDocument();
    const form = await analyzeForm();
    expect(within(form).getByRole("button", { name: "Analyze match" })).toBeDisabled();
    expect(within(form).getByText("AI provider not configured.")).toBeInTheDocument();
  });

  it("asks for My Profile when it's empty and shows empty states", async () => {
    const empty = { experience: 0, projects: 0, statements: 0, skills: 0, education: 0, detailed_entries: 0, empty: true };
    const adapter = spiedAdapter({ getMatchingProfile: async () => empty, listMatches: async () => [], listJobs: async () => [] });
    renderAt("/matching", adapter);
    expect(await screen.findByRole("link", { name: "Add them in My Profile" })).toHaveAttribute("href", "/profile");
    expect(screen.getByText("No assessments yet. Run your first analysis above.")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Add a job" })).toHaveAttribute("href", "/jobs?add=1");
  });

  it("views a previous assessment and labels demo traces", async () => {
    renderAt("/matching", createDemoAdapter());
    await userEvent.click(await screen.findByRole("button", { name: /View assessment for Backend Engineer \(Python\)/ }));
    const result = screen.getByRole("region", { name: "Backend Engineer (Python) at Lumen Harbor Labs" });
    expect(within(result).getByText("Strong (older scale)")).toBeInTheDocument();
    expect(within(result).getByText("Recorded demo trace, fictional data.")).toBeInTheDocument();
    expect(screen.getAllByRole("note").some((n) => /No AI provider is contacted/.test(n.textContent ?? ""))).toBe(true);
  });
});

describe("demo AI matching isolation", () => {
  it("never makes a network request and reuses recorded results", async () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    const demo = createDemoAdapter();
    expect((await demo.getAIStatus()).provider).toBe("demo");
    expect((await demo.getProfile())?.resume_text).toMatch(/fictional demo candidate/);
    const jobs = await demo.listJobs(50, 0);
    const kestrel = jobs.find((j) => j.company === "Kestrel Data Co.")!;
    const first = await demo.requestMatch({ job_id: kestrel.id, job_description: "x", force: false });
    const again = await demo.requestMatch({ job_id: kestrel.id, job_description: "x", force: false });
    expect(first.run.provider).toBe("demo");
    expect(again.reused).toBe(true);
    const other = jobs.find((j) => j.company === "Fernway Systems")!;
    await expect(demo.requestMatch({ job_id: other.id, job_description: "x", force: false })).rejects.toThrow("recorded analyses");
    expect((await demo.getMatchingProfile()).empty).toBe(false);
    expect(fetch).not.toHaveBeenCalled();
  });

  it("recorded evidence quotes appear verbatim in the fictional profile", async () => {
    const demo = createDemoAdapter();
    const resume = (await demo.getProfile())!.resume_text;
    for (const job of await demo.listJobs(50, 0)) {
      const match = await demo.requestMatch({ job_id: job.id, job_description: "x", force: true }).catch(() => null);
      for (const q of match ? [...match.assessment.supported, ...match.assessment.partial] : []) {
        for (const ev of q.evidence) expect(resume).toContain(ev);
      }
    }
  });

  it("upgrades demo state saved before AI matching existed", async () => {
    const old = createDemoAdapter();
    const raw = JSON.parse(localStorage.getItem("careerops-demo-v1")!);
    delete raw.profile;
    delete raw.matches;
    localStorage.setItem("careerops-demo-v1", JSON.stringify(raw));
    const demo = createDemoAdapter();
    expect((await demo.listJobs(50, 0)).length).toBe((await old.listJobs(50, 0)).length);
    expect(await demo.getProfile()).not.toBeNull();
    expect(await demo.listMatches(50, 0)).toHaveLength(1);
  });
});

describe("live adapter AI endpoints", () => {
  it("calls the matching API only with explicit methods", async () => {
    const fetch = vi.fn(async (_url: string, _init?: RequestInit) => new Response("{}", { status: 200 }));
    vi.stubGlobal("fetch", fetch);
    await liveAdapter.getMatchingProfile();
    await liveAdapter.requestMatch({ job_id: "j", job_description: "d", force: true });
    await liveAdapter.listMatches(10, 0);
    expect(fetch.mock.calls.map((c) => [c[0], c[1]?.method])).toEqual([
      ["/api/ai/matching-profile", undefined], ["/api/matches", "POST"], ["/api/matches?limit=10&offset=0", undefined],
    ]);
    expect(JSON.parse(fetch.mock.calls[1][1]!.body as string)).toEqual({ job_id: "j", job_description: "d", force: true });
  });
});

describe("assessments from My Profile (Stage 2D.8C)", () => {
  it("shows where evidence comes from and labels a stale assessment without changing it", async () => {
    const demo = createDemoAdapter();
    const [seeded] = await demo.listMatches(1, 0);
    const quote = seeded.assessment.supported[0].evidence[0];
    const stale = { ...seeded, freshness: "stale" as const, stale_reasons: ["My Profile changed since this assessment."],
      evidence_sources: [{ quote, kind: "project" as const, ref: "P1", record_name: "Sample Tracker", statement_id: "P1.1", client_or_context: null }] };
    renderAt("/matching", spiedAdapter({ listMatches: async () => [stale] }));
    expect(await screen.findByText("Needs refresh")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /View assessment/ }));
    const result = screen.getByRole("region", { name: `${seeded.job!.title} at ${seeded.job!.company}` });
    expect(within(result).getByText(/This assessment needs a refresh/).closest("div")).toHaveTextContent("My Profile changed since this assessment.");
    expect(within(result).getByText(/— Project · Sample Tracker/)).toBeInTheDocument();
  });
});

describe("automatic matching on the AI matching page (Stage 2D.9G)", () => {
  const queue = {
    eligible: 40, by_state: { not_evaluated: 5, queued: 10, running: 1, current: 20, stale: 2, failed: 2, insufficient: 0 },
    by_result: { strong_match: 3, good_match: 9, stretch: 5, unlikely: 2, insufficient_information: 1 }, retry_scheduled: 1,
    failures: { invalid_response: 2 }, paused: false, provider_unavailable_until: null, provider_error_type: null, idle_reason: null,
    runs_today: 12, max_runs_per_day: 200, concurrency: 1, local_problem: null, provider: "openai", model: "qwen3:4b",
  };

  it("shows real queue counts and pauses, cancels and retries only on explicit clicks", async () => {
    const adapter = spiedAdapter({
      getMatchingQueue: async () => queue, pauseMatching: async () => undefined,
      retryFailedMatching: async () => ({ eligible: 2, queued: 2, already_queued: 0, current: 0, insufficient: 0, deferred: 0 }),
    });
    renderAt("/matching", adapter);
    const card = await screen.findByRole("region", { name: "Automatic matching queue" });
    expect(card).toHaveTextContent("qwen3:4b (openai) · available");
    expect(card).toHaveTextContent("12 of 200 assessments in the last 24 hours");
    expect(card).toHaveTextContent("10 queued (1 waiting to retry) · 1 assessing");
    expect(card).toHaveTextContent("Strong match 3 · Good match 9 · Stretch opportunity 5 · Unlikely match 2 · Insufficient information 1");
    expect(card).toHaveTextContent("by cause: invalid_response 2");
    expect(adapter.pauseMatching).not.toHaveBeenCalled();
    await userEvent.click(within(card).getByRole("button", { name: "Pause" }));
    expect(adapter.pauseMatching).toHaveBeenCalledTimes(1);
    await userEvent.click(within(card).getByRole("button", { name: "Retry failed" }));
    expect(await within(card).findByText("2 failed assessments queued again.")).toBeInTheDocument();
  });

  it("opens a classified assessment of a discovered job from a link, with its strongest evidence and sources", async () => {
    const base = createDemoAdapter();
    const [seeded] = await base.listMatches(1, 0);
    const discovered = {
      ...seeded, id: "m-auto", job_id: null, job: null, discovered_job_id: "d1", overall_match: null, classification: "good_match" as const,
      posting: { company: "Example Freight", title: "Software Engineer II", location: "Remote" },
      assessment: { ...seeded.assessment, overall_match: undefined, classification: "good_match" as const,
        strongest_evidence: ["Built order status APIs in Java"], recommendation: "Relevant API work; Kubernetes not shown." },
      evidence_sources: [{ quote: "Built order status APIs in Java", kind: "professional" as const, ref: "X2", record_name: "Example Consulting",
        statement_id: "X2.3", client_or_context: "Client: Northwind" }],
      profile_fingerprint: "abcdef1234567890", prompt_version: "job-match-v4", freshness: "current" as const,
    };
    const adapter = spiedAdapter({ getMatch: async () => discovered });
    renderAt("/matching?match=m-auto", adapter);
    const result = await screen.findByRole("region", { name: "Software Engineer II at Example Freight" });
    expect(adapter.getMatch).toHaveBeenCalledWith("m-auto");
    expect(within(result).getByText("Good match")).toBeInTheDocument();
    expect(result).toHaveTextContent("automatic (Job Discovery) · My Profile revision abcdef12 · instructions job-match-v4");
    expect(within(result).getByRole("heading", { name: "Strongest supporting experience" })).toBeInTheDocument();
    expect(result).toHaveTextContent("“Built order status APIs in Java” — Professional experience · Example Consulting · Client: Northwind");
  });
});
