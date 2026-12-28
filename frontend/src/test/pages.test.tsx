import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { renderAt, spiedAdapter } from "./render";
import { today } from "../dates";

const strip = () => screen.getByRole("list", { name: "Totals" });
const nextSteps = () => screen.getByRole("region", { name: "Job search and preparation" });

describe("Dashboard", () => {
  it("lists what to do next, each linked to its workflow, with follow-ups and compact totals", async () => {
    renderAt("/", spiedAdapter());
    await waitFor(() => expect(strip()).toHaveTextContent("10 saved jobs"));
    expect(strip()).toHaveTextContent("1 preparing");
    expect(strip()).toHaveTextContent("7 submitted (5 active)"); // drafts are never counted as submitted
    const steps = nextSteps();
    expect(within(steps).getByText(/saved jobs not started/).closest("li")).toHaveTextContent("2 saved jobs not started");
    expect(within(steps).getByRole("link", { name: "Prepare an application" })).toHaveAttribute("href", "/jobs");
    expect(within(steps).getByRole("link", { name: "Review new jobs" })).toHaveAttribute("href", "/discovery");
    expect(within(steps).getByText(/new jobs? matching your preferences/)).toBeInTheDocument();
    expect(within(steps).getByRole("link", { name: /1 application in preparation/ })).toHaveAttribute("href", "/applications");
    const upcoming = screen.getByRole("region", { name: "Upcoming interviews and follow-ups" });
    // Soonest follow-up first (offer at +1 day).
    expect(within(upcoming).getAllByRole("listitem")[0]).toHaveTextContent("Tidewater Robotics");
  });

  it("keeps overdue follow-ups visible at the top", async () => {
    const base = spiedAdapter();
    const yesterday = new Date(Date.now() - 86_400_000).toLocaleDateString("en-CA");
    renderAt("/", spiedAdapter({
      listApplications: async (f, l, o) => {
        const rows = await base.listApplications(f, l, o);
        return f.status === "preparing" ? rows : rows.map((a, i) => (i === 0 ? { ...a, status: "applied", follow_up_date: yesterday } : a));
      },
    }));
    const item = (await screen.findByText("Follow-up overdue")).closest("li")!;
    expect(item).toHaveTextContent(/1 day overdue/);
    const upcoming = screen.getByRole("region", { name: "Upcoming interviews and follow-ups" });
    expect(within(upcoming).getAllByRole("listitem")[0]).toBe(item);  // the earliest date comes first
    expect(within(item).getByRole("link", { name: "Open application" })).toHaveAttribute("href", expect.stringMatching(/^\/applications\/(?!drafts)/));
  });

  it("shows zero counts and the next step when there is no data", async () => {
    renderAt("/", spiedAdapter({ listJobs: async () => [], listApplications: async () => [] }));
    expect(await screen.findByText("No upcoming interviews or follow-ups.")).toBeInTheDocument();
    expect(strip()).toHaveTextContent("0 saved jobs");
    expect(strip()).toHaveTextContent("0 submitted");
    expect(within(nextSteps()).queryByText(/saved jobs? not started/)).not.toBeInTheDocument();
  });

  it("Add job action opens the job form on the Saved jobs page", async () => {
    renderAt("/", spiedAdapter());
    expect(await within(screen.getByRole("main")).findByRole("link", { name: "Discover jobs" })).toHaveAttribute("href", "/discovery");
    await userEvent.click(within(screen.getByRole("main")).getByRole("link", { name: "Add job" }));
    expect(await screen.findByRole("form", { name: "Add a job opportunity" })).toBeInTheDocument();
  });

  it("shows an error with retry when loading fails", async () => {
    let fail = true;
    const adapter = spiedAdapter();
    const real = adapter.listJobs;
    adapter.listJobs = vi.fn((l, o) => (fail ? Promise.reject(new Error("Cannot reach the CareerOps API.")) : real(l, o)));
    renderAt("/", adapter);
    expect(await screen.findByRole("alert")).toHaveTextContent("Cannot reach the CareerOps API.");
    fail = false;
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(strip()).toHaveTextContent("10 saved jobs"));
  });
});

