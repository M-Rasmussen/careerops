// Demo-only applicant profile: a fictional person ("Jordan Sample") stored in the browser. No network requests.
// Mirrors the API's rules closely enough for representative editing (required fields, http(s) links, one LinkedIn /
// GitHub, case-insensitive skill de-duplication, date order, "current" / "ongoing" means no end date).
import type {
  ApplicantProfile, ApplicantProfileFields, DataAdapter, ProfileCollection, ProfileEducation, ProfileExperience, ProfileLink,
  ProfileProject, ProfileRecord, ProfileSkill,
} from "../types";

export interface ApplicantState {
  fields: ApplicantProfileFields & { updated_at: string | null };
  links: ProfileLink[];
  education: ProfileEducation[];
  experience: ProfileExperience[];
  skills: ProfileSkill[];
  projects: ProfileProject[];
}

type Methods = Pick<DataAdapter, "getApplicantProfile" | "updateApplicantProfile" | "getResumePreferences" | "saveResumePreferences" | "createProfileRecord" | "updateProfileRecord" |
  "deleteProfileRecord" | "reorderProfileRecords">;

const AT = "2026-01-15T12:00:00Z";
const base = () => ({ id: crypto.randomUUID(), created_at: AT, updated_at: AT });

export function seedApplicant(): ApplicantState {
  return {
    fields: {
      first_name: "Jordan", middle_name: null, last_name: "Sample", preferred_name: "Jo", email: "jordan.sample@example.com",
      phone: "+1 555 010 0199", street_address: null, city: "Springfield", region: "OR", postal_code: "97000", country: "United States",
      work_authorized_us: true, requires_sponsorship: false, willing_to_relocate: null, preferred_workplace: "remote",
      preferred_employment_type: "Full-time", earliest_start_date: null, notice_period: "Two weeks", desired_compensation: null,
      preferred_locations: ["Remote (US)", "Portland, OR"], updated_at: AT,
    },
    links: [
      { ...base(), position: 1, kind: "github", label: null, url: "https://github.com/jordan-sample-demo" },
      { ...base(), position: 2, kind: "portfolio", label: null, url: "https://jordan-sample.example.com/" },
    ],
    education: [{
      ...base(), position: 1, institution: "Example State University", degree: "Bachelor's", field_of_study: "Computer Science",
      start_year: 2014, start_month: 9, end_year: 2018, end_month: 5, currently_attending: false, location: "Springfield, OR", notes: null,
    }],
    experience: [
      {
        ...base(), position: 1, employer: "Fictional Analytics Co.", title: "Software Engineer", employment_type: "Full-time",
        start_year: 2021, start_month: 3, end_year: null, end_month: null, is_current: true, location: "Portland, OR", workplace_type: "hybrid",
        description: "Maintain internal reporting APIs.\n- Moved nightly batch jobs to a task queue\n- Added integration tests for billing exports",
        technologies: ["Python", "FastAPI", "PostgreSQL"],
      },
      {
        ...base(), position: 2, employer: "Sample Web Studio", title: "Junior Developer", employment_type: "Full-time",
        start_year: 2018, start_month: 7, end_year: 2021, end_month: 2, is_current: false, location: null, workplace_type: "onsite",
        description: "Built and maintained client websites.", technologies: ["JavaScript", "React"],
      },
    ],
    skills: [
      { ...base(), name: "Python", category: "Programming Languages", proficiency: "advanced", years_experience: null },
      { ...base(), name: "TypeScript", category: "Programming Languages", proficiency: null, years_experience: null },
      { ...base(), name: "PostgreSQL", category: "Databases", proficiency: null, years_experience: null },
      { ...base(), name: "Docker", category: "DevOps", proficiency: null, years_experience: null },
    ],
    projects: [{
      ...base(), position: 1, name: "Trail Conditions Tracker", role: "Personal project", url: null,
      repository_url: "https://github.com/jordan-sample-demo/trails", demo_url: null,
      start_year: 2023, start_month: 4, end_year: null, end_month: null, is_ongoing: true,
      description: "- Collects fictional trail reports into a searchable map\n- Nightly import job with retry and alerting",
      technologies: ["Go", "SQLite", "Leaflet"],
    }],
  };
}

/** Same rule as the API: a section counts only when its core information is present. */
export function profileCompleteness(p: Omit<ApplicantProfile, "completeness">): ApplicantProfile["completeness"] {
  const sections = {
    contact: Boolean(p.first_name && p.last_name && p.email), links: p.links.length > 0, education: p.education.length > 0,
    experience: p.experience.length > 0, skills: p.skills.length > 0,
    questions: p.work_authorized_us !== null && p.requires_sponsorship !== null,
  };
  return { sections, completed: Object.values(sections).filter(Boolean).length, total: 6 };
}

