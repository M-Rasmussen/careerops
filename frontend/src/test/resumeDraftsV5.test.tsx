import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ApiError } from "../api/errors";
import { addSkill, availableProjects, grouped, moveBullet, moveSkill, replaceSummary, restoreRecord, unusedFacts } from "../pages/ResumeDraftV5";
import type { DataAdapter, DocumentDraft, ResumeDraftV5Content } from "../types";
import { renderAt, spiedAdapter } from "./render";

// Stage 2D.5C: reviewing and editing a resume-draft-v5 draft. Fictional data only; every save goes through the same
// PATCH (draft version checked) and the server's checks.

const CONTENT: ResumeDraftV5Content = {
  summary: [{ text: "Backend engineer who builds Java REST APIs.", facts: ["X2.3"] },
            { text: "Reviews model-written code.", facts: ["X1.1"] }],
  experience: [ // deliberately oldest first: the screen shows employers newest first, as the server orders them
    { ref: "X2", bullets: [
      { text: "Built React forms for beneficiary updates", facts: ["X2.6"] },
      { text: "Built Spring Boot REST APIs", facts: ["X2.3"] },
      { text: "Cut lookup time from 2 seconds to 300 ms", facts: ["X2.4"] }] },
    { ref: "X1", bullets: [{ text: "Reviewed model-written Python code", facts: ["X1.1"] }] }],
  projects: [{ ref: "P1", bullets: [{ text: "Built the Express API for incident intake", facts: ["P1.1"] }] }],
  skill_groups: [{ category: "Languages", skills: ["Java"] }, { category: "Backend", skills: ["Spring Boot"] }],
  education: ["E1"],
  omitted: ["P2"],
  gaps: [{ requirement: "Kafka", note: "No Kafka work in the evidence." }],
};
const GENERATED: ResumeDraftV5Content = {
  ...CONTENT,
  experience: [{ ref: "X2", bullets: [...CONTENT.experience[0].bullets,
    { text: "Migrated 40 batch reports to a scheduled AWS job", facts: ["X2.7"] }] }, CONTENT.experience[1]],
};

function makeDraft(over: Partial<DocumentDraft> = {}): DocumentDraft {
  return {
    id: "draft-5", application_id: "", kind: "resume", status: "ready", model_id: "openrouter:anthropic/claude-haiku-5.5",
    created_at: "2026-12-03T10:00:00Z", updated_at: "2026-12-03T10:01:00Z", error_type: null, error: null,
    blocking_issues: 0, warnings: 0, version: 1, editable: true, prompt_version: "resume-draft-v5", snapshot_version: 1,
    evidence: {
      experience: [
        { ref: "X1", record_id: "r1", name: "Example Labs", title: "AI Trainer", dates: "Aug 2026 – Present", location: null,
          technologies: [], facts: [{ id: "X1.1", kind: "accomplishment", text: "Reviewed model-written Python code" },
                                    { id: "X1.2", kind: "accomplishment", text: "Wrote 120 graded coding tasks" }] },
        { ref: "X2", record_id: "r2", name: "Fictional Consulting Group", title: "Software Engineer", dates: "Jun 2021 – Dec 2025",
          location: null, technologies: ["Java"], facts: [
            { id: "X2.1", kind: "accomplishment", text: "Delivered software for enterprise clients." },
            { id: "X2.2", kind: "context", text: "Client: Northwind Telecom" },
            { id: "X2.3", kind: "accomplishment", text: "Built Spring Boot REST APIs for the order-status service", group: "X2.2" },
            { id: "X2.4", kind: "accomplishment", text: "Cut lookup time from 2 seconds to 300 ms", group: "X2.2" },
            { id: "X2.5", kind: "context", text: "Client: Harbor Retirement" },
            { id: "X2.6", kind: "accomplishment", text: "Built React forms for beneficiary updates", group: "X2.5" },
            { id: "X2.7", kind: "accomplishment", text: "Migrated 40 batch reports to a scheduled AWS job", group: "X2.5" }] },
      ],
      projects: [
        { ref: "P1", record_id: "r3", name: "Incident Tracker", title: "Personal project", dates: "Jul 2026", location: null,
          technologies: ["Express"], facts: [{ id: "P1.1", kind: "accomplishment", text: "Built the Express API for incident intake" },
                                             { id: "P1.2", kind: "accomplishment", text: "Wrote PostgreSQL migrations" }],
          links: [["repository", "https://github.com/example-dev/incident-tracker"], ["demo", "https://incidents.example.com/"]] },
        { ref: "P2", record_id: "r4", name: "Recipe Scaler", title: null, dates: "", location: null, technologies: [],
          facts: [{ id: "P2.1", kind: "accomplishment", text: "iOS app that scales recipe quantities" }] },
      ],
      education: [{ ref: "E1", record_id: "r5", institution: "Fictional State University", degree: "B.S.", field_of_study: "Computer Science",
        dates: "May 2021" }],
      skills: [{ name: "Java", category: "Programming Languages" }],
    },
    generated: GENERATED,
    content: CONTENT,
    resume: { experience: [{ ref: "X1" }, { ref: "X2" }] },
    report: { issues: [] },
    fact_kinds: { "X1.1": "accomplishment", "X1.2": "accomplishment", "X2.1": "accomplishment", "X2.2": "heading",
      "X2.3": "accomplishment", "X2.4": "accomplishment", "X2.5": "heading", "X2.6": "accomplishment", "X2.7": "accomplishment",
      "P1.1": "accomplishment", "P1.2": "accomplishment", "P2.1": "accomplishment" },
    skill_options: [{ name: "Java", category: "Languages", key: "java" }, { name: "Spring Boot", category: "Backend", key: "spring boot" },
      { name: "PostgreSQL", category: "Databases", key: "postgresql" }, { name: "Express", category: "Backend", key: "express" }],
    approvals: [],
    usage: null,
    ...over,
  };
}

