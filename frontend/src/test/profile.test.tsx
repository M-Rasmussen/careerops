import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { liveAdapter } from "../api/live";
import { createDemoAdapter } from "../demo/adapter";
import { profileCompleteness } from "../demo/profile";
import { dateRange } from "../components/ProfileFields";
import type { ApplicantProfile } from "../types";
import { renderAt, spiedAdapter } from "./render";

const region = (name: string) => screen.getByRole("region", { name });
const contactForm = () => screen.getByRole("form", { name: "Contact information" });

function emptyProfile(): ApplicantProfile {
  const fields = {
    first_name: null, middle_name: null, last_name: null, preferred_name: null, email: null, phone: null, street_address: null,
    city: null, region: null, postal_code: null, country: null, work_authorized_us: null, requires_sponsorship: null,
    willing_to_relocate: null, preferred_workplace: null, preferred_employment_type: null, earliest_start_date: null,
    notice_period: null, desired_compensation: null, preferred_locations: [], updated_at: null, links: [], education: [], experience: [], skills: [], projects: [],
  };
  return { ...fields, completeness: profileCompleteness(fields) };
}

async function openProfile(adapter = spiedAdapter()) {
  renderAt("/profile", adapter);
  await screen.findByRole("form", { name: "Contact information" });
  return adapter;
}

afterEach(() => vi.unstubAllGlobals());

