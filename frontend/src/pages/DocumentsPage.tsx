import { Link } from "react-router";
import { Fragment, useRef, useState, type FormEvent } from "react";
import { useData } from "../api/context";
import { useAsync } from "../hooks/useAsync";
import { Empty, ErrorBox, Loading, saveBlob } from "../components/ui";
import { formatTimestamp } from "../dates";
import { resumeFileProblem } from "./ResumeImport";
import type { DocumentKind, DocumentVersion, LibraryDocument } from "../types";

export const KIND_LABELS: Record<DocumentKind, string> = { resume: "Resume", cover_letter: "Cover letter" };
const SOURCE_LABELS: Record<DocumentVersion["source"], string> = { upload: "Uploaded", copied: "Copied", generated: "Generated" };
const FORMATS: Record<string, string> = {
  "application/pdf": "PDF",
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "DOCX",
};
export const format = (v: DocumentVersion) => FORMATS[v.media_type] ?? v.media_type;
const size = (bytes: number) => (bytes < 1024 * 1024 ? `${Math.max(1, Math.round(bytes / 1024))} KB` : `${(bytes / 1024 / 1024).toFixed(1)} MB`);

/** Saves the exact version requested (by its id), under the file name the server chose. */
export function useDownload() {
  const data = useData();
  const [error, setError] = useState<string | null>(null);
  async function download(v: DocumentVersion) {
    setError(null);
    try {
      const { blob, filename } = await data.downloadDocumentVersion(v.id);
      saveBlob(blob, filename);
    } catch (e) {
      setError(`Couldn't download version ${v.version_no}: ${(e as Error).message}`);
    }
  }
  return { download, error };
}