function adapterWith(draft: DocumentDraft, over: Partial<DataAdapter> = {}) {
  let current = draft;
  return spiedAdapter({
    getGenerationStatus: async () => ({ cloud_configured: false, default_model: null, models: [], max_output_tokens: 4000,
      budget: { month: "2026-12", monthly_budget_usd: "5", max_cost_per_generation_usd: "0.25", reported_spent_usd: "0",
        estimated_spent_usd: "0", reserved_usd: "0", remaining_usd: "5" },
      privacy: { data_collection: "deny", zdr_required: true, disclosure: "Fictional." } }),
    listDocumentDrafts: async () => [current],
    getDocumentDraft: async () => current,
    updateDocumentDraft: async (_a, _id, version, content) => {
      if (version !== current.version) throw new ApiError(409, "This draft was changed elsewhere (for example in another tab). Reload it first.");
      current = { ...current, version: current.version + 1, content, report: { issues: [] } };
      return current;
    },
    estimateDraftPages: async () => ({ pages: 1, renderer_version: "resume-render-v2", draft_version: current.version }),
    ...over,
  });
}

async function open(adapter: DataAdapter) {
  const [app] = await adapter.listApplications({ status: "preparing" }, 50, 0);
  renderAt(`/applications/drafts/${app.id}`, adapter);
  return screen.findByRole("region", { name: "Professional experience" });
}

const draftArea = () => within(screen.getByRole("region", { name: "Resume draft (AI)" }));
const saved = (adapter: DataAdapter) => vi.mocked(adapter.updateDocumentDraft).mock.calls.at(-1)![3] as ResumeDraftV5Content;
const save = () => userEvent.click(draftArea().getByRole("button", { name: "Save changes" }));