const http = /^https?:\/\/[^\s/$.?#][^\s]*$/i;
const REQUIRED: Record<ProfileCollection, string[]> = {
  links: ["kind", "url"], education: ["institution"], experience: ["employer", "title"], skills: ["name", "category"], projects: ["name"],
};

export function checkRecord(c: ProfileCollection, r: Record<string, unknown>, others: ProfileRecord[]): void {
  for (const f of REQUIRED[c]) if (!String(r[f] ?? "").trim()) throw new Error(`${f}: Field required`);
  for (const key of c === "projects" ? ["url", "repository_url", "demo_url"] : c === "links" ? ["url"] : []) {
    if (r[key] != null && r[key] !== "" && !http.test(String(r[key]))) throw new Error(`${key}: Input should be a valid URL`);
  }
  if (c === "projects" && r.repository_url && !/^https?:\/\/(www\.)?github\.com\/[^/\s]+\/[^/\s]+/i.test(String(r.repository_url))) {
    throw new Error("repository_url: Enter a GitHub repository link (https://github.com/owner/repository)");
  }
  if (c === "links") {
    if (!http.test(String(r.url))) throw new Error("url: Input should be a valid URL");
    const links = others as ProfileLink[];
    if (links.some((l) => l.url === r.url) || (["linkedin", "github"].includes(String(r.kind)) && links.some((l) => l.kind === r.kind))) {
      throw new Error("That link is already in your profile (only one LinkedIn and one GitHub profile are allowed).");
    }
  }
  if (c === "skills" && (others as ProfileSkill[]).some((s) => s.name.toLowerCase() === String(r.name).trim().toLowerCase())) {
    throw new Error("That skill is already in your profile.");
  }
  if (c === "education" || c === "experience" || c === "projects") {
    const n = (k: string) => (r[k] == null ? null : Number(r[k]));
    for (const p of ["start", "end"]) if (n(`${p}_month`) !== null && n(`${p}_year`) === null) throw new Error(`${p}_month needs ${p}_year`);
    const [sy, ey] = [n("start_year"), n("end_year")];
    if (sy !== null && ey !== null && ey * 100 + (n("end_month") ?? 12) < sy * 100 + (n("start_month") ?? 1)) {
      throw new Error("The end date can't be before the start date");
    }
    if (c === "experience" && r.is_current && ey !== null) throw new Error("A current position has no end date");
    if (c === "projects" && r.is_ongoing && ey !== null) throw new Error("An ongoing project has no end date");
  }
}

export function profileMethods(get: () => ApplicantState, set: (s: ApplicantState) => void): Methods {
  const now = () => new Date().toISOString();
  let preferences = ""; // demo: kept in memory for this visit
  const read = (): ApplicantProfile => {
    const s = get();
    const skills = [...s.skills].sort((a, b) => a.category.localeCompare(b.category) || a.name.toLowerCase().localeCompare(b.name.toLowerCase()));
    const byPos = <T extends { position: number }>(xs: T[]) => [...xs].sort((a, b) => a.position - b.position);
    const p = { ...s.fields, links: byPos(s.links), education: byPos(s.education), experience: byPos(s.experience), skills,
      projects: byPos(s.projects) };
    return { ...p, completeness: profileCompleteness(p) };
  };
  const records = (c: ProfileCollection) => get()[c] as ProfileRecord[];
  const put = (c: ProfileCollection, rows: ProfileRecord[]) => set({ ...get(), [c]: rows });
  const find = (c: ProfileCollection, id: string) => {
    const r = records(c).find((x) => x.id === id);
    if (!r) throw new Error("Record not found");
    return r;
  };

  return {
    async getResumePreferences() { return { text: preferences }; },
    async saveResumePreferences(text) {
      if (text.trim().length > 4000) throw new Error("Résumé preferences can be at most 4,000 characters.");
      preferences = text.trim();
      return { text: preferences };
    },
    async getApplicantProfile() {
      return read();
    },
    async updateApplicantProfile(patch) {
      if (patch.email && !/^[^@\s]+@[^@\s]+\.[^@\s.]+$/.test(patch.email)) throw new Error("email: Enter a valid email address");
      set({ ...get(), fields: { ...get().fields, ...patch, updated_at: now() } });
      return read();
    },
    async createProfileRecord(c, body) {
      checkRecord(c, body, records(c));
      const position = c === "skills" ? undefined : Math.max(0, ...records(c).map((r) => (r as ProfileLink).position)) + 1;
      const row = { ...body, id: crypto.randomUUID(), created_at: now(), updated_at: now(), ...(position && { position }) } as ProfileRecord;
      put(c, [...records(c), row]);
      return row;
    },
    async updateProfileRecord(c, id, patch) {
      const row = { ...find(c, id), ...patch, updated_at: now() } as ProfileRecord;
      checkRecord(c, row as unknown as Record<string, unknown>, records(c).filter((r) => r.id !== id));
      put(c, records(c).map((r) => (r.id === id ? row : r)));
      return row;
    },
    async deleteProfileRecord(c, id) {
      find(c, id);
      put(c, records(c).filter((r) => r.id !== id));
    },
    async reorderProfileRecords(c, ids) {
      const rows = records(c) as ProfileLink[];
      if (ids.length !== rows.length || new Set(ids).size !== ids.length || !ids.every((id) => rows.some((r) => r.id === id))) {
        throw new Error("ids must list every record exactly once");
      }
      put(c, rows.map((r) => ({ ...r, position: ids.indexOf(r.id) + 1 })));
      return records(c);
    },
  };
}
