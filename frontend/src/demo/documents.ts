// Simulated document library for the public demo. Fictional metadata only, kept in memory: an "uploaded" file is never
// read or stored (only its name and size are recorded), and a download is a clearly labelled text placeholder. It follows
// the API's rules: one master per kind, the current version and versions a (fictional) application selected can't be
// deleted, the master can't be deleted until cleared, and a new version identical to the current one is refused.
import type { ApplicationDocuments, DataAdapter, DocumentDetail, DocumentKind, DocumentVersion, RecordStatus } from "../types";
import { addDays, today } from "../dates";
import { resumeFileProblem } from "../pages/ResumeImport";

type Methods = Pick<DataAdapter, "listDocuments" | "getDocument" | "uploadDocument" | "downloadDocumentVersion" |
  "updateDocument" | "uploadDocumentVersion" | "deleteDocument" | "deleteDocumentVersion" |
  "getApplicationDocuments" | "selectApplicationDocument" | "clearApplicationDocument" | "copyApplicationDocument" | "deleteApplicationDocument">;
type Selection = { document_id: string; version_id: string; selected_at: string };
// A fictional application outside the demo's lists, which has selected the master resume's first version.
const OTHER_APP = "fictional-other-application";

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

/** `statusOf` gives a demo application's status (undefined if it doesn't exist). Selections and application copies
 * live here, in memory; `forget` drops a deleted draft's copies and selections. */
export function demoDocuments(statusOf: (applicationId: string) => RecordStatus | undefined):
    { methods: Methods; reset(): void; forget(applicationId: string): void } {
  let docs = seed();
  const strip = ({ versions: _versions, ...d }: DocumentDetail) => d;
  const seedSelections = (): Record<string, Partial<Record<DocumentKind, Selection>>> => ({
    [OTHER_APP]: { resume: { document_id: docs[0].id, version_id: docs[0].versions[docs[0].versions.length - 1].id, selected_at: new Date().toISOString() } },
  });
  let selections = seedSelections();
  const isSelected = (versionId: string) =>
    Object.values(selections).some((byKind) => Object.values(byKind).some((sel) => sel?.version_id === versionId));
  const view = (applicationId: string): ApplicationDocuments => {
    const status = statusOf(applicationId);
    if (!status) throw new Error("Application not found");
    const byKind = selections[applicationId] ?? {};
    return structuredClone({
      application_id: applicationId,
      editable: status === "preparing",
      selections: (["cover_letter", "resume"] as const).flatMap((kind) => {
        const sel = byKind[kind];
        const d = sel && docs.find((x) => x.id === sel.document_id);
        const v = d?.versions.find((x) => x.id === sel?.version_id);
        return sel && d && v ? [{ kind, selected_at: sel.selected_at, version: v, document: strip(d) }] : [];
      }),
      own_documents: docs.filter((d) => d.application_id === applicationId).map(strip),
    });
  };
  const editable = (applicationId: string) => {
    const status = statusOf(applicationId);
    if (!status) throw new Error("Application not found");
    if (status !== "preparing") throw new Error("This application is recorded as submitted, so its document selection can't change.");
  };
  // Like the API: an application's copy only changes while that application is Preparing, and is never deleted here.
  const changeable = (d: DocumentDetail) => {
    if (d.application_id && statusOf(d.application_id) !== "preparing") {
      throw new Error("This document belongs to a submitted application and can't be changed.");
    }
  };
  const deletable = (d: DocumentDetail) => {
    if (d.application_id) throw new Error("This document belongs to an application and can't be deleted here.");
  };
  // A deleted library version's copies lose their provenance link (the API's ON DELETE SET NULL).
  const unlinkCopies = (removed: Set<string>) => {
    docs = docs.map((x) => ({ ...x, versions: x.versions.map((v) => (v.copied_from_version_id && removed.has(v.copied_from_version_id)
      ? { ...v, copied_from_version_id: null } : v)) })).map((x) => ({ ...x, latest_version: x.versions[0] }));
  };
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
  return {
    reset() {
      docs = seed();
      selections = seedSelections();
    },
    forget(applicationId) {
      const { [applicationId]: _gone, ...rest } = selections;
      selections = rest;
      docs = docs.filter((d) => d.application_id !== applicationId);
    },
    methods: {
      async listDocuments() { // the library only: application copies are listed with their application
        return docs.filter((d) => !d.application_id).sort((a, b) => b.updated_at.localeCompare(a.updated_at)).map(strip);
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
        changeable(d);
        if (is_master && d.application_id) throw new Error("Only library documents can be the master; this one belongs to an application.");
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
        changeable(d);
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
        deletable(d);
        if (d.is_master) throw new Error("This is the master document. Clear it as master first.");
        if (d.versions.some((v) => isSelected(v.id))) throw new Error(IN_USE("this document"));
        docs = docs.filter((x) => x.id !== id);
        unlinkCopies(new Set(d.versions.map((v) => v.id)));
      },
      async deleteDocumentVersion(versionId) {
        const d = docs.find((x) => x.versions.some((v) => v.id === versionId));
        if (!d) throw new Error("Document not found");
        deletable(d);
        if (d.versions[0].id === versionId) {
          throw new Error("The current version can't be deleted. Upload a newer version first, or delete the document.");
        }
        if (isSelected(versionId)) throw new Error(IN_USE("this version"));
        touch(d, { versions: d.versions.filter((v) => v.id !== versionId) });
        unlinkCopies(new Set([versionId]));
      },
      async getApplicationDocuments(applicationId) {
        return view(applicationId);
      },
      async selectApplicationDocument(applicationId, kind, versionId) {
        editable(applicationId);
        const d = docs.find((x) => x.versions.some((v) => v.id === versionId));
        if (!d) throw new Error("Document version not found");
        if (d.kind !== kind) throw new Error(`This version belongs to a ${d.kind.replace("_", " ")}, not a ${kind.replace("_", " ")}.`);
        if (d.application_id && d.application_id !== applicationId) throw new Error("This document belongs to another application.");
        selections = { ...selections, [applicationId]: { ...selections[applicationId],
          [kind]: { document_id: d.id, version_id: versionId, selected_at: new Date().toISOString() } } };
        return view(applicationId);
      },
      async copyApplicationDocument(applicationId, sourceVersionId) {
        editable(applicationId);
        const source = docs.find((x) => x.versions.some((v) => v.id === sourceVersionId));
        const v = source?.versions.find((x) => x.id === sourceVersionId);
        if (!source || !v) throw new Error("Document version not found");
        if (source.application_id) throw new Error("Only library documents can be copied into an application.");
        const at = new Date().toISOString();
        const copy: DocumentDetail = { ...document(source.kind, source.title, false, [
          { ...v, id: crypto.randomUUID(), version_no: 1, source: "copied", copied_from_version_id: v.id, created_at: at }]),
          application_id: applicationId };
        docs = [...docs, copy];
        return structuredClone(copy);
      },
      async deleteApplicationDocument(applicationId, documentId) {
        editable(applicationId);
        const d = docs.find((x) => x.id === documentId);
        if (d && !d.application_id) throw new Error("This is a library document; delete it on the Documents page.");
        if (!d || d.application_id !== applicationId) throw new Error("Document not found");
        if (d.versions.some((v) => isSelected(v.id))) {
          throw new Error("This copy is selected for this application. Clear or change the selection first.");
        }
        docs = docs.filter((x) => x.id !== documentId);
      },
      async clearApplicationDocument(applicationId, kind) {
        editable(applicationId);
        const { [kind]: _cleared, ...rest } = selections[applicationId] ?? {};
        selections = { ...selections, [applicationId]: rest };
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
