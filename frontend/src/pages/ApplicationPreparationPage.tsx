import { useEffect, useState } from "react";
import { Link, useParams } from "react-router";
import { useData } from "../api/context";
import { useAsync } from "../hooks/useAsync";
import { ApplicationDocumentsSection } from "./ApplicationDocumentsSection";
import { ErrorBox, ExternalLink, Loading, StatusBadge, safeExternalUrl } from "../components/ui";
import { formatTimestamp } from "../dates";
import type { ApplicationPreparation } from "../types";
import { WORKPLACE_LABELS, salaryText } from "./DiscoveryPage";
import { ResumeDraftSection } from "./ResumeDraftSection";
import { MarkApplied } from "./MarkApplied";
import { ResumeWorkspace } from "./ResumeWorkspace";

const ATS = ["greenhouse", "lever", "lever_eu", "ashby"];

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
  const { data: prep, error, loading, reload } = useAsync(() => data.getApplicationPreparation(draftId), [data, draftId]);
  const back = <Link className="btn btn-small btn-ghost" to="/jobs">← Back to Saved Jobs</Link>;
  const [documentsShown, setDocumentsShown] = useState(0); // reloads the documents section after a résumé is created
  const [current, setCurrent] = useState<string | null>(null); // the résumé the workspace shows (manual editing below)
  const [saved, setSaved] = useState(0); // a saved manual edit: the workspace re-renders the preview and page count
  useEffect(() => { // links from Applications open the workspace
    if (prep && window.location.hash === "#workspace") document.getElementById("workspace")?.scrollIntoView?.();
  }, [prep]);

  if (loading) return <>{back}<Loading what="application draft" /></>;
  if (error || !prep) {
    return (
      <>
        {back}
        <h1>Application draft</h1>
        <ErrorBox message={`Couldn't load this application draft: ${error ?? "not found"}`} onRetry={reload} />
        <p className="muted small">Drafts you've started are also listed on the <Link to="/applications">Applications</Link> page.</p>
      </>
    );
  }

  const { job, posting: p } = prep;
  const link = employerLink(prep);
  const salary = p ? salaryText(p) : null;
  const description = p?.description ?? job.description;
  const action = link ? (
    <ExternalLink href={link.url} className="btn btn-primary">{link.label}</ExternalLink>
  ) : (
    <p className="muted" role="status">No employer application or posting link is available for this job.</p>
  );

  return (
    <>
      {back}
      <div className="page-head">
        <div>
          <p className="page-sub">{job.company}</p>
          <h1>{job.title}</h1>
          <p className="page-sub">
            {job.location ?? p?.location ?? "Location not stated"} · <StatusBadge status={prep.status} />
            {prep.preparation_started_at && <> · Preparation started {formatTimestamp(prep.preparation_started_at)}</>}
          </p>
        </div>
      </div>

      {prep.status === "preparing" ? (
        <div className="notice">
          <p>This application hasn't been submitted. Opening the employer's site doesn't change that; mark it as applied once you've actually applied.</p>
          <MarkApplied jobId={prep.job_id} title={`${job.title} at ${job.company}`} onDone={reload} />
        </div>
      ) : (
        <p className="notice">This application is recorded as submitted. Manage it on the <Link to="/applications">Applications</Link> page.</p>
      )}
      {job.unsaved_at && <p className="notice notice-warn">This job isn't in Saved Jobs anymore. The draft is kept; save the job again to see it there.</p>}
      {p?.closed_at && <p className="notice notice-warn">The employer stopped listing this posting on {formatTimestamp(p.closed_at)}. The details below are the last ones seen.</p>}

      <ResumeWorkspace applicationId={prep.id} preparing={prep.status === "preparing"} onCurrent={setCurrent} savedKey={saved} />

      <section className="card" aria-labelledby="apply-h">
        <h2 id="apply-h">Employer application</h2>
        {action}
        {link?.note && <p className="muted small">{link.note}</p>}
      </section>

      <section className="card" aria-labelledby="job-h">
        <h2 id="job-h">Job information</h2>
        <dl className="facts">
          <dt>Employment type</dt><dd>{p?.employment_type ?? "Not stated"}</dd>
          <dt>Work arrangement</dt><dd>{p?.workplace_type ? WORKPLACE_LABELS[p.workplace_type] ?? p.workplace_type : "Not stated"}</dd>
          <dt>Salary</dt><dd>{salary ?? "Not stated"}</dd>
          <dt>Required experience</dt>
          <dd>{prep.experience_required.length ? <ul className="reasons">{prep.experience_required.map((x) => <li key={x}>{x}</li>)}</ul> : "Not stated in the posting"}</dd>
        </dl>
        {description ? (
          <details>
            <summary>Full job description</summary>
            <div className="description">{description}</div>
          </details>
        ) : <p className="muted">No job description was saved for this job.</p>}
      </section>

      <section className="card applicant-profile-card" aria-labelledby="profile-h">
        <h2 id="profile-h">Applicant profile</h2>
        <p className="muted">Using your latest saved My Profile information. Each new resume draft reads it when you generate.</p>
        <Link className="btn" to="/profile">View My Profile</Link>
      </section>

      <ResumeDraftSection key={current ?? "none"} applicationId={prep.id} currentDraftId={current} preparing={prep.status === "preparing"}
        onDocumentCreated={() => setDocumentsShown((n) => n + 1)} onSaved={() => setSaved((n) => n + 1)} />

      <ApplicationDocumentsSection key={documentsShown} applicationId={prep.id} />

      <nav className="actions" aria-label="Application navigation">
        {back}
        {link && <ExternalLink href={link.url} className="btn">{link.label}</ExternalLink>}
      </nav>
    </>
  );
}
