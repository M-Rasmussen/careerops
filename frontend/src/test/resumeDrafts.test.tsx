import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ApiError } from "../api/errors";
import { liveAdapter } from "../api/live";
import { today } from "../dates";
import type { DataAdapter, DocumentDraft, GenerationStatus, ResumeDraftContent } from "../types";
import { renderAt, spiedAdapter } from "./render";

// --- Fictional fixtures (no real applicant data) ---

const CONTENT: ResumeDraftContent = {
  summary: [{ text: "Backend engineer who builds Python APIs.", facts: ["X1.1"] }],
  experience: [{ ref: "X1", bullets: [
    { text: "Built a FastAPI REST API handling 2,500 requests per second", facts: ["X1.1"] },
    { text: "Cut p95 latency from 800 ms to 120 ms", facts: ["X1.2"] },
  ] }],
  projects: [{ ref: "P1", bullets: [{ text: "Maintain a Go rate limiter with 300 GitHub stars", facts: ["P1.1", "P1.9"] }] }],
  skills: ["Python", "FastAPI"],
  education: ["E1"],
  omitted: ["X2"],
  gaps: [{ requirement: "Payments domain experience", note: "No payments work appears in the records." }],
};

function makeDraft(over: Partial<DocumentDraft> = {}): DocumentDraft {
  return {
    id: "draft-1", application_id: "", kind: "resume", status: "ready", model_id: "ollama:qwen3:8b",
    created_at: "2026-12-01T10:00:00Z", updated_at: "2026-12-01T10:01:00Z", error_type: null, error: null,
    blocking_issues: 1, warnings: 1, version: 1, editable: true, prompt_version: "resume-draft-v4", snapshot_version: 1,
    evidence: {
      experience: [
        { ref: "X1", record_id: "r1", name: "Lumen Ledger Inc.", title: "Senior Backend Engineer", dates: "Mar 2021 – Present",
          location: null, technologies: ["Python"], facts: [
            { id: "X1.1", kind: "accomplishment", text: "Designed and built a REST API in FastAPI handling 2,500 requests per second at peak" },
            { id: "X1.2", kind: "accomplishment", text: "Cut p95 query latency from 800 ms to 120 ms" }] },
        { ref: "X2", record_id: "r2", name: "Brightfield Analytics", title: "Software Engineer", dates: "2018 – 2021",
          location: null, technologies: [], facts: [{ id: "X2.1", kind: "accomplishment", text: "Built Django services" }] },
      ],
      projects: [{ ref: "P1", record_id: "r3", name: "Open Rate Limiter", title: "Maintainer", dates: "", location: null,
        technologies: ["Go"], facts: [{ id: "P1.1", kind: "accomplishment", text: "Token-bucket rate limiter for Go services" }] }],
      education: [{ ref: "E1", record_id: "r4", institution: "Fictional State University", degree: "B.S.", field_of_study: "CS", dates: "2018" }],
      skills: [{ name: "Python", category: "Technical" }],
    },
    generated: CONTENT,
    content: CONTENT,
    report: { issues: [
      { severity: "blocking", code: "unknown_fact", location: "projects[0].bullets[0]", message: "Cites P1.9, which don't exist." },
      { severity: "warning", code: "experience_omitted", location: "X2", message: "Employment at Brightfield Analytics is left out." },
    ] },
    approvals: [],
    usage: { provider: "ollama", model: "qwen3:8b", status: "succeeded", cost_status: "none", estimated_cost_usd: null,
      reported_cost_usd: null, input_tokens: 1400, output_tokens: 600 },
    ...over,
  };
}

const OFF: GenerationStatus = {
  cloud_configured: false, default_model: null, models: [], max_output_tokens: 4000,
  budget: { month: "2026-12", monthly_budget_usd: "5", max_cost_per_generation_usd: "0.25", reported_spent_usd: "0",
    estimated_spent_usd: "0", reserved_usd: "0", remaining_usd: "5" },
  privacy: { data_collection: "deny", zdr_required: false, disclosure: "Fictional disclosure text." },
};
const LOCAL: GenerationStatus = { ...OFF, default_model: "ollama:qwen3:8b",
  models: [{ id: "ollama:qwen3:8b", provider: "ollama", model: "qwen3:8b", local: true, available: true }] };

