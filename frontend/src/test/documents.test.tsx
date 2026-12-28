import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { MockInstance } from "vitest";
import { liveAdapter } from "../api/live";
import { createDemoAdapter } from "../demo/adapter";
import { renderAt, spiedAdapter } from "./render";

const file = (name: string, size = 2048) => {
  const f = new File(["%PDF-1.4 fictional"], name, { type: "application/octet-stream" });
  Object.defineProperty(f, "size", { value: size });
  return f;
};
// The visible title (buttons repeat it as screen-reader text).
const row = (title: string) => screen.getByText(title, { selector: "td strong" }).closest("tr")!;

afterEach(() => vi.unstubAllGlobals());

describe("Documents page", () => {
  it("is reachable from the navigation and lists resumes and cover letters with master status", async () => {
    renderAt("/", spiedAdapter());
    await userEvent.click(screen.getByRole("link", { name: "Documents" }));
    expect(await screen.findByRole("heading", { name: "Documents" })).toBeInTheDocument();
    const master = row("Jordan Sample — Resume");
    expect(within(master).getByText("Master")).toBeInTheDocument();
    expect(master).toHaveClass("row-master");
    expect(screen.getByText("Master resume:").parentElement).toHaveTextContent("Master resume: Jordan Sample — Resume");
    expect(within(screen.getByRole("main")).getByRole("link", { name: "Applications" })).toHaveAttribute("href", "/applications");
    expect(within(master).getByText("Resume")).toBeInTheDocument();
    expect(within(master).getByText("Version 2")).toBeInTheDocument();
    expect(within(master).getByText("PDF")).toBeInTheDocument();
    const letter = row("General cover letter");
    expect(within(letter).getByText("Cover letter")).toBeInTheDocument();
    expect(within(letter).getByText("DOCX")).toBeInTheDocument();
    expect(within(letter).queryByText("Master")).not.toBeInTheDocument();
  });

  it("shows an empty state", async () => {
    renderAt("/documents", spiedAdapter({ listDocuments: async () => [] }));
    expect(await screen.findByText(/No documents yet/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Upload your first document" })).toBeInTheDocument();
  });

  it("validates the upload form before sending anything", async () => {
    const adapter = spiedAdapter();
    renderAt("/documents", adapter);
    await userEvent.click(await screen.findByRole("button", { name: "Upload document" }));
    const form = screen.getByRole("form", { name: "Upload document" });
    await userEvent.click(within(form).getByRole("button", { name: "Upload" }));
    expect(within(form).getByText("Enter a title.")).toBeInTheDocument();
    const input = form.querySelector<HTMLInputElement>('input[type="file"]')!;
    await userEvent.upload(input, file("letter.rtf"), { applyAccept: false });
    expect(within(form).getByText("Choose a PDF or DOCX file.")).toBeInTheDocument();
    await userEvent.selectOptions(within(form).getByLabelText("Kind"), "cover_letter");
    await userEvent.upload(input, file("letter.doc"), { applyAccept: false });
    expect(within(form).getByText(/Save the cover letter as \.docx or PDF/)).toBeInTheDocument();
    await userEvent.upload(input, file("big.pdf", 6 * 1024 * 1024));
    await userEvent.click(within(form).getByRole("button", { name: "Upload" }));
    expect(within(form).getByText(/larger than 5 MB/)).toBeInTheDocument();
    expect(adapter.uploadDocument).not.toHaveBeenCalled();
  });

  it("uploads once, refreshes the list, and never marks the upload as master", async () => {
    let finish: () => void = () => {};
    const demo = createDemoAdapter();
    const adapter = spiedAdapter({
      uploadDocument: (kind, title, f) => new Promise((resolve) => { finish = () => resolve(demo.uploadDocument(kind, title, f)); }),
      listDocuments: () => demo.listDocuments(),
    });
    renderAt("/documents", adapter);
    await userEvent.click(await screen.findByRole("button", { name: "Upload document" }));
    const form = screen.getByRole("form", { name: "Upload document" });
    await userEvent.upload(form.querySelector<HTMLInputElement>('input[type="file"]')!, file("Résumé 2026.pdf"));
    expect(within(form).getByLabelText("Title")).toHaveValue("Résumé 2026"); // suggested from the file name
    const button = within(form).getByRole("button", { name: "Upload" });
    await userEvent.click(button);
    await userEvent.click(within(form).getByRole("button", { name: "Uploading…" })); // pending: disabled, ignored
    expect(adapter.uploadDocument).toHaveBeenCalledTimes(1);
    expect(adapter.uploadDocument).toHaveBeenCalledWith("resume", "Résumé 2026", expect.any(File));
    finish();
    expect(await screen.findByRole("status")).toHaveTextContent("Uploaded “Résumé 2026”.");
    // The table stays on screen while the list refreshes, so wait for the new row rather than assuming it's there.
    const added = (await screen.findByText("Résumé 2026", { selector: "strong" })).closest("tr")!;
    expect(within(added).getByText("Version 1")).toBeInTheDocument();
    expect(within(added).queryByText("Master")).not.toBeInTheDocument();
  });

  it("shows upload errors from the server and lets you try again", async () => {
    const adapter = spiedAdapter({
      uploadDocument: async () => { throw new Error("The document library is full (250 MB). Delete documents you no longer need first."); },
    });
    renderAt("/documents", adapter);
    await userEvent.click(await screen.findByRole("button", { name: "Upload document" }));
    const form = screen.getByRole("form", { name: "Upload document" });
    await userEvent.upload(form.querySelector<HTMLInputElement>('input[type="file"]')!, file("cv.pdf"));
    await userEvent.click(within(form).getByRole("button", { name: "Upload" }));
    expect(await within(form).findByText(/library is full/)).toBeInTheDocument();
    expect(within(form).getByRole("button", { name: "Upload" })).toBeEnabled();
  });

  it("lists versions and downloads exactly the one chosen, under the server's file name", async () => {
    const createUrl = vi.fn(() => "blob:test");
    const revoke = vi.fn();
    Object.assign(URL, { createObjectURL: createUrl, revokeObjectURL: revoke });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    const adapter = spiedAdapter();
    renderAt("/documents", adapter);
    await userEvent.click(await screen.findByRole("button", { name: "Manage Jordan Sample — Resume" }));
    const versions = await screen.findByRole("table", { name: "Versions of Jordan Sample — Resume" });
    const [, v2, v1] = within(versions).getAllByRole("row");
    expect(v2).toHaveTextContent("2 (current)PDF");
    expect(v1).toHaveTextContent("Jordan-Sample-Resume.pdf");
    expect(v1).toHaveTextContent("Uploaded");
    await userEvent.click(within(v1).getByRole("button", { name: "Download version 1" }));
    const detail = await vi.mocked(adapter.getDocument).mock.results[0].value;
    const version1 = detail.versions.find((v: { version_no: number }) => v.version_no === 1);
    expect(adapter.downloadDocumentVersion).toHaveBeenCalledWith(version1.id); // not the newer version 2
    await waitFor(() => expect(click).toHaveBeenCalled());
    expect(click.mock.instances[0]).toHaveProperty("download", "demo-placeholder-v1.txt");
    expect(revoke).toHaveBeenCalledWith("blob:test"); // the temporary object URL is released
    click.mockRestore();
  });

  it("reports a download that fails", async () => {
    const adapter = spiedAdapter({ downloadDocumentVersion: async () => { throw new Error("Document not found"); } });
    renderAt("/documents", adapter);
    await userEvent.click(await screen.findByRole("button", { name: /Download Jordan Sample — Resume version 2/ }));
    expect(await screen.findByText("Couldn't download version 2: Document not found")).toBeInTheDocument();
  });
});

describe("Managing documents (Stage 2C.8B)", () => {
  const manage = async (title: string) => {
    await userEvent.click(await screen.findByRole("button", { name: `Manage ${title}` }));
    return screen.findByRole("region", { name: `Manage ${title}` });
  };
  const masters = () => screen.getAllByText("Master").map((b) => b.closest("tr")!.querySelector("strong")!.textContent);
  let confirm: MockInstance<typeof window.confirm>;
  beforeEach(() => { confirm = vi.spyOn(window, "confirm").mockReturnValue(true); });
  afterEach(() => confirm.mockRestore());

  it("sets, replaces and clears masters, one per kind", async () => {
    const adapter = spiedAdapter();
    renderAt("/documents", adapter);
    const data = await manage("Data-focused resume");
    const make = within(data).getByRole("button", { name: /Make master resume/ });
    expect(make).toHaveTextContent("replaces “Jordan Sample — Resume”");
    await userEvent.click(make);
    expect(await within(data).findByRole("status")).toHaveTextContent("This is now your master resume.");
    await waitFor(() => expect(masters()).toEqual(["Data-focused resume"])); // the old master was replaced
    await userEvent.click(screen.getByRole("button", { name: "Close Data-focused resume" }));
    const letter = await manage("General cover letter");
    await userEvent.click(within(letter).getByRole("button", { name: "Make master cover letter" }));
    await waitFor(() => expect(masters().sort()).toEqual(["Data-focused resume", "General cover letter"])); // independent
    await userEvent.click(within(letter).getByRole("button", { name: "Clear master" }));
    await waitFor(() => expect(masters()).toEqual(["Data-focused resume"]));
    expect(adapter.updateDocument).toHaveBeenLastCalledWith(expect.any(String), { is_master: false });
  });

  it("uploads a new version, keeping the older ones, and explains an identical file", async () => {
    const adapter = spiedAdapter();
    renderAt("/documents", adapter);
    const panel = await manage("General cover letter");
    const input = within(panel).getByLabelText(/New version/);
    await userEvent.upload(input, file("Cover-Letter-2.docx", 15_000));
    await userEvent.click(within(panel).getByRole("button", { name: "Upload new version" }));
    expect(await within(panel).findByRole("status")).toHaveTextContent("Version 2 uploaded.");
    const versions = await within(panel).findByRole("table", { name: "Versions of General cover letter" });
    await waitFor(() => expect(within(versions).getAllByRole("row")).toHaveLength(3)); // header + v2 + v1
    expect(within(versions).getByText("Cover-Letter.docx")).toBeInTheDocument();
    await waitFor(() => expect(within(row("General cover letter")).getByText("Version 2")).toBeInTheDocument());
    await userEvent.upload(input, file("Cover-Letter-2.docx", 15_000));
    await userEvent.click(within(panel).getByRole("button", { name: "Upload new version" }));
    expect(await within(panel).findByText("This file is identical to the current version.")).toBeInTheDocument();
    await userEvent.upload(input, file("notes.txt"), { applyAccept: false });
    expect(within(panel).getByText("Choose a PDF or DOCX file.")).toBeInTheDocument();
    expect(adapter.uploadDocumentVersion).toHaveBeenCalledTimes(2);
  });

  it("renames a document and validates the title", async () => {
    const adapter = spiedAdapter();
    renderAt("/documents", adapter);
    const panel = await manage("Data-focused resume");
    await userEvent.click(within(panel).getByRole("button", { name: "Rename" }));
    const form = within(panel).getByRole("form", { name: "Rename document" });
    const input = within(form).getByLabelText("New title");
    await userEvent.clear(input);
    await userEvent.click(within(form).getByRole("button", { name: "Save title" }));
    expect(within(panel).getByText("Enter a title.")).toBeInTheDocument();
    expect(adapter.updateDocument).not.toHaveBeenCalled();
    await userEvent.type(input, "Analytics resume");
    await userEvent.click(within(form).getByRole("button", { name: "Save title" }));
    expect(await screen.findByText("Analytics resume", { selector: "strong" })).toBeInTheDocument();
    expect(adapter.updateDocument).toHaveBeenCalledWith(expect.any(String), { title: "Analytics resume" });
  });

  it("deletes only after confirmation, and never the master or the current version", async () => {
    const adapter = spiedAdapter();
    renderAt("/documents", adapter);
    const master = await manage("Jordan Sample — Resume");
    expect(within(master).getByRole("button", { name: /Delete document/ })).toBeDisabled();
    expect(within(master).getByText("Clear it as master before deleting it.")).toBeInTheDocument();
    const versions = await within(master).findByRole("table", { name: /Versions of/ });
    const [, current, older] = within(versions).getAllByRole("row");
    expect(within(current).queryByRole("button", { name: /Delete/ })).not.toBeInTheDocument(); // the current version
    // Version 1 is selected by a (fictional) application: the API refuses, and that is shown.
    await userEvent.click(within(older).getByRole("button", { name: "Delete version 1" }));
    expect(await within(master).findByText("An application has selected this version. Nothing was deleted.")).toBeInTheDocument();
    expect(within(versions).getAllByRole("row")).toHaveLength(3);
    await userEvent.click(screen.getByRole("button", { name: "Close Jordan Sample — Resume" }));

    const letter = await manage("General cover letter");
    confirm.mockReturnValue(false);
    await userEvent.click(within(letter).getByRole("button", { name: /Delete document/ }));
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining("all 1 version permanently"));
    expect(adapter.deleteDocument).not.toHaveBeenCalled(); // cancelled
    confirm.mockReturnValue(true);
    await userEvent.click(within(letter).getByRole("button", { name: /Delete document/ }));
    expect(await screen.findByText("Deleted “General cover letter”.")).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole("cell", { name: /General cover letter/ })).not.toBeInTheDocument());
  });

  it("deletes an earlier version that nothing selected, keeping the rest", async () => {
    const adapter = spiedAdapter();
    renderAt("/documents", adapter);
    const panel = await manage("Data-focused resume");
    await userEvent.upload(within(panel).getByLabelText(/New version/), file("Resume-Data-2.pdf", 30_000));
    await userEvent.click(within(panel).getByRole("button", { name: "Upload new version" }));
    await within(panel).findByText(/Version 2 uploaded/);
    await userEvent.click(await within(panel).findByRole("button", { name: "Delete version 1" }));
    expect(await within(panel).findByRole("status")).toHaveTextContent("Version 1 deleted.");
    const versions = within(panel).getByRole("table", { name: /Versions of/ });
    await waitFor(() => expect(within(versions).getAllByRole("row")).toHaveLength(2));
    expect(within(versions).getByText("Resume-Data-2.pdf")).toBeInTheDocument();
  });

  it("shows API errors, such as a refused deletion", async () => {
    const adapter = spiedAdapter({ deleteDocument: async () => { throw new Error("An application has selected this document. Nothing was deleted."); } });
    renderAt("/documents", adapter);
    const panel = await manage("Data-focused resume");
    await userEvent.click(within(panel).getByRole("button", { name: /Delete document/ }));
    expect(await within(panel).findByText(/An application has selected this document/)).toBeInTheDocument();
    expect(row("Data-focused resume")).toBeInTheDocument();
  });
});

