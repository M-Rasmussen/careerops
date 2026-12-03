import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ApiError } from "../api/errors";
import { liveAdapter } from "../api/live";
import { today } from "../dates";
import type { DataAdapter, DocumentDraft, DraftApproval, GenerationStatus, ResumeDraftContent } from "../types";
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
const CLOUD: GenerationStatus = { ...OFF, cloud_configured: true,
  models: [{ id: "openrouter:anthropic/claude-haiku-5.5", provider: "openrouter", model: "anthropic/claude-haiku-5.5", local: false, available: true }] };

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

const section = () => screen.getByRole("region", { name: "Resume draft (AI)" });

async function open(adapter: DataAdapter, submitted = false) {
  const [app] = await adapter.listApplications({ status: "preparing" }, 50, 0);
  if (submitted) {
    await adapter.createApplication({ job_id: app.job_id, submission_confirmed: true, status: "applied", applied_date: today(),
      follow_up_date: null, notes: null });
  }
  renderAt(`/applications/drafts/${app.id}`, adapter);
  await screen.findByRole("region", { name: "Resume draft (AI)" });
  return app.id;
}

let confirm: ReturnType<typeof vi.fn>;
beforeEach(() => { confirm = vi.fn(() => true); vi.stubGlobal("confirm", confirm); });
afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); });