export function DocumentsPage() {
  const data = useData();
  const { data: docs, error, loading, reload } = useAsync(() => data.listDocuments(), [data]);
  const [showForm, setShowForm] = useState(false);
  const [uploaded, setUploaded] = useState<string | null>(null);
  const [deleted, setDeleted] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const { download, error: downloadError } = useDownload();

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Documents</h1>
          <p className="page-sub">Your resumes and cover letters. Every upload is kept as an exact version you can download again; choose one master resume and one master cover letter.</p>
        </div>
        <button type="button" className="btn btn-primary" onClick={() => setShowForm((v) => !v)} aria-expanded={showForm}>
          {showForm ? "Close form" : "Upload document"}
        </button>
      </div>

      {docs && docs.length > 0 && (
        <p className="master-summary">
          {(["resume", "cover_letter"] as const).map((k) => {
            const m = docs.find((x) => x.kind === k && x.is_master);
            return (
              <span key={k}>
                <span className="muted">Master {KIND_LABELS[k].toLowerCase()}:</span>{" "}
                {m ? <strong>{m.title}</strong> : <span className="muted">none chosen (Manage → Make master)</span>}
              </span>
            );
          })}
        </p>
      )}
      <p className="muted small">
        Résumés written for an application stay with that application: open it from <Link to="/applications">Applications</Link>.
        The master résumé is the starting point the résumé assistant tailors.
      </p>
      {showForm && <UploadForm onUploaded={(title) => { setShowForm(false); setDeleted(null); setUploaded(title); reload(); }} />}
      {uploaded && <p className="notice" role="status">Uploaded “{uploaded}”.</p>}
      {deleted && <p className="notice" role="status">Deleted “{deleted}”.</p>}
      {downloadError && <ErrorBox message={downloadError} />}

      {/* After the first load, refreshes keep the table (and an open panel with its messages) on screen. */}
      {loading && !docs ? <Loading what="documents" /> : error ? <ErrorBox message={error} onRetry={reload} /> :
        !docs?.length ? (
          <Empty action={!showForm && <button type="button" className="btn btn-primary btn-small" onClick={() => setShowForm(true)}>Upload your first document</button>}>
            No documents yet. Upload a resume or cover letter (PDF or DOCX) to keep it here.
          </Empty>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr><th scope="col">Title</th><th scope="col">Kind</th><th scope="col">Latest</th><th scope="col">Format</th><th scope="col">Updated</th><th scope="col"><span className="sr-only">Actions</span></th></tr>
              </thead>
              <tbody>
                {docs.map((d) => (
                  <Fragment key={d.id}>
                    <DocumentRow doc={d} open={open === d.id} onToggle={() => setOpen(open === d.id ? null : d.id)} onDownload={download} />
                    {open === d.id && (
                      <ManageRow doc={d} onDownload={download} onChanged={reload}
                        otherMaster={docs.find((x) => x.kind === d.kind && x.is_master && x.id !== d.id)?.title ?? null}
                        onDeleted={(title) => { setOpen(null); setUploaded(null); setDeleted(title); reload(); }} />
                    )}
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>
        )}
    </>
  );
}

function DocumentRow({ doc, open, onToggle, onDownload }: {
  doc: LibraryDocument; open: boolean; onToggle: () => void; onDownload: (v: DocumentVersion) => void;
}) {
  const v = doc.latest_version;
  return (
    <tr className={doc.is_master ? "row-master" : undefined}>
      <td data-label="Title"><strong>{doc.title}</strong>{doc.is_master && <> <span className="badge badge-master">Master</span></>}</td>
      <td data-label="Kind">{KIND_LABELS[doc.kind]}</td>
      <td data-label="Latest">Version {v.version_no}</td>
      <td data-label="Format">{format(v)}</td>
      <td data-label="Updated">{formatTimestamp(doc.updated_at)}</td>
      <td className="row-actions">
        <button type="button" className="btn btn-small" onClick={onToggle} aria-expanded={open}>
          {open ? "Close" : "Manage"}<span className="sr-only"> {doc.title}</span>
        </button>
        <button type="button" className="btn btn-small" onClick={() => onDownload(v)}>
          Download<span className="sr-only"> {doc.title} version {v.version_no}</span>
        </button>
      </td>
    </tr>
  );
}

/** Rename, master, new version, version history and deletion for one library document. The API decides what's allowed;
 * this only avoids offering what it always refuses (deleting the current version, or the master before it's cleared). */
function ManageRow({ doc, otherMaster, onChanged, onDeleted, onDownload }: {
  doc: LibraryDocument; otherMaster: string | null; onChanged: () => void; onDeleted: (title: string) => void;
  onDownload: (v: DocumentVersion) => void;
}) {
  const data = useData();
  const { data: detail, error, loading, reload } = useAsync(() => data.getDocument(doc.id), [data, doc.id, doc.updated_at]);
  const [busy, setBusy] = useState<string | null>(null); // one action at a time
  const [problem, setProblem] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [renaming, setRenaming] = useState(false);
  const [title, setTitle] = useState(doc.title);
  const [file, setFile] = useState<File | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const noun = doc.kind === "resume" ? "resume" : "cover letter";

  async function run(action: string, work: () => Promise<string | null>) {
    if (busy) return;
    setBusy(action);
    setProblem(null);
    setDone(null);
    try {
      const message = await work();
      if (message !== null) {
        setDone(message);
        onChanged();
        reload();
      }
    } catch (e) {
      setProblem((e as Error).message);
    } finally {
      setBusy(null);
    }
  }

  const rename = (e: FormEvent) => {
    e.preventDefault();
    if (!title.trim()) return setProblem("Enter a title.");
    run("rename", async () => {
      await data.updateDocument(doc.id, { title: title.trim() });
      setRenaming(false);
      return "Renamed.";
    });
  };
  const setMaster = (isMaster: boolean) => run("master", async () => {
    await data.updateDocument(doc.id, { is_master: isMaster });
    return isMaster ? `This is now your master ${noun}.` : `Cleared: you have no master ${noun} now.`;
  });
  const uploadVersion = (e: FormEvent) => {
    e.preventDefault();
    const issue = file ? resumeFileProblem(file, noun) : "Choose a PDF or DOCX file.";
    if (issue || !file) return setProblem(issue);
    run("upload", async () => {
      const updated = await data.uploadDocumentVersion(doc.id, file);
      setFile(null);
      if (fileInput.current) fileInput.current.value = "";
      return `Version ${updated.latest_version.version_no} uploaded. Earlier versions are kept, and applications keep the version they selected.`;
    });
  };
  const deleteVersion = (v: DocumentVersion) => run(`delete-${v.id}`, async () => {
    if (!window.confirm(`Delete version ${v.version_no} of “${doc.title}” permanently? Other versions are kept. This cannot be undone.`)) return null;
    await data.deleteDocumentVersion(v.id);
    return `Version ${v.version_no} deleted.`;
  });
  const deleteDocument = () => run("delete", async () => {
    const count = detail?.versions.length ?? 1;
    if (!window.confirm(`Delete “${doc.title}” and all ${count} version${count === 1 ? "" : "s"} permanently? ` +
      "If an application has selected any of them, nothing is deleted. This cannot be undone.")) return null;
    await data.deleteDocument(doc.id);
    onDeleted(doc.title);
    return null;
  });

  return (
    <tr className="editing">
      <td colSpan={6}>
        <section className="doc-panel" aria-label={`Manage ${doc.title}`}>
          <div className="doc-actions">
            {doc.is_master ? (
              <>
                <span>Your master {noun}.</span>
                <button type="button" className="btn btn-small" disabled={!!busy} onClick={() => setMaster(false)}>Clear master</button>
              </>
            ) : (
              <button type="button" className="btn btn-small" disabled={!!busy} onClick={() => setMaster(true)}
                title={otherMaster ? `Replaces “${otherMaster}” as master` : undefined}>
                Make master {noun}{otherMaster && <span className="small"> (replaces “{otherMaster}”)</span>}
              </button>
            )}
            {!renaming && <button type="button" className="btn btn-small" disabled={!!busy} onClick={() => { setTitle(doc.title); setRenaming(true); }}>Rename</button>}
          </div>

          {renaming && (
            <form className="doc-actions" onSubmit={rename} aria-label="Rename document">
              <label>New title<input value={title} maxLength={200} onChange={(e) => setTitle(e.target.value)} /></label>
              <button type="submit" className="btn btn-small btn-primary" disabled={!!busy}>{busy === "rename" ? "Saving…" : "Save title"}</button>
              <button type="button" className="btn btn-small btn-ghost" onClick={() => { setRenaming(false); setProblem(null); }}>Cancel</button>
            </form>
          )}

          <form className="doc-actions" onSubmit={uploadVersion} aria-label="Upload new version">
            <label>New version (PDF or DOCX, up to 5 MB)
              <input ref={fileInput} type="file" accept=".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                onChange={(e) => { const f = e.target.files?.[0] ?? null; setFile(f); setProblem(f ? resumeFileProblem(f, noun) : null); }} />
            </label>
            <button type="submit" className="btn btn-small" disabled={!!busy}>{busy === "upload" ? "Uploading…" : "Upload new version"}</button>
          </form>

          {problem && <ErrorBox message={problem} />}
          {done && <p className="notice" role="status">{done}</p>}

          {loading && !detail ? <Loading what="versions" /> : error ? <ErrorBox message={error} onRetry={reload} /> : detail && (
            <table aria-label={`Versions of ${doc.title}`}>
              <thead>
                <tr><th scope="col">Version</th><th scope="col">Format</th><th scope="col">File name</th><th scope="col">Added</th><th scope="col">Source</th><th scope="col"><span className="sr-only">Actions</span></th></tr>
              </thead>
              <tbody>
                {detail.versions.map((v, i) => (
                  <tr key={v.id}>
                    <td data-label="Version">{v.version_no}{i === 0 && <span className="small"> (current)</span>}</td>
                    <td data-label="Format">{format(v)} · {size(v.size_bytes)}</td>
                    <td data-label="File name">{v.original_filename ?? "—"}</td>
                    <td data-label="Added">{formatTimestamp(v.created_at)}</td>
                    <td data-label="Source">{SOURCE_LABELS[v.source]}</td>
                    <td className="row-actions">
                      <button type="button" className="btn btn-small" onClick={() => onDownload(v)}>
                        Download<span className="sr-only"> version {v.version_no}</span>
                      </button>
                      {i > 0 && ( // the current version can't be deleted (upload a newer one first, or delete the document)
                        <button type="button" className="btn btn-small btn-danger" disabled={!!busy} onClick={() => deleteVersion(v)}>
                          Delete<span className="sr-only"> version {v.version_no}</span>
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}

          <div className="doc-actions doc-danger">
            <button type="button" className="btn btn-small btn-danger" disabled={!!busy || doc.is_master} onClick={deleteDocument}>
              Delete document<span className="sr-only"> {doc.title}</span>
            </button>
            {doc.is_master && <span className="small">Clear it as master before deleting it.</span>}
          </div>
        </section>
      </td>
    </tr>
  );
}

function UploadForm({ onUploaded }: { onUploaded: (title: string) => void }) {
  const data = useData();
  const [kind, setKind] = useState<DocumentKind>("resume");
  const [title, setTitle] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const busy = useRef(false); // blocks a second submit before the "Uploading…" state renders
  const noun = kind === "resume" ? "resume" : "cover letter";

  function choose(f: File | null) {
    setFile(f);
    setProblem(f ? resumeFileProblem(f, noun) : null);
    if (f && !title.trim()) setTitle(f.name.replace(/\.[^.]+$/, ""));
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (busy.current) return;
    const issue = !title.trim() ? "Enter a title." : !file ? "Choose a PDF or DOCX file." : resumeFileProblem(file, noun);
    setProblem(issue);
    if (issue || !file) return;
    busy.current = true;
    setUploading(true);
    try {
      await data.uploadDocument(kind, title.trim(), file); // never made the master automatically
      onUploaded(title.trim());
    } catch (err) {
      setProblem((err as Error).message);
    } finally {
      busy.current = false;
      setUploading(false);
    }
  }

  return (
    <form className="form" onSubmit={submit} noValidate aria-label="Upload document">
      <div className="form-grid">
        <label>Kind
          <select value={kind} onChange={(e) => setKind(e.target.value as DocumentKind)}>
            <option value="resume">Resume</option>
            <option value="cover_letter">Cover letter</option>
          </select>
        </label>
        <label>Title<input value={title} maxLength={200} required onChange={(e) => setTitle(e.target.value)} /></label>
        <label>File (PDF or DOCX, up to 5 MB)
          <input type="file" accept=".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            onChange={(e) => choose(e.target.files?.[0] ?? null)} />
        </label>
      </div>
      {data.mode === "demo" && (
        <p className="small">Demo: the file isn't read or stored. Only its name and size are recorded in this browser tab, and downloads give a placeholder.</p>
      )}
      {problem && <ErrorBox message={problem} />}
      <div className="form-actions">
        <button type="submit" className="btn btn-primary" disabled={uploading}>{uploading ? "Uploading…" : "Upload"}</button>
      </div>
    </form>
  );
}
