// Simulated document library for the public demo. Fictional metadata only, kept in memory: an "uploaded" file is never
// read or stored (only its name and size are recorded), and a download is a clearly labelled text placeholder. It follows
// the API's rules: one master per kind, the current version and versions a (fictional) application selected can't be
// deleted, the master can't be deleted until cleared, and a new version identical to the current one is refused.
import type { DataAdapter, DocumentDetail, DocumentKind, DocumentVersion } from "../types";
import { addDays, today } from "../dates";
import { resumeFileProblem } from "../pages/ResumeImport";

type Methods = Pick<DataAdapter, "listDocuments" | "getDocument" | "uploadDocument" | "downloadDocumentVersion" |
  "updateDocument" | "uploadDocumentVersion" | "deleteDocument" | "deleteDocumentVersion">;

const PDF = "application/pdf";
const DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document";
const fakeHash = () => Array.from(crypto.getRandomValues(new Uint8Array(32)), (b) => b.toString(16).padStart(2, "0")).join("");

function version(no: number, filename: string, size: number, daysAgo: number): DocumentVersion {
  return {
    id: crypto.randomUUID(), version_no: no, original_filename: filename, media_type: filename.endsWith(".pdf") ? PDF : DOCX,
    size_bytes: size, page_count: filename.endsWith(".pdf") ? 1 : null, sha256: fakeHash(), source: "upload",
    copied_from_version_id: null, created_at: `${addDays(today(), -daysAgo)}T15:00:00Z`,
  };
}

function document(kind: DocumentKind, title: string, isMaster: boolean, versions: DocumentVersion[]): DocumentDetail {
  const sorted = [...versions].sort((a, b) => b.version_no - a.version_no);
  return {
    id: crypto.randomUUID(), kind, title, application_id: null, is_master: isMaster,
    created_at: sorted[sorted.length - 1].created_at, updated_at: sorted[0].created_at, latest_version: sorted[0], versions: sorted,
  };
}

function seed(): DocumentDetail[] {
  return [
    document("resume", "Jordan Sample — Resume", true,
      [version(1, "Jordan-Sample-Resume.pdf", 48_213, 30), version(2, "Jordan-Sample-Resume-2026.pdf", 51_904, 6)]),
    document("resume", "Data-focused resume", false, [version(1, "Resume-Data.docx", 22_118, 12)]),
    document("cover_letter", "General cover letter", false, [version(1, "Cover-Letter.docx", 14_502, 9)]),
  ];
}

const IN_USE = (what: string) => `An application has selected ${what}. Nothing was deleted.`;

export function demoDocuments(): { methods: Methods; reset(): void } {
  let docs = seed();
  // The master resume's first version is "selected" by a fictional Preparing application, to show that protection.
  let selected = new Set([docs[0].versions[docs[0].versions.length - 1].id]);
  const touch = (d: DocumentDetail, changes: Partial<DocumentDetail>) => {
    const next = { ...d, ...changes, updated_at: new Date().toISOString() };
    next.latest_version = next.versions[0];
    docs = docs.map((x) => (x.id === d.id ? next : x));
    return structuredClone(next);
  };
  const find = (id: string) => {
    const d = docs.find((x) => x.id === id);
    if (!d) throw new Error("Document not found");
    return d;
  };
  const strip = ({ versions: _versions, ...d }: DocumentDetail) => d;
  return {
    reset() {
      docs = seed();
      selected = new Set([docs[0].versions[docs[0].versions.length - 1].id]);
    },
    methods: {
      async listDocuments() {
        return [...docs].sort((a, b) => b.updated_at.localeCompare(a.updated_at)).map(strip);
      },
      async getDocument(id) {
        return structuredClone(find(id));
      },
      async uploadDocument(kind, title, file) {
        const clean = title.trim();
        if (!clean) throw new Error("X-Document-Title: Enter a title");
        const problem = resumeFileProblem(file, kind === "resume" ? "resume" : "cover letter");
        if (problem) throw new Error(problem);
        const created = document(kind, clean, false, [{ ...version(1, file.name, file.size, 0), created_at: new Date().toISOString() }]);
        docs = [...docs, created];
        return structuredClone(created);
      },
      async updateDocument(id, { title, is_master }) {
        let d = find(id);
        if (title !== undefined) {
          if (!title.trim() || title.trim().length > 200) throw new Error("title: Enter a title (at most 200 characters)");
          d = { ...d, title: title.replace(/\s+/g, " ").trim() };
        }
        if (is_master === true && !d.is_master) { // replaces the previous master of the same kind
          docs = docs.map((x) => (x.kind === d.kind && x.is_master ? { ...x, is_master: false } : x));
        }
        return touch(d, is_master === undefined ? {} : { is_master });
      },
      async uploadDocumentVersion(id, file) {
        const d = find(id);
        const problem = resumeFileProblem(file, d.kind === "resume" ? "resume" : "cover letter");
        if (problem) throw new Error(problem);
        const current = d.versions[0];
        if (current.original_filename === file.name && current.size_bytes === file.size) { // the demo has no bytes to compare
          throw new Error("This file is identical to the current version.");
        }
        const added = { ...version(current.version_no + 1, file.name, file.size, 0), created_at: new Date().toISOString() };
        return touch(d, { versions: [added, ...d.versions] });
      },
      async deleteDocument(id) {
        const d = find(id);
        if (d.is_master) throw new Error("This is the master document. Clear it as master first.");
        if (d.versions.some((v) => selected.has(v.id))) throw new Error(IN_USE("this document"));
        docs = docs.filter((x) => x.id !== id);
      },
      async deleteDocumentVersion(versionId) {
        const d = docs.find((x) => x.versions.some((v) => v.id === versionId));
        if (!d) throw new Error("Document not found");
        if (d.versions[0].id === versionId) {
          throw new Error("The current version can't be deleted. Upload a newer version first, or delete the document.");
        }
        if (selected.has(versionId)) throw new Error(IN_USE("this version"));
        touch(d, { versions: d.versions.filter((v) => v.id !== versionId) });
      },
      async downloadDocumentVersion(versionId) {
        const d = docs.find((x) => x.versions.some((v) => v.id === versionId));
        const v = d?.versions.find((x) => x.id === versionId);
        if (!d || !v) throw new Error("Document not found");
        const text = `CareerOps demo placeholder.\n\nIn the real app this downloads the exact stored file of "${d.title}", ` +
          `version ${v.version_no} (${v.original_filename ?? "no file name"}). The demo keeps no files.\n`;
        return { blob: new Blob([text], { type: "text/plain" }), filename: `demo-placeholder-v${v.version_no}.txt` };
      },
    },
  };
}