describe("Saved jobs", () => {
  it("creates a job with trimmed values and shows it unapplied", async () => {
    const adapter = spiedAdapter();
    renderAt("/jobs", adapter);
    await userEvent.click(await screen.findByRole("button", { name: "Add job" }));
    await userEvent.type(screen.getByLabelText("Company *"), "  Acme Test Corp ");
    await userEvent.type(screen.getByLabelText("Title *"), "QA Engineer");
    await userEvent.type(screen.getByLabelText("Posting URL"), "https://example.com/acme");
    await userEvent.click(screen.getByRole("button", { name: "Save job" }));
    expect(adapter.createJob).toHaveBeenCalledWith({
      company: "Acme Test Corp", title: "QA Engineer", location: null,
      posting_url: "https://example.com/acme", description: null, notes: null,
    });
    const row = (await screen.findByText("Acme Test Corp")).closest("tr")!;
    expect(within(row).getByRole("button", { name: /^Prepare application/ })).toHaveClass("btn-primary");
    expect(within(row).getByRole("button", { name: /^Mark as applied/ })).toBeInTheDocument();
    expect(within(row).queryByRole("link", { name: /record application/i })).not.toBeInTheDocument();
    expect(within(row).queryByText("Applied")).not.toBeInTheDocument();
  });

  it("validates required fields before calling the API and surfaces server errors", async () => {
    const adapter = spiedAdapter({ createJob: () => Promise.reject(new Error("posting_url: Input should be a valid URL")) });
    renderAt("/jobs", adapter);
    await userEvent.click(await screen.findByRole("button", { name: "Add job" }));
    await userEvent.click(screen.getByRole("button", { name: "Save job" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Company and title are required.");
    expect(adapter.createJob).not.toHaveBeenCalled();
    await userEvent.type(screen.getByLabelText("Company *"), "X");
    await userEvent.type(screen.getByLabelText("Title *"), "Y");
    await userEvent.click(screen.getByRole("button", { name: "Save job" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("posting_url: Input should be a valid URL");
  });

  it("empty filter results offer a way to clear the filters", async () => {
    renderAt("/jobs", spiedAdapter());
    await screen.findByText("Kestrel Data Co.");
    await userEvent.type(screen.getByRole("searchbox"), "no such company");
    await userEvent.click(screen.getByRole("button", { name: "Show all saved jobs" }));
    expect(screen.getByRole("searchbox")).toHaveValue("");
    expect(screen.getByText("Lumen Harbor Labs")).toBeInTheDocument();
  });

  it("shows jobs not started by default, and filters by search text and application state", async () => {
    renderAt("/jobs", spiedAdapter());
    await screen.findByText("Kestrel Data Co.");
    expect(screen.getAllByRole("row")).toHaveLength(3); // header + 2 jobs without a draft or an application
    expect(screen.queryByText("Lumen Harbor Labs")).not.toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("Show"), "all");
    expect(window.location.search).toBe("?show=all");
    await userEvent.type(screen.getByRole("searchbox"), "kestrel");
    expect(screen.getAllByRole("row")).toHaveLength(2); // header + 1
    await userEvent.clear(screen.getByRole("searchbox"));
    await userEvent.selectOptions(screen.getByLabelText("Show"), "preparing");
    expect(screen.getAllByRole("row")).toHaveLength(2); // header + the draft
  });
});

describe("Applications", () => {
  it("requires explicit submission confirmation before recording an application", async () => {
    const adapter = spiedAdapter();
    const job = (await adapter.listJobs(50, 0)).find((j) => j.company === "Pinecrest Fintech")!;
    renderAt("/applications?view=submitted", adapter);
    await userEvent.click(await screen.findByRole("button", { name: "Record application" }));
    expect(window.location.search).not.toContain("record"); // the form, then a choice of saved job
    await userEvent.selectOptions(await screen.findByLabelText("Saved job *"), job.id);
    const form = await screen.findByRole("form", { name: "Record a submitted application" });
    await waitFor(() => expect(within(form).getByLabelText("Saved job *")).toHaveDisplayValue("Pinecrest Fintech — API Engineer"));
    const submit = within(form).getByRole("button", { name: "Record application" });
    expect(submit).toBeDisabled();
    expect(adapter.createApplication).not.toHaveBeenCalled();

    await userEvent.click(within(form).getByRole("checkbox", { name: /I confirm I actually submitted/ }));
    await userEvent.click(submit);
    expect(adapter.createApplication).toHaveBeenCalledWith(expect.objectContaining({
      submission_confirmed: true, status: "applied", follow_up_date: null, notes: null,
    }));
    expect(await screen.findByText("Pinecrest Fintech")).toBeInTheDocument();
  });

  it("only offers saved jobs that have no application yet", async () => {
    renderAt("/applications?record=", spiedAdapter());
    const select = await screen.findByLabelText("Saved job *");
    expect(within(select).getAllByRole("option")).toHaveLength(4); // placeholder + 3 open jobs
  });

  it("ignores a preselected job that already has an application", async () => {
    const adapter = spiedAdapter();
    const [existing] = await adapter.listApplications({}, 1, 0);
    renderAt(`/applications?record=${existing.job_id}`, adapter);
    const select = await screen.findByLabelText("Saved job *");
    expect(select).toHaveDisplayValue("Select a saved job…");
    await userEvent.click(screen.getByRole("checkbox", { name: /I confirm/ }));
    await userEvent.click(screen.getByRole("button", { name: "Record application" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Choose the saved job you applied to.");
    expect(adapter.createApplication).not.toHaveBeenCalled();
  });

  it("rejects a follow-up date before the application date", async () => {
    const adapter = spiedAdapter();
    renderAt("/applications?view=submitted", adapter);
    await userEvent.click(await screen.findByRole("button", { name: /Edit Backend Engineer/ }));
    const date = screen.getByLabelText("Follow-up date");
    await userEvent.clear(date);
    await userEvent.type(date, "2000-01-01");
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Follow-up date cannot be before the application date.");
    expect(adapter.updateApplication).not.toHaveBeenCalled();
  });

  it("updates an application's status", async () => {
    const adapter = spiedAdapter();
    renderAt("/applications?view=submitted", adapter);
    await userEvent.click(await screen.findByRole("button", { name: /Edit Data Engineer at Cedarline Health/ }));
    const edit = screen.getByRole("form", { name: /Edit application/ });
    await userEvent.selectOptions(within(edit).getByLabelText("Status"), "interviewing");
    await userEvent.click(screen.getByRole("button", { name: "Save changes" }));
    expect(adapter.updateApplication).toHaveBeenCalledWith(expect.any(String), expect.objectContaining({ status: "interviewing" }));
    const row = (await screen.findByText("Cedarline Health")).closest("tr")!;
    expect(within(row).getByText("Interviewing")).toBeInTheDocument();
  });

  it("filters by status, company, and date and paginates", async () => {
    const adapter = spiedAdapter();
    renderAt("/applications?view=submitted", adapter);
    await screen.findByText("Lumen Harbor Labs");
    const filters = screen.getByRole("form", { name: "Filter applications" });
    await userEvent.selectOptions(within(filters).getByLabelText("Status"), "interviewing");
    await userEvent.type(within(filters).getByLabelText("Company"), "saltmarsh");
    await userEvent.type(within(filters).getByLabelText("Applied from"), "2000-01-01");
    await userEvent.click(within(filters).getByRole("button", { name: "Apply filters" }));
    expect(adapter.listApplications).toHaveBeenLastCalledWith(
      { status: "interviewing", company: "saltmarsh", applied_from: "2000-01-01", applied_to: "" }, 21, 0,
    );
    await waitFor(() => expect(screen.getAllByRole("row")).toHaveLength(2));
    expect(screen.getByText("Saltmarsh Energy")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
  });

  it("offers no Delete action for submitted applications (they are a record; the API refuses)", async () => {
    const adapter = spiedAdapter();
    renderAt("/applications?view=submitted", adapter);
    expect(await screen.findByRole("button", { name: /Edit Data Engineer at Cedarline Health/ })).toBeInTheDocument();
    expect(screen.getAllByRole("row").length).toBeGreaterThan(1);
    expect(screen.queryByRole("button", { name: /Delete/ })).not.toBeInTheDocument();
    expect(adapter.deleteApplication).not.toHaveBeenCalled();
  });

  async function changeStatus(row: RegExp, status: string) {
    await userEvent.click(await screen.findByRole("button", { name: row }));
    const form = screen.getByRole("form", { name: /Edit application/ });
    await userEvent.selectOptions(within(form).getByLabelText("Status"), status);
    await userEvent.click(within(form).getByRole("button", { name: "Save changes" }));
  }

  it("returns to the previous page, keeping filters, when an edit empties the current page", async () => {
    const adapter = spiedAdapter();
    // Seed has 2 "applied" rows; 19 more (applied today) make 21, so page 2 holds only the oldest: Cedarline.
    for (let i = 0; i < 19; i++) {
      const job = await adapter.createJob({ company: `Filler ${i}`, title: "Dev" });
      await adapter.createApplication({
        job_id: job.id, submission_confirmed: true, status: "applied", applied_date: today(), follow_up_date: null, notes: null,
      });
    }
    renderAt("/applications?view=submitted", adapter);
    await screen.findByText("Filler 0");
    await userEvent.selectOptions(screen.getByLabelText("Status"), "applied");
    await userEvent.click(screen.getByRole("button", { name: "Apply filters" }));
    await userEvent.click(await screen.findByRole("button", { name: "Next" }));
    await changeStatus(/Edit Data Engineer at Cedarline Health/, "interviewing"); // no longer matches the filter

    await waitFor(() => expect(screen.getByText("Page 1")).toBeInTheDocument());
    await waitFor(() => expect(screen.getAllByRole("row")).toHaveLength(21)); // header + 20
    expect(adapter.listApplications).toHaveBeenLastCalledWith(expect.objectContaining({ status: "applied" }), 21, 0);
    expect(screen.getByLabelText("Status")).toHaveValue("applied");
  });

  it("stays on page 1 when an edit removes its last row from the filter", async () => {
    const adapter = spiedAdapter();
    renderAt("/applications?view=submitted", adapter);
    await screen.findByText("Lumen Harbor Labs");
    await userEvent.selectOptions(screen.getByLabelText("Status"), "offer");
    await userEvent.click(screen.getByRole("button", { name: "Apply filters" }));
    await changeStatus(/Edit Software Engineer, Platform at Tidewater Robotics/, "interviewing");
    expect(await screen.findByText("No applications match these filters.")).toBeInTheDocument();
    expect(screen.getByText("Page 1")).toBeInTheDocument();
    for (const [, , offset] of vi.mocked(adapter.listApplications).mock.calls) expect(offset).toBeGreaterThanOrEqual(0);
  });

  it("downloads the Excel export using the active filters", async () => {
    const blob = new Blob(["x"]);
    const adapter = spiedAdapter({ exportApplications: async () => ({ blob, filename: "applications_20261120.xlsx" }) });
    const createUrl = vi.fn(() => "blob:test");
    Object.assign(URL, { createObjectURL: createUrl, revokeObjectURL: vi.fn() });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    renderAt("/applications?view=submitted", adapter);
    await screen.findByText("Lumen Harbor Labs");
    await userEvent.selectOptions(screen.getByLabelText("Status"), "offer");
    await userEvent.click(screen.getByRole("button", { name: "Apply filters" }));
    await userEvent.click(screen.getByRole("button", { name: "Download Excel" }));
    expect(adapter.exportApplications).toHaveBeenCalledWith(expect.objectContaining({ status: "offer" }));
    expect(createUrl).toHaveBeenCalledWith(blob);
    expect(click).toHaveBeenCalled();
    click.mockRestore();
  });

  it("shows export errors", async () => {
    renderAt("/applications?view=submitted", spiedAdapter({ exportApplications: () => Promise.reject(new Error("Request failed (HTTP 500)")) }));
    await userEvent.click(await screen.findByRole("button", { name: "Download Excel" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Export failed: Request failed (HTTP 500)");
  });
});
