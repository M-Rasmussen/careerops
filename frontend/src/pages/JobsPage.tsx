import { useEffect, useState, type FormEvent } from "react";
import { Link, useLocation, useNavigate, useSearchParams } from "react-router";
import { useData } from "../api/context";
import { fetchAll } from "../api/fetchAll";
import { useAsync } from "../hooks/useAsync";
import { Empty, ErrorBox, Loading, PostingLink, StatusBadge } from "../components/ui";
import { formatTimestamp } from "../dates";
import { MarkApplied } from "./MarkApplied";
import type { Job, JobCreate } from "../types";

const SHOW = ["not_started", "preparing", "submitted", "all"] as const;
type Show = (typeof SHOW)[number];
const SHOW_LABELS: Record<Show, string> = {
  not_started: "Not started", preparing: "Preparing", submitted: "Applied", all: "All saved jobs",
};
const EMPTY_JOB = { company: "", title: "", location: "", posting_url: "", description: "", notes: "" };

export function JobsPage() {
  const data = useData();
  const [search, setSearch] = useState("");
  const [params, setParams] = useSearchParams();
  // Default: jobs you haven't started yet (prepare or apply next); the rest stay one choice away.
  const show = (SHOW.find((v) => v === params.get("show")) ?? "not_started") as Show;
  const setShow = (v: Show) => setParams(v === "not_started" ? {} : { show: v }, { replace: true });
  const notice = (useLocation().state as { notice?: string } | null)?.notice; // e.g. after deleting a draft
  const [showForm, setShowForm] = useState(params.has("add")); // Dashboard "Add job" links here with ?add=1.
  const [actionError, setActionError] = useState<string | null>(null);
  const [removed, setRemoved] = useState<string | null>(null);
  const [starting, setStarting] = useState<string | null>(null);
  const navigate = useNavigate();
  const linkedJob = params.get("job"); // the Dashboard's "View saved job": this row, wherever it's listed
  const { data: result, error, loading, reload } = useAsync(
    () => Promise.all([
      fetchAll(data.listJobs),
      fetchAll((l, o) => data.listApplications({}, l, o)), // submitted only
      fetchAll((l, o) => data.listApplications({ status: "preparing" }, l, o)),
    ]),
    [data],
  );

  useEffect(() => {
    if (result && linkedJob) document.getElementById(`job-${linkedJob}`)?.scrollIntoView?.({ block: "center" });
  }, [result, linkedJob]);

  async function startApplication(job: Job) {
    if (starting) return; // one request at a time; the server is idempotent anyway
    setStarting(job.id);
    setActionError(null);
    try {
      const { application } = await data.startApplicationDraft(job.id);
      navigate(`/applications/drafts/${application.id}`);
    } catch (e) {
      setActionError(`Couldn't start the application for “${job.title}”: ${(e as Error).message}`);
      setStarting(null);
      reload();
    }
  }

  async function unsave(id: string, title: string, hasDraft: boolean) {
    const kept = hasDraft ? " Your application draft is kept under Applications → Preparing." : "";
    if (!window.confirm(`Remove “${title}” from Saved Jobs? Nothing is deleted, and you can save it again later.${kept}`)) return;
    setActionError(null);
    setRemoved(null);
    try {
      await data.unsaveJob(id);
      setRemoved(title);
      reload();
    } catch (e) {
      setActionError((e as Error).message);
    }
  }

  const appByJob = new Map(result?.[1].map((a) => [a.job_id, a]));
  const draftByJob = new Map(result?.[2].map((a) => [a.job_id, a]));
  const q = search.trim().toLowerCase();
  const stateOf = (j: Job): Show => (appByJob.has(j.id) ? "submitted" : draftByJob.has(j.id) ? "preparing" : "not_started");
  const counts = Object.fromEntries(SHOW.map((v) => [v, (result?.[0] ?? []).filter((j) => v === "all" || stateOf(j) === v).length]));
  const jobs = (result?.[0] ?? []).filter((j) => {
    if (j.id === linkedJob && !q) return true;
    if (show !== "all" && stateOf(j) !== show) return false;
    return !q || [j.company, j.title, j.location ?? ""].some((v) => v.toLowerCase().includes(q));
  });

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Saved jobs</h1>
          <p className="page-sub">Opportunities you're tracking. Saving a job doesn't mark it as applied.</p>
        </div>
        <button type="button" className="btn btn-primary" onClick={() => setShowForm((v) => !v)} aria-expanded={showForm}>
          {showForm ? "Close form" : "Add job"}
        </button>
      </div>

      {notice && <p className="notice" role="status">{notice}</p>}
      {showForm && <JobForm onCreated={() => { setShowForm(false); reload(); }} />}
      {actionError && <ErrorBox message={actionError} />}
      {removed && (
        <p className="notice" role="status">
          Removed “{removed}” from Saved Jobs. It's still in <Link to="/discovery?saved_state=unsaved&review_status=all&filter_result=all">Discover jobs</Link> if it came from there, and you can save it again.
        </p>
      )}

      <div className="toolbar" role="search">
        <label>
          Search
          <input type="search" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Company, title, or location" />
        </label>
        <label>
          Show
          <select value={show} onChange={(e) => setShow(e.target.value as Show)}>
            {SHOW.map((v) => <option key={v} value={v}>{SHOW_LABELS[v]}{result ? ` (${counts[v]})` : ""}</option>)}
          </select>
        </label>
      </div>

      {loading ? <Loading what="saved jobs" /> : error ? <ErrorBox message={error} onRetry={reload} /> :
        jobs.length === 0 ? (
          result?.[0].length ? (
            <Empty action={<button type="button" className="btn btn-small" onClick={() => { setSearch(""); setShow("all"); }}>Show all saved jobs</button>}>
              {show === "not_started" && !q ? "Every saved job has an application in progress or submitted." : "No saved jobs match your filters."}
            </Empty>
          ) : (
            <Empty action={!showForm && <button type="button" className="btn btn-primary btn-small" onClick={() => setShowForm(true)}>Add your first job</button>}>
              No saved jobs yet. Add an opportunity you're interested in to start tracking it.
            </Empty>
          )
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr><th scope="col">Company</th><th scope="col">Title</th><th scope="col">Location</th><th scope="col">Saved</th><th scope="col">Posting</th><th scope="col">Next step</th><th scope="col"><span className="sr-only">More actions</span></th></tr>
              </thead>
              <tbody>
                {jobs.map((j) => {
                  const app = appByJob.get(j.id);
                  const draft = draftByJob.get(j.id);
                  const label = <span className="sr-only"> for {j.title} at {j.company}</span>;
                  return (
                    <tr key={j.id} id={`job-${j.id}`} className={linkedJob === j.id ? "row-linked" : undefined}>
                      <td data-label="Company"><strong>{j.company}</strong></td>
                      <td data-label="Title">{j.title}{j.notes && <div className="muted small">{j.notes}</div>}</td>
                      <td data-label="Location">{j.location ?? "—"}</td>
                      <td data-label="Saved">{formatTimestamp(j.created_at)}</td>
                      <td data-label="Posting"><PostingLink url={j.posting_url} /></td>
                      <td data-label="Next step">
                        {app ? (
                          <span className="actions">
                            <StatusBadge status={app.status} />
                            <Link className="small" to={`/applications/${app.id}`}>View application{label}</Link>
                          </span>
                        ) : draft ? (
                          <span className="actions">
                            <Link className="btn btn-small btn-primary" to={`/applications/drafts/${draft.id}`}>Continue application{label}</Link>
                            <MarkApplied jobId={j.id} applicationId={draft.id} title={`${j.title} at ${j.company}`} onDone={reload} />
                          </span>
                        ) : (
                          <span className="actions">
                            <button type="button" className="btn btn-small btn-primary" disabled={starting !== null}
                              aria-busy={starting === j.id} onClick={() => startApplication(j)}>
                              {starting === j.id ? "Starting…" : "Prepare application"}{label}
                            </button>
                            <MarkApplied jobId={j.id} title={`${j.title} at ${j.company}`} onDone={reload} />
                          </span>
                        )}
                      </td>
                      <td className="row-actions">
                        {!app && (
                          <button type="button" className="btn btn-small btn-ghost" onClick={() => unsave(j.id, j.title, draft !== undefined)}>
                            Remove<span className="sr-only"> {j.title} at {j.company} from saved jobs</span>
                          </button>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
    </>
  );
}

function JobForm({ onCreated }: { onCreated: () => void }) {
  const data = useData();
  const [form, setForm] = useState(EMPTY_JOB);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const set = (k: keyof typeof EMPTY_JOB) => (e: { target: { value: string } }) => setForm({ ...form, [k]: e.target.value });

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!form.company.trim() || !form.title.trim()) {
      setError("Company and title are required.");
      return;
    }
    const payload: JobCreate = {
      company: form.company.trim(),
      title: form.title.trim(),
      location: form.location.trim() || null,
      posting_url: form.posting_url.trim() || null,
      description: form.description.trim() || null,
      notes: form.notes.trim() || null,
    };
    setSaving(true);
    setError(null);
    try {
      await data.createJob(payload);
      setForm(EMPTY_JOB);
      onCreated();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSaving(false);
    }
  }

  return (
    <form className="card form" onSubmit={submit} aria-labelledby="add-job-h" noValidate>
      <h2 id="add-job-h">Add a job opportunity</h2>
      <p className="muted small">Saving a job does not mark it as applied.</p>
      {error && <ErrorBox message={error} />}
      <div className="form-grid">
        <label>Company *<input required maxLength={200} value={form.company} onChange={set("company")} /></label>
        <label>Title *<input required maxLength={300} value={form.title} onChange={set("title")} /></label>
        <label>Location<input maxLength={200} value={form.location} onChange={set("location")} /></label>
        <label>Posting URL<input type="url" maxLength={2048} placeholder="https://" value={form.posting_url} onChange={set("posting_url")} /></label>
      </div>
      <label>Description<textarea rows={3} value={form.description} onChange={set("description")} /></label>
      <label>Notes<textarea rows={2} value={form.notes} onChange={set("notes")} /></label>
      <div className="form-actions">
        <button type="submit" className="btn btn-primary" disabled={saving}>{saving ? "Saving…" : "Save job"}</button>
      </div>
    </form>
  );
}
