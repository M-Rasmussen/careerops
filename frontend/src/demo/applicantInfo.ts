// Demo-only application-specific applicant information: per-draft copies of the fictional demo profile, kept in the
// browser. No network requests. Same rules as the API (app/services/applicant_info.py): editing a copy never changes
// the demo profile; refresh copies only what is selected; nothing is removed automatically.
import type {
  ApplicantInfo, ApplicantInfoComparison, ApplicantProfile, ApplicantSnapshot, DataAdapter, ProfileCollection, ProfileRecord,
  RecordDifference,
} from "../types";
import { checkRecord, profileCompleteness, type ApplicantState } from "./profile";

export type StoredInfo = Omit<ApplicantInfo, "editable" | "completeness">;
type Methods = Pick<DataAdapter, "getApplicantInfo" | "updateApplicantInfo" | "compareApplicantInfo" | "refreshApplicantInfo">;
type Rec = Record<string, unknown>;
interface Store { applicant: ApplicantState; applicantInfo: Record<string, StoredInfo>; apps: { id: string; status: string }[] }

const SECTIONS: ProfileCollection[] = ["links", "education", "experience", "skills", "projects"];
const META = new Set(["id", "source_id", "created_at", "updated_at", "position"]);
/** A record's content with sorted keys, so two copies compare equal by JSON. */
const content = (r: object): Rec =>
  Object.fromEntries(Object.entries(r).filter(([k]) => !META.has(k)).sort(([a], [b]) => a.localeCompare(b)));
const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);
const clone = <T>(x: T): T => JSON.parse(JSON.stringify(x)) as T;

function masterRecords(a: ApplicantState, c: ProfileCollection): ProfileRecord[] {
  const rows = [...(a[c] as ProfileRecord[])];
  return c === "skills"
    ? rows.sort((x, y) => (x as { category: string }).category.localeCompare((y as { category: string }).category))
    : rows.sort((x, y) => (x as { position: number }).position - (y as { position: number }).position);
}

function snapshotFrom(a: ApplicantState): ApplicantSnapshot {
  const { updated_at: _u, ...profile } = a.fields;
  const copy = (c: ProfileCollection) => masterRecords(a, c).map((r) => ({ ...content(r), id: crypto.randomUUID(), source_id: r.id }));
  return {
    schema_version: 2, profile, links: copy("links"), education: copy("education"), experience: copy("experience"), skills: copy("skills"),
    projects: copy("projects"),
  } as ApplicantSnapshot;
}

export function newInfo(applicationId: string, a: ApplicantState): StoredInfo {
  const at = new Date().toISOString();
  return { application_id: applicationId, version: 1, copied_from_profile_at: a.fields.updated_at, created_at: at, updated_at: at, snapshot: snapshotFrom(a) };
}

function validate(s: ApplicantSnapshot): void {
  if (s.profile.email && !/^[^@\s]+@[^@\s]+\.[^@\s.]+$/.test(s.profile.email)) throw new Error("email: Enter a valid email address");
  for (const c of SECTIONS) {
    const rows = s[c] as unknown as ProfileRecord[];
    rows.forEach((r) => checkRecord(c, r as unknown as Rec, rows.filter((o) => o !== r)));
  }
}

export function applicantInfoMethods(get: () => Store, set: (info: Record<string, StoredInfo>) => void): Methods {
  const find = (id: string) => {
    const info = get().applicantInfo[id];
    if (!info) throw new Error("No applicant information for this application");
    return info;
  };
  const read = (info: StoredInfo): ApplicantInfo => {
    const s = info.snapshot;
    const flat = { ...s.profile, links: s.links, education: s.education, experience: s.experience, skills: s.skills };
    return {
      ...clone(info), editable: get().apps.find((a) => a.id === info.application_id)?.status === "preparing",
      completeness: profileCompleteness(flat as unknown as Omit<ApplicantProfile, "completeness">),
    };
  };
  const save = (id: string, version: number, change: (s: ApplicantSnapshot) => void): ApplicantInfo => {
    const info = find(id);
    if (!read(info).editable) throw new Error("This application is recorded as submitted, so its applicant information can't be changed.");
    if (info.version !== version) throw new Error("This applicant information was changed elsewhere (for example in another tab). Reload to get the latest version.");
    const snapshot = { ...clone(info.snapshot), schema_version: 2 } as ApplicantSnapshot; // a version-1 copy is upgraded on save
    change(snapshot);
    for (const c of SECTIONS) for (const r of snapshot[c] as Rec[]) { r.id ??= crypto.randomUUID(); r.source_id ??= null; }
    validate(snapshot);
    const next = { ...info, snapshot, version: info.version + 1, updated_at: new Date().toISOString() };
    set({ ...get().applicantInfo, [id]: next });
    return read(next);
  };
  const master = () => {
    const a = get().applicant;
    const { updated_at: _u, ...fields } = a.fields;
    return { fields: fields as Rec, records: Object.fromEntries(SECTIONS.map((c) => [c, new Map(masterRecords(a, c).map((r) => [r.id, content(r)]))])) };
  };

  return {
    async getApplicantInfo(id) {
      return read(find(id));
    },
    async updateApplicantInfo(id, update) {
      return save(id, update.version, (s) => {
        if (update.profile) Object.assign(s.profile, update.profile);
        for (const c of SECTIONS) if (update[c]) (s as unknown as Record<string, unknown>)[c] = clone(update[c]);
      });
    },
    async compareApplicantInfo(id): Promise<ApplicantInfoComparison> {
      const info = find(id);
      const m = master();
      const profile = info.snapshot.profile as unknown as Rec;
      const out = {
        version: info.version,
        fields: Object.keys(m.fields).filter((f) => !same(profile[f], m.fields[f]))
          .map((f) => ({ field: f, application: profile[f], profile: m.fields[f] })),
      } as ApplicantInfoComparison;
      for (const c of SECTIONS) {
        const records = m.records[c];
        const copied = (info.snapshot[c] as unknown as Rec[]).filter((r) => r.source_id);
        const diffs: RecordDifference[] = copied.flatMap((r): RecordDifference[] => {
          const sid = r.source_id as string;
          const theirs = records.get(sid);
          if (!theirs) return [{ source_id: sid, change: "not_in_profile", application: content(r), profile: null }];
          return same(content(r), theirs) ? [] : [{ source_id: sid, change: "changed", application: content(r), profile: theirs }];
        });
        for (const [sid, theirs] of records) {
          if (!copied.some((r) => r.source_id === sid)) diffs.push({ source_id: sid, change: "new", application: null, profile: theirs });
        }
        out[c] = diffs;
      }
      return out;
    },
    async refreshApplicantInfo(id, req) {
      const m = master();
      return save(id, req.version, (s) => {
        for (const f of req.fields) (s.profile as unknown as Rec)[f] = clone(m.fields[f]);
        for (const c of SECTIONS) {
          for (const sid of req[c]) {
            const theirs = m.records[c].get(sid);
            if (!theirs) throw new Error("A selected record is no longer in My Profile. Compare again.");
            const rows = s[c] as unknown as Rec[];
            const mine = rows.find((r) => r.source_id === sid);
            if (mine) Object.assign(mine, clone(theirs));
            else rows.push({ ...clone(theirs), id: crypto.randomUUID(), source_id: sid });
          }
        }
      });
    },
  };
}
