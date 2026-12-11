import { useRef, useState, type FormEvent } from "react";
import { Link } from "react-router";
import { useData } from "../api/context";
import { useAsync } from "../hooks/useAsync";
import { ErrorBox, Loading } from "../components/ui";
import { formatTimestamp } from "../dates";
import { KIND_LABELS, format, useDownload } from "./DocumentsPage";
import { resumeFileProblem } from "./ResumeImport";
import type { ApplicationDocumentSelection, DocumentKind, LibraryDocument } from "../types";

const KINDS: DocumentKind[] = ["resume", "cover_letter"];
const NOUNS: Record<DocumentKind, string> = { resume: "resume", cover_letter: "cover letter" };

/** Which exact resume and cover-letter versions this application intends to use (Preparation page). The API decides
 * what's allowed; a selection is pinned to its version and never moves when a newer version is uploaded. */
export function ApplicationDocumentsSection({ applicationId }: { applicationId: string }) {
  const data = useData();
  const { data: loaded, error, loading, reload } = useAsync(
    () => Promise.all([data.getApplicationDocuments(applicationId), data.listDocuments()]),
    [data, applicationId],
  );
  const { download, error: downloadError } = useDownload();

  return (
    <section className="card" aria-labelledby="docs-h">
      <h2 id="docs-h">Application documents</h2>
      <p className="muted">
        Choose the exact resume and cover-letter versions you intend to use for this application. This records your choice
        only: CareerOps doesn't send documents to employers.
      </p>
      {downloadError && <ErrorBox message={downloadError} />}
      {loading && !loaded ? <Loading what="application documents" /> : error ? <ErrorBox message={error} onRetry={reload} /> : loaded && (
        <>
          {!loaded[0].editable && (
            <p className="notice" role="note">
              This application is recorded as submitted, so its document selection is kept as it was and can't change.
            </p>
          )}
          <div className="doc-kinds">
            {KINDS.map((kind) => (
              <KindPanel key={kind} kind={kind} applicationId={applicationId} editable={loaded[0].editable}
                selection={loaded[0].selections.find((s) => s.kind === kind) ?? null}
                options={[...loaded[0].own_documents, ...loaded[1]].filter((d) => d.kind === kind)}
                onChanged={reload} onDownload={download} />
            ))}
          </div>
        </>
      )}
    </section>
  );
}

