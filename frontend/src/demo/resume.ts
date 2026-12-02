// Demo-only resume import: a prerecorded extraction of a fictional resume ("Jordan Sample"), compared with the demo
// profile in the browser. No file is read or uploaded and no network request is made. The comparison and import
// follow the API's rules: never match on employer or school name alone, skip exact duplicates, all or nothing.
import type {
  ApplicantProfile, DataAdapter, ImportedCollection, ProfileRecord, ResumeContactField, ResumeImportRequest,
  ResumeImportResult, ResumePreview, ResumeRecordSuggestion, SuggestionStatus,
} from "../types";

type ProfileMethods = Pick<DataAdapter, "getApplicantProfile" | "updateApplicantProfile" | "createProfileRecord" | "updateProfileRecord">;
type Methods = Pick<DataAdapter, "previewResume" | "importResume">;
type Rec = Record<string, unknown>;

const COLLECTIONS: ImportedCollection[] = ["links", "education", "experience", "skills"];
const TOP = "Top of resume";

export const SAMPLE_RESUME_TEXT = `Jordan Sample
Springfield, OR | jordan.sample@example.com | +1 555 010 0123
linkedin.com/in/jordan-sample-demo | github.com/jordan-sample-demo
EXPERIENCE
Software Engineer — Fictional Analytics Co., Portland, OR        Mar 2021 – Present
• Maintain internal reporting APIs used by 40+ analysts
• Moved nightly batch jobs to a task queue, cutting runtime by 35%
Technologies: Python, FastAPI, PostgreSQL, Redis
Junior Developer | Sample Web Studio | Jul 2018 – Feb 2021
• Built and maintained client websites
Volunteer Developer, Example Food Bank        2017
EDUCATION
Example State University — Bachelor's, Computer Science, 2014 – 2018
SKILLS
Languages: Python, TypeScript, SQL
Tools: Docker, Redis, FastAPI, Quuxworks
AWARDS
Fictional Hackathon, first place (2019)`;

const contact = (field: ResumeContactField, value: string, evidence: string, status: SuggestionStatus = "found", notes: string[] = []) =>
  ({ field, value, evidence, section: TOP, status, notes });

function record(c: ImportedCollection, i: number, value: Rec, evidence: string, section: string, status: SuggestionStatus = "found", notes: string[] = []) {
  return { key: `${c}-${i}`, record: value, evidence, section, status, notes };
}

const LINES = SAMPLE_RESUME_TEXT.split("\n");
const SAMPLE = {
  contact: [
    contact("first_name", "Jordan", LINES[0]), contact("last_name", "Sample", LINES[0]),
    contact("email", "jordan.sample@example.com", LINES[1]), contact("phone", "+1 555 010 0123", LINES[1]),
    contact("city", "Springfield", LINES[1]), contact("region", "OR", LINES[1]),
  ],
  links: [
    record("links", 0, { kind: "linkedin", label: null, url: "https://linkedin.com/in/jordan-sample-demo" }, LINES[2], TOP),
    record("links", 1, { kind: "github", label: null, url: "https://github.com/jordan-sample-demo" }, LINES[2], TOP),
  ],
  education: [record("education", 0, {
    institution: "Example State University", degree: "Bachelor's", field_of_study: "Computer Science", start_year: 2014,
    start_month: null, end_year: 2018, end_month: null, currently_attending: false, location: null, notes: null,
  }, LINES[13], "Education")],
  experience: [
    record("experience", 0, {
      employer: "Fictional Analytics Co.", title: "Software Engineer", employment_type: null, start_year: 2021, start_month: 3,
      end_year: null, end_month: null, is_current: true, location: "Portland, OR", workplace_type: null,
      description: "- Maintain internal reporting APIs used by 40+ analysts\n- Moved nightly batch jobs to a task queue, cutting runtime by 35%",
      technologies: ["Python", "FastAPI", "PostgreSQL", "Redis"],
    }, LINES.slice(4, 8).join("\n"), "Experience"),
    record("experience", 1, {
      employer: "Sample Web Studio", title: "Junior Developer", employment_type: null, start_year: 2018, start_month: 7,
      end_year: 2021, end_month: 2, is_current: false, location: null, workplace_type: null,
      description: "- Built and maintained client websites", technologies: [],
    }, LINES.slice(8, 10).join("\n"), "Experience"),
    record("experience", 2, {
      employer: "Example Food Bank", title: "Volunteer Developer", employment_type: null, start_year: 2017, start_month: null,
      end_year: null, end_month: null, is_current: false, location: null, workplace_type: null, description: null, technologies: [],
    }, LINES[10], "Experience", "needs_review", ["Only one date was found for this role."]),
  ],
  skills: [
    ...["Python", "TypeScript", "SQL"].map((name, i) =>
      record("skills", i, { name, category: "Programming Languages", proficiency: null, years_experience: null }, LINES[15], "Skills")),
    ...[["Docker", "Tools"], ["Redis", "Tools"], ["FastAPI", "Tools"]].map(([name, category], i) =>
      record("skills", i + 3, { name, category, proficiency: null, years_experience: null }, LINES[16], "Skills")),
    record("skills", 6, { name: "Quuxworks", category: "Tools", proficiency: null, years_experience: null }, LINES[16], "Skills",
      "needs_review", ["Not in CareerOps' skill dictionary; check it's a skill you want to list."]),
  ],
};

