import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { useData } from "../api/context";
import { useAsync } from "../hooks/useAsync";
import { ApplicationDocumentsSection } from "./ApplicationDocumentsSection";
import { ErrorBox, Loading, StatusBadge, safeExternalUrl } from "../components/ui";
import { formatTimestamp } from "../dates";
import { PROVIDERS, type ApplicationPreparation } from "../types";
import { WORKPLACE_LABELS, salaryText } from "./DiscoveryPage";
import { ResumeWorkspace } from "./ResumeWorkspace";

const ATS: readonly string[] = PROVIDERS; // employer ATS boards (not aggregators)

/** Where "apply" should go: the ATS's own apply form, else the employer's posting, else any posting link we have. */
export function employerLink(prep: ApplicationPreparation): { label: string; url: string; note?: string } | null {
  const p = prep.posting;
  const apply = p && ATS.includes(p.provider) ? safeExternalUrl(p.application_url) : null;
  if (apply) return { label: "Open employer application", url: apply };
  const employer = p?.posting_link?.kind === "employer" ? safeExternalUrl(p.posting_link.url) : null;
  if (employer) return { label: "Open employer job posting", url: employer };
  const other = safeExternalUrl(p?.posting_link?.url ?? prep.job.posting_url);
  if (!other) return null;
  const via = p?.posting_link?.kind === "aggregator" ? p.posting_link.via : null;
  return { label: "Open job posting", url: other, note: via ? `Listed via ${via}, not the employer's own site.` : undefined };
}

export function ApplicationPreparationPage() {
  const { draftId = "" } = useParams();
  const data = useData();
  const navigate = useNavigate();
  const { data: prep, error, loading, reload } = useAsync(() => data.getApplicationPreparation(draftId), [data, draftId]);
  const back = <Link className="btn btn-small btn-ghost" to="/applications">← Applications</Link>;
  const [documentsOpen, setDocumentsOpen] = useState<boolean | null>(null); // null = the default for the status
  useEffect(() => { // links from Applications open the workspace
    if (prep && window.location.hash === "#workspace") document.getElementById("workspace")?.scrollIntoView?.();
  }, [prep]);

  if (loading) return <>{back}<Loading what="application" /></>;
  if (error || !prep) {
    return (
      <>
        {back}
        <h1>Application</h1>
        <ErrorBox message={`Couldn't load this application: ${error ?? "not found"}`} onRetry={reload} />
        <p className="muted small">Applications you've started are listed on the <Link to="/applications">Applications</Link> page.</p>
      </>
    );
  }

  const { job, posting: p } = prep;
  const preparing = prep.status === "preparing";
  const salary = p ? salaryText(p) : null;
  const description = p?.description ?? job.description;
  const facts = [
    job.location ?? p?.location,
    p?.workplace_type && (WORKPLACE_LABELS[p.workplace_type] ?? p.workplace_type),
    p?.employment_type,
    salary,
  ].filter(Boolean);
  // Downloads create application documents, so the list is read when opened (and open by default once submitted).
  const showDocuments = documentsOpen ?? !preparing;

  return (
    <>
      {back}
      <div className="page-head">
        <div>
          <p className="page-sub">{job.company}</p>
          <h1>{job.title}</h1>
          <p className="page-sub">
            <StatusBadge status={prep.status} />
            {facts.length > 0 && <> · {facts.join(" · ")}</>}
            {prep.preparation_started_at && <> · started {formatTimestamp(prep.preparation_started_at)}</>}
          </p>
        </div>
      </div>

      {preparing ? (
        <p className="muted small">Not submitted yet. Opening the employer's site doesn't change that: use Mark as applied once you've actually applied.</p>
      ) : (
        <p className="notice">This application is recorded as submitted. Its résumé and documents are kept read-only here. Track it — status, documents sent, email and follow-ups — on its <Link to={`/applications/${prep.id}`}>application page</Link>.</p>
      )}
      {job.unsaved_at && <p className="notice notice-warn">This job isn't in Saved jobs anymore. The application is kept.</p>}
      {p?.closed_at && <p className="notice notice-warn">The employer stopped listing this posting on {formatTimestamp(p.closed_at)}. The details below are the last ones seen.</p>}

      <details className="card job-info">
        <summary><h2>Job details</h2></summary>
        <dl className="facts">
          <dt>Employment type</dt><dd>{p?.employment_type ?? "Not stated"}</dd>
          <dt>Work arrangement</dt><dd>{p?.workplace_type ? WORKPLACE_LABELS[p.workplace_type] ?? p.workplace_type : "Not stated"}</dd>
          <dt>Salary</dt><dd>{salary ?? "Not stated"}</dd>
          <dt>Required experience</dt>
          <dd>{prep.experience_required.length ? <ul className="reasons">{prep.experience_required.map((x) => <li key={x}>{x}</li>)}</ul> : "Not stated in the posting"}</dd>
        </dl>
        <h3>Job description</h3>
        {description ? <div className="description">{description}</div> : <p className="muted">No job description was saved for this job.</p>}
      </details>

      <ResumeWorkspace applicationId={prep.id} jobId={prep.job_id} title={`${job.title} at ${job.company}`} preparing={preparing}
        employer={employerLink(prep)} onApplied={() => navigate(`/applications/${prep.id}`)}
        onDeleted={() => navigate("/jobs", { state: { notice: `Deleted the draft for “${job.title}”. The job is back in Saved jobs.` } })} />

      <details className="documents-disclosure" open={showDocuments} onToggle={(e) => setDocumentsOpen((e.target as HTMLDetailsElement).open)}>
        <summary>Application documents <span className="muted small">(downloaded résumés, copies and the résumé and cover letter you intend to send)</span></summary>
        {showDocuments && <ApplicationDocumentsSection applicationId={prep.id} />}
      </details>
    </>
  );
}