/** A live-mode adapter (demo data underneath) whose draft endpoints serve `drafts` and keep a server-side version. */
function adapterWith(drafts: DocumentDraft[], over: Partial<DataAdapter> = {}) {
  const store = new Map(drafts.map((d) => [d.id, d]));
  return spiedAdapter({
    getGenerationStatus: async () => OFF,
    listDocumentDrafts: async () => [...store.values()],
    getDocumentDraft: async (_a, id) => store.get(id)!,
    updateDocumentDraft: async (_a, id, version, content) => {
      const d = store.get(id)!;
      if (d.version !== version) throw new ApiError(409, "This draft was changed elsewhere (for example in another tab). Reload it first.");
      const saved = { ...d, version: d.version + 1, content, report: { issues: [] } };
      store.set(id, saved);
      return saved;
    },
    approveDocumentDraft: async (_a, id, version, ack) => {
      const d = store.get(id)!;
      if (d.status !== "ready" || d.version !== version) {
        throw new ApiError(409, "This draft changed after you reviewed it (for example in another tab). Reload it and review it again before approving.");
      }
      const issues = d.report?.issues ?? [];
      if (issues.some((i) => i.severity === "blocking")) throw new ApiError(422, "This draft has blocking findings.");
      const warnings = issues.filter((i) => i.severity === "warning").length;
      if (warnings && !ack) throw new ApiError(422, "Confirm you've reviewed the warnings.");
      const approval = { id: `approval-${version}`, draft_id: id, draft_version: version, approved_at: "2026-12-03T09:00:00Z",
        warnings, warnings_acknowledged: warnings > 0, documents: [] };
      store.set(id, { ...d, approvals: [approval, ...d.approvals] });
      return approval;
    },
    discardDocumentDraft: async (_a, id) => {
      const saved = { ...store.get(id)!, status: "discarded" as const, editable: false };
      store.set(id, saved);
      return saved;
    },
    ...over,
  });
}

const section = () => screen.getByRole("region", { name: "Edit résumé" });

async function open(adapter: DataAdapter, submitted = false) {
  const [app] = await adapter.listApplications({ status: "preparing" }, 50, 0);
  if (submitted) {
    await adapter.createApplication({ job_id: app.job_id, submission_confirmed: true, status: "applied", applied_date: today(),
      follow_up_date: null, notes: null });
  }
  renderAt(`/applications/drafts/${app.id}?tab=edit`, adapter);
  await screen.findByRole("region", { name: "Edit résumé" });
  return app.id;
}

let confirm: ReturnType<typeof vi.fn>;
beforeEach(() => { confirm = vi.fn(() => true); vi.stubGlobal("confirm", confirm); });
afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); });

