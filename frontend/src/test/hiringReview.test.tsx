import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import type { ResumePreparation, ResumeReviewSummary } from "../types";
import { ReviewSummary } from "../pages/ResumeWorkspace";
import { isWorking, progressText, stateLabel } from "../pages/resumePreparation";

afterEach(cleanup);

const prep = (over: Partial<ResumePreparation>): ResumePreparation => ({
  application_id: "a", status: "preparing", task: "prepare", draft_id: null, error: null, instruction: null,
  updated_at: null, ...over,
});
const summary = (over: Partial<ResumeReviewSummary>): ResumeReviewSummary => ({
  status: "completed", reason: null, correction: "not_needed", selection: null, unresolved: [], gaps: [], ...over,
});

describe("Phase 5: independent review and optimization", () => {
  it("names each stage of the bounded operation", () => {
    expect(stateLabel(prep({ stage: "writing" }))).toBe("Preparing résumé");
    expect(stateLabel(prep({ stage: "reviewing" }))).toBe("Reviewing résumé");
    expect(stateLabel(prep({ stage: "optimizing" }))).toBe("Optimizing résumé");
    expect(stateLabel(prep({ task: "revise", stage: "writing" }))).toBe("Revising résumé");
    expect(stateLabel(prep({ status: "ready" }))).toBe("Résumé ready");
    expect(stateLabel(prep({ status: "failed" }))).toBe("Generation failed");
    expect(progressText(prep({ stage: "reviewing" }))).toMatch(/recruiter and hiring manager/);
  });

  it("says when the work waits for its one retry after a rate limit", () => {
    const waiting = prep({ status: "queued", stage: "rate_limited" });
    expect(stateLabel(waiting)).toBe("Rate-limited, retrying");
    expect(progressText(waiting)).toBe("Temporarily rate-limited. Retrying when available…");
    expect(isWorking(waiting)).toBe(true); // keeps polling until the retry runs
    expect(stateLabel(prep({ status: "queued" }))).toBe("Queued");
  });

  it("says plainly what the review did, without scores or promises", () => {
    render(<ReviewSummary review={summary({ correction: "accepted" })} />);
    const note = screen.getByRole("note");
    expect(note).toHaveTextContent("Independent review completed: one optimization was applied.");
    expect(note.textContent).not.toMatch(/score|%|interview guarantee|will get/i);
  });

  it("never presents a failed review as passed", () => {
    render(<ReviewSummary review={summary({ status: "failed", reason: "The model didn't respond in time." })} />);
    const note = screen.getByRole("note");
    expect(note).toHaveTextContent("Independent review didn't complete");
    expect(note).toHaveTextContent("hasn't been independently reviewed");
    expect(note.className).toContain("warn-text");
  });

  it("says nothing about a review when none was requested (the default)", () => {
    const { container } = render(<ReviewSummary review={summary({ status: "not_requested" })} />);
    expect(container).toBeEmptyDOMElement();  // a valid one-page résumé: nothing to report
    cleanup();
    render(<ReviewSummary review={summary({ status: "not_requested", correction: "accepted" })} />);
    expect(screen.getByRole("note")).toHaveTextContent("One automatic optimization was applied.");
    cleanup();
    render(<ReviewSummary review={summary({
      status: "not_requested", correction: "rejected", selection: "the corrected version was longer",
      unresolved: ["Still 2 pages: about 3 lines run past page one."],
    })} />);
    const note = screen.getByRole("note");
    expect(note).toHaveTextContent("An automatic optimization wasn't used (the corrected version was longer).");
    expect(note).toHaveTextContent("Still 2 pages");
    expect(note.textContent).not.toMatch(/review/i);
    expect(progressText(prep({ stage: "optimizing" }))).toBe("Optimizing the résumé…");
  });

  it("lists what is still open and the genuine gaps", () => {
    render(<ReviewSummary review={summary({
      correction: "rejected", selection: "the corrected version was longer",
      unresolved: ["Still 2 pages: about 3 lines run past page one."], gaps: ["Kubernetes in production"],
    })} />);
    const note = screen.getByRole("note");
    expect(note).toHaveTextContent("its suggested optimization wasn't used (the corrected version was longer)");
    expect(screen.getByText(/Still 2 pages/)).toBeInTheDocument();
    expect(note).toHaveTextContent("Kubernetes in production");
  });
});