describe("My profile", () => {
  it("is reachable from the sidebar and loads the existing (fictional demo) profile", async () => {
    renderAt("/", spiedAdapter());
    await userEvent.click(screen.getByRole("link", { name: "My profile" }));
    expect(await screen.findByRole("heading", { name: "My profile", level: 1 })).toBeInTheDocument();
    expect(await within(contactForm()).findByLabelText("First name")).toHaveValue("Jordan");
    expect(screen.getByText("Your profile has 6 of 6 sections completed.")).toBeInTheDocument();
    expect(within(region("Professional experience")).getByText("Software Engineer")).toBeInTheDocument();
    expect(within(region("Professional experience")).getByText(/Mar 2021 – Present/)).toBeInTheDocument();
    expect(within(region("Technical skills")).getByRole("heading", { name: "Databases" })).toBeInTheDocument();
  });

  it("edits contact information and reports success only after the save completes", async () => {
    let finish!: () => void;
    const base = createDemoAdapter();
    const adapter = await openProfile(spiedAdapter({
      updateApplicantProfile: async (p) => { await new Promise<void>((r) => (finish = r)); return base.updateApplicantProfile(p); },
    }));
    const city = within(contactForm()).getByLabelText("City");
    await userEvent.clear(city);
    await userEvent.type(city, "Riverton");
    expect(within(contactForm()).getByText("Unsaved changes")).toBeInTheDocument();
    await userEvent.click(within(contactForm()).getByRole("button", { name: "Save changes" }));
    expect(within(contactForm()).getByRole("button", { name: "Saving…" })).toBeDisabled();
    expect(within(contactForm()).queryByText("Saved.")).not.toBeInTheDocument();
    expect(adapter.updateApplicantProfile).toHaveBeenCalledWith(expect.objectContaining({ city: "Riverton", first_name: "Jordan" }));
    // Only contact fields are sent from this form: common answers are untouched.
    expect(adapter.updateApplicantProfile).toHaveBeenCalledWith(expect.not.objectContaining({ work_authorized_us: expect.anything() }));
    finish();
    expect(await within(contactForm()).findByText("Saved.")).toBeInTheDocument();
    expect((await base.getApplicantProfile()).city).toBe("Riverton");
  });

  it("shows validation errors without saving", async () => {
    const adapter = await openProfile();
    const email = within(contactForm()).getByLabelText("Email");
    await userEvent.clear(email);
    await userEvent.type(email, "not-an-email");
    await userEvent.click(within(contactForm()).getByRole("button", { name: "Save changes" }));
    expect(within(contactForm()).getByRole("alert")).toHaveTextContent("Enter a valid email address.");
    await userEvent.clear(email);
    const phone = within(contactForm()).getByLabelText("Phone number");
    await userEvent.clear(phone);
    await userEvent.type(phone, "+44 20 7946 0958");
    await userEvent.click(within(contactForm()).getByRole("button", { name: "Save changes" }));
    await within(contactForm()).findByText("Saved.");
    expect(adapter.updateApplicantProfile).toHaveBeenCalledTimes(1);
    expect(adapter.updateApplicantProfile).toHaveBeenCalledWith(expect.objectContaining({ email: null, phone: "+44 20 7946 0958" }));
  });

  it("shows server errors as they are", async () => {
    await openProfile(spiedAdapter({ updateApplicantProfile: async () => { throw new Error("Cannot reach the CareerOps API."); } }));
    await userEvent.click(within(contactForm()).getByRole("button", { name: "Save changes" }));
    expect(await within(contactForm()).findByRole("alert")).toHaveTextContent("Cannot reach the CareerOps API.");
    expect(within(contactForm()).queryByText("Saved.")).not.toBeInTheDocument();
  });

  it("adds education with only a graduation year", async () => {
    const adapter = await openProfile();
    const edu = region("Education and qualifications");
    await userEvent.click(within(edu).getByRole("button", { name: "Add education" }));
    const form = within(edu).getByRole("form", { name: "Add education" });
    await userEvent.click(within(form).getByRole("button", { name: "Add education" }));
    expect(within(form).getByRole("alert")).toHaveTextContent("Institution is required.");
    await userEvent.type(within(form).getByLabelText("Institution *"), "Sample Night School");
    await userEvent.type(within(form).getByLabelText("Graduation year"), "2012");
    await userEvent.click(within(form).getByRole("button", { name: "Add education" }));
    expect(await within(edu).findByText("Sample Night School", { selector: "strong" })).toBeInTheDocument();
    expect(within(edu).getByText("Until 2012")).toBeInTheDocument();
    expect(adapter.createProfileRecord).toHaveBeenCalledWith("education", expect.objectContaining({
      institution: "Sample Night School", end_year: 2012, start_year: null, currently_attending: false }));
    expect(within(edu).getByRole("status")).toHaveTextContent("Added.");
  });

  it("edits employment, enforcing that a current job has no end date", async () => {
    const adapter = await openProfile();
    const exp = region("Professional experience");
    await userEvent.click(within(exp).getByRole("button", { name: "Edit Software Engineer at Fictional Analytics Co." }));
    const form = within(exp).getByRole("form", { name: "Edit Software Engineer at Fictional Analytics Co." });
    expect(within(form).getByLabelText("Responsibilities and accomplishments")).toHaveValue(
      "Maintain internal reporting APIs.\n- Moved nightly batch jobs to a task queue\n- Added integration tests for billing exports");
    await userEvent.type(within(form).getByLabelText("End year"), "2026");
    await userEvent.click(within(form).getByRole("button", { name: "Save changes" }));
    expect(within(form).getByRole("alert")).toHaveTextContent("A current position has no end date");
    await userEvent.click(within(form).getByLabelText("I currently work here"));
    await userEvent.click(within(form).getByRole("button", { name: "Save changes" }));
    expect(await within(exp).findByText(/Mar 2021 – 2026/)).toBeInTheDocument();
    expect(adapter.updateProfileRecord).toHaveBeenCalledWith("experience", expect.any(String), expect.objectContaining({
      is_current: false, end_year: 2026, employer: "Fictional Analytics Co.", technologies: ["Python", "FastAPI", "PostgreSQL"] }));
  });

  it("removes and reorders records", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    const adapter = await openProfile();
    const exp = region("Professional experience");
    await userEvent.click(within(exp).getByRole("button", { name: "Move down Software Engineer at Fictional Analytics Co." }));
    await waitFor(() => expect(within(exp).getAllByRole("listitem")[0]).toHaveTextContent("Junior Developer"));
    expect(adapter.reorderProfileRecords).toHaveBeenCalledWith("experience", expect.any(Array));
    await userEvent.click(within(exp).getByRole("button", { name: "Remove Junior Developer at Sample Web Studio" }));
    await waitFor(() => expect(within(exp).queryByText("Junior Developer", { selector: "strong" })).not.toBeInTheDocument());
    expect(window.confirm).toHaveBeenCalledWith("Remove Junior Developer at Sample Web Studio from your profile?");
  });

  it("adds skills and refuses duplicates", async () => {
    await openProfile();
    const skills = region("Technical skills");
    const addSkill = async (name: string, category: string) => {
      await userEvent.click(within(skills).getByRole("button", { name: "Add skill" }));
      const form = within(skills).getByRole("form", { name: "Add skill" });
      await userEvent.type(within(form).getByLabelText("Skill *"), name);
      await userEvent.type(within(form).getByLabelText("Category *"), category);
      await userEvent.click(within(form).getByRole("button", { name: "Add skill" }));
      return form;
    };
    const form = await addSkill("python", "Other");
    expect(await within(form).findByRole("alert")).toHaveTextContent("That skill is already in your profile.");
    await userEvent.click(within(form).getByRole("button", { name: "Cancel" }));
    await addSkill("Playwright", "Testing");
    expect(await within(skills).findByRole("heading", { name: "Testing" })).toBeInTheDocument();
    expect(within(skills).getByText("Playwright", { selector: "strong" })).toBeInTheDocument();
  });

  it("saves common answers with an explicit unanswered state", async () => {
    const adapter = await openProfile();
    const form = screen.getByRole("form", { name: "Common application questions" });
    expect(within(form).getByLabelText("Willing to relocate")).toHaveValue(""); // Not answered
    await userEvent.selectOptions(within(form).getByLabelText("Willing to relocate"), "No");
    await userEvent.selectOptions(within(form).getByLabelText("Requires current or future visa sponsorship"), "Not answered");
    await userEvent.click(within(form).getByRole("button", { name: "Save changes" }));
    await within(form).findByText("Saved.");
    expect(adapter.updateApplicantProfile).toHaveBeenCalledWith(expect.objectContaining({
      willing_to_relocate: false, requires_sponsorship: null, work_authorized_us: true, preferred_locations: ["Remote (US)", "Portland, OR"] }));
    expect(screen.getByText("Your profile has 5 of 6 sections completed.")).toBeInTheDocument();
  });

  it("warns before leaving with unsaved changes", async () => {
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    await openProfile();
    await userEvent.type(within(contactForm()).getByLabelText("Middle name"), "Q");
    await userEvent.click(screen.getByRole("link", { name: "Saved jobs" }));
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining("unsaved changes"));
    expect(window.location.pathname).toBe("/profile");
    confirm.mockReturnValue(true);
    await userEvent.click(screen.getByRole("link", { name: "Saved jobs" }));
    await waitFor(() => expect(window.location.pathname).toBe("/jobs"));
  });

  it("works with an empty, incomplete profile", async () => {
    const adapter = await openProfile(spiedAdapter({ getApplicantProfile: async () => emptyProfile(), updateApplicantProfile: async (p) => ({ ...emptyProfile(), ...p }) }));
    expect(screen.getByText("Your profile has 0 of 6 sections completed.")).toBeInTheDocument();
    expect(within(contactForm()).getByLabelText("First name")).toHaveValue("");
    expect(screen.getByText("No employment history added yet.")).toBeInTheDocument();
    await userEvent.type(within(contactForm()).getByLabelText("First name"), "Avery");
    await userEvent.click(within(contactForm()).getByRole("button", { name: "Save changes" }));
    await within(contactForm()).findByText("Saved.");
    expect(adapter.updateApplicantProfile).toHaveBeenCalledWith(expect.objectContaining({ first_name: "Avery", last_name: null }));
  });

  it("shows a load error with retry", async () => {
    renderAt("/profile", spiedAdapter({ getApplicantProfile: async () => { throw new Error("boom"); } }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't load your profile: boom");
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });
});

