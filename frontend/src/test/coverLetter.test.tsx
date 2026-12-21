import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ApiError } from "../api/errors";
import { DataContext } from "../api/context";
import { CoverLetterTab } from "../pages/CoverLetterTab";
import type { CoverLetterDraft, CoverLetterState, DataAdapter, DocumentDraftSummary } from "../types";
import { renderAt, spiedAdapter } from "./render";

const summary = (id: string, over: Partial<DocumentDraftSummary> = {}): DocumentDraftSummary => ({
  id, kind: "cover_letter", status: "ready", model_id: "chatgpt:gpt-6.2-sol", error_type: null, error: null,
  created_at: `2026-12-2${id.at(-1)}T10:00:00Z`, updated_at: `2026-12-2${id.at(-1)}T10:00:00Z`, version: 1,
  revision_of: null, instruction: null, ...over,
} as DocumentDraftSummary);

const letter = (id: string, paragraphs: string[], over: Partial<CoverLetterDraft> = {}): CoverLetterDraft => ({
  ...summary(id), version: 1, editable: true, prompt_version: "cover-letter-v1", paragraphs,
  edited: paragraphs.map(() => false), report: { issues: [] }, ...over,
});

const EMPTY: CoverLetterState = { current: null, restored: false, generating: null, failed: null, history: [], requests: [], preparing: true };
const FIRST = letter("d1", ["I maintained the company's APIs.", "I would welcome a conversation."]);

function withLetter(start: CoverLetterState, over: Partial<DataAdapter> = {}) {
  URL.createObjectURL = vi.fn(() => "blob:letter");
  URL.revokeObjectURL = vi.fn();
  let state = start;
  const adapter = spiedAdapter({
    getCoverLetter: async () => state,
    writeCoverLetter: async () => {
      state = { ...state, generating: summary("d2", { status: "generating" }) };
      return state;
    },
    editCoverLetter: async (_id, _draft, version, text) => {
      state = { ...state, current: { ...state.current!, version: version + 1, paragraphs: text.split(/\n\s*\n/) } };
      return state;
    },
    previewCoverLetter: async () => ({ blob: new Blob(["%PDF"]), pages: 1 }),
    downloadCoverLetter: async () => ({ blob: new Blob(["%PDF"]), filename: "Jordan_Sample_Example_Robotics_Cover_Letter.pdf" }),
    ...over,
  });
  return { adapter, set: (s: CoverLetterState) => { state = s; } };
}

function show(adapter: DataAdapter, preparing = true) {
  return render(
    <DataContext.Provider value={adapter}>
      <CoverLetterTab applicationId="a1" preparing={preparing} active refreshKey={0} onChat={() => undefined}
        conversation={<p>conversation slot</p>} />
    </DataContext.Provider>,
  );
}

