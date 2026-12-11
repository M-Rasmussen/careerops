import { useEffect, useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router";
import { useData } from "../api/context";
import { fetchAll } from "../api/fetchAll";
import { useAsync } from "../hooks/useAsync";
import { Empty, ErrorBox, Loading } from "../components/ui";
import { formatTimestamp } from "../dates";
import { CLASSIFICATION_LABELS } from "../types";
import type { Classification, EvidenceSource, Job, JobMatch, MatchingProfileSummary, OverallMatch, Qualification } from "../types";
import { QueueManager } from "./MatchingQueue";

// Reuses the status badge colors; the text label is always shown alongside.
// Assessments before job-match-v4 keep their own scale (never converted to the new categories).
const OVERALL: Record<OverallMatch, { label: string; badge: string }> = {
  strong: { label: "Strong (older scale)", badge: "badge-offer" },
  moderate: { label: "Moderate (older scale)", badge: "badge-interviewing" },
  weak: { label: "Weak (older scale)", badge: "badge-rejected" },
  insufficient_information: { label: "Insufficient information", badge: "badge-withdrawn" },
};
const CLASSIFIED: Record<Classification, string> = {
  strong_match: "badge-offer", good_match: "badge-interviewing", stretch: "badge-applied", unlikely: "badge-rejected",
  insufficient_information: "badge-withdrawn",
};

/** What was assessed: a saved job, or a discovered posting (automatic matching). */
const subject = (m: JobMatch) => m.job ? `${m.job.title} at ${m.job.company}`
  : m.posting ? `${m.posting.title} at ${m.posting.company}` : "A discovered job";

export function MatchingPage() {
  const data = useData();
  const demo = data.mode === "demo";
  // Page load only reads data. The AI runs solely from the Analyze match button.
  const base = useAsync(() => Promise.all([data.getAIStatus(), data.getMatchingProfile(), fetchAll(data.listJobs)]), [data]);
  const history = useAsync(() => data.listMatches(50, 0), [data]);
  const [shown, setShown] = useState<JobMatch | null>(null);
  const [params] = useSearchParams();
  const linked = params.get("match"); // from Job Discovery: "See the evidence in AI matching"
  useEffect(() => {
    if (linked) data.getMatch(linked).then(setShown, () => undefined);
  }, [data, linked]);

  if (base.loading) return <Loading what="AI matching" />;
  if (base.error || !base.data) return <ErrorBox message={base.error ?? "Failed to load"} onRetry={base.reload} />;
  const [status, profile, jobs] = base.data;

  return (
    <>
      <div className="page-head">
        <div>
          <h1>AI matching</h1>
          <p className="page-sub">Assessments of your experience against jobs, from your latest My Profile. Discovered jobs are assessed
            automatically in the background; a saved job can also be analyzed here on request.</p>
        </div>
      </div>

      {demo ? (
        <div className="notice" role="note">
          <strong>Demo:</strong> the profile and assessments are fictional, and results are <strong>recorded agent traces</strong> replayed in your browser. No AI provider is contacted.
        </div>
      ) : !status.configured && (
        <div className="notice" role="note">
          <strong>No AI provider configured.</strong> The tracker works normally; analysis is unavailable until you set <code>AI_PROVIDER</code>, <code>AI_MODEL</code>, and <code>AI_BASE_URL</code> (plus <code>AI_API_KEY</code> if your provider needs one) in <code>.env</code> and restart.
        </div>
      )}

      <ProfileSource profile={profile} />
      <QueueManager refreshKey={0} onChange={history.reload} />
      <AnalyzeForm
        jobs={jobs}
        blocked={!status.configured ? "AI provider not configured." : profile.empty ? "Add your experience to My Profile first." : null}
        onResult={(m) => { setShown(m); history.reload(); }}
      />
      {shown && <AssessmentView match={shown} demo={demo} />}

      <section className="card" aria-labelledby="history-h">
        <div className="card-head"><h2 id="history-h">Previous assessments</h2></div>
        {history.loading ? <Loading what="assessments" /> : history.error ? <ErrorBox message={history.error} onRetry={history.reload} /> :
          !history.data?.length ? <Empty>No assessments yet. Run your first analysis above.</Empty> : (
            <ul className="list">
              {history.data.map((m) => (
                <li key={m.id}>
                  <div className="list-main">
                    <strong>{subject(m)}</strong>
                    <span className="muted">{formatTimestamp(m.created_at)} · {m.run.provider}/{m.run.model}</span>
                  </div>
                  <div className="list-meta">
                    <ResultBadge match={m} />
                    {m.freshness && m.freshness !== "current" && <span className="badge badge-withdrawn">{FRESHNESS[m.freshness]}</span>}
                    <button type="button" className="btn btn-small" onClick={() => setShown(m)}>
                      View<span className="sr-only"> assessment for {subject(m)}</span>
                    </button>
                  </div>
                </li>
              ))}
            </ul>
          )}
      </section>
    </>
  );
}

function ResultBadge({ match: m }: { match: JobMatch }) {
  if (m.classification) return <span className={`badge ${CLASSIFIED[m.classification]}`}>{CLASSIFICATION_LABELS[m.classification]}</span>;
  return m.overall_match ? <span className={`badge ${OVERALL[m.overall_match].badge}`}>{OVERALL[m.overall_match].label}</span> : null;
}

const FRESHNESS = { current: "Current", stale: "Needs refresh", historical: "Old pasted profile" } as const;

function ProfileSource({ profile }: { profile: MatchingProfileSummary }) {
  const n = (count: number, word: string) => `${count} ${word}${count === 1 ? "" : "s"}`;
  return (
    <section className="card" aria-labelledby="profile-h">
      <h2 id="profile-h">Your experience comes from My Profile</h2>
      {profile.empty ? (
        <p className="small">My Profile has no experience, projects or skills yet. <Link to="/profile">Add them in My Profile</Link>.</p>
      ) : (
        <p className="small">
          Each analysis reads your latest saved My Profile: {n(profile.experience, "job")}, {n(profile.projects, "project")},{" "}
          {n(profile.statements, "statement")} ({profile.detailed_entries} detailed {profile.detailed_entries === 1 ? "entry" : "entries"}),{" "}
          {n(profile.skills, "listed skill")} and {n(profile.education, "education record")}. Contact details aren't sent.{" "}
          <Link to="/profile">View My Profile</Link>
        </p>
      )}
      <p className="muted small">There's no separate profile to maintain here. Add detailed experience from a resume draft's
        "Requirements to Verify", or edit My Profile.</p>
    </section>
  );
}

function AnalyzeForm({ jobs, blocked, onResult }: { jobs: Job[]; blocked: string | null; onResult: (m: JobMatch) => void }) {
  const data = useData();
  const [jobId, setJobId] = useState("");
  const [description, setDescription] = useState("");
  const [force, setForce] = useState(false);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (!jobs.length) {
    return (
      <section className="card" aria-labelledby="analyze-h">
        <h2 id="analyze-h">Analyze a saved job</h2>
        <Empty action={<Link className="btn btn-primary btn-small" to="/jobs?add=1">Add a job</Link>}>Save a job first, then analyze it here.</Empty>
      </section>
    );
  }

  function pick(id: string) {
    setJobId(id);
    setDescription(jobs.find((j) => j.id === id)?.description ?? "");
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!jobId || !description.trim()) return setError("Select a job and paste its job description.");
    setRunning(true);
    setError(null);
    try {
      onResult(await data.requestMatch({ job_id: jobId, job_description: description.trim(), force }));
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setRunning(false);
    }
  }

  return (
    <form className="card form" onSubmit={submit} aria-labelledby="analyze-h" noValidate>
      <h2 id="analyze-h">Analyze a saved job</h2>
      {error && <ErrorBox message={error} />}
      <label>
        Saved job *
        <select value={jobId} onChange={(e) => pick(e.target.value)}>
          <option value="">Select a job…</option>
          {jobs.map((j) => <option key={j.id} value={j.id}>{j.company} — {j.title}</option>)}
        </select>
      </label>
      <label>Job description *<textarea rows={6} maxLength={30000} value={description} onChange={(e) => setDescription(e.target.value)} placeholder="Paste the full job description" /></label>
      <label className="inline-check">
        <input type="checkbox" checked={force} onChange={(e) => setForce(e.target.checked)} />
        Run a new analysis even if one exists for these exact inputs
      </label>
      <div className="form-actions">
        <button type="submit" className="btn btn-primary" disabled={running || blocked !== null}>{running ? "Analyzing…" : "Analyze match"}</button>
        {blocked && <span className="muted small">{blocked}</span>}
      </div>
      {running && <p className="muted small" role="status">The agent is reading the job and your profile. This can take up to a minute.</p>}
    </form>
  );
}

