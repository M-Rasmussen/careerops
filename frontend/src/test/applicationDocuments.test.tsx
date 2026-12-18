import { cleanup, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { liveAdapter } from "../api/live";
import { createDemoAdapter } from "../demo/adapter";
import { today } from "../dates";
import type { ApplicationDocuments, DataAdapter } from "../types";
import { renderAt, spiedAdapter } from "./render";

const panel = (name: "Resume" | "Cover letter") => screen.getByRole("region", { name });

/** The Preparation page keeps application documents in a collapsed section (read when opened). */
async function openDocuments() {
  const summary = await screen.findByText("Application documents", { exact: false, selector: "summary" });
  if (!summary.closest("details")!.open) await userEvent.click(summary); // open by default once submitted
  await screen.findByRole("region", { name: "Resume" });
}

async function openDraft(adapter: DataAdapter, id?: string) {
  const draftId = id ?? (await adapter.listApplications({ status: "preparing" }, 50, 0))[0].id;
  renderAt(`/applications/drafts/${draftId}`, adapter);
  await openDocuments();
  return draftId;
}

async function pick(name: "Resume" | "Cover letter", document: RegExp, version?: RegExp) {
  const form = within(panel(name)).getByRole("form", { name: /^Choose / });
  await userEvent.selectOptions(within(form).getByLabelText(name), within(form).getByRole("option", { name: document }));
  const versionSelect = within(form).getByLabelText("Version");
  await waitFor(() => expect(versionSelect).toBeEnabled());
  if (version) await userEvent.selectOptions(versionSelect, within(versionSelect).getByRole("option", { name: version }));
  await userEvent.click(within(form).getByRole("button", { name: /Use this version/ }));
}

afterEach(() => vi.unstubAllGlobals());

describe("Application documents on the Preparation page", () => {
  it("points to the Documents page when the library is empty", async () => {
    await openDraft(spiedAdapter({ listDocuments: async () => [] }));
    expect(within(panel("Resume")).getByText("No resume selected.")).toBeInTheDocument();
    expect(within(panel("Resume")).getByRole("link", { name: /Upload one on the Documents page/ })).toHaveAttribute("href", "/documents");
    expect(within(panel("Cover letter")).getByText(/No cover letters yet/)).toBeInTheDocument();
    expect(screen.getByText(/CareerOps doesn't send documents to employers/)).toBeInTheDocument();
  });

  it("selects an exact older version, keeps it pinned, and survives a reload", async () => {
    const adapter = spiedAdapter();
    const draftId = await openDraft(adapter);
    const options = within(within(panel("Resume")).getByLabelText("Resume")).getAllByRole("option").map((o) => o.textContent);
    expect(options).toContain("Jordan Sample — Resume (master)"); // the master is marked, not preselected
    expect(within(panel("Resume")).getByText("No resume selected.")).toBeInTheDocument();

    await pick("Resume", /Jordan Sample — Resume/, /Version 1/);
    expect(await within(panel("Resume")).findByRole("status")).toHaveTextContent("Resume selected.");
    const detail = await adapter.getDocument((await adapter.listDocuments()).find((d) => d.is_master)!.id);
    const v1 = detail.versions.find((v) => v.version_no === 1)!;
    expect(adapter.selectApplicationDocument).toHaveBeenCalledWith(draftId, "resume", v1.id);
    await waitFor(() => expect(within(panel("Resume")).getByText(/^Version 1 · PDF/)).toBeInTheDocument());
    expect(within(panel("Resume")).getByText("Master")).toBeInTheDocument();
    expect(within(panel("Resume")).getByText("From your library")).toBeInTheDocument();
    expect(within(panel("Resume")).getByText(/A newer version \(2\) exists/)).toBeInTheDocument();

    // A newer upload and a master change elsewhere never move the selection.
    await adapter.uploadDocumentVersion(detail.id, new File(["x"], "Resume-v3.pdf"));
    const other = (await adapter.listDocuments()).find((d) => d.title === "Data-focused resume")!;
    await adapter.updateDocument(other.id, { is_master: true });
    cleanup();
    await openDraft(adapter, draftId);
    await waitFor(() => expect(within(panel("Resume")).getByText(/^Version 1 · PDF/)).toBeInTheDocument());
    expect(within(panel("Resume")).getByText(/A newer version \(3\) exists/)).toBeInTheDocument();
    expect(within(panel("Resume")).queryByText("Master")).not.toBeInTheDocument(); // no longer the master, still selected
  });

  it("selects a cover letter, replaces a resume and clears a selection without deleting anything", async () => {
    const adapter = spiedAdapter();
    await openDraft(adapter);
    await pick("Cover letter", /General cover letter/); // latest version by default
    await waitFor(() => expect(within(panel("Cover letter")).getByText(/^Version 1 · DOCX/)).toBeInTheDocument());
    await pick("Resume", /Jordan Sample — Resume/);
    await waitFor(() => expect(within(panel("Resume")).getByText("Jordan Sample — Resume", { selector: "strong" })).toBeInTheDocument());
    await pick("Resume", /Data-focused resume/);
    await waitFor(() => expect(within(panel("Resume")).getByText("Data-focused resume", { selector: "strong" })).toBeInTheDocument());
    expect(within(panel("Resume")).queryByText("Jordan Sample — Resume", { selector: "strong" })).not.toBeInTheDocument();
    expect(within(panel("Cover letter")).getByText("General cover letter", { selector: "strong" })).toBeInTheDocument(); // the other kind is untouched

    await userEvent.click(within(panel("Cover letter")).getByRole("button", { name: "Clear selected cover letter" }));
    expect(await within(panel("Cover letter")).findByText("No cover letter selected.")).toBeInTheDocument();
    expect((await adapter.listDocuments()).some((d) => d.title === "General cover letter")).toBe(true);
  });

  it("shows the application's own documents", async () => {
    const base = createDemoAdapter();
    const [lib] = await base.listDocuments();
    const own = { ...lib, id: "own-1", title: "Tailored resume", is_master: false, application_id: "x" };
    const adapter = spiedAdapter({
      getApplicationDocuments: async (id): Promise<ApplicationDocuments> => ({
        application_id: id, editable: true, own_documents: [own],
        selections: [{ kind: "resume", selected_at: lib.updated_at, version: own.latest_version, document: own }],
      }),
    });
    await openDraft(adapter);
    expect(within(panel("Resume")).getByText("This application's copy")).toBeInTheDocument();
    expect(within(panel("Resume")).getByRole("option", { name: "Tailored resume (this application's copy)" })).toBeInTheDocument();
  });

  it("keeps a submitted application's selection read-only", async () => {
    const adapter = spiedAdapter();
    const [draft] = await adapter.listApplications({ status: "preparing" }, 50, 0);
    const letter = (await adapter.listDocuments()).find((d) => d.kind === "cover_letter")!;
    await adapter.selectApplicationDocument(draft.id, "cover_letter", letter.latest_version.id);
    await adapter.createApplication({ job_id: draft.job_id, submission_confirmed: true, status: "applied",
      applied_date: today(), follow_up_date: null, notes: null }); // the draft becomes the submission
    await openDraft(adapter, draft.id);
    expect(screen.getByText(/recorded as submitted, so its document selection is kept/)).toBeInTheDocument();
    expect(within(panel("Cover letter")).getByText("General cover letter")).toBeInTheDocument();
    expect(within(panel("Cover letter")).getByRole("button", { name: /Download/ })).toBeInTheDocument();
    expect(screen.queryByRole("form", { name: /Choose/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Clear/ })).not.toBeInTheDocument();
  });

  it("sends one request at a time and shows API errors", async () => {
    let fail: (e: Error) => void = () => {};
    const adapter = spiedAdapter({ selectApplicationDocument: () => new Promise((_, reject) => { fail = reject; }) });
    await openDraft(adapter);
    await pick("Resume", /Data-focused resume/);
    const button = within(panel("Resume")).getByRole("button", { name: "Saving…" });
    expect(button).toBeDisabled();
    await userEvent.click(button);
    expect(adapter.selectApplicationDocument).toHaveBeenCalledTimes(1);
    fail(new Error("This application is recorded as submitted, so its document selection can't change."));
    expect(await within(panel("Resume")).findByText(/recorded as submitted/)).toBeInTheDocument();
    expect(within(panel("Resume")).getByRole("button", { name: "Use this version" })).toBeEnabled();
  });
});

describe("demo and live application-document requests", () => {
  it("the demo selects, replaces and clears in memory, following the API's rules, with no network", async () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    const demo = createDemoAdapter();
    const [draft] = await demo.listApplications({ status: "preparing" }, 50, 0);
    const [submitted] = await demo.listApplications({}, 50, 0);
    const docs = await demo.listDocuments();
    const resume = docs.find((d) => d.kind === "resume")!;
    const letter = docs.find((d) => d.kind === "cover_letter")!;
    const picked = await demo.selectApplicationDocument(draft.id, "resume", resume.latest_version.id);
    expect(picked.selections.map((s) => [s.kind, s.version.id])).toEqual([["resume", resume.latest_version.id]]);
    await expect(demo.selectApplicationDocument(draft.id, "resume", letter.latest_version.id)).rejects.toThrow("not a resume");
    await expect(demo.selectApplicationDocument(submitted.id, "resume", resume.latest_version.id)).rejects.toThrow("recorded as submitted");
    await expect(demo.deleteDocumentVersion(resume.latest_version.id)).rejects.toThrow(); // current, and now selected
    await demo.clearApplicationDocument(draft.id, "resume");
    expect((await demo.getApplicationDocuments(draft.id)).selections).toEqual([]);
    expect(fetch).not.toHaveBeenCalled();
  });

  it("live calls use the application-document endpoints with the security header", async () => {
    const fetch = vi.fn(async (_url: string, _init?: RequestInit) => new Response("{}", { status: 200 }));
    vi.stubGlobal("fetch", fetch);
    await liveAdapter.getApplicationDocuments("a-1");
    await liveAdapter.selectApplicationDocument("a-1", "cover_letter", "v-9");
    await liveAdapter.clearApplicationDocument("a-1", "resume");
    expect(fetch.mock.calls.map(([url, init]) => [init?.method ?? "GET", url])).toEqual([
      ["GET", "/api/applications/a-1/documents"],
      ["PUT", "/api/applications/a-1/documents/selection/cover_letter"],
      ["DELETE", "/api/applications/a-1/documents/selection/resume"],
    ]);
    for (const [, init] of fetch.mock.calls) expect(init?.headers).toMatchObject({ "X-CareerOps-Request": "1" });
    expect(fetch.mock.calls[1][1]).toMatchObject({ body: JSON.stringify({ version_id: "v-9" }) });
  });
});

describe("Application copies on the Preparation page (Stage 2C.9B.1)", () => {
  async function chooseSource(name: "Resume" | "Cover letter", document: RegExp, version?: RegExp) {
    const form = within(panel(name)).getByRole("form", { name: /^Choose / });
    await userEvent.selectOptions(within(form).getByLabelText(name), within(form).getByRole("option", { name: document }));
    const versionSelect = within(form).getByLabelText("Version");
    await waitFor(() => expect(versionSelect).toBeEnabled());
    if (version) await userEvent.selectOptions(versionSelect, within(versionSelect).getByRole("option", { name: version }));
  }
  const copies = (name: "Resume" | "Cover letter") => within(panel(name)).getByRole("heading", { name: "This application's copies" }).parentElement!;

  it("copies an exact library version, leaves it unselected and the source unchanged, then selects and versions the copy", async () => {
    const adapter = spiedAdapter();
    const draftId = await openDraft(adapter);
    const source = (await adapter.listDocuments()).find((d) => d.is_master)!;
    const sourceBefore = await adapter.getDocument(source.id);
    const v1 = sourceBefore.versions.find((v) => v.version_no === 1)!;

    await chooseSource("Resume", /Jordan Sample — Resume/, /Version 1/);
    expect(within(panel("Resume")).getByText("Chosen: “Jordan Sample — Resume” version 1 (from your library).")).toBeInTheDocument();
    await userEvent.click(within(panel("Resume")).getByRole("button", { name: "Create application copy" }));
    expect(await within(panel("Resume")).findByRole("status")).toHaveTextContent("Created this application's copy of “Jordan Sample — Resume” version 1.");
    expect(adapter.copyApplicationDocument).toHaveBeenCalledWith(draftId, v1.id);
    await waitFor(() => expect(within(copies("Resume")).getByText(/Application copy · latest version 1 · PDF/)).toBeInTheDocument());
    expect(within(panel("Resume")).getByText("No resume selected.")).toBeInTheDocument(); // not selected automatically
    expect(within(panel("Cover letter")).queryByText("This application's copies")).not.toBeInTheDocument();
    expect(await adapter.getDocument(source.id)).toEqual(sourceBefore); // the library document is unchanged
    expect((await adapter.listDocuments()).filter((d) => d.application_id)).toEqual([]); // copies aren't in the library

    // Library-only: no copy button for a copy, which is selected explicitly like any version.
    await chooseSource("Resume", /\(this application's copy\)/);
    expect(within(panel("Resume")).queryByRole("button", { name: "Create application copy" })).not.toBeInTheDocument();
    await userEvent.click(within(panel("Resume")).getByRole("button", { name: "Use this version" }));
    await waitFor(() => expect(within(panel("Resume")).getByText("This application's copy")).toBeInTheDocument());
    expect(within(panel("Resume")).getByText(/^Version 1 · PDF/)).toBeInTheDocument();

    // A new version of the copy is kept alongside version 1; the selection stays on version 1.
    const upload = within(copies("Resume")).getByRole("form", { name: "Upload new version of Jordan Sample — Resume" });
    await userEvent.upload(within(upload).getByLabelText(/New version/), new File(["tailored"], "Tailored-Resume.pdf"));
    await userEvent.click(within(upload).getByRole("button", { name: "Upload new version" }));
    expect(await within(copies("Resume")).findByRole("status")).toHaveTextContent("Version 2 uploaded. The selection doesn't change");
    await waitFor(() => expect(within(copies("Resume")).getByText(/latest version 2/)).toBeInTheDocument());
    expect(within(panel("Resume")).getByText(/^Version 1 · PDF/)).toBeInTheDocument();
    expect(within(panel("Resume")).getByText(/A newer version \(2\) exists/)).toBeInTheDocument();
    const own = (await adapter.getApplicationDocuments(draftId)).own_documents[0];
    const copyDetail = await adapter.getDocument(own.id);
    expect(copyDetail.versions.map((v) => [v.version_no, v.source, v.copied_from_version_id])).toEqual([[2, "upload", null], [1, "copied", v1.id]]);
    expect(await adapter.getDocument(source.id)).toEqual(sourceBefore); // still unchanged
  });

  it("copies a cover letter into the cover-letter panel", async () => {
    const adapter = spiedAdapter();
    await openDraft(adapter);
    await chooseSource("Cover letter", /General cover letter/);
    await userEvent.click(within(panel("Cover letter")).getByRole("button", { name: "Create application copy" }));
    await waitFor(() => expect(within(copies("Cover letter")).getByText(/Application copy · latest version 1 · DOCX/)).toBeInTheDocument());
    expect(within(panel("Resume")).queryByText("This application's copies")).not.toBeInTheDocument();
  });

  it("shows copy and upload errors", async () => {
    const adapter = spiedAdapter({
      copyApplicationDocument: async () => { throw new Error("Only library documents can be copied into an application."); },
    });
    await openDraft(adapter);
    await chooseSource("Resume", /Data-focused resume/);
    await userEvent.click(within(panel("Resume")).getByRole("button", { name: "Create application copy" }));
    expect(await within(panel("Resume")).findByText("Only library documents can be copied into an application.")).toBeInTheDocument();

    const base = spiedAdapter({ uploadDocumentVersion: async () => { throw new Error("This file is identical to the current version."); } });
    cleanup();
    const draftId = await openDraft(base);
    await base.copyApplicationDocument(draftId, (await base.listDocuments())[0].latest_version.id);
    cleanup();
    await openDraft(base, draftId);
    const upload = await within(panel("Resume")).findByRole("form", { name: /Upload new version of/ });
    await userEvent.upload(within(upload).getByLabelText(/New version/), new File(["x"], "again.pdf"));
    await userEvent.click(within(upload).getByRole("button", { name: "Upload new version" }));
    expect(await within(copies("Resume")).findByText("This file is identical to the current version.")).toBeInTheDocument();
    await userEvent.upload(within(upload).getByLabelText(/New version/), new File(["x"], "notes.txt"), { applyAccept: false });
    expect(within(copies("Resume")).getByText("Choose a PDF or DOCX file.")).toBeInTheDocument();
  });

  it("keeps a submitted application's copies read-only", async () => {
    const adapter = spiedAdapter();
    const [draft] = await adapter.listApplications({ status: "preparing" }, 50, 0);
    await adapter.copyApplicationDocument(draft.id, (await adapter.listDocuments())[0].latest_version.id);
    await adapter.createApplication({ job_id: draft.job_id, submission_confirmed: true, status: "applied",
      applied_date: today(), follow_up_date: null, notes: null });
    await openDraft(adapter, draft.id);
    expect(within(copies("Resume")).getByText(/Application copy · latest version 1/)).toBeInTheDocument();
    expect(screen.queryByRole("form", { name: /Upload new version/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Create application copy" })).not.toBeInTheDocument();
  });
});

describe("demo and live application copies", () => {
  it("the demo keeps copies independent and owned, enforces the API's rules, and cleans up with the draft", async () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    const demo = createDemoAdapter();
    const [draft] = await demo.listApplications({ status: "preparing" }, 50, 0);
    const job = await demo.createJob({ company: "Another Fictional Co", title: "Engineer" });
    const { application: other } = await demo.startApplicationDraft(job.id);
    const [submitted] = await demo.listApplications({}, 50, 0);
    const library = await demo.listDocuments();
    const resume = library.find((d) => d.kind === "resume")!;
    const copy = await demo.copyApplicationDocument(draft.id, resume.latest_version.id);
    expect(copy).toMatchObject({ application_id: draft.id, is_master: false, kind: "resume",
      latest_version: { version_no: 1, source: "copied", copied_from_version_id: resume.latest_version.id, sha256: resume.latest_version.sha256 } });
    expect(await demo.listDocuments()).toEqual(library); // the library is unchanged and doesn't list the copy
    expect((await demo.getApplicationDocuments(draft.id)).selections).toEqual([]); // not selected automatically
    const sourceBefore = await demo.getDocument(resume.id);
    await demo.uploadDocumentVersion(copy.id, new File(["x"], "Tailored.pdf"));
    expect(await demo.getDocument(resume.id)).toEqual(sourceBefore); // a new copy version leaves the source alone
    await expect(demo.copyApplicationDocument(draft.id, copy.latest_version.id)).rejects.toThrow("Only library documents");
    await expect(demo.selectApplicationDocument(other.id, "resume", copy.latest_version.id)).rejects.toThrow("another application");
    await expect(demo.copyApplicationDocument(submitted.id, resume.latest_version.id)).rejects.toThrow("recorded as submitted");
    await expect(demo.updateDocument(copy.id, { is_master: true })).rejects.toThrow("Only library documents can be the master");
    await expect(demo.deleteDocument(copy.id)).rejects.toThrow("belongs to an application");

    await demo.selectApplicationDocument(draft.id, "resume", copy.latest_version.id);
    await demo.deleteApplication(draft.id); // the draft's copies and selections go with it
    await expect(demo.getDocument(copy.id)).rejects.toThrow("Document not found");
    expect(await demo.listDocuments()).toHaveLength(library.length);
    expect(fetch).not.toHaveBeenCalled();
  });

  it("live copy uses the application-documents endpoint with the security header", async () => {
    const fetch = vi.fn(async (_url: string, _init?: RequestInit) => new Response("{}", { status: 201 }));
    vi.stubGlobal("fetch", fetch);
    await liveAdapter.copyApplicationDocument("a-1", "v-7");
    expect(fetch).toHaveBeenCalledWith("/api/applications/a-1/documents", expect.objectContaining({
      method: "POST", body: JSON.stringify({ source_version_id: "v-7" }), headers: expect.objectContaining({ "X-CareerOps-Request": "1" }),
    }));
  });
});

describe("Renaming and deleting application copies (Stage 2C.9B.2)", () => {
  const copies = (name: "Resume" | "Cover letter") => within(panel(name)).getByRole("heading", { name: "This application's copies" }).parentElement!;
  async function draftWithCopy(adapter: DataAdapter) {
    const [draft] = await adapter.listApplications({ status: "preparing" }, 50, 0);
    const source = (await adapter.listDocuments()).find((d) => d.is_master)!;
    const copy = await adapter.copyApplicationDocument(draft.id, source.latest_version.id);
    await openDraft(adapter, draft.id);
    await within(panel("Resume")).findByText("This application's copies");
    return { draft, source, copy };
  }
  let confirm: ReturnType<typeof vi.fn>;
  beforeEach(() => { confirm = vi.fn(() => true); vi.stubGlobal("confirm", confirm); });

  it("renames a copy without touching its library source", async () => {
    const adapter = spiedAdapter();
    const { source, copy } = await draftWithCopy(adapter);
    await userEvent.click(within(copies("Resume")).getByRole("button", { name: `Rename ${copy.title}` }));
    const form = within(copies("Resume")).getByRole("form", { name: `Rename ${copy.title}` });
    await userEvent.clear(within(form).getByLabelText("New title"));
    await userEvent.click(within(form).getByRole("button", { name: "Save title" }));
    expect(within(copies("Resume")).getByText("Enter a title.")).toBeInTheDocument();
    await userEvent.type(within(form).getByLabelText("New title"), "Tailored for Kestrel");
    await userEvent.click(within(form).getByRole("button", { name: "Save title" }));
    expect(await within(copies("Resume")).findByText("Tailored for Kestrel", { selector: "strong" })).toBeInTheDocument();
    expect(adapter.updateDocument).toHaveBeenCalledWith(copy.id, { title: "Tailored for Kestrel" });
    expect(within(panel("Resume")).getByRole("option", { name: "Tailored for Kestrel (this application's copy)" })).toBeInTheDocument();
    expect((await adapter.getDocument(source.id)).title).toBe(source.title);
  });

  it("deletes a copy only after confirmation, and not while it's selected", async () => {
    const adapter = spiedAdapter();
    const { draft, source, copy } = await draftWithCopy(adapter);
    const sourceBefore = await adapter.getDocument(source.id);
    await adapter.selectApplicationDocument(draft.id, "resume", copy.latest_version.id);
    cleanup();
    await openDraft(adapter, draft.id);
    const del = await within(panel("Resume")).findByRole("button", { name: `Delete copy ${copy.title}` });
    expect(del).toBeDisabled(); // selected: the selection is never cleared automatically
    expect(within(copies("Resume")).getByText(/clear or change the selection to delete it/)).toBeInTheDocument();

    await userEvent.click(within(panel("Resume")).getByRole("button", { name: "Clear selected resume" }));
    await waitFor(() => expect(del).toBeEnabled());
    confirm.mockReturnValueOnce(false);
    await userEvent.click(del);
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining("and all its versions permanently"));
    expect(adapter.deleteApplicationDocument).not.toHaveBeenCalled(); // cancelled: nothing happens
    await userEvent.click(del);
    expect(adapter.deleteApplicationDocument).toHaveBeenCalledWith(draft.id, copy.id);
    expect(await within(panel("Resume")).findByText(/Deleted this application's copy/)).toBeInTheDocument();
    await waitFor(() => expect(within(panel("Resume")).queryByText("This application's copies")).not.toBeInTheDocument());
    expect(await adapter.getDocument(source.id)).toEqual(sourceBefore);
  });

  it("shows the API's refusal", async () => {
    const adapter = spiedAdapter({
      deleteApplicationDocument: async () => { throw new Error("This copy is selected for this application. Clear or change the selection first."); },
    });
    const { copy } = await draftWithCopy(adapter);
    await userEvent.click(within(copies("Resume")).getByRole("button", { name: `Delete copy ${copy.title}` }));
    expect(await within(copies("Resume")).findByText(/Clear or change the selection first/)).toBeInTheDocument();
  });

  it("offers no rename or delete after submission", async () => {
    const adapter = spiedAdapter();
    const [draft] = await adapter.listApplications({ status: "preparing" }, 50, 0);
    await adapter.copyApplicationDocument(draft.id, (await adapter.listDocuments())[0].latest_version.id);
    await adapter.createApplication({ job_id: draft.job_id, submission_confirmed: true, status: "applied",
      applied_date: today(), follow_up_date: null, notes: null });
    await openDraft(adapter, draft.id);
    expect(within(copies("Resume")).queryByRole("button", { name: /Rename|Delete copy/ })).not.toBeInTheDocument();
  });

  it("the demo and the live adapter follow the same rules", async () => {
    const demo = createDemoAdapter();
    const [draft] = await demo.listApplications({ status: "preparing" }, 50, 0);
    const job = await demo.createJob({ company: "Another Fictional Co", title: "Engineer" });
    const { application: other } = await demo.startApplicationDraft(job.id);
    const library = await demo.listDocuments();
    const mine = await demo.copyApplicationDocument(draft.id, library[0].latest_version.id);
    const theirs = await demo.copyApplicationDocument(other.id, library[0].latest_version.id);
    await demo.updateDocument(mine.id, { title: "Renamed copy" });
    expect((await demo.getDocument(library[0].id)).title).toBe(library[0].title);
    await expect(demo.deleteApplicationDocument(draft.id, theirs.id)).rejects.toThrow("Document not found");
    await expect(demo.deleteApplicationDocument(draft.id, library[0].id)).rejects.toThrow("library document");
    await demo.selectApplicationDocument(draft.id, "resume", mine.latest_version.id);
    await expect(demo.deleteApplicationDocument(draft.id, mine.id)).rejects.toThrow("Clear or change the selection first");
    await demo.clearApplicationDocument(draft.id, "resume");
    await demo.deleteApplicationDocument(draft.id, mine.id);
    await expect(demo.getDocument(mine.id)).rejects.toThrow("Document not found");
    expect((await demo.getDocument(theirs.id)).application_id).toBe(other.id); // other applications' copies stay
    expect(await demo.listDocuments()).toEqual(library);
    await demo.createApplication({ job_id: job.id, submission_confirmed: true, status: "applied", applied_date: today(),
      follow_up_date: null, notes: null });
    await expect(demo.deleteApplicationDocument(other.id, theirs.id)).rejects.toThrow("recorded as submitted");
    await expect(demo.updateDocument(theirs.id, { title: "x" })).rejects.toThrow("submitted application");

    const fetch = vi.fn(async (_url: string, _init?: RequestInit) => new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetch);
    await liveAdapter.deleteApplicationDocument("a-1", "d-2");
    expect(fetch).toHaveBeenCalledWith("/api/applications/a-1/documents/d-2", expect.objectContaining({
      method: "DELETE", headers: expect.objectContaining({ "X-CareerOps-Request": "1" }),
    }));
  });
});