describe("v5 structure", () => {
  it("shows summary, categorized skills, employers newest first, client headings, project links, education, off-page notes", async () => {
    await open(adapterWith(makeDraft()));
    const regions = ["Summary", "Technical skills", "Professional experience", "Projects", "Education", "Not on the resume"];
    const found = regions.map((name) => draftArea().getByRole("region", { name }));
    found.slice(1).forEach((r, i) => expect(found[i].compareDocumentPosition(r) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy());
    expect(within(found[0]).getByText("Backend engineer who builds Java REST APIs. Reviews model-written code.")).toBeInTheDocument();
    expect(within(found[1]).getByText("Languages:").closest("div")).toHaveTextContent("Languages: Java");

    const jobs = within(found[2]).getAllByRole("article").map((a) => a.getAttribute("aria-label"));
    expect(jobs).toEqual(["Example Labs", "Fictional Consulting Group"]);
    const consulting = within(found[2]).getByRole("article", { name: "Fictional Consulting Group" });
    const groups = within(consulting).getAllByRole("group").filter((g) => g.classList.contains("draft-group"));
    expect(groups.map((g) => g.getAttribute("aria-label"))).toEqual(["Client: Northwind Telecom", "Client: Harbor Retirement"]);
    expect(within(groups[0]).getAllByRole("textbox").map((t) => (t as HTMLTextAreaElement).value))
      .toEqual(["Built Spring Boot REST APIs", "Cut lookup time from 2 seconds to 300 ms"]);

    expect(within(found[3]).getByRole("link", { name: "https://github.com/example-dev/incident-tracker" }))
      .toHaveAttribute("href", "https://github.com/example-dev/incident-tracker");
    expect(within(found[3]).getByText(/Live demo:/)).toBeInTheDocument();
    expect(within(found[4]).getByText(/Fictional State University — B.S., Computer Science — May 2021/)).toBeInTheDocument();
    expect(within(found[5]).getByText("Recipe Scaler")).toBeInTheDocument();
    expect(within(found[5]).getByText(/No Kafka work/)).toBeInTheDocument();
  });

  it("keeps a submitted (read-only) draft without editing tools", async () => {
    await open(adapterWith(makeDraft({ editable: false })));
    expect(draftArea().queryByRole("button", { name: "Remove" })).not.toBeInTheDocument();
    expect(draftArea().queryByRole("button", { name: /Add skill/ })).not.toBeInTheDocument();
    expect(draftArea().queryByRole("textbox")).not.toBeInTheDocument();
  });
});

describe("résumé versions are shown by their structure, not a client-side version list", () => {
  it.each(["resume-draft-v8", "resume-revise-v2", "resume-draft-v9", "resume-revise-v3", "resume-draft-v42"])(
    "opens a %s draft in the structured editor", async (version) => {
      await open(adapterWith(makeDraft({ prompt_version: version, layout: "sections", groups_follow_bullets: true })));
      expect(draftArea().getByRole("region", { name: "Technical skills" })).toBeInTheDocument();
    });

  it("falls back to the content's shape when the server doesn't say", async () => {
    await open(adapterWith(makeDraft({ prompt_version: "resume-draft-v9", layout: undefined })));
    expect(draftArea().getByRole("region", { name: "Technical skills" })).toBeInTheDocument();
  });

  it("contains malformed content to the draft panel instead of blanking the page", async () => {
    const spy = vi.spyOn(console, "error").mockImplementation(() => undefined);
    const broken = makeDraft({ layout: "text", content: { summary: [] } as unknown as ResumeDraftV5Content });
    const adapter = adapterWith(broken);
    const [app] = await adapter.listApplications({ status: "preparing" }, 50, 0);
    renderAt(`/applications/drafts/${app.id}`, adapter);
    expect(await screen.findByText(/This résumé draft couldn't be displayed/)).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Employer application" })).toBeInTheDocument(); // the rest of the page stays
    spy.mockRestore();
  });
});

describe("replacing the whole summary (Scenario D)", () => {
  it("replaces every old sentence instead of keeping them after the new text", () => {
    const next = replaceSummary(CONTENT, "QA engineer focused on test automation.  Writes clear test plans.") as ResumeDraftV5Content;
    expect(next.summary.map((x) => x.text)).toEqual(["QA engineer focused on test automation.", "Writes clear test plans."]);
    expect(next.summary[0].facts).toEqual(["X2.3", "X1.1", "X2.6", "X2.4"]); // what the old summary cited, then the jobs'
    expect(next.experience).toBe(CONTENT.experience); // nothing else changes
  });

  it("explains limits instead of saving something the server would refuse", () => {
    expect(replaceSummary(CONTENT, "  ")).toMatch(/Write the new summary/);
    expect(replaceSummary(CONTENT, "One. Two. Three. Four.")).toMatch(/at most 3 sentences/);
    expect(replaceSummary(CONTENT, `${"x".repeat(301)}.`)).toMatch(/300 characters/);
  });

  it("saves the replacement through the usual version-checked save", async () => {
    const adapter = adapterWith(makeDraft());
    await open(adapter);
    await userEvent.click(draftArea().getByRole("button", { name: "Replace summary" }));
    const box = draftArea().getByRole("textbox", { name: "New summary (replaces the whole paragraph)" });
    await userEvent.clear(box);
    await userEvent.click(box);
    await userEvent.paste("QA engineer focused on test automation.");
    await userEvent.click(draftArea().getByRole("button", { name: "Use this summary" }));
    await save();
    expect(saved(adapter).summary).toEqual([{ text: "QA engineer focused on test automation.", facts: ["X2.3", "X1.1", "X2.6", "X2.4"] }]);
    expect((await draftArea().findAllByText("QA engineer focused on test automation.")).length).toBeGreaterThan(0);
    expect(draftArea().queryByText(/Backend engineer who builds Java REST APIs/)).not.toBeInTheDocument();
  });
});

describe("v5 editing rules (pure)", () => {
  const d = makeDraft();
  const kinds = d.fact_kinds!;
  it("groups bullets by what they cite and never moves one into another client's group", () => {
    expect(grouped(d.evidence, kinds, CONTENT.experience[0]).map((g) => [g.key, g.items.map((x) => x.j)]))
      .toEqual([["X2.2", [1, 2]], ["X2.5", [0]]]);
    expect(moveBullet(CONTENT, d.evidence, kinds, "experience", 0, 1, -1)).toBe(CONTENT); // only Harbor above: unchanged
    const down = moveBullet(CONTENT, d.evidence, kinds, "experience", 0, 1, 1);
    expect(down.experience[0].bullets.map((b) => b.facts[0])).toEqual(["X2.6", "X2.4", "X2.3"]);
  });

  it("offers only unused accomplishments, never headings", () => {
    expect(unusedFacts(d.evidence, kinds, CONTENT.experience[0]).map((f) => f.id)).toEqual(["X2.1", "X2.7"]);
  });

  it("restores a left-out project with its first accomplishment, verbatim and cited", () => {
    const back = restoreRecord(CONTENT, GENERATED, d.evidence, kinds, "P2");
    expect(back.omitted).toEqual([]);
    expect(back.projects.at(-1)).toEqual({ ref: "P2", bullets: [{ text: "iOS app that scales recipe quantities", facts: ["P2.1"] }] });
  });

  it("moves skills between categories without duplicates", () => {
    const moved = moveSkill(CONTENT, 0, 0, "Backend");
    expect(moved.skill_groups).toEqual([{ category: "Backend", skills: ["Spring Boot", "Java"] }]);
    expect(addSkill(moved, "java", "Languages")).toBe(moved);
  });
});

describe("v5 editing through the screen", () => {
  it("removes, restores and adds bullets, then saves through the version-checked PATCH", async () => {
    const adapter = adapterWith(makeDraft());
    await open(adapter);
    const consulting = draftArea().getByRole("article", { name: "Fictional Consulting Group" });
    const tools = within(consulting).getByRole("group", { name: "Bullet 3 of Fictional Consulting Group" });
    await userEvent.click(within(tools).getByRole("button", { name: "Remove" }));
    await userEvent.click(within(consulting).getByText("Removed bullets (2)"));
    const removedList = within(consulting).getByText("Removed bullets (2)").closest("details")!;
    const removed = within(removedList).getByText(/Migrated 40 batch reports/).closest("li")!;
    await userEvent.click(within(removed).getByRole("button", { name: "Restore" }));
    await userEvent.click(within(consulting).getByText(/Unused evidence/));
    const unused = within(consulting).getByText("Delivered software for enterprise clients.").closest("li")!;
    await userEvent.click(within(unused).getByRole("button", { name: "Add as bullet" }));
    expect(within(consulting).queryByText("Client: Northwind Telecom", { selector: ".evidence-text" })).not.toBeInTheDocument();
    await save();
    const content = saved(adapter);
    expect(vi.mocked(adapter.updateDocumentDraft).mock.calls[0][2]).toBe(1); // the reviewed version
    expect(content.experience[0].bullets).toEqual([
      { text: "Built React forms for beneficiary updates", facts: ["X2.6"] },
      { text: "Built Spring Boot REST APIs", facts: ["X2.3"] },
      { text: "Migrated 40 batch reports to a scheduled AWS job", facts: ["X2.7"] },
      { text: "Delivered software for enterprise clients.", facts: ["X2.1"] }]);
    expect(await draftArea().findByRole("status")).toHaveTextContent(/Saved/);
  });

  it("keeps the last bullet of a job, and removes and restores projects consistently with 'left out'", async () => {
    const adapter = adapterWith(makeDraft());
    await open(adapter);
    const labs = draftArea().getByRole("article", { name: "Example Labs" });
    expect(within(labs).getByRole("button", { name: "Remove" })).toBeDisabled();
    await userEvent.click(draftArea().getByRole("button", { name: "Remove project" }));
    const available = draftArea().getByRole("group", { name: "Available projects" });
    const recipe = within(available).getByText("Recipe Scaler").closest("li")!;
    await userEvent.click(within(recipe).getByRole("button", { name: "Add to resume" }));
    await save();
    const content = saved(adapter);
    expect(content.omitted).toEqual(["P1"]);
    expect(content.projects.map((p) => p.ref)).toEqual(["P2"]);
  });

  it("moves, removes and adds supported skills only", async () => {
    const adapter = adapterWith(makeDraft());
    await open(adapter);
    await userEvent.click(draftArea().getByRole("button", { name: "Edit skills" }));
    await userEvent.selectOptions(draftArea().getByRole("combobox", { name: "Category of Java" }), "Backend");
    await userEvent.click(draftArea().getByRole("button", { name: "Remove skill Spring Boot" }));
    const add = draftArea().getByRole("combobox", { name: "Add a skill" });
    expect(within(add).queryByRole("option", { name: "Java" })).not.toBeInTheDocument(); // already listed
    await userEvent.selectOptions(add, "postgresql");
    await userEvent.click(draftArea().getByRole("button", { name: "Add skill" }));
    await userEvent.click(draftArea().getByRole("button", { name: "Done" }));
    expect(draftArea().getByText("Databases:").closest("div")).toHaveTextContent("Databases: PostgreSQL");
    await save();
    expect(saved(adapter).skill_groups).toEqual([{ category: "Backend", skills: ["Java"] }, { category: "Databases", skills: ["PostgreSQL"] }]);
  });

  it("edits a summary sentence with its evidence", async () => {
    const adapter = adapterWith(makeDraft());
    await open(adapter);
    await userEvent.click(draftArea().getByRole("button", { name: "Edit summary" }));
    const box = draftArea().getByRole("textbox", { name: "Text of summary[1]" });
    await userEvent.clear(box);
    await userEvent.type(box, "Reviews model-written Python code.");
    expect(draftArea().getByText("Backend engineer who builds Java REST APIs. Reviews model-written Python code.")).toBeInTheDocument();
    await save();
    expect(saved(adapter).summary[1]).toEqual({ text: "Reviews model-written Python code.", facts: ["X1.1"] });
  });

  it("keeps unsaved edits on a 409 and offers a reload", async () => {
    const adapter = adapterWith(makeDraft(), {
      updateDocumentDraft: vi.fn(async () => { throw new ApiError(409, "This draft was changed elsewhere (for example in another tab). Reload it first."); }),
    });
    await open(adapter);
    await userEvent.click(draftArea().getByRole("button", { name: "Edit skills" }));
    await userEvent.click(draftArea().getByRole("button", { name: "Remove skill Spring Boot" }));
    await save();
    expect(await draftArea().findByRole("button", { name: "Reload latest draft" })).toBeInTheDocument();
    expect(draftArea().queryByRole("button", { name: "Remove skill Spring Boot" })).not.toBeInTheDocument(); // edit kept
    expect(draftArea().getByText("Unsaved changes")).toBeInTheDocument();
  });

  it("previews the saved revision only", async () => {
    const opened = { location: { href: "" }, close: vi.fn() };
    vi.stubGlobal("open", vi.fn(() => opened));
    URL.createObjectURL = vi.fn(() => "blob:preview");
    URL.revokeObjectURL = vi.fn();
    const adapter = adapterWith(makeDraft(), { previewDocumentDraft: vi.fn(async () => ({ blob: new Blob(["%PDF"]), pages: 1 })) });
    await open(adapter);
    await userEvent.click(draftArea().getByRole("button", { name: "Preview PDF" }));
    expect(await draftArea().findByText("Fits on one page.")).toBeInTheDocument();
    await userEvent.click(draftArea().getByRole("button", { name: "Edit skills" }));
    await userEvent.click(draftArea().getByRole("button", { name: "Remove skill Java" }));
    expect(draftArea().getByRole("button", { name: "Preview PDF" })).toBeDisabled();
    expect(adapter.previewDocumentDraft).toHaveBeenCalledTimes(1);
  });
});


describe("2D.6A review improvements", () => {
  it("shows skills as compact rows until Edit skills, and Done returns to them", async () => {
    await open(adapterWith(makeDraft()));
    const skills = draftArea().getByRole("region", { name: "Technical skills" });
    expect(within(skills).queryByRole("combobox")).not.toBeInTheDocument();
    expect(within(skills).queryByRole("button", { name: /Remove skill/ })).not.toBeInTheDocument();
    expect(within(skills).getByText("Backend:").closest("div")).toHaveTextContent("Backend: Spring Boot");
    await userEvent.click(within(skills).getByRole("button", { name: "Edit skills" }));
    expect(within(skills).getByRole("combobox", { name: "Category of Java" })).toBeInTheDocument();
    await userEvent.click(within(skills).getByRole("button", { name: "Done" }));
    expect(within(skills).queryByRole("combobox")).not.toBeInTheDocument();
  });

  it("edits the summary sentence by sentence with a live paragraph, keeps citations, and Cancel restores it", async () => {
    const adapter = adapterWith(makeDraft());
    await open(adapter);
    const summary = draftArea().getByRole("region", { name: "Summary" });
    expect(within(summary).queryByRole("textbox")).not.toBeInTheDocument(); // the normal view is a paragraph
    await userEvent.click(within(summary).getByRole("button", { name: "Edit summary" }));
    await userEvent.click(within(summary).getAllByRole("button", { name: "Remove sentence" })[1]);
    expect(within(summary).getByText("Backend engineer who builds Java REST APIs.", { selector: "p.draft-summary" })).toBeInTheDocument();
    await userEvent.click(within(summary).getByRole("button", { name: "Cancel" }));
    expect(within(summary).getByText("Backend engineer who builds Java REST APIs. Reviews model-written code.", { selector: "p.draft-summary" }))
      .toBeInTheDocument();
    await userEvent.click(within(summary).getByRole("button", { name: "Edit summary" }));
    const box = within(summary).getByRole("textbox", { name: "Text of summary[0]" });
    await userEvent.clear(box);
    await userEvent.type(box, "Backend engineer building Java REST APIs.");
    await userEvent.click(within(summary).getByRole("button", { name: "Done" }));
    await save();
    expect(saved(adapter).summary).toEqual([{ text: "Backend engineer building Java REST APIs.", facts: ["X2.3"] },
      { text: "Reviews model-written code.", facts: ["X1.1"] }]);
  });

  it("offers projects the draft left out or never accounted for, and adds them from their own facts", async () => {
    const adapter = adapterWith(makeDraft({ content: { ...CONTENT, projects: [], omitted: [] } }));
    await open(adapter);
    const available = draftArea().getByRole("group", { name: "Available projects" });
    expect(within(available).getAllByText(/not used, and not listed as left out/)).toHaveLength(2);
    expect(draftArea().getByText(/weren't listed as left out by the draft/)).toBeInTheDocument();
    const tracker = within(available).getByText("Incident Tracker").closest("li")!;
    await userEvent.click(within(tracker).getByRole("button", { name: "Add to resume" }));
    await save();
    // The generated bullets come back when the draft had them; otherwise the project's own facts, verbatim and cited.
    expect(saved(adapter).projects).toEqual([{ ref: "P1", bullets: [{ text: "Built the Express API for incident intake", facts: ["P1.1"] }] }]);
    expect(saved(adapter).omitted).toEqual([]);
  });

  it("starts a hand-added project with its accomplishments when the draft had no bullets for it", () => {
    const d = makeDraft();
    const added = restoreRecord({ ...CONTENT, projects: [] }, { ...CONTENT, projects: [] }, d.evidence, d.fact_kinds!, "P1");
    expect(added.projects).toEqual([{ ref: "P1", bullets: [
      { text: "Built the Express API for incident intake", facts: ["P1.1"] }, { text: "Wrote PostgreSQL migrations", facts: ["P1.2"] }] }]);
    expect(availableProjects(added, d.evidence).map((p) => [p.record.ref, p.listed])).toEqual([["P2", true]]);
  });

  it("explains a draft generated without projects instead of showing an empty list", async () => {
    const d = makeDraft();
    await open(adapterWith(makeDraft({ evidence: { ...d.evidence, projects: [] }, content: { ...CONTENT, projects: [], omitted: [] } })));
    const projects = draftArea().getByRole("region", { name: "Projects" });
    expect(await within(projects).findByRole("note")).toHaveTextContent(/My Profile/);
    expect(within(projects).queryByRole("group", { name: "Available projects" })).not.toBeInTheDocument();
  });
});

// --- Stage 2D.7A: Requirements to Verify and "Add my experience" ---

const REQUIREMENTS: DocumentDraft["requirements"] = [
  { requirement: "Experience performing code reviews", note: "No code review work is described.", status: "not_documented",
    explanation: "Your profile mentions code, but no accomplishment shows this. Your experience may not be written down yet.",
    evidence: [], duration: null },
  { requirement: "Production APIs using Express", note: "Only a personal project.", status: "partially_supported",
    explanation: "Related accomplishments appear only in personal projects, but they don't fully establish this requirement.",
    evidence: [{ id: "P1.1", record: "P1", record_name: "Incident Tracker", text: "Built the Express API for incident intake" }],
    duration: null },
];
const TARGETS = [
  { source: "experience" as const, id: "r2", name: "Fictional Consulting Group", title: "Software Engineer",
    groups: ["Client: Northwind Telecom", "Client: Harbor Retirement"] },
  { source: "experience" as const, id: "r1", name: "Example Labs", title: "AI Trainer", groups: [] },
];
const LONG = "At Northwind I reviewed pull requests for the order-status service every week.\n\n" +
  "When exports timed out I traced the slow queries and rewrote two of them. ".repeat(80);
const PREVIEW = { record_name: "Fictional Consulting Group", group: "Client: Northwind Telecom",
  statements: ["At Northwind I reviewed pull requests for the order-status service every week.", "When exports timed out…"],
  issues: [], new_skills: ["Kotlin"], base_sha256: "a".repeat(64), blocked: false };

function captureAdapter(over: Partial<DataAdapter> = {}) {
  return adapterWith(makeDraft({ requirements: REQUIREMENTS }), {
    evidenceTargets: async () => TARGETS,
    previewEvidence: async () => PREVIEW,
    saveEvidence: async (input) => ({ saved: true, entry: { ...input, id: "e1", provenance: "user_provided", created_at: "" } as never }),
    ...over,
  });
}

const verify = () => within(draftArea().getByRole("region", { name: "Requirements to Verify" }));

async function fillForm(text = "Reviewed pull requests for the order-status service") {
  await userEvent.click(within(verify().getByRole("listitem", { name: "Experience performing code reviews" }))
    .getByRole("button", { name: "Add my experience" }));
  const form = within(await verify().findByRole("form", { name: "Add my experience" }));
  await userEvent.selectOptions(await form.findByLabelText("Employer or project"), "r2");
  await userEvent.selectOptions(form.getByLabelText("Client/context"), "Client: Northwind Telecom");
  const describe = form.getByLabelText(/Describe your experience/);
  await userEvent.click(describe);
  await userEvent.paste(text);
  await userEvent.type(form.getByLabelText(/Technologies used/), "Kotlin");
  return form;
}

describe("Requirements to Verify", () => {
  it("shows each requirement with its classification, explanation, the draft's note and related evidence", async () => {
    await open(captureAdapter());
    expect(draftArea().queryByText("Job requirements without evidence")).not.toBeInTheDocument();
    const first = within(verify().getByRole("listitem", { name: "Experience performing code reviews" }));
    expect(first.getByText("Not documented")).toBeInTheDocument();
    expect(first.getByText(/may not be written down yet/)).toBeInTheDocument();
    expect(first.getByText("Draft note: No code review work is described.")).toBeInTheDocument();
    const second = within(verify().getByRole("listitem", { name: "Production APIs using Express" }));
    expect(second.getByText("Partially supported")).toBeInTheDocument();
    expect(second.getByText("Incident Tracker: Built the Express API for incident intake")).toBeInTheDocument();
    expect(verify().getAllByRole("button", { name: "Add my experience" })).toHaveLength(2);
  });

  it("takes a long multi-paragraph description, previews it whole, needs confirmation, and offers new skills separately", async () => {
    const adapter = captureAdapter();
    await open(adapter);
    expect(LONG.length).toBeGreaterThan(5000);
    const form = await fillForm(LONG);
    expect(form.getByText(/Include as much detail as needed/)).toBeInTheDocument();
    expect(form.getByLabelText(/Describe your experience/)).toHaveAttribute("maxLength", "20000");
    await userEvent.click(verify().getByRole("button", { name: "Preview" }));
    expect(adapter.previewEvidence).toHaveBeenCalledWith({
      source: "experience", record_id: "r2", group: "Client: Northwind Telecom", body: LONG, technologies: ["Kotlin"],
      result: null, context: null, requirement: "Experience performing code reviews" });
    const confirm = within(await verify().findByRole("group", { name: "Confirm experience" }));
    expect(confirm.getByLabelText("Experience to save").textContent).toBe(LONG.trim()); // whole, line breaks kept
    expect(confirm.getByText(/How resumes and matching will read it \(2 statements\)/)).toBeInTheDocument();
    expect(confirm.getByText("Client: Northwind Telecom")).toBeInTheDocument();
    const button = confirm.getByRole("button", { name: "Confirm and save" });
    expect(button).toBeDisabled();
    await userEvent.click(confirm.getByLabelText(/This is accurate/));
    await userEvent.click(button);
    expect(await verify().findByText("Experience saved to My Profile.")).toBeInTheDocument();
    expect(adapter.saveEvidence).toHaveBeenCalledWith(expect.objectContaining({
      record_id: "r2", body: LONG, base_sha256: PREVIEW.base_sha256, confirmed: true, idempotency_key: expect.any(String) }));
    expect(verify().getByRole("link", { name: "View in My Profile" })).toHaveAttribute("href", "/profile");
    expect(verify().getByText("Create a new resume version to use this experience.")).toBeInTheDocument();
    expect(verify().queryByRole("button", { name: /new resume version/i })).not.toBeInTheDocument(); // informational only
    expect(adapter.createProfileRecord).not.toHaveBeenCalled(); // skills are never added automatically
    await userEvent.click(verify().getByRole("button", { name: "Add Kotlin to Skills" }));
    expect(adapter.createProfileRecord).toHaveBeenCalledWith("skills", { name: "Kotlin", category: "Technical" });
    expect(adapter.createDocumentDraft).not.toHaveBeenCalled();
    expect(adapter.updateDocumentDraft).not.toHaveBeenCalled(); // this draft is never changed
  });

  it("cancels without saving, from the form or the preview", async () => {
    const adapter = captureAdapter();
    await open(adapter);
    await fillForm();
    await userEvent.click(verify().getByRole("button", { name: "Cancel" }));
    expect(verify().queryByRole("form", { name: "Add my experience" })).not.toBeInTheDocument();
    await fillForm();
    await userEvent.click(verify().getByRole("button", { name: "Preview" }));
    await verify().findByRole("group", { name: "Confirm experience" });
    await userEvent.click(verify().getByRole("button", { name: "Edit" }));
    expect(verify().getByLabelText(/Describe your experience/)).toHaveValue("Reviewed pull requests for the order-status service");
    await userEvent.click(verify().getByRole("button", { name: "Preview" }));
    await userEvent.click(await verify().findByRole("button", { name: "Cancel" }));
    expect(adapter.saveEvidence).not.toHaveBeenCalled();
  });

  it("can't confirm a blocked line, and a changed record sends the user back to review", async () => {
    const blocked = { ...PREVIEW, blocked: true, issues: [{ severity: "blocking" as const, code: "duplicate", message: "Fictional Consulting Group already has this accomplishment." }] };
    const adapter = captureAdapter({ previewEvidence: async () => blocked });
    await open(adapter);
    await fillForm();
    await userEvent.click(verify().getByRole("button", { name: "Preview" }));
    expect(await verify().findByRole("alert")).toHaveTextContent("already has this accomplishment");
    expect(verify().queryByLabelText(/This is accurate/)).not.toBeInTheDocument();
    expect(verify().getByRole("button", { name: "Confirm and save" })).toBeDisabled();

    vi.mocked(adapter.previewEvidence).mockResolvedValue(PREVIEW);
    vi.mocked(adapter.saveEvidence).mockRejectedValue(new ApiError(409, "This record changed in My Profile since the preview. Review it again."));
    await userEvent.click(verify().getByRole("button", { name: "Edit" }));
    await userEvent.click(verify().getByRole("button", { name: "Preview" }));
    await userEvent.click(await verify().findByLabelText(/This is accurate/));
    await userEvent.click(verify().getByRole("button", { name: "Confirm and save" }));
    expect(await verify().findByRole("alert")).toHaveTextContent("Review it again");
    expect(verify().getByRole("form", { name: "Add my experience" })).toBeInTheDocument();
  });

  it("points to My Profile when there's no record of that kind", async () => {
    await open(captureAdapter());
    await userEvent.click(verify().getAllByRole("button", { name: "Add my experience" })[0]);
    await verify().findByLabelText("Employer or project");
    await userEvent.click(verify().getByLabelText("Personal project"));
    expect(verify().getByRole("link", { name: "Add one in My Profile" })).toHaveAttribute("href", "/profile");
  });
});

describe("Lines the applicant wrote", () => {
  it("offers to remember only the applicant's own lines in My Profile", async () => {
    const mine = { text: "Wrote test plans so testers knew how to verify each change", facts: ["X1.1"] };
    const content = { ...CONTENT, experience: [CONTENT.experience[0], { ref: "X1", bullets: [...CONTENT.experience[1].bullets, mine] }] };
    const adapter = adapterWith(makeDraft({ content }), { rememberDraftLine: async () => ({ added: true }) });
    await open(adapter);
    const buttons = draftArea().getAllByRole("button", { name: "Remember in My Profile" });
    expect(buttons).toHaveLength(1); // generated lines aren't offered
    await userEvent.click(buttons[0]);
    expect(adapter.rememberDraftLine).toHaveBeenCalledWith(expect.any(String), expect.any(String),
      { ref: "X1", text: mine.text, facts: ["X1.1"] });
    expect(await draftArea().findByText(/Saved to My Profile/)).toBeInTheDocument();
  });
});