describe("live document management requests", () => {
  it("uses the document endpoints with the security header and no names in URLs", async () => {
    const fetch = vi.fn(async (_url: string, _init?: RequestInit) => new Response("{}", { status: 200 }));
    vi.stubGlobal("fetch", fetch);
    await liveAdapter.updateDocument("d-1", { title: "Résumé privé", is_master: true });
    await liveAdapter.uploadDocumentVersion("d-1", new File(["x"], "Résumé v2.pdf"));
    await liveAdapter.deleteDocumentVersion("v-1");
    await liveAdapter.deleteDocument("d-1");
    expect(fetch.mock.calls.map(([url, init]) => [init?.method, url])).toEqual([
      ["PATCH", "/api/documents/d-1"],
      ["POST", "/api/documents/d-1/versions"],
      ["DELETE", "/api/documents/versions/v-1"],
      ["DELETE", "/api/documents/d-1"],
    ]);
    for (const [, init] of fetch.mock.calls) expect(init?.headers).toMatchObject({ "X-CareerOps-Request": "1" });
    expect(fetch.mock.calls[0][1]).toMatchObject({ body: JSON.stringify({ title: "Résumé privé", is_master: true }) });
    expect(fetch.mock.calls[1][1]).toMatchObject({ headers: {
      "Content-Type": "application/octet-stream", "X-Document-Filename": "R%C3%A9sum%C3%A9%20v2.pdf" } });
  });
});