// --- Same comparison rules as the API (app/services/resume/importer.py) ---

const norm = (v: unknown) =>
  String(v ?? "").toLowerCase().replace(/&/g, " and ").replace(/[^a-z0-9+# ]+/g, " ")
    .replace(/\b(the|inc|llc|ltd|co|corp|corporation|company)\b/g, "").split(/\s+/).filter(Boolean).join(" ");
const linkKey = (url: unknown) => {
  try {
    const u = new URL(String(url));
    return (u.hostname.replace(/^www\./, "") + u.pathname.replace(/\/+$/, "")).toLowerCase();
  } catch {
    return String(url);
  }
};
const empty = (v: unknown) => v == null || v === "" || v === false || (Array.isArray(v) && v.length === 0);

export function duplicateKey(c: ImportedCollection, r: Rec): string {
  if (c === "links") return linkKey(r.url);
  if (c === "skills") return String(r.name).trim().toLowerCase();
  if (c === "education") return [norm(r.institution), norm(r.degree), norm(r.field_of_study), r.end_year ?? ""].join("|");
  return [norm(r.employer), norm(r.title), r.start_year ?? "", r.start_month ?? ""].join("|");
}

function probablySame(c: ImportedCollection, s: Rec, r: Rec): boolean {
  if (c === "links") return linkKey(s.url) === linkKey(r.url) || (["linkedin", "github"].includes(String(s.kind)) && s.kind === r.kind);
  if (c === "skills") return String(s.name).trim().toLowerCase() === String(r.name).toLowerCase();
  const both = (f: string) => !empty(s[f]) && !empty(r[f]) && norm(s[f]) === norm(r[f]);
  if (c === "education") return both("institution") && (both("degree") || both("field_of_study") || both("end_year"));
  return both("employer") && (both("title") || (both("start_year") && s.start_month === r.start_month));
}

function identical(s: Rec, r: Rec): boolean {
  return Object.entries(s).every(([k, v]) => {
    if (empty(v)) return true;
    if (Array.isArray(v)) return v.every((x) => ((r[k] as unknown[]) ?? []).some((y) => norm(y) === norm(x)));
    return typeof v === "string" ? norm(v) === norm(r[k]) : v === r[k];
  });
}

function summary(c: ImportedCollection, r: Rec): string {
  if (c === "links") return String(r.url);
  if (c === "skills") return `${r.name} (${r.category})`;
  if (c === "education") return [r.institution, r.degree, r.field_of_study, r.end_year].filter(Boolean).join(", ");
  return `${r.title} at ${r.employer}${r.start_year ? `, from ${r.start_year}` : ""}`;
}

export function samplePreview(profile: ApplicantProfile): ResumePreview {
  const records = (c: ImportedCollection): ResumeRecordSuggestion[] => SAMPLE[c].map((s) => {
    const same = (profile[c] as ProfileRecord[]).find((r) => probablySame(c, s.record, r as unknown as Rec));
    const match = same ? { id: same.id, summary: summary(c, same as unknown as Rec), identical: identical(s.record, same as unknown as Rec) } : null;
    return { ...s, record: { ...s.record }, match };
  });
  return {
    parser: "demo-recording", file: { kind: "pdf", size_bytes: 48_213, pages: 1, characters: SAMPLE_RESUME_TEXT.length },
    text: SAMPLE_RESUME_TEXT,
    warnings: ["Demo: this is a prerecorded extraction of a fictional resume. No file was read or uploaded."],
    contact: SAMPLE.contact.map((s) => {
      const existing = profile[s.field];
      const same = existing != null && (s.field === "phone"
        ? existing.replace(/\D/g, "") === s.value.replace(/\D/g, "")
        : existing.trim().toLowerCase() === s.value.toLowerCase());
      return { ...s, existing, same };
    }),
    links: records("links"), education: records("education"), experience: records("experience"), skills: records("skills"),
    unrecognized: [{ section: "Awards", text: "Fictional Hackathon, first place (2019)" }],
  };
}

/** Update keeps saved values the import leaves empty; dates (with the "current" flag) move together. */
function mergePatch(c: ImportedCollection, record: Rec): Rec {
  const flag = c === "education" ? "currently_attending" : c === "experience" ? "is_current" : null;
  const dateKeys = flag ? ["start_year", "start_month", "end_year", "end_month", flag] : [];
  const dated = dateKeys.some((k) => !empty(record[k]));
  return Object.fromEntries(Object.entries(record).filter(([k, v]) => (dateKeys.includes(k) ? dated : !empty(v))));
}

export function resumeMethods<S>(get: () => S, set: (s: S) => void, profile: ProfileMethods): Methods {
  const done = new Map<string, { fingerprint: string; result: Omit<ResumeImportResult, "profile" | "replayed"> }>();
  return {
    async previewResume() {
      return samplePreview(await profile.getApplicantProfile());
    },
    async importResume(req: ResumeImportRequest) {
      const fingerprint = JSON.stringify({ ...req, idempotency_key: null });
      const previous = done.get(req.idempotency_key);
      if (previous) {
        if (previous.fingerprint !== fingerprint) throw new Error("This import was already confirmed with different selections. Start the import again.");
        return { ...previous.result, replayed: true, profile: await profile.getApplicantProfile() };
      }
      const zero = () => ({ links: 0, education: 0, experience: 0, skills: 0 });
      const result = { contact_fields: Object.keys(req.contact).sort(), added: zero(), updated: zero(), skipped_duplicates: zero() };
      const snapshot = get();
      try { // all or nothing: any failure restores the demo profile as it was
        if (result.contact_fields.length) await profile.updateApplicantProfile(req.contact);
        for (const c of COLLECTIONS) {
          const saved = (await profile.getApplicantProfile())[c] as ProfileRecord[];
          const keys = new Set(saved.map((r) => duplicateKey(c, r as unknown as Rec)));
          for (const item of req[c]) {
            if (item.action === "update") {
              if (!saved.some((r) => r.id === item.target_id)) throw new Error("A record you chose to update is no longer in your profile.");
              await profile.updateProfileRecord(c, item.target_id!, mergePatch(c, item.record));
              result.updated[c] += 1;
            } else if (keys.has(duplicateKey(c, item.record))) {
              result.skipped_duplicates[c] += 1;
            } else {
              await profile.createProfileRecord(c, item.record);
              keys.add(duplicateKey(c, item.record));
              result.added[c] += 1;
            }
          }
        }
      } catch (err) {
        set(snapshot);
        throw err;
      }
      done.set(req.idempotency_key, { fingerprint, result });
      return { ...result, replayed: false, profile: await profile.getApplicantProfile() };
    },
  };
}