describe("Resume draft review", () => {
  it("offers no generation of its own: new résumés come only from the workspace", async () => {
    const adapter = adapterWith([], { getGenerationStatus: async () => LOCAL });
    await open(adapter);
    expect(await within(section()).findByText(/No résumé yet\. Prepare one in the Résumé tab/)).toBeInTheDocument();
    expect(within(section()).queryByRole("button", { name: /Generate/ })).not.toBeInTheDocument();
    expect(within(section()).queryByLabelText("Model")).not.toBeInTheDocument();
    expect(adapter.createDocumentDraft).not.toHaveBeenCalled();
  });

  it("edits the workspace's current revision and says which one", async () => {
    const older = makeDraft({ id: "draft-0", created_at: "2026-11-30T10:00:00Z" });
    await open(adapterWith([older, makeDraft()]));
    expect(await within(section()).findByText(/Editing/)).toHaveTextContent("Editing Revision 2");
    expect(within(section()).queryByRole("combobox", { name: "Draft" })).not.toBeInTheDocument(); // no second draft picker
  });

  it("shows a ready draft with its checks, gaps, omissions, model and prompt version", async () => {
    await open(adapterWith([makeDraft()]));
    const s = section();
    expect(await within(s).findByText(/ollama:qwen3:8b · prompt resume-draft-v4/)).toBeInTheDocument();
    expect(within(s).getByRole("heading", { name: "Lumen Ledger Inc. · Senior Backend Engineer · Mar 2021 – Present" })).toBeInTheDocument();
    expect(within(s).getByRole("heading", { name: "Open Rate Limiter · Maintainer" })).toBeInTheDocument();
    expect(within(s).getByDisplayValue("Cut p95 latency from 800 ms to 120 ms")).toBeInTheDocument();
    const checks = within(s).getByRole("group", { name: "Checks" });
    expect(checks.tagName).toBe("DETAILS"); // collapsed by default: advisory, not in the way
    expect(checks).not.toHaveAttribute("open");
    expect(checks).toHaveTextContent("Checks: 2 to review (1 not supported by your evidence as written)");
    expect(checks).toHaveTextContent("Open Rate Limiter, bullet 1: Cites P1.9, which don't exist.");
    expect(checks).toHaveTextContent("Brightfield Analytics: Employment at Brightfield Analytics is left out.");
    expect(within(s).getByText("Python, FastAPI")).toBeInTheDocument();
    expect(within(s).getByText("B.S., CS, Fictional State University, 2018")).toBeInTheDocument();
    expect(within(s).getByText("Brightfield Analytics")).toBeInTheDocument(); // left out, by name
    expect(within(s).getByText(/No payments work appears in the records/)).toBeInTheDocument();
  });

  it("never calls a draft accurate just because the checks passed", async () => {
    await open(adapterWith([makeDraft({ report: { issues: [] } })]));
    expect(await within(section()).findByText(/Passing them isn't proof the résumé is accurate/)).toBeInTheDocument();
  });

  it("shows each citation's original evidence and flags citations the draft's evidence doesn't have", async () => {
    await open(adapterWith([makeDraft()]));
    const s = section();
    await within(s).findByText(/prompt resume-draft-v4/);
    const bullet = within(s).getAllByText("Evidence (X1.1)")[1].closest("details")!; // the first experience bullet's
    await userEvent.click(within(bullet).getByText("Evidence (X1.1)"));
    expect(within(bullet).getByText("Designed and built a REST API in FastAPI handling 2,500 requests per second at peak")).toBeVisible();
    expect(within(bullet).getByText("Lumen Ledger Inc. · Senior Backend Engineer · Mar 2021 – Present")).toBeVisible();
    expect(within(s).getByText("Cites P1.9, which this draft's evidence doesn't contain.")).toBeInTheDocument();
    const project = within(s).getByText("Evidence (P1.1, P1.9)").closest("details")!;
    await userEvent.click(within(project).getByText("Evidence (P1.1, P1.9)"));
    expect(within(project).getByText("Token-bucket rate limiter for Go services")).toBeVisible();
    expect(within(project).getByText("Not found in this draft's evidence")).toBeVisible();
  });

  it("shows the draft's recorded evidence only: neither the application's copy nor today's My Profile", async () => {
    const adapter = adapterWith([makeDraft({ snapshot_version: 0 })]);
    await open(adapter);
    expect(await within(section()).findByText(/written only from your saved My Profile as it was when it was generated/)).toBeInTheDocument();
    expect(await within(section()).findByDisplayValue("Cut p95 latency from 800 ms to 120 ms")).toBeInTheDocument();
    expect(adapter.getApplicantInfo).not.toHaveBeenCalled();
    expect(adapter.getApplicantProfile).not.toHaveBeenCalled();
  });

  it("saves an edit with its version, keeps the generated original, and never selects a document", async () => {
    const adapter = adapterWith([makeDraft()]);
    const appId = await open(adapter);
    const box = await within(section()).findByDisplayValue("Cut p95 latency from 800 ms to 120 ms");
    await userEvent.clear(box);
    await userEvent.type(box, "Reduced p95 query latency from 800 ms to 120 ms");
    expect(within(section()).getByText("Unsaved changes")).toBeInTheDocument();
    await userEvent.click(within(section()).getByRole("button", { name: "Save changes" }));
    expect(await within(section()).findByText("Saved. Checks re-run: nothing to review.")).toBeInTheDocument();
    const [, , version, content] = vi.mocked(adapter.updateDocumentDraft).mock.calls[0];
    expect(version).toBe(1);
    expect(content.experience[0].bullets[1]).toEqual({ text: "Reduced p95 query latency from 800 ms to 120 ms", facts: ["X1.2"] });
    expect(content.experience[0].bullets[0]).toEqual(CONTENT.experience[0].bullets[0]); // untouched text sent as it was
    expect(within(section()).getByText("Edited")).toBeInTheDocument();
    expect(within(section()).getByText("Generated text: Cut p95 latency from 800 ms to 120 ms")).toBeInTheDocument();
    for (const call of ["selectApplicationDocument", "copyApplicationDocument", "uploadDocument", "uploadDocumentVersion"] as const) {
      expect(adapter[call]).not.toHaveBeenCalled();
    }
    expect(appId).toBeTruthy();
    expect(adapter.downloadDocumentDraft).not.toHaveBeenCalled(); // saving never creates a document
  });

  it("refuses empty text before calling the server", async () => {
    const adapter = adapterWith([makeDraft()]);
    await open(adapter);
    await userEvent.clear(await within(section()).findByDisplayValue("Cut p95 latency from 800 ms to 120 ms"));
    await userEvent.click(within(section()).getByRole("button", { name: "Save changes" }));
    expect(await within(section()).findByText(/Not saved: A summary sentence or bullet can't be empty/)).toBeInTheDocument();
    expect(adapter.updateDocumentDraft).not.toHaveBeenCalled();
  });

  it("keeps the user's edits on a version conflict and reloads only when asked", async () => {
    const adapter = adapterWith([makeDraft()]);
    const appId = await open(adapter);
    const box = await within(section()).findByDisplayValue("Cut p95 latency from 800 ms to 120 ms");
    await adapter.updateDocumentDraft(appId, "draft-1", 1, CONTENT); // another tab saves first (version 2)
    await userEvent.type(box, " overall");
    await userEvent.click(within(section()).getByRole("button", { name: "Save changes" }));
    expect(await within(section()).findByText(/changed elsewhere .* Your edits are still here and weren't saved/)).toBeInTheDocument();
    expect(within(section()).getByDisplayValue("Cut p95 latency from 800 ms to 120 ms overall")).toBeInTheDocument();
    await userEvent.click(within(section()).getByRole("button", { name: "Reload latest draft" }));
    expect(await within(section()).findByDisplayValue("Cut p95 latency from 800 ms to 120 ms")).toBeInTheDocument();
    expect(within(section()).queryByText("Unsaved changes")).not.toBeInTheDocument();
  });

  it("reports a network failure and keeps the edit", async () => {
    const adapter = adapterWith([makeDraft()], {
      updateDocumentDraft: async () => { throw new Error("Cannot reach the CareerOps API. Is the backend running?"); },
    });
    await open(adapter);
    const box = await within(section()).findByDisplayValue("Cut p95 latency from 800 ms to 120 ms");
    await userEvent.type(box, "!");
    await userEvent.click(within(section()).getByRole("button", { name: "Save changes" }));
    expect(await within(section()).findByText(/Not saved: Cannot reach the CareerOps API/)).toBeInTheDocument();
    expect(within(section()).getByDisplayValue("Cut p95 latency from 800 ms to 120 ms!")).toBeInTheDocument();
  });

  it("keeps a submitted application's drafts read-only", async () => {
    const adapter = adapterWith([makeDraft({ editable: false })], { getGenerationStatus: async () => LOCAL });
    await open(adapter, true);
    expect(await within(section()).findByText("Cut p95 latency from 800 ms to 120 ms")).toBeInTheDocument();
    expect(within(section()).getByText(/application is submitted, so its résumé is read-only/)).toBeInTheDocument();
    expect(within(section()).queryByRole("textbox")).not.toBeInTheDocument();
    for (const name of [/Generate/, "Save changes", "Discard draft"]) {
      expect(within(section()).queryByRole("button", { name })).not.toBeInTheDocument();
    }
  });

  it("the demo explains that it never generates", async () => {
    const adapter = spiedAdapter();
    (adapter as { mode: string }).mode = "demo";
    await open(adapter);
    expect(await screen.findByText(/The demo doesn't prepare résumés/, {}, { timeout: 5000 })).toBeInTheDocument();
  });
});

describe("live draft endpoints", () => {
  const reply = (status: number, body: unknown) => vi.fn(async () => new Response(JSON.stringify(body), { status }));

  it("sends an edit with its version and turns a 409 into an ApiError that keeps the status", async () => {
    const fetch = reply(409, { detail: "This draft was changed elsewhere (for example in another tab). Reload it first." });
    vi.stubGlobal("fetch", fetch);
    const error = await liveAdapter.updateDocumentDraft("app 1", "d1", 3, CONTENT).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(409);
    const [url, init] = (fetch.mock.calls as unknown as [string, RequestInit][])[0];
    expect(url).toBe("/api/applications/app%201/document-drafts/d1");
    expect(init.method).toBe("PATCH");
    expect(JSON.parse(init.body as string)).toEqual({ version: 3, content: CONTENT });
    expect(init.headers).toMatchObject({ "X-CareerOps-Request": "1" });
  });

  it("starts a generation with the chosen model and idempotency key", async () => {
    const fetch = reply(202, {});
    vi.stubGlobal("fetch", fetch);
    await liveAdapter.createDocumentDraft("a1", "ollama:qwen3:8b", "key-1");
    const [url, init] = (fetch.mock.calls as unknown as [string, RequestInit][])[0];
    expect(url).toBe("/api/applications/a1/document-drafts");
    expect(JSON.parse(init.body as string)).toEqual({ model: "ollama:qwen3:8b", idempotency_key: "key-1" });
  });
});

const CLEAN = { issues: [] };

describe("Preview and download in the workspace (no separate approval step)", () => {
  function downloading(drafts: DocumentDraft[], over: Partial<DataAdapter> = {}) {
    return adapterWith(drafts, {
      previewDocumentDraft: async () => ({ blob: new Blob(["%PDF"], { type: "application/pdf" }), pages: 1 }),
      downloadDocumentDraft: async (_a, _d, version, format) => {
        await new Promise((r) => setTimeout(r, 20));
        return { blob: new Blob(["%PDF"]), filename: `Generated-resume-v${version}.${format}` };
      },
      ...over,
    });
  }
  beforeEach(() => {
    URL.createObjectURL = vi.fn(() => "blob:preview");
    URL.revokeObjectURL = vi.fn();
  });
  const bar = () => within(screen.getByRole("group", { name: "Application actions" }));
  // Downloads sit in the Résumé tab (hidden while another tab is open, so include hidden elements).
  const dl = (name: string) => screen.getByRole("button", { name, hidden: true });
  const findDl = (name: string) => screen.findByRole("button", { name, hidden: true });
  async function openTab(adapter: DataAdapter, tab = "", submitted = false) {
    const [app] = await adapter.listApplications({ status: "preparing" }, 50, 0);
    if (submitted) {
      await adapter.createApplication({ job_id: app.job_id, submission_confirmed: true, status: "applied", applied_date: today(),
        follow_up_date: null, notes: null });
    }
    renderAt(`/applications/drafts/${app.id}${tab}`, adapter);
    await screen.findByRole("group", { name: "Application actions" });
    return app.id;
  }

  it("previews the current revision in the page with its page count, storing nothing", async () => {
    const adapter = downloading([makeDraft({ report: CLEAN })]);
    await openTab(adapter);
    expect(await screen.findByText("✓ Fits on one page.")).toBeInTheDocument();
    expect(screen.getByRole("document", { name: "Résumé preview" })).toHaveAttribute("data-src", "blob:preview");
    expect(adapter.downloadDocumentDraft).not.toHaveBeenCalled();
    expect(adapter.approveDocumentDraft).not.toHaveBeenCalled();
    expect(adapter.createDocumentDraft).not.toHaveBeenCalled();
  });

  it("says when the résumé runs past one page", async () => {
    await openTab(downloading([makeDraft({ report: CLEAN })], {
      previewDocumentDraft: async () => ({ blob: new Blob(["%PDF"]), pages: 2 }) }));
    expect(await screen.findByText(/Formatting issue: 2 pages, so the one-page check failed/)).toBeInTheDocument();
  });

  it("downloads PDF or DOCX of the current revision, even with findings to review", async () => {
    const adapter = downloading([makeDraft()]); // the fixture has a finding that isn't supported by the evidence
    const appId = await openTab(adapter);
    const pdf = await findDl("Download PDF");
    await userEvent.click(pdf);
    expect(dl("Download DOCX")).toBeDisabled(); // one request at a time
    await waitFor(() => expect(adapter.downloadDocumentDraft).toHaveBeenCalledWith(appId, "draft-1", 1, "pdf"));
    await waitFor(() => expect(dl("Download DOCX")).toBeEnabled());
    await userEvent.click(dl("Download DOCX"));
    await waitFor(() => expect(adapter.downloadDocumentDraft).toHaveBeenCalledWith(appId, "draft-1", 1, "docx"));
    expect(adapter.approveDocumentDraft).not.toHaveBeenCalled(); // the server records the revision itself
    expect(adapter.selectApplicationDocument).not.toHaveBeenCalled();
    expect(adapter.createDocumentDraft).not.toHaveBeenCalled();
  });

  it("uses only saved text: unsaved edits disable downloads until saved", async () => {
    await openTab(downloading([makeDraft({ report: CLEAN })]), "?tab=edit");
    const box = await within(section()).findByDisplayValue("Cut p95 latency from 800 ms to 120 ms");
    await userEvent.type(box, " overall");
    expect(dl("Download PDF")).toBeDisabled();
    expect(screen.getByText(/unsaved edits in Edit résumé/)).toBeInTheDocument();
    await userEvent.click(within(section()).getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(dl("Download PDF")).toBeEnabled());
  });

  it("shows a server refusal without saving a file", async () => {
    await openTab(downloading([makeDraft({ report: CLEAN })], {
      downloadDocumentDraft: async () => { throw new ApiError(409, "Only a Preparing application's documents can be created."); } }));
    await userEvent.click(await findDl("Download PDF"));
    expect(await screen.findByText("Only a Preparing application's documents can be created.")).toHaveAttribute("role", "alert");
  });

  it("shows the preview but no download or Mark as applied once the application is submitted", async () => {
    await openTab(downloading([makeDraft({ report: CLEAN, editable: false })]), "", true);
    expect(await screen.findByText("✓ Fits on one page.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Download/, hidden: true })).not.toBeInTheDocument();
    expect(bar().queryByRole("button", { name: /Mark as applied/ })).not.toBeInTheDocument();
    expect(bar().queryByRole("button", { name: /Delete draft/ })).not.toBeInTheDocument();
  });
});

describe("Unsaved draft edits", () => {
  it("asks before an in-app link discards them, stays on request, and leaves when confirmed", async () => {
    await open(adapterWith([makeDraft()]));
    await userEvent.type(await within(section()).findByDisplayValue("Cut p95 latency from 800 ms to 120 ms"), " overall");
    confirm.mockReturnValueOnce(false);
    await userEvent.click(screen.getByRole("link", { name: "Saved jobs" }));
    expect(confirm.mock.calls.at(-1)![0]).toMatch(/unsaved changes on this résumé/);
    expect(window.location.pathname).toMatch(/^\/applications\/drafts\//);
    expect(within(section()).getByDisplayValue("Cut p95 latency from 800 ms to 120 ms overall")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("link", { name: "Saved jobs" }));
    expect(window.location.pathname).toBe("/jobs");
  });

  it("keeps them after a failed save, still guarded", async () => {
    const adapter = adapterWith([makeDraft()], {
      updateDocumentDraft: async () => { throw new ApiError(409, "This draft was changed elsewhere."); },
    });
    await open(adapter);
    await userEvent.type(await within(section()).findByDisplayValue("Cut p95 latency from 800 ms to 120 ms"), "!");
    await userEvent.click(within(section()).getByRole("button", { name: "Save changes" }));
    await within(section()).findByText(/Your edits are still here/);
    confirm.mockReturnValueOnce(false);
    await userEvent.click(screen.getByRole("link", { name: "Saved jobs" }));
    expect(confirm).toHaveBeenCalled();
    expect(within(section()).getByDisplayValue("Cut p95 latency from 800 ms to 120 ms!")).toBeInTheDocument();
  });
});
