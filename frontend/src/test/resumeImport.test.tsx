import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { liveAdapter } from "../api/live";
import { createDemoAdapter } from "../demo/adapter";
import { resumeFileProblem } from "../pages/ResumeImport";
import type { DataAdapter, ResumeImportRequest } from "../types";
import { renderAt, spiedAdapter } from "./render";

// The spied adapter is "live" mode (file upload UI) backed by the demo's fictional profile and recorded extraction.
const user = () => userEvent.setup({ applyAccept: false });
const importCard = () => screen.getByRole("region", { name: /resume/i });
const pdf = (name = "jordan-sample.pdf", size = 2048) => new File([new Uint8Array(size)], name, { type: "application/pdf" });

async function openImport(adapter: DataAdapter = spiedAdapter()) {
  renderAt("/profile", adapter);
  await screen.findByRole("form", { name: "Contact information" });
  await userEvent.click(screen.getByRole("button", { name: "Import resume" }));
  return adapter;
}

async function extract(adapter: DataAdapter = spiedAdapter()) {
  await openImport(adapter);
  await user().upload(screen.getByLabelText("Resume file (PDF or DOCX)"), pdf());
  await userEvent.click(screen.getByRole("button", { name: "Extract information" }));
  await screen.findByRole("heading", { name: "Review resume import" });
  return adapter;
}

