import { Link } from "react-router";
import { useData } from "../api/context";
import { fetchAll } from "../api/fetchAll";
import { useAsync } from "../hooks/useAsync";
import { ErrorBox, Loading } from "../components/ui";
import { formatDate, today } from "../dates";
import type { Application, DiscoveredJobQuery, ResumePreparation } from "../types";

const ACTIVE = new Set(["applied", "interviewing", "offer"]);
/** The Discover jobs default view: new, matching or undecided by your preferences, technical occupations. */
const NEW_OPPORTUNITIES: DiscoveredJobQuery = { review_status: "new", filter_result: ["match", "unknown"], occupations: "relevant", hide_duplicates: true };

/** "Today", "Tomorrow", "In N days" or "N days overdue" for a YYYY-MM-DD date. */
function dueIn(iso: string, now: string): string {
  const days = Math.round((Date.parse(iso) - Date.parse(now)) / 86_400_000);
  if (days < 0) return days === -1 ? "1 day overdue" : `${-days} days overdue`;
  return days === 0 ? "Today" : days === 1 ? "Tomorrow" : `In ${days} days`;
}

/** What needs doing next, each linked to where it's done. Reads existing endpoints only; nothing here calls a model. */
export function DashboardPage() {
  const data = useData();
  const optional = <T,>(p: Promise<T>) => p.catch(() => null); // a missing extra never hides the rest
  const { data: result, error, loading, reload } = useAsync(
    () => Promise.all([
      fetchAll(data.listJobs),
      fetchAll((l, o) => data.listApplications({}, l, o)), // submitted only
      fetchAll((l, o) => data.listApplications({ status: "preparing" }, l, o)),
      optional(data.listResumePreparations()),
      optional(data.getDiscoverySummary(NEW_OPPORTUNITIES)),
      optional(data.getPendingKnowledge()),
    ]),
    [data],
  );

  const head = (
    <div className="page-head">
      <div>
        <h1>Dashboard</h1>
        <p className="page-sub">What to do next in your job search.</p>
      </div>
      <div className="actions">
        <Link className="btn" to="/jobs?add=1">Add job</Link>
        <Link className="btn btn-primary" to="/discovery">Discover jobs</Link>
      </div>
    </div>
  );

  if (loading) return <>{head}<Loading what="dashboard" /></>;
  if (error || !result) return <>{head}<ErrorBox message={error ?? "No data"} onRetry={reload} /></>;

  const [jobs, apps, drafts, preps, discovery, pending] = result;
  const now = today();
  const started = new Set([...apps, ...drafts].map((a) => a.job_id));
  const notStarted = jobs.filter((j) => !started.has(j.id)).length;
  const prepOf = new Map((preps ?? []).map((p) => [p.application_id, p]));
  const draftsWhere = (test: (p: ResumePreparation) => boolean) => drafts.filter((d) => { const p = prepOf.get(d.id); return p && test(p); });
  const consulting = draftsWhere((p) => p.status === "needs_attention" || p.status === "ready_to_generate");
  const ready = draftsWhere((p) => p.status === "ready" && !(p.requests?.length));
  const changes = draftsWhere((p) => (p.requests?.length ?? 0) > 0 && p.status !== "queued" && p.status !== "preparing");
  const waiting = pending?.groups.reduce((n, g) => n + g.learned.filter((l) => l.status === "pending").length, 0) ?? 0;
  const followUps = apps
    .filter((a) => a.follow_up_date && ACTIVE.has(a.status))
    .sort((a, b) => a.follow_up_date!.localeCompare(b.follow_up_date!));
  const overdue = followUps.filter((a) => a.follow_up_date! < now);
  const upcoming = followUps.filter((a) => a.follow_up_date! >= now).slice(0, 5);
  const active = apps.filter((a) => ACTIVE.has(a.status)).length;
  const workspace = (a: Application, tab?: string) => `/applications/drafts/${a.id}${tab ? `?tab=${tab}` : ""}#workspace`;
  const nothing = !discovery?.matching && !notStarted && !consulting.length && !ready.length && !changes.length && !waiting && !followUps.length;

  return (
    <>
      {head}
      <ul className="stat-strip" aria-label="Totals">
        <li><Link to="/jobs"><strong>{jobs.length}</strong> saved jobs</Link></li>
        <li><Link to="/applications"><strong>{drafts.length}</strong> preparing</Link></li>
        <li><Link to="/applications?view=submitted"><strong>{apps.length}</strong> submitted</Link> <span className="muted">({active} active)</span></li>
      </ul>

      <div className="dash-columns">
      <section className="card" aria-labelledby="next-h">
        <h2 id="next-h">Next steps</h2>
        {nothing ? (
          <p className="muted">You're up to date. <Link to="/discovery">Discover jobs</Link> or <Link to="/jobs?add=1">add a job</Link> to keep going.</p>
        ) : (
          <ul className="action-list">
            {overdue.length > 0 && (
              <ActionItem tone="warn" count={overdue.length} label={overdue.length === 1 ? "follow-up overdue" : "follow-ups overdue"}
                to="/applications?view=submitted" action="Review follow-ups"
                items={overdue.map((a) => ({ key: a.id, text: `${a.job.company} — ${a.job.title}`, meta: dueIn(a.follow_up_date!, now) }))} />
            )}
            {consulting.length > 0 && (
              <ActionItem tone="attention" count={consulting.length} label={consulting.length === 1 ? "résumé waiting for your input" : "résumés waiting for your input"}
                items={consulting.map((d) => ({ key: d.id, text: `${d.job.company} — ${d.job.title}`, to: workspace(d, "assistant"),
                  meta: prepOf.get(d.id)!.status === "needs_attention" ? "Questions to answer" : "Ready to generate" }))} />
            )}
            {changes.length > 0 && (
              <ActionItem count={changes.length} label={changes.length === 1 ? "résumé with pending changes" : "résumés with pending changes"}
                items={changes.map((d) => ({ key: d.id, text: `${d.job.company} — ${d.job.title}`, to: workspace(d),
                  meta: `${prepOf.get(d.id)!.requests!.length} pending` }))} />
            )}
            {ready.length > 0 && (
              <ActionItem tone="good" count={ready.length} label={ready.length === 1 ? "résumé ready to download" : "résumés ready to download"}
                items={ready.map((d) => ({ key: d.id, text: `${d.job.company} — ${d.job.title}`, to: workspace(d) }))} />
            )}
            {waiting > 0 && (
              <ActionItem count={waiting} label={waiting === 1 ? "learned detail waiting for your decision" : "learned details waiting for your decision"}
                to="/profile#pending" action="Review in My profile" />
            )}
            {notStarted > 0 && (
              <ActionItem count={notStarted} label={notStarted === 1 ? "saved job not started" : "saved jobs not started"} to="/jobs" action="Prepare an application" />
            )}
            {(discovery?.matching ?? 0) > 0 && (
              <ActionItem count={discovery!.matching} label={discovery!.matching === 1 ? "new job matching your preferences" : "new jobs matching your preferences"}
                to="/discovery" action="Review new jobs" />
            )}
            {drafts.length > 0 && (
              <li className="action-item muted small">
                <Link to="/applications">{drafts.length} {drafts.length === 1 ? "application" : "applications"} in preparation</Link> (not counted as submitted)
              </li>
            )}
          </ul>
        )}
      </section>

      <section className="card" aria-labelledby="upcoming-h">
        <h2 id="upcoming-h">Upcoming follow-ups</h2>
        {upcoming.length === 0 ? (
          <p className="muted small">No upcoming follow-ups.{apps.length > 0 && <> Add a follow-up date when editing an application on the <Link to="/applications?view=submitted">Applications</Link> page.</>}</p>
        ) : (
          <ul className="list">
            {upcoming.map((a) => (
              <li key={a.id}>
                <span className="list-main"><strong>{a.job.company}</strong><span className="muted">{a.job.title}</span></span>
                <span className="list-meta">
                  <span className="due">{dueIn(a.follow_up_date!, now)}</span>
                  <span className="muted small">{formatDate(a.follow_up_date)}</span>
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>
      </div>
    </>
  );
}

function ActionItem({ count, label, to, action, items, tone }: {
  count: number; label: string; to?: string; action?: string; tone?: "warn" | "attention" | "good";
  items?: { key: string; text: string; to?: string; meta?: string }[];
}) {
  return (
    <li className={`action-item${tone ? ` action-${tone}` : ""}`}>
      <span className="action-head">
        <span><strong className="action-count">{count}</strong> {label}</span>
        {to && action && <Link className="btn btn-small" to={to}>{action}</Link>}
      </span>
      {items && items.length > 0 && (
        <ul className="action-sub">
          {items.slice(0, 5).map((i) => (
            <li key={i.key}>
              {i.to ? <Link to={i.to}>{i.text}</Link> : i.text}
              {i.meta && <span className="muted small"> · {i.meta}</span>}
            </li>
          ))}
          {items.length > 5 && <li className="muted small">and {items.length - 5} more</li>}
        </ul>
      )}
    </li>
  );
}