const SOURCE_LABEL: Record<EvidenceSource["kind"], string> = {
  professional: "Professional experience", project: "Project", listed_skill: "Listed skill (not shown in work)",
  education: "Education", record: "Job or project details",
};

function sourceText(s: EvidenceSource | undefined): string | null {
  if (!s) return null;
  return [SOURCE_LABEL[s.kind], s.record_name, s.client_or_context].filter(Boolean).join(" · ");
}

function QualificationList({ title, items, sources }: { title: string; items: Qualification[]; sources: EvidenceSource[] }) {
  return (
    <div className="qual">
      <h3>{title} ({items.length})</h3>
      {!items.length ? <p className="muted small">None identified.</p> : (
        <ul>
          {items.map((q, i) => (
            <li key={i}>
              <strong>{q.requirement}</strong> <span className="muted small">{q.category.replaceAll("_", " ")}</span>
              {q.evidence.map((ev, j) => {
                const where = sourceText(sources.find((x) => x.quote === ev));
                return <blockquote key={j}>“{ev}”{where && <span className="muted small"> — {where}</span>}</blockquote>;
              })}
              {q.note && <p className="small">{q.note}</p>}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function AssessmentView({ match, demo }: { match: JobMatch; demo: boolean }) {
  const { assessment: a, run } = match;
  const tokens = run.input_tokens === null && run.output_tokens === null ? "not reported" : `${run.input_tokens ?? "?"} in / ${run.output_tokens ?? "?"} out`;
  return (
    <section className="card assessment" aria-labelledby="result-h">
      <div className="card-head">
        <h2 id="result-h">{subject(match)}</h2>
        <ResultBadge match={match} />
      </div>
      <p className="muted small">
        {demo && <><strong>Recorded demo trace, fictional data.</strong> · </>}
        Assessed {formatTimestamp(match.created_at)}
        {match.discovered_job_id ? " · automatic (Job Discovery)" : " · saved job"}
        {match.profile_fingerprint && <> · My Profile revision {match.profile_fingerprint.slice(0, 8)}</>}
        {match.prompt_version && <> · instructions {match.prompt_version}</>}
        {match.reused && " · Reused an earlier assessment for identical inputs (no new AI call)"}
      </p>
      <h3>{match.classification ? "Why" : "Recommendation"}</h3>
      <p>{a.recommendation}</p>
      {(a.strongest_evidence ?? []).length > 0 && (
        <>
          <h3>Strongest supporting experience</h3>
          {a.strongest_evidence!.map((ev, j) => {
            const where = sourceText((match.evidence_sources ?? []).find((x) => x.quote === ev));
            return <blockquote key={j}>“{ev}”{where && <span className="muted small"> — {where}</span>}</blockquote>;
          })}
        </>
      )}
      {match.freshness && match.freshness !== "current" && (
        <div className="notice" role="note">
          <strong>{match.freshness === "historical" ? "Historical assessment." : "This assessment needs a refresh."}</strong>{" "}
          {(match.stale_reasons ?? []).join(" ")} The recorded result is kept as it was.
        </div>
      )}
      <QualificationList title="Clearly supported" items={a.supported} sources={match.evidence_sources ?? []} />
      <QualificationList title="Partially supported" items={a.partial} sources={match.evidence_sources ?? []} />
      <QualificationList title="Not shown in your profile" items={a.missing} sources={match.evidence_sources ?? []} />
      {a.missing.length > 0 && (
        <p className="muted small">Not shown doesn't mean you lack it: it isn't in your saved evidence.{" "}
          <Link to="/profile">Add it to My Profile</Link>, or use "Add my experience" in a resume draft's Requirements to Verify.</p>
      )}
      <h3>Uncertainty</h3>
      {a.uncertainties.length ? <ul>{a.uncertainties.map((u, i) => <li key={i}>{u}</li>)}</ul> : <p className="muted small">None noted.</p>}
      <details>
        <summary>Agent trace: {run.steps} steps · {run.provider}/{run.model} · tokens {tokens}</summary>
        <ol className="trace">
          {run.tool_calls.map((c, i) => (
            <li key={i}>
              Step {c.step}: <code>{c.tool}</code> — {c.ok ? "ok" : <span className="danger-text">rejected: {c.error}</span>}
            </li>
          ))}
        </ol>
      </details>
    </section>
  );
}