describe("Cover letter tab", () => {
  it("writes a letter only on a click, with a new key per click, and shows it while it's written", async () => {
    const { adapter } = withLetter(EMPTY);
    show(adapter);
    const generate = await screen.findByRole("button", { name: "Generate cover letter" });
    expect(screen.getByText(/résumé writer.*current résumé \(not required\)/)).toBeInTheDocument();
    expect(adapter.writeCoverLetter).not.toHaveBeenCalled(); // nothing is written by itself
    await userEvent.click(generate);
    await waitFor(() => expect(adapter.writeCoverLetter).toHaveBeenCalledTimes(1));
    const [id, task, key] = vi.mocked(adapter.writeCoverLetter).mock.calls[0];
    expect([id, task]).toEqual(["a1", "generate"]);
    expect(key).toMatch(/^[0-9a-f-]{36}$/);
    expect(await screen.findByRole("status")).toHaveTextContent("Writing the cover letter");
    expect(screen.queryByRole("button", { name: "Generate cover letter" })).not.toBeInTheDocument(); // no second click
  });

  it("shows the letter's PDF with Edit, Generate new cover letter and Download PDF", async () => {
    const { adapter } = withLetter({ ...EMPTY, current: FIRST, history: [summary("d1")] });
    show(adapter);
    await waitFor(() => expect(adapter.previewCoverLetter).toHaveBeenCalledWith("a1", "d1", expect.stringMatching(/^\d{4}-\d{2}-\d{2}$/)));
    expect(await screen.findByText("✓ Fits on one page.")).toBeInTheDocument();
    for (const name of ["Edit", "Generate new cover letter", "Download PDF", "Open PDF"]) {
      expect(screen.getByRole("button", { name })).toBeEnabled();
    }
    expect(screen.getByText(/Current:/)).toHaveTextContent("Current: Revision 1");

    await userEvent.click(screen.getByRole("button", { name: "Download PDF" }));
    await waitFor(() => expect(adapter.downloadCoverLetter).toHaveBeenCalledWith("a1", "d1", 1, expect.any(String)));

    await userEvent.click(screen.getByRole("button", { name: "Generate new cover letter" }));
    await waitFor(() => expect(adapter.writeCoverLetter).toHaveBeenCalledWith("a1", "generate", expect.any(String)));
    expect(await screen.findByText(/The current letter stays until the new one is ready/)).toBeInTheDocument();
  });

  it("edits the body as paragraphs and saves the reviewed version", async () => {
    const { adapter } = withLetter({ ...EMPTY, current: FIRST, history: [summary("d1")] });
    show(adapter);
    await userEvent.click(await screen.findByRole("button", { name: "Edit" }));
    const box = screen.getByRole("textbox", { name: /Body of the letter/ });
    expect(box).toHaveValue("I maintained the company's APIs.\n\nI would welcome a conversation.");
    expect(screen.getByRole("button", { name: "Download PDF" })).toBeDisabled(); // downloads use the saved text
    await userEvent.clear(box);
    await userEvent.type(box, "My own opening.{Enter}{Enter}Thank you.");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(adapter.editCoverLetter).toHaveBeenCalledWith("a1", "d1", 1, "My own opening.\n\nThank you."));
    await waitFor(() => expect(screen.queryByRole("textbox", { name: /Body of the letter/ })).not.toBeInTheDocument());
    await waitFor(() => expect(adapter.previewCoverLetter).toHaveBeenCalledTimes(2)); // the saved revision re-renders
  });

  it("keeps the current letter when writing failed, lists pending changes and restores earlier letters", async () => {
    const second = letter("d2", ["A newer letter."], { revision_of: "d1", instruction: "Shorter." });
    const { adapter } = withLetter({
      ...EMPTY, current: second, history: [summary("d2", { revision_of: "d1", instruction: "Shorter." }), summary("d1")],
      failed: summary("d3", { status: "failed", error: "ChatGPT plan usage limit reached." }),
      requests: [{ id: "r1", verbatim: "Mention Python in the cover letter", instruction: "Mention Python." }],
    }, {
      restoreCoverLetter: vi.fn(async () => ({ ...EMPTY, current: FIRST, restored: true, history: [summary("d2"), summary("d1")],
        requests: [{ id: "r1", verbatim: "Mention Python in the cover letter", instruction: "Mention Python." }] })),
      removeCoverLetterRequest: vi.fn(async () => ({ ...EMPTY, current: second, history: [summary("d2"), summary("d1")] })),
    });
    show(adapter);
    const failure = await screen.findByRole("alert");
    expect(failure).toHaveTextContent("ChatGPT plan usage limit reached. Your current cover letter is unchanged. Your change is kept.");
    expect(screen.getByRole("region", { name: "Pending cover letter changes" })).toHaveTextContent("Mention Python.");

    await userEvent.click(screen.getByText("Cover letter history (2)"));
    expect(screen.getByText("“Shorter.”")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Restore revision 1" }));
    await waitFor(() => expect(adapter.restoreCoverLetter).toHaveBeenCalledWith("a1", "d1"));
    expect(await screen.findByText(/· restored/)).toBeInTheDocument();

    const pending = screen.getByRole("region", { name: "Pending cover letter changes" });
    await userEvent.click(within(pending).getByRole("button", { name: "Update cover letter" }));
    await waitFor(() => expect(adapter.writeCoverLetter).toHaveBeenCalledWith("a1", "revise", expect.any(String)));
    expect(await screen.findByRole("button", { name: "Restore revision 1" })).toBeDisabled(); // nothing changes while one is written
  });

  it("a submitted application shows its letter without actions", async () => {
    const { adapter } = withLetter({ ...EMPTY, preparing: false, current: { ...FIRST, editable: false }, history: [summary("d1")] });
    show(adapter, false);
    expect(await screen.findByText(/This application is submitted/)).toBeInTheDocument();
    for (const name of ["Edit", "Generate new cover letter", "Download PDF", "Generate cover letter"]) {
      expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
    }
    expect(screen.queryByRole("button", { name: /Restore/ })).not.toBeInTheDocument();
  });

  it("shows a server refusal as-is", async () => {
    const { adapter } = withLetter(EMPTY, {
      writeCoverLetter: vi.fn(async () => { throw new ApiError(409, "A cover letter is already being generated for this application."); }),
    });
    show(adapter);
    await userEvent.click(await screen.findByRole("button", { name: "Generate cover letter" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("A cover letter is already being generated");
  });
});

describe("Workspace Cover letter tab", () => {
  it("is the last tab, opens from ?tab=cover-letter and shares the one conversation with the résumé tab", async () => {
    const { adapter } = withLetter(EMPTY, { listDocumentDrafts: async () => [] });
    const [app] = await adapter.listApplications({ status: "preparing" }, 50, 0);
    renderAt(`/applications/drafts/${app.id}?tab=cover-letter`, adapter);
    const tabs = await screen.findAllByRole("tab");
    expect(tabs.map((t) => t.textContent)).toEqual(["Résumé", "Edit résumé", "Revision history", "Cover letter"]);
    expect(screen.getByRole("tab", { name: "Cover letter" })).toHaveAttribute("aria-selected", "true");
    const panel = screen.getByRole("tabpanel", { name: "Cover letter" });
    expect(await within(panel).findByRole("button", { name: "Generate cover letter" })).toBeInTheDocument();
    const conversations = () => document.querySelectorAll("details.conversation");
    await waitFor(() => expect(panel.querySelector("details.conversation")).not.toBeNull()); // moved here
    expect(conversations()).toHaveLength(1); // one conversation
    expect(adapter.writeCoverLetter).not.toHaveBeenCalled();
    expect(adapter.startResumePreparation).not.toHaveBeenCalled();

    await userEvent.click(screen.getByRole("tab", { name: "Résumé" }));
    await waitFor(() => expect(screen.getByRole("tabpanel", { name: "Résumé" }).querySelector("details.conversation")).not.toBeNull());
    expect(conversations()).toHaveLength(1);
  });
});