describe("live document requests", () => {
  it("uploads the raw file with percent-encoded names in headers, never in the URL", async () => {
    const fetch = vi.fn(async (_url: string, _init?: RequestInit) => new Response("{}", { status: 201 }));
    vi.stubGlobal("fetch", fetch);
    const f = new File(["x"], "Résumé (final).pdf");
    await liveAdapter.uploadDocument("cover_letter", "Lettre — Jordan", f);
    const [url, init] = fetch.mock.calls[0];
    expect(url).toBe("/api/documents?kind=cover_letter");
    expect(init).toMatchObject({ method: "POST", body: f, headers: {
      "Content-Type": "application/octet-stream",
      "X-CareerOps-Request": "1",
      "X-Document-Title": "Lettre%20%E2%80%94%20Jordan",
      "X-Document-Filename": "R%C3%A9sum%C3%A9%20(final).pdf",
    } });
    expect(url).not.toMatch(/Lettre|R%C3%A9sum|final/);
  });

  it("downloads a version by its id and keeps the server's file name", async () => {
    const fetch = vi.fn(async () => new Response("bytes", { status: 200, headers: { "Content-Disposition": 'attachment; filename="Resume-v1.pdf"' } }));
    vi.stubGlobal("fetch", fetch);
    const { filename } = await liveAdapter.downloadDocumentVersion("v-1");
    expect(fetch).toHaveBeenCalledWith("/api/documents/versions/v-1/content", expect.anything());
    expect(filename).toBe("Resume-v1.pdf");
  });
});

describe("demo documents", () => {
  it("simulates uploads and downloads without any network request or stored bytes", async () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    const demo = createDemoAdapter();
    const before = (await demo.listDocuments()).length;
    const created = await demo.uploadDocument("resume", "Tailored resume", new File(["private bytes"], "cv.pdf"));
    expect(created).toMatchObject({ is_master: false, latest_version: { version_no: 1, original_filename: "cv.pdf", source: "upload" } });
    expect(JSON.stringify(created)).not.toContain("private bytes");
    expect(await demo.listDocuments()).toHaveLength(before + 1);
    const { blob, filename } = await demo.downloadDocumentVersion(created.latest_version.id);
    expect(filename).toBe("demo-placeholder-v1.txt");
    const text = await new Promise<string>((resolve) => {
      const reader = new FileReader(); // jsdom's Blob has no .text()
      reader.onload = () => resolve(reader.result as string);
      reader.readAsText(blob);
    });
    expect(text).toMatch(/demo placeholder/);
    await expect(demo.uploadDocument("resume", "x", new File(["x"], "cv.txt"))).rejects.toThrow("Choose a PDF or DOCX file.");
    expect(fetch).not.toHaveBeenCalled();
  });
});