const action = (name: string) => screen.getByRole("combobox", { name: `Action for ${name}` });
const LINKEDIN = "LinkedIn: https://linkedin.com/in/jordan-sample-demo";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("resume import", () => {
  it("validates the chosen file before uploading and shows its details", async () => {
    await openImport();
    const input = screen.getByLabelText("Resume file (PDF or DOCX)");
    const extractButton = screen.getByRole("button", { name: "Extract information" });
    expect(extractButton).toBeDisabled();
    await user().upload(input, new File(["x"], "notes.txt", { type: "text/plain" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Choose a PDF or DOCX file.");
    expect(extractButton).toBeDisabled();
    await user().upload(input, new File(["x"], "old.doc"));
    expect(screen.getByRole("alert")).toHaveTextContent("Legacy .doc files aren't supported");
    await user().upload(input, pdf("huge.pdf", 5 * 1024 * 1024 + 1));
    expect(screen.getByRole("alert")).toHaveTextContent("larger than 5 MB");
    await user().upload(input, pdf("Resume Final.docx", 300 * 1024));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByText("Resume Final.docx")).toBeInTheDocument();
    expect(screen.getByText("Word document (DOCX)")).toBeInTheDocument();
    expect(screen.getByText("300 KB")).toBeInTheDocument();
    expect(extractButton).toBeEnabled();
  });

  it("shows extraction progress, then the review with conflicts, evidence and uncertain items", async () => {
    let finish!: () => void;
    const base = createDemoAdapter();
    const adapter = spiedAdapter({ previewResume: async (f) => { await new Promise<void>((r) => (finish = r)); return base.previewResume(f); } });
    await openImport(adapter);
    await user().upload(screen.getByLabelText("Resume file (PDF or DOCX)"), pdf());
    await userEvent.click(screen.getByRole("button", { name: "Extract information" }));
    expect(screen.getByRole("status")).toHaveTextContent("Reading your resume…");
    expect(screen.getByRole("button", { name: "Extract information" })).toBeDisabled();
    expect(adapter.previewResume).toHaveBeenCalledWith(expect.any(File));
    finish();
    await screen.findByRole("heading", { name: "Review resume import" });

    for (const h of ["1. Contact information", "2. Professional links", "3. Education", "4. Employment history", "5. Skills", "6. Unrecognized or uncertain information"]) {
      expect(screen.getByRole("heading", { name: h })).toBeInTheDocument();
    }
    // Existing value vs resume value: the saved one is kept unless the user chooses otherwise.
    const phone = screen.getByLabelText("Phone number from resume").closest("li")!;
    expect(within(phone).getByText(/In your profile: \+1 555 010 0199/)).toBeInTheDocument();
    expect(action("Phone number")).toHaveValue("keep");
    expect(within(screen.getByLabelText("First name from resume").closest("li")!).getByText("Already in your profile")).toBeInTheDocument();
    // New items are included, likely duplicates and uncertain items are not.
    expect(action(LINKEDIN)).toHaveValue("add");
    expect(action("SQL")).toHaveValue("add");
    expect(action("Python")).toHaveValue("skip");
    expect(screen.getByText(/Possibly already in your profile: Software Engineer at Fictional Analytics Co\./)).toBeInTheDocument();
    const volunteer = action("Volunteer Developer · Example Food Bank").closest("li")!;
    expect(action("Volunteer Developer · Example Food Bank")).toHaveValue("skip");
    expect(within(volunteer).getByText("Needs review")).toBeInTheDocument();
    expect(within(volunteer).getByText("Only one date was found for this role.")).toBeInTheDocument();
    expect(within(volunteer).getByText(/Volunteer Developer, Example Food Bank\s+2017/)).toBeInTheDocument(); // source text
    expect(screen.getByText("Fictional Hackathon, first place (2019)")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Review changes (4 selected)" })).toBeInTheDocument();
  });

  it("edits a suggestion, includes and excludes items, and imports exactly the selection", async () => {
    const adapter = await extract();
    await userEvent.click(screen.getByRole("button", { name: "Edit Volunteer Developer · Example Food Bank" }));
    const form = screen.getByRole("form", { name: "Edit Volunteer Developer · Example Food Bank" });
    await userEvent.clear(within(form).getByLabelText("Job title *"));
    await userEvent.type(within(form).getByLabelText("Job title *"), "Volunteer Web Developer");
    await userEvent.click(within(form).getByRole("button", { name: "Use these values" }));
    await userEvent.selectOptions(action("Volunteer Web Developer · Example Food Bank"), "add");
    await userEvent.selectOptions(action("SQL"), "skip");
    await userEvent.selectOptions(action("Phone number"), "replace");
    await userEvent.clear(screen.getByLabelText("Phone number from resume"));
    await userEvent.type(screen.getByLabelText("Phone number from resume"), "+1 555 010 0124");
    await userEvent.selectOptions(action("Software Engineer · Fictional Analytics Co."), "update");

    await userEvent.click(screen.getByRole("button", { name: "Review changes (6 selected)" }));
    expect(await screen.findByRole("heading", { name: "Confirm import" })).toBeInTheDocument();
    expect(screen.getByText("Contact information: replace Phone number")).toBeInTheDocument();
    expect(screen.getByText("Employment history: add 1, update 1")).toBeInTheDocument();
    expect(screen.getByText("Skills: add 2")).toBeInTheDocument();
    expect(screen.getByText("Education: no changes")).toBeInTheDocument();
    expect(adapter.importResume).not.toHaveBeenCalled(); // nothing is written before confirming

    await userEvent.click(screen.getByRole("button", { name: "Confirm import" }));
    expect(await screen.findByText("Imported 6 items from your resume.")).toBeInTheDocument();
    const req = vi.mocked(adapter.importResume).mock.calls[0][0];
    expect(req.contact).toEqual({ phone: "+1 555 010 0124" });
    expect(req.links).toEqual([{ action: "add", record: expect.objectContaining({ kind: "linkedin" }) }]);
    expect(req.skills.map((s) => s.record.name)).toEqual(["Redis", "FastAPI"]);
    expect(req.experience).toEqual([
      { action: "update", target_id: expect.any(String), record: expect.objectContaining({ title: "Software Engineer" }) },
      { action: "add", record: expect.objectContaining({ title: "Volunteer Web Developer", employer: "Example Food Bank" }) },
    ]);
    // Back on My profile with the saved values (the contact form shows the imported phone).
    expect(screen.queryByRole("heading", { name: "Confirm import" })).not.toBeInTheDocument();
    expect(within(screen.getByRole("form", { name: "Contact information" })).getByLabelText("Phone number")).toHaveValue("+1 555 010 0124");
    expect(within(screen.getByRole("region", { name: "Professional experience" })).getByText("Volunteer Web Developer")).toBeInTheDocument();
    expect(within(screen.getByRole("region", { name: "Professional links" })).getByText("https://linkedin.com/in/jordan-sample-demo")).toBeInTheDocument();
  });

  it("keeps the review after a failed save and retries with the same idempotency key", async () => {
    const base = createDemoAdapter();
    let fail = true;
    const adapter = await extract(spiedAdapter({
      importResume: async (r) => {
        if (fail) { fail = false; throw new Error("Cannot reach the CareerOps API. Is the backend running?"); }
        return base.importResume(r);
      },
    }));
    await userEvent.click(screen.getByRole("button", { name: /Review changes/ }));
    await userEvent.click(screen.getByRole("button", { name: "Confirm import" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Nothing was imported: Cannot reach the CareerOps API");
    expect(screen.queryByText(/Imported \d+ item/)).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText("Imported 4 items from your resume.")).toBeInTheDocument();
    const keys = vi.mocked(adapter.importResume).mock.calls.map((c) => (c[0] as ResumeImportRequest).idempotency_key);
    expect(keys).toHaveLength(2);
    expect(keys[0]).toBe(keys[1]);
  });

  it("refreshes completeness after importing into an empty profile", async () => {
    const base = createDemoAdapter();
    const p = await base.getApplicantProfile();
    for (const c of ["links", "education", "experience", "skills"] as const) {
      for (const r of p[c]) await base.deleteProfileRecord(c, r.id);
    }
    await base.updateApplicantProfile({ first_name: null, last_name: null, email: null, phone: null, city: null, region: null, work_authorized_us: null });
    await extract(spiedAdapter({ getApplicantProfile: base.getApplicantProfile, previewResume: base.previewResume, importResume: base.importResume }));
    expect(screen.getByText("Your profile has 0 of 6 sections completed.")).toBeInTheDocument();
    expect(action("First name")).toHaveValue("add");
    expect(action("Example State University")).toHaveValue("add");
    await userEvent.click(screen.getByRole("button", { name: /Review changes/ }));
    await userEvent.click(screen.getByRole("button", { name: "Confirm import" }));
    expect(await screen.findByText("Your profile has 5 of 6 sections completed.")).toBeInTheDocument();
    expect(within(screen.getByRole("form", { name: "Contact information" })).getByLabelText("First name")).toHaveValue("Jordan");
    // Common application questions are never filled in by an import.
    expect(within(screen.getByRole("form", { name: "Common application questions" })).getByLabelText("Authorized to work in the United States")).toHaveValue("");
  });

  it("can be cancelled without changing anything", async () => {
    const adapter = await extract();
    vi.spyOn(window, "confirm").mockReturnValue(true);
    await userEvent.click(screen.getByRole("button", { name: "Cancel import" }));
    expect(screen.queryByRole("heading", { name: "Review resume import" })).not.toBeInTheDocument();
    expect(adapter.importResume).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Import resume" })).toBeInTheDocument();
  });
});

describe("demo resume import", () => {
  it("uses a recorded fictional extraction, imports into the demo profile, and makes no network requests", async () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    renderAt("/profile", createDemoAdapter());
    await screen.findByRole("form", { name: "Contact information" });
    await userEvent.click(screen.getByRole("button", { name: "Import resume" }));
    expect(within(importCard()).getByText(/No file is uploaded or read/)).toBeInTheDocument();
    expect(screen.queryByLabelText("Resume file (PDF or DOCX)")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Use the sample resume" }));
    await screen.findByRole("heading", { name: "Review resume import" });
    expect(screen.getByText(/prerecorded extraction of a fictional resume/)).toBeInTheDocument();
    await userEvent.selectOptions(action("Redis"), "skip");
    await userEvent.click(screen.getByRole("button", { name: "Review changes (3 selected)" }));
    await userEvent.click(screen.getByRole("button", { name: "Confirm import" }));
    expect(await screen.findByText("Imported 3 items from your resume.")).toBeInTheDocument();
    const saved = await createDemoAdapter().getApplicantProfile();
    expect(saved.links.map((l) => l.kind)).toContain("linkedin");
    expect(saved.skills.map((s) => s.name)).toEqual(expect.arrayContaining(["SQL", "FastAPI"]));
    expect(saved.skills.map((s) => s.name)).not.toContain("Redis");
    expect(fetch).not.toHaveBeenCalled();
  });

  it("is all or nothing and idempotent", async () => {
    const demo = createDemoAdapter();
    const before = await demo.getApplicantProfile();
    const bad: ResumeImportRequest = {
      idempotency_key: "k1", contact: { city: "Lakeside" }, education: [], experience: [], skills: [],
      links: [{ action: "add", record: { kind: "github", url: "https://github.com/someone-else" } }],
    };
    await expect(demo.importResume(bad)).rejects.toThrow("already");
    expect((await demo.getApplicantProfile()).city).toBe(before.city); // the contact change was rolled back
    const ok = { ...bad, idempotency_key: "k2", links: [] };
    expect((await demo.importResume(ok)).replayed).toBe(false);
    expect((await demo.importResume(ok)).replayed).toBe(true);
    await expect(demo.importResume({ ...ok, contact: { city: "Elsewhere" } })).rejects.toThrow("different selections");
  });
});

describe("resume import helpers and live endpoints", () => {
  it("checks file names and sizes", () => {
    expect(resumeFileProblem(pdf("a.PDF"))).toBeNull();
    expect(resumeFileProblem(pdf("a.docx"))).toBeNull();
    expect(resumeFileProblem(pdf("a.pdf", 0))).toBe("The file is empty.");
    expect(resumeFileProblem(pdf("a.rtf"))).toBe("Choose a PDF or DOCX file.");
  });

  it("posts the raw file for preview and JSON for import", async () => {
    const fetch = vi.fn(async (_url: string, _init?: RequestInit) => new Response("{}", { status: 200 }));
    vi.stubGlobal("fetch", fetch);
    const file = pdf();
    await liveAdapter.previewResume(file);
    await liveAdapter.importResume({ idempotency_key: "k", contact: {}, links: [], education: [], experience: [], skills: [] });
    expect(fetch.mock.calls[0][0]).toBe("/api/applicant-profile/resume/preview");
    expect(fetch.mock.calls[0][1]).toMatchObject({ method: "POST", body: file, headers: { "Content-Type": "application/octet-stream", "X-CareerOps-Request": "1" } });
    expect(fetch.mock.calls[1][0]).toBe("/api/applicant-profile/resume/import");
    expect(fetch.mock.calls[1][1]).toMatchObject({ method: "POST", headers: { "Content-Type": "application/json" } });
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2));
  });
});