describe("profile helpers", () => {
  it("formats partial date ranges without inventing dates", () => {
    const r = (sy: number | null, sm: number | null, ey: number | null, em: number | null) => ({ start_year: sy, start_month: sm, end_year: ey, end_month: em });
    expect(dateRange(r(2019, 6, null, null), true, "Present")).toBe("Jun 2019 – Present");
    expect(dateRange(r(2019, null, 2021, 2), false, "Present")).toBe("2019 – Feb 2021");
    expect(dateRange(r(null, null, 2016, null), false, "Attending")).toBe("Until 2016");
    expect(dateRange(r(null, null, null, null), false, "Present")).toBe("Dates not provided");
  });
});

describe("demo applicant profile", () => {
  it("is fictional, stays in the browser, and never calls the network", async () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    const demo = createDemoAdapter();
    const p = await demo.getApplicantProfile();
    expect(p.email).toMatch(/@example\.com$/);
    expect(p.links.every((l) => /example|demo/.test(l.url))).toBe(true);
    await demo.updateApplicantProfile({ city: "Lakeside" });
    await demo.createProfileRecord("skills", { name: "Go", category: "Programming Languages" });
    await expect(demo.createProfileRecord("links", { kind: "other", url: "javascript:alert(1)" })).rejects.toThrow("valid URL");
    await expect(demo.createProfileRecord("links", { kind: "github", url: "https://github.com/other" })).rejects.toThrow("already");
    const again = await createDemoAdapter().getApplicantProfile(); // persisted in this browser only
    expect(again.city).toBe("Lakeside");
    expect(again.skills.map((s) => s.name)).toContain("Go");
    expect(fetch).not.toHaveBeenCalled();
  });
});

describe("live adapter applicant profile", () => {
  it("uses the applicant-profile endpoints", async () => {
    const fetch = vi.fn(async (_url: string, _init?: RequestInit) => new Response("{}", { status: 200 }));
    vi.stubGlobal("fetch", fetch);
    await liveAdapter.getApplicantProfile();
    await liveAdapter.updateApplicantProfile({ city: "X" });
    await liveAdapter.createProfileRecord("education", { institution: "U" });
    await liveAdapter.updateProfileRecord("skills", "a b", { name: "Go" });
    await liveAdapter.deleteProfileRecord("links", "l1");
    await liveAdapter.reorderProfileRecords("experience", ["e2", "e1"]);
    expect(fetch.mock.calls.map((c) => [c[0], c[1]?.method])).toEqual([
      ["/api/applicant-profile", undefined], ["/api/applicant-profile", "PATCH"], ["/api/applicant-profile/education", "POST"],
      ["/api/applicant-profile/skills/a%20b", "PATCH"], ["/api/applicant-profile/links/l1", "DELETE"],
      ["/api/applicant-profile/experience/order", "PUT"],
    ]);
  });
});