function KindPanel({ kind, applicationId, editable, selection, options, onChanged, onDownload }: {
  kind: DocumentKind; applicationId: string; editable: boolean; selection: ApplicationDocumentSelection | null;
  options: LibraryDocument[]; onChanged: () => void; onDownload: (v: ApplicationDocumentSelection["version"]) => void;
}) {
  const data = useData();
  const [docId, setDocId] = useState("");
  const [versionId, setVersionId] = useState("");
  const [busy, setBusy] = useState(false);
  const pending = useRef(false); // blocks a second request before the disabled state renders
  const [problem, setProblem] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  // Versions of the chosen document (useAsync drops a stale response when the choice changes quickly).
  const versions = useAsync(() => (docId ? data.getDocument(docId) : Promise.resolve(null)), [data, docId]);
  const noun = NOUNS[kind];
  const label = KIND_LABELS[kind];

  async function change(work: () => Promise<string>) {
    if (pending.current) return;
    pending.current = true;
    setBusy(true);
    setProblem(null);
    setDone(null);
    try {
      setDone(await work());
      onChanged();
    } catch (e) {
      setProblem((e as Error).message);
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  const source = versions.data;
  const chosenVersion = source?.versions.find((v) => v.id === versionId) ?? source?.versions[0]; // "" = the latest
  const choose = (e: FormEvent) => {
    e.preventDefault();
    if (!docId || !chosenVersion) return setProblem(`Choose a ${noun} and a version.`);
    const chosen = chosenVersion.id;
    change(async () => {
      await data.selectApplicationDocument(applicationId, kind, chosen);
      setDocId("");
      setVersionId("");
      return `${label} selected.`;
    });
  };
  // A copy of the chosen library version, owned by this application (for tailoring). Not selected automatically.
  const copy = () => {
    if (!source || !chosenVersion) return setProblem(`Choose a ${noun} and a version.`);
    const from = { title: source.title, id: chosenVersion.id, no: chosenVersion.version_no };
    change(async () => {
      await data.copyApplicationDocument(applicationId, from.id);
      setDocId("");
      setVersionId("");
      return `Created this application's copy of “${from.title}” version ${from.no}. It isn't selected: choose it in the picker and click Use this version when you're ready.`;
    });
  };
  const clear = () => change(async () => {
    await data.clearApplicationDocument(applicationId, kind);
    return `${label} selection cleared. The document itself is unchanged.`;
  });

  const s = selection;
  const newer = s && s.document.latest_version.version_no > s.version.version_no ? s.document.latest_version.version_no : null;
  return (
    <section className="doc-kind" aria-label={label}>
      <h3>{label}</h3>
      {s ? (
        <div className="doc-selected">
          <p>
            <strong>{s.document.title}</strong>
            {s.document.is_master && <> <span className="badge badge-master">Master</span></>}
            {" "}<span className="small">{s.document.application_id ? "This application's copy" : "From your library"}</span>
          </p>
          <p className="small">
            Version {s.version.version_no} · {format(s.version)} · {s.version.original_filename ?? "no file name"} · selected {formatTimestamp(s.selected_at)}
          </p>
          {newer && (
            <p className="small">A newer version ({newer}) exists. This application keeps version {s.version.version_no} unless you choose again.</p>
          )}
          <div className="doc-actions">
            <button type="button" className="btn btn-small" onClick={() => onDownload(s.version)}>
              Download<span className="sr-only"> selected {noun}</span>
            </button>
            {editable && (
              <button type="button" className="btn btn-small btn-ghost" disabled={busy} onClick={clear}>
                Clear<span className="sr-only"> selected {noun}</span>
              </button>
            )}
          </div>
        </div>
      ) : (
        <p className="muted">No {noun} selected.</p>
      )}

      {options.some((d) => d.application_id) && (
        <div className="doc-copies">
          <h4>This application's copies</h4>
          <ul>
            {options.filter((d) => d.application_id).map((d) => (
              <OwnCopy key={d.id} doc={d} noun={noun} editable={editable} selected={s?.document.id === d.id} onChanged={onChanged}
                onDeleted={(title) => { setProblem(null); setDone(`Deleted this application's copy “${title}”. The library document it came from is unchanged.`); onChanged(); }} />
            ))}
          </ul>
        </div>
      )}

      {editable && (options.length === 0 ? (
        <p className="small">No {noun}s yet. <Link to="/documents">Upload one on the Documents page.</Link></p>
      ) : (
        <form className="doc-actions" onSubmit={choose} aria-label={`Choose ${noun}`}>
          <label>{label}
            <select value={docId} onChange={(e) => { setDocId(e.target.value); setVersionId(""); setProblem(null); }}>
              <option value="">Choose a {noun}…</option>
              {options.map((d) => (
                <option key={d.id} value={d.id}>
                  {d.title}{d.is_master ? " (master)" : ""}{d.application_id ? " (this application's copy)" : ""}
                </option>
              ))}
            </select>
          </label>
          <label>Version
            <select value={versionId} disabled={!versions.data} onChange={(e) => setVersionId(e.target.value)}>
              {versions.data?.versions.map((v, i) => (
                <option key={v.id} value={i === 0 ? "" : v.id}>
                  Version {v.version_no}{i === 0 ? " (latest)" : ""} · {format(v)} · {formatTimestamp(v.created_at)}
                </option>
              ))}
            </select>
          </label>
          <button type="submit" className="btn btn-small btn-primary" disabled={busy || !docId || !versions.data}>
            {busy ? "Saving…" : s ? "Use this version instead" : "Use this version"}
          </button>
          {source && !source.application_id && ( // copies are made from library documents only
            <button type="button" className="btn btn-small" disabled={busy} onClick={copy}>Create application copy</button>
          )}
        </form>
      ))}
      {editable && source && chosenVersion && (
        <p className="small">
          Chosen: “{source.title}” version {chosenVersion.version_no} ({source.application_id ? "this application's copy" : "from your library"}).
        </p>
      )}
      {versions.error && <ErrorBox message={versions.error} />}
      {problem && <ErrorBox message={problem} />}
      {done && <p className="notice" role="status">{done}</p>}
    </section>
  );
}

/** One of this application's own copies: its latest version and, while Preparing, rename, an upload for the next version
 * and deletion. Library documents are never changed from here (that's the Documents page). A new version never changes the
 * selection, and a selected copy isn't deleted (the API refuses; the selection is never cleared automatically). */
function OwnCopy({ doc, noun, editable, selected, onChanged, onDeleted }: {
  doc: LibraryDocument; noun: string; editable: boolean; selected: boolean; onChanged: () => void; onDeleted: (title: string) => void;
}) {
  const data = useData();
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const pending = useRef(false);
  const input = useRef<HTMLInputElement>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [renaming, setRenaming] = useState(false);
  const [title, setTitle] = useState(doc.title);

  async function act(work: () => Promise<string | null>) {
    if (pending.current) return;
    pending.current = true;
    setBusy(true);
    setProblem(null);
    setDone(null);
    try {
      const message = await work();
      if (message) {
        setDone(message);
        onChanged();
      }
    } catch (err) {
      setProblem((err as Error).message);
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }
  const rename = (e: FormEvent) => {
    e.preventDefault();
    if (!title.trim()) return setProblem("Enter a title.");
    act(async () => {
      await data.updateDocument(doc.id, { title: title.trim() }); // the title travels in the request body
      setRenaming(false);
      return "Renamed. The library document it came from keeps its title.";
    });
  };
  const remove = () => act(async () => {
    if (!window.confirm(`Delete this application's copy “${doc.title}” and all its versions permanently? ` +
      "The library document it came from is not affected. This cannot be undone.")) return null;
    await data.deleteApplicationDocument(doc.application_id!, doc.id);
    onDeleted(doc.title);
    return null;
  });

  async function upload(e: FormEvent) {
    e.preventDefault();
    const issue = file ? resumeFileProblem(file, noun) : "Choose a PDF or DOCX file.";
    if (issue || !file || pending.current) return setProblem(issue);
    pending.current = true;
    setBusy(true);
    setProblem(null);
    setDone(null);
    try {
      const updated = await data.uploadDocumentVersion(doc.id, file);
      setFile(null);
      if (input.current) input.current.value = "";
      setDone(`Version ${updated.latest_version.version_no} uploaded. The selection doesn't change: choose this version in the picker to use it.`);
      onChanged();
    } catch (err) {
      setProblem((err as Error).message);
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  return (
    <li>
      <strong>{doc.title}</strong>{" "}
      <span className="small">{doc.latest_version.source === "generated" ? "Generated from an approved draft" : "Application copy"} · latest version {doc.latest_version.version_no} · {format(doc.latest_version)}</span>
      {editable && (
        <div className="doc-actions">
          {!renaming && (
            <button type="button" className="btn btn-small" disabled={busy} onClick={() => { setTitle(doc.title); setRenaming(true); }}>
              Rename<span className="sr-only"> {doc.title}</span>
            </button>
          )}
          <button type="button" className="btn btn-small btn-danger" disabled={busy || selected} onClick={remove}>
            Delete copy<span className="sr-only"> {doc.title}</span>
          </button>
          {selected && <span className="small">Selected for this application: clear or change the selection to delete it.</span>}
        </div>
      )}
      {editable && renaming && (
        <form className="doc-actions" onSubmit={rename} aria-label={`Rename ${doc.title}`}>
          <label>New title<input value={title} maxLength={200} onChange={(e) => setTitle(e.target.value)} /></label>
          <button type="submit" className="btn btn-small btn-primary" disabled={busy}>Save title</button>
          <button type="button" className="btn btn-small btn-ghost" onClick={() => { setRenaming(false); setProblem(null); }}>Cancel</button>
        </form>
      )}
      {editable && (
        <form className="doc-actions" onSubmit={upload} aria-label={`Upload new version of ${doc.title}`}>
          <label>New version (PDF or DOCX, up to 5 MB)
            <input ref={input} type="file" accept=".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
              onChange={(e) => { const f = e.target.files?.[0] ?? null; setFile(f); setProblem(f ? resumeFileProblem(f, noun) : null); }} />
          </label>
          <button type="submit" className="btn btn-small" disabled={busy}>{busy ? "Uploading…" : "Upload new version"}</button>
        </form>
      )}
      {problem && <ErrorBox message={problem} />}
      {done && <p className="notice" role="status">{done}</p>}
    </li>
  );
}