describe("Resume draft review", () => {
  it("shows no draft and explains that generation isn't set up, without offering a request", async () => {
    const adapter = adapterWith([]);
    await open(adapter);
    expect(await within(section()).findByText("No resume draft yet.")).toBeInTheDocument();
    expect(within(section()).getByText(/Resume generation isn't set up/)).toBeInTheDocument();
    expect(within(section()).queryByRole("button", { name: /Generate/ })).not.toBeInTheDocument();
    expect(adapter.createDocumentDraft).not.toHaveBeenCalled();
  });

  it("generates only on a deliberate click with one idempotency key, then follows the generating draft", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const ready = makeDraft();
    let current: DocumentDraft | null = null;
    const adapter = adapterWith([], {
      getGenerationStatus: async () => LOCAL,
      listDocumentDrafts: async () => (current ? [current] : []),
      getDocumentDraft: async () => current!,
      createDocumentDraft: async () => (current = makeDraft({ status: "generating", content: null, generated: null, report: null, editable: false })),
    });
    const appId = await open(adapter);
    await userEvent.click(await within(section()).findByRole("button", { name: "Generate draft" }));
    expect(adapter.createDocumentDraft).toHaveBeenCalledTimes(1);
    expect(adapter.createDocumentDraft).toHaveBeenCalledWith(appId, "ollama:qwen3:8b", expect.stringMatching(/^[0-9a-f-]{36}$/));
    expect(confirm).not.toHaveBeenCalled(); // a local model sends nothing out
    expect(await within(section()).findByText(/Generating… This checks again/)).toBeInTheDocument();
    current = ready;
    await act(async () => { vi.advanceTimersByTime(3100); });
    expect(await within(section()).findByDisplayValue("Backend engineer who builds Python APIs.")).toBeInTheDocument();
    expect(adapter.createDocumentDraft).toHaveBeenCalledTimes(1); // nothing is retried or restarted
  });

  it("asks before sending anything to a cloud model, and sends nothing if declined", async () => {
    confirm.mockReturnValue(false);
    const adapter = adapterWith([], { getGenerationStatus: async () => CLOUD });
    await open(adapter);
    const model = await within(section()).findByLabelText("Model");
    await userEvent.selectOptions(model, "openrouter:anthropic/claude-haiku-5.5");
    await userEvent.click(within(section()).getByRole("button", { name: "Generate draft" }));
    expect(confirm.mock.calls[0][0]).toMatch(/sends the evidence .* to OpenRouter and may cost money/s);
    expect(adapter.createDocumentDraft).not.toHaveBeenCalled();
  });

  it("shows a ready draft with its checks, gaps, omissions, model and prompt version", async () => {
    await open(adapterWith([makeDraft()]));
    const s = section();
    expect(await within(s).findByText(/ollama:qwen3:8b · prompt resume-draft-v4/)).toBeInTheDocument();
    expect(within(s).getByRole("heading", { name: "Lumen Ledger Inc. · Senior Backend Engineer · Mar 2021 – Present" })).toBeInTheDocument();
    expect(within(s).getByRole("heading", { name: "Open Rate Limiter · Maintainer" })).toBeInTheDocument();
    expect(within(s).getByDisplayValue("Cut p95 latency from 800 ms to 120 ms")).toBeInTheDocument();
    const checks = within(s).getByRole("group", { name: "Checks" });
    expect(checks).toHaveTextContent("1 blocking finding");
    expect(checks).toHaveTextContent("Open Rate Limiter, bullet 1: Cites P1.9, which don't exist.");
    expect(within(s).getByText("1 warning to review").closest("details"))
      .toHaveTextContent("Brightfield Analytics: Employment at Brightfield Analytics is left out.");
    expect(within(s).getByText("Python, FastAPI")).toBeInTheDocument();
    expect(within(s).getByText("B.S., CS, Fictional State University, 2018")).toBeInTheDocument();
    expect(within(s).getByText("Brightfield Analytics")).toBeInTheDocument(); // left out, by name
    expect(within(s).getByText(/No payments work appears in the records/)).toBeInTheDocument();
  });

  it("never calls a draft accurate just because the checks passed", async () => {
    await open(adapterWith([makeDraft({ report: { issues: [] } })]));
    expect(await within(section()).findByText(/That isn't proof the draft is accurate/)).toBeInTheDocument();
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
    expect(await within(section()).findByText(/written only from your saved My Profile as it was when you generated it/)).toBeInTheDocument();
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
    expect(await within(section()).findByText("Saved. Checks re-run: 0 blocking, 0 warnings.")).toBeInTheDocument();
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
    expect(within(section()).queryByRole("button", { name: /Save to Documents|Download|PDF|DOCX/ })).not.toBeInTheDocument();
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

  it("discards only after confirmation, and a discarded draft is read-only", async () => {
    confirm.mockReturnValueOnce(false);
    const adapter = adapterWith([makeDraft()]);
    await open(adapter);
    const discard = await within(section()).findByRole("button", { name: "Discard draft" });
    await userEvent.click(discard);
    expect(adapter.discardDocumentDraft).not.toHaveBeenCalled();
    await userEvent.click(discard);
    expect(adapter.discardDocumentDraft).toHaveBeenCalledTimes(1);
    expect(await within(section()).findByText(/This draft was discarded/)).toBeInTheDocument();
    expect(within(section()).queryByRole("textbox")).not.toBeInTheDocument();
    expect(within(section()).queryByRole("button", { name: "Discard draft" })).not.toBeInTheDocument();
  });

  it("shows a failed generation without retrying it", async () => {
    const adapter = adapterWith([makeDraft({ status: "failed", content: null, generated: null, report: null, editable: false,
      error_type: "truncated", error: "The model's answer was cut off." })]);
    await open(adapter);
    expect(await within(section()).findByText(/Generation failed \(truncated\): The model's answer was cut off\. It isn't retried/)).toBeInTheDocument();
    expect(within(section()).getByRole("button", { name: "Discard draft" })).toBeInTheDocument();
    expect(adapter.createDocumentDraft).not.toHaveBeenCalled();
  });

  it("keeps a submitted application's drafts read-only", async () => {
    const adapter = adapterWith([makeDraft({ editable: false })], { getGenerationStatus: async () => LOCAL });
    await open(adapter, true);
    expect(await within(section()).findByText(/recorded as submitted, so its drafts are read-only/)).toBeInTheDocument();
    expect(await within(section()).findByText("Cut p95 latency from 800 ms to 120 ms")).toBeInTheDocument();
    expect(within(section()).queryByRole("textbox")).not.toBeInTheDocument();
    for (const name of [/Generate/, "Save changes", "Discard draft"]) {
      expect(within(section()).queryByRole("button", { name })).not.toBeInTheDocument();
    }
  });

  it("the demo explains that it never generates", async () => {
    const adapter = spiedAdapter();
    (adapter as { mode: string }).mode = "demo";
    await open(adapter);
    expect(await within(section()).findByText(/The demo doesn't generate resumes/)).toBeInTheDocument();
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
const approvalPanel = () => within(section()).getByRole("region", { name: "Approval" });

describe("Approving a reviewed revision", () => {
  it("freezes the saved revision after confirmation and labels it, without creating or selecting a document", async () => {
    const adapter = adapterWith([makeDraft({ report: CLEAN })]);
    const appId = await open(adapter);
    const button = await within(section()).findByRole("button", { name: "Approve revision 1" });
    expect(within(approvalPanel()).getByText(/doesn't create a document or select anything/)).toBeInTheDocument();
    await userEvent.click(button);
    expect(confirm.mock.calls.at(-1)![0]).toMatch(/Approve revision 1\? This freezes exactly the saved text/);
    expect(adapter.approveDocumentDraft).toHaveBeenCalledWith(appId, "draft-1", 1, false);
    expect(await within(approvalPanel()).findByText(/Revision 1 was approved on/)).toBeInTheDocument();
    expect(within(approvalPanel()).getByText(/It isn't selected for the application: choose it yourself/)).toBeInTheDocument();
    expect(within(section()).queryByRole("button", { name: /Approve revision/ })).not.toBeInTheDocument();
    for (const call of ["selectApplicationDocument", "copyApplicationDocument", "uploadDocument", "uploadDocumentVersion",
      "createDocumentDraft", "createDocumentFromApproval"] as const) {
      expect(adapter[call]).not.toHaveBeenCalled(); // approving alone: no document, selection or model call
    }
  });

  it("asks first and does nothing if the user declines", async () => {
    confirm.mockReturnValue(false);
    const adapter = adapterWith([makeDraft({ report: CLEAN })]);
    await open(adapter);
    await userEvent.click(await within(section()).findByRole("button", { name: "Approve revision 1" }));
    expect(adapter.approveDocumentDraft).not.toHaveBeenCalled();
  });

  it("can't approve while blocking findings remain", async () => {
    await open(adapterWith([makeDraft()])); // one blocking finding
    expect(await within(section()).findByRole("button", { name: "Approve revision 1" })).toBeDisabled();
    expect(within(approvalPanel()).getByText(/Resolve the blocking findings/)).toBeInTheDocument();
  });

  it("needs the warnings acknowledged, and sends the acknowledgement", async () => {
    const warning = { severity: "warning" as const, code: "experience_omitted", location: "X2", message: "Brightfield is left out." };
    const adapter = adapterWith([makeDraft({ report: { issues: [warning] } })]);
    const appId = await open(adapter);
    const button = await within(section()).findByRole("button", { name: "Approve revision 1" });
    expect(button).toBeDisabled();
    await userEvent.click(within(approvalPanel()).getByLabelText("I've reviewed the 1 warning above"));
    await userEvent.click(button);
    expect(adapter.approveDocumentDraft).toHaveBeenCalledWith(appId, "draft-1", 1, true);
    expect(await within(approvalPanel()).findByText(/\(1 acknowledged warning\)/)).toBeInTheDocument();
  });

  it("requires unsaved edits to be saved first, then approves the new revision", async () => {
    const adapter = adapterWith([makeDraft({ report: CLEAN })]);
    const appId = await open(adapter);
    await userEvent.type(await within(section()).findByDisplayValue("Cut p95 latency from 800 ms to 120 ms"), "!");
    expect(within(section()).getByRole("button", { name: "Approve revision 1" })).toBeDisabled();
    expect(within(approvalPanel()).getByText(/Save your changes before approving/)).toBeInTheDocument();
    await userEvent.click(within(section()).getByRole("button", { name: "Save changes" }));
    const next = await within(section()).findByRole("button", { name: "Approve revision 2" });
    await userEvent.click(next);
    expect(adapter.approveDocumentDraft).toHaveBeenCalledWith(appId, "draft-1", 2, false);
  });

  it("reports a changed draft and offers a reload instead of approving other content", async () => {
    const adapter = adapterWith([makeDraft({ report: CLEAN })]);
    const appId = await open(adapter);
    const button = await within(section()).findByRole("button", { name: "Approve revision 1" });
    await adapter.updateDocumentDraft(appId, "draft-1", 1, CONTENT); // edited in another tab: now version 2
    await userEvent.click(button);
    expect(await within(approvalPanel()).findByText(/Not approved: This draft changed after you reviewed it/)).toBeInTheDocument();
    await userEvent.click(within(approvalPanel()).getByRole("button", { name: "Reload latest draft" }));
    expect(await within(section()).findByRole("button", { name: "Approve revision 2" })).toBeInTheDocument();
  });

  it("keeps earlier approvals listed when a later revision is edited", async () => {
    const approved = { id: "a1", draft_id: "draft-1", draft_version: 1, approved_at: "2026-12-02T09:00:00Z", warnings: 0,
      warnings_acknowledged: false, documents: [] };
    await open(adapterWith([makeDraft({ report: CLEAN, version: 2, approvals: [approved] })]));
    expect(await within(section()).findByRole("button", { name: "Approve revision 2" })).toBeEnabled();
    expect(within(approvalPanel()).getByText("Earlier approved revisions (1)")).toBeInTheDocument();
  });

  it("shows a submitted application's approval read-only", async () => {
    const approved = { id: "a1", draft_id: "draft-1", draft_version: 1, approved_at: "2026-12-02T09:00:00Z", warnings: 0,
      warnings_acknowledged: false, documents: [] };
    await open(adapterWith([makeDraft({ editable: false, report: CLEAN, approvals: [approved] })]), true);
    expect(await within(section()).findByText(/Revision 1 was approved on/)).toBeInTheDocument();
    expect(within(section()).queryByRole("button", { name: /Approve/ })).not.toBeInTheDocument();
  });
});

describe("Unsaved draft edits", () => {
  it("asks before an in-app link discards them, stays on request, and leaves when confirmed", async () => {
    await open(adapterWith([makeDraft()]));
    await userEvent.type(await within(section()).findByDisplayValue("Cut p95 latency from 800 ms to 120 ms"), " overall");
    confirm.mockReturnValueOnce(false);
    await userEvent.click(screen.getByRole("link", { name: "Saved jobs" }));
    expect(confirm.mock.calls.at(-1)![0]).toMatch(/unsaved changes on this resume draft/);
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

describe("Documents from an approval", () => {
  const approval = { id: "a1", draft_id: "draft-1", draft_version: 1, approved_at: "2026-12-02T09:00:00Z", warnings: 0,
    warnings_acknowledged: false, documents: [] as DraftApproval["documents"] };

  function renderingAdapter(over: Partial<DataAdapter> = {}) {
    const store = { approval: { ...approval, documents: [] as DraftApproval["documents"] } };
    const draft = () => makeDraft({ report: CLEAN, approvals: [store.approval] });
    return adapterWith([draft()], {
      getDocumentDraft: async () => draft(),
      createDocumentFromApproval: async (_a, _d, _id, format) => {
        await new Promise((r) => setTimeout(r, 20));
        const ref = { format, renderer_version: "resume-render-v1", document_id: `doc-${format}`, version_id: `ver-${format}`,
          created_at: "2026-12-03T10:00:00Z" };
        store.approval = { ...store.approval, documents: [...store.approval.documents, ref] };
        return { created: true, format, renderer_version: "resume-render-v1", version_id: ref.version_id,
          document: { title: `Generated resume, draft revision 1 (${format.toUpperCase()})` } as never };
      },
      downloadDocumentVersion: async () => ({ blob: new Blob(["%PDF"]), filename: "Generated-resume-v1.pdf" }),
      ...over,
    });
  }

  it("creates a PDF once per click, says it isn't selected, then offers its download", async () => {
    const adapter = renderingAdapter();
    const appId = await open(adapter);
    const create = await within(section()).findByRole("button", { name: "Create PDF" });
    await userEvent.click(create);
    expect(adapter.createDocumentFromApproval).toHaveBeenCalledTimes(1);
    expect(adapter.createDocumentFromApproval).toHaveBeenCalledWith(appId, "draft-1", "a1", "pdf");
    expect(await within(section()).findByText(/Created “Generated resume, draft revision 1 \(PDF\)”.*isn't selected/)).toBeInTheDocument();
    const download = await within(section()).findByRole("button", { name: "Download PDF" });
    vi.stubGlobal("URL", { ...URL, createObjectURL: vi.fn(() => "blob:x"), revokeObjectURL: vi.fn() });
    await userEvent.click(download);
    expect(adapter.downloadDocumentVersion).toHaveBeenCalledWith("ver-pdf");
    expect(within(section()).getByRole("button", { name: "Create DOCX" })).toBeEnabled();
    expect(within(section()).getByRole("link", { name: "See this application's documents" })).toHaveAttribute("href", "#docs-h");
    for (const call of ["selectApplicationDocument", "createDocumentDraft", "updateDocument"] as const) {
      expect(adapter[call]).not.toHaveBeenCalled(); // nothing selected, no model call, no master change
    }
  });

  it("disables both buttons while a document is being created, so a double click sends one request", async () => {
    let finish: () => void = () => {};
    const base = renderingAdapter();
    const adapter = renderingAdapter({
      createDocumentFromApproval: (...args) => new Promise((resolve) => {
        finish = () => resolve(base.createDocumentFromApproval(...args));
      }),
    });
    await open(adapter);
    const pdf = await within(section()).findByRole("button", { name: "Create PDF" });
    await userEvent.click(pdf);
    expect(await within(section()).findByRole("button", { name: "Creating…" })).toBeDisabled();
    expect(within(section()).getByRole("button", { name: "Create DOCX" })).toBeDisabled();
    await userEvent.click(within(section()).getByRole("button", { name: "Creating…" }));
    expect(adapter.createDocumentFromApproval).toHaveBeenCalledTimes(1);
    await act(async () => { finish(); });
    await waitFor(() => expect(within(section()).getByRole("button", { name: "Create DOCX" })).toBeEnabled());
  });

  it("shows a refusal from the server without creating anything", async () => {
    const adapter = renderingAdapter({
      createDocumentFromApproval: async () => { throw new ApiError(422, "The PDF font can't show some characters in this résumé (U+4E2D). Create a DOCX instead."); },
    });
    await open(adapter);
    await userEvent.click(await within(section()).findByRole("button", { name: "Create PDF" }));
    expect(await within(section()).findByText(/Not created: The PDF font can't show some characters.*Create a DOCX instead/)).toBeInTheDocument();
    expect(within(section()).queryByRole("button", { name: "Download PDF" })).not.toBeInTheDocument();
  });

  it("keeps existing documents downloadable but offers no creation once submitted", async () => {
    const withPdf = { ...approval, documents: [{ format: "pdf" as const, renderer_version: "resume-render-v1", document_id: "d",
      version_id: "v", created_at: "2026-12-03T10:00:00Z" }] };
    await open(adapterWith([makeDraft({ editable: false, report: CLEAN, approvals: [withPdf] })]), true);
    expect(await within(section()).findByRole("button", { name: "Download PDF" })).toBeInTheDocument();
    expect(within(section()).queryByRole("button", { name: /Create (PDF|DOCX)/ })).not.toBeInTheDocument();
  });
});
