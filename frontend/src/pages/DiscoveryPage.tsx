import { useEffect, useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router";
import { useData } from "../api/context";
import { useAsync } from "../hooks/useAsync";
import { Empty, ErrorBox, ExternalLink, Loading, safeExternalUrl } from "../components/ui";
import { formatTimestamp } from "../dates";
import {
  DISCOVERY_SORTS, EMPLOYMENT_TYPES, GEOGRAPHIES, JOB_PROVIDERS, PROVIDER_LABELS, PROVIDERS, ROLE_FAMILIES, SENIORITY_LEVELS,
  WORKPLACE_TYPES,
} from "../types";
import type {
  DiscoveredJob, DiscoveredJobQuery, DiscoveryFilters, DiscoveryRun, DiscoverySort, EmploymentTypeFilter, FilterResult, JobProvider,
  Occupations, ReviewStatus,
} from "../types";

const PAGE_SIZE = 20;
const EXPERIENCE_SHOWN = 3; // experience requirements shown on a card before "Show more"
const RESULT_LABELS: Record<FilterResult, string> = { match: "Matches preferences", unknown: "Not enough information", rejected: "Outside preferences" };
const REVIEW_LABELS: Record<ReviewStatus, string> = { new: "Needs review", later: "Review later", saved: "Saved", skipped: "Ignored" };
const OCCUPATION_LABELS: Record<Occupations, string> = { relevant: "Technical roles (hide excluded)", excluded: "Excluded occupations only", all: "All occupations" };
const ROLE_TEXT: Record<string, string> = { eligible: "Technical role", unclear: "Unclear", excluded: "Excluded occupation" };
export const WORKPLACE_LABELS: Record<string, string> = { remote: "Remote", hybrid: "Hybrid", onsite: "On-site" };
const providerLabel = (p: string) => PROVIDER_LABELS[p as JobProvider] ?? p;
const ATS_PROVIDERS: readonly string[] = PROVIDERS;
const RUN_POLL_MS = 2000;
const RESULTS: FilterResult[] = ["match", "unknown", "rejected"];
/** The default view: jobs that match your explicit search preferences, plus those the preferences can't decide. */
const PREFERENCE_VIEW: FilterResult[] = ["match", "unknown"];
const DISMISSED_RUN = "careerops-dismissed-sync-warning";

/** The `filter_result` URL value: absent = your preferences (match + unknown), except when one employer is shown (all
 * its jobs); "all" = any result; otherwise a comma-separated list (an older link's single value still works). */
function readResults(p: URLSearchParams): FilterResult[] {
  const raw = p.get("filter_result");
  if (raw === null) return p.has("company") ? [] : PREFERENCE_VIEW;
  if (raw === "all") return [];
  return raw.split(",").filter((r): r is FilterResult => (RESULTS as string[]).includes(r));
}

// Filters live in the URL, so they survive review actions, paging, and navigating away and back.
// Defaults: "Needs review", your search preferences, possible duplicates hidden.
function readQuery(p: URLSearchParams): DiscoveredJobQuery {
  const get = (k: string) => p.get(k) ?? "";
  const num = (k: string) => (/^\d+$/.test(get(k)) ? Number(get(k)) : "");
  return {
    q: get("q"), role_family: get("role_family") as DiscoveredJobQuery["role_family"], location: get("location"),
    workplace: get("workplace") as DiscoveredJobQuery["workplace"], seniority: get("seniority") as DiscoveredJobQuery["seniority"],
    min_salary: num("min_salary"), posted_within_days: num("posted_within_days"),
    filter_result: readResults(p), provider: get("provider") as JobProvider | "",
    saved_state: get("saved_state") as DiscoveredJobQuery["saved_state"],
    // Comma-separated in the page URL; sent to the API as repeated parameters.
    employment_type: get("employment_type").split(",").filter((t): t is EmploymentTypeFilter =>
      t === "unknown" || (EMPLOYMENT_TYPES as readonly string[]).includes(t)),
    review_status: p.has("review_status") ? (get("review_status") === "all" ? "" : (get("review_status") as ReviewStatus)) : "new",
    hide_duplicates: get("show_duplicates") !== "1",
    sort: (get("sort") || "discovered") as DiscoverySort,
    occupations: (get("occupations") || "relevant") as Occupations,
    company_id: get("company") || undefined,
  };
}

/** "125,000–150,000 USD per year". Only what the source states; nothing is estimated. */
export function salaryText(j: Pick<DiscoveredJob, "salary_min" | "salary_max" | "salary_currency" | "salary_interval">): string | null {
  if (j.salary_min === null && j.salary_max === null) return null;
  const range = j.salary_min !== null && j.salary_max !== null && j.salary_min !== j.salary_max
    ? `${j.salary_min.toLocaleString()}–${j.salary_max.toLocaleString()}`
    : (j.salary_max ?? j.salary_min)!.toLocaleString();
  const i = (j.salary_interval ?? "").toLowerCase();
  const period = /year|annual/.test(i) ? "per year" : /hour/.test(i) ? "per hour" : /month/.test(i) ? "per month" : /week/.test(i) ? "per week" : "pay period not stated";
  return `${range} ${j.salary_currency ?? "(currency not stated)"} ${period}`;
}

// Less used filters, in the collapsible "More filters" (opened when one of them is set).
const MORE_FILTERS = ["occupations", "seniority", "min_salary", "posted_within_days", "filter_result", "provider", "saved_state", "employment_type", "show_duplicates"];

export function DiscoveryPage() {
  const data = useData();
  const [params, setParams] = useSearchParams();
  const query = readQuery(params);
  const page = Number(params.get("page") ?? "0") || 0;
  const key = params.toString();
  const [busy, setBusy] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [lastRun, setLastRun] = useState<DiscoveryRun | null>(null);
  const [tick, setTick] = useState(0); // bumps after review actions so counts refresh with the list
  const [sourcesOpen, setSourcesOpen] = useState(false);
  const [dismissed, setDismissed] = useState(() => localStorage.getItem(DISMISSED_RUN));
  const { data: rows, error, loading, reload } = useAsync(
    () => data.listDiscoveredJobs(query, PAGE_SIZE + 1, page * PAGE_SIZE), [data, key, tick],
  );
  const summary = useAsync(() => data.getDiscoverySummary(query), [data, key, tick]);
  const runs = useAsync(() => data.listDiscoveryRuns(1, 0), [data, lastRun?.id, lastRun?.status]);
  const coverage = useAsync(() => data.getDiscoveryCoverage(), [data, lastRun?.id, lastRun?.status]);
  const company = useAsync(() => (query.company_id ? data.getCompany(query.company_id) : Promise.resolve(null)), [data, query.company_id]);
  const hasNext = (rows?.length ?? 0) > PAGE_SIZE;
  const jobs = rows?.slice(0, PAGE_SIZE) ?? [];
  const run = lastRun ?? runs.data?.[0] ?? null;
  const running = run?.status === "running";

  // A run is processed in the background: poll its progress, and refresh counts and cards as boards finish.
  useEffect(() => {
    if (!running || !run) return;
    let done = run.tasks_done + run.tasks_failed;
    const timer = window.setInterval(async () => {
      try {
        const next = await data.getDiscoveryRun(run.id);
        setLastRun(next);
        if (next.tasks_done + next.tasks_failed !== done || next.status !== "running") {
          done = next.tasks_done + next.tasks_failed;
          setTick((t) => t + 1);
        }
      } catch {
        // transient: try again on the next tick
      }
    }, RUN_POLL_MS);
    return () => window.clearInterval(timer);
  }, [data, running, run?.id]);  // eslint-disable-line react-hooks/exhaustive-deps
  const filtersActive = [...params.keys()].some((k) => k !== "page");

  // Reviewing the last row on a later page empties it: step back.
  useEffect(() => {
    if (!loading && !error && rows?.length === 0 && page > 0) setPage(page - 1);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loading, error, rows, page]);

  function update(patch: Record<string, string | number | boolean | undefined>) {
    const next = new URLSearchParams(params);
    for (const [k, v] of Object.entries(patch)) {
      if (v === undefined || v === "" || v === false) next.delete(k);
      else next.set(k, String(v));
    }
    if (!("page" in patch)) next.delete("page");
    setParams(next, { replace: true });
  }
  const setPage = (p: number) => update({ page: p || undefined });
  const reset = () => setParams({}, { replace: true });
  const refresh = () => { setTick((t) => t + 1); reload(); };
  const preferenceView = query.filter_result!.join(",") === PREFERENCE_VIEW.join(",");
  const allResults = query.filter_result!.length === 0;
  // The URL value for a preference choice ("" = the default view, which needs no parameter unless one employer is shown).
  const setResults = (value: "preferences" | "all" | FilterResult) => update({
    filter_result: value === "preferences" ? (query.company_id ? PREFERENCE_VIEW.join(",") : undefined)
      : value === "all" ? (query.company_id ? undefined : "all") : value,
  });
  const resultChoice = preferenceView ? "preferences" : allResults ? "all" : query.filter_result!.length === 1 ? query.filter_result![0] : "preferences";

  async function act(id: string, fn: () => Promise<unknown>, done?: string) {
    setBusy(id);
    setActionError(null);
    setNotice(null);
    try {
      await fn();
      if (done) setNotice(done);
      refresh();
    } catch (e) {
      setActionError((e as Error).message);
    } finally {
      setBusy(null);
    }
  }

  const s = summary.data;
  const start = page * PAGE_SIZE + 1;
  const end = page * PAGE_SIZE + jobs.length;
  const failed = run && run.status !== "running" && (run.status === "failed" || run.status === "partial") && dismissed !== run.id;
  const dismiss = () => { if (run) { localStorage.setItem(DISMISSED_RUN, run.id); setDismissed(run.id); } };

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Discover jobs</h1>
          {s && (
            <p className="page-sub discovery-count" role="status" aria-live="polite">
              <strong>{s.matching.toLocaleString()} {s.matching === 1 ? "job" : "jobs"}</strong>
              {preferenceView ? " matching your search preferences" : allResults ? " in all results" : ` · ${RESULT_LABELS[query.filter_result![0]].toLowerCase()}`}
              {!query.hide_duplicates && " (including possible duplicates)"}
              {s.matching > 0 && jobs.length > 0 && s.matching > PAGE_SIZE && <span className="muted"> · showing {start}–{end}</span>}
            </p>
          )}
        </div>
        <div className="actions">
          <Link className="btn" to="/companies">Manage sources</Link>
          <button type="button" className="btn btn-primary" disabled={busy !== null || running}
            onClick={() => act("run", async () => { setLastRun(await data.startDiscoveryRun()); setSourcesOpen(true); })}>
            {busy === "run" ? "Starting…" : running ? "Discovery running…" : "Run discovery"}
          </button>
        </div>
      </div>

      {data.mode === "demo" && (
        <p className="notice">Demo: employers, boards, and postings are fictional and runs are simulated. No job board, provider, or AI is contacted; preference results and technologies are prerecorded.</p>
      )}
      {running && run && (
        <p className="notice small" role="status" aria-live="polite">
          Discovery is running: {run.tasks_done + run.tasks_failed} of {run.tasks_total} sources checked, {run.jobs_inserted} new jobs so far.
        </p>
      )}
      {failed && run && (
        <div className="notice notice-warn small sync-alert" role="status">
          <span>
            {run.trigger === "scheduled" ? "Scheduled sync" : "Discovery run"} {formatTimestamp(run.started_at)}:{" "}
            {run.sources_failed > 0 ? `${run.sources_failed} ${run.sources_failed === 1 ? "source" : "sources"} failed.` : "some sources failed."}
          </span>
          <button type="button" className="btn btn-small btn-ghost" onClick={() => setSourcesOpen(true)}
            aria-controls="sources-coverage">Show details</button>
          <button type="button" className="btn btn-small btn-ghost" onClick={dismiss}>Dismiss<span className="sr-only"> sync warning</span></button>
        </div>
      )}
      {actionError && <ErrorBox message={actionError} />}
      {notice && <p className="notice" role="status">{notice} <Link to="/jobs">View saved jobs</Link></p>}
      {query.company_id && (
        <p className="notice">
          Showing jobs for <strong>{company.data?.name ?? "one employer"}</strong>.{" "}
          <button type="button" className="btn btn-small" onClick={() => update({ company: undefined, filter_result: undefined })}>Show all employers</button>
        </p>
      )}

      <div className="view-switch" role="group" aria-label="Which jobs to show">
        <button type="button" className={`btn btn-small${preferenceView ? " btn-selected" : ""}`} aria-pressed={preferenceView}
          onClick={() => setResults("preferences")}>
          My preferences{s && <span className="muted"> ({(s.by_result.match + s.by_result.unknown).toLocaleString()})</span>}
        </button>
        <button type="button" className={`btn btn-small${allResults ? " btn-selected" : ""}`} aria-pressed={allResults}
          onClick={() => setResults("all")}>
          All jobs{s && <span className="muted"> ({(s.by_result.match + s.by_result.unknown + s.by_result.rejected).toLocaleString()})</span>}
        </button>
        {s && (
          <span className="muted small">
            {s.by_result.match} match · {s.by_result.unknown} not enough information · {s.by_result.rejected} outside preferences
          </span>
        )}
      </div>

      <form className="toolbar filters" role="search" aria-label="Filter discovered jobs" onSubmit={(e) => e.preventDefault()}>
        <label>Search<input type="search" value={query.q} onChange={(e) => update({ q: e.target.value })} placeholder="Title, company, or location" /></label>
        <label>Review
          <select value={params.get("review_status") ?? "new"} onChange={(e) => update({ review_status: e.target.value === "new" ? undefined : e.target.value })}>
            {Object.entries(REVIEW_LABELS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            <option value="all">All</option>
          </select>
        </label>
        <label>Role family
          <select value={query.role_family} onChange={(e) => update({ role_family: e.target.value })}>
            <option value="">Any</option>
            {Object.entries(ROLE_FAMILIES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </label>
        <label>Location<input value={query.location} onChange={(e) => update({ location: e.target.value })} placeholder="e.g. NJ, Remote" /></label>
        <label>Work arrangement
          <select value={query.workplace} onChange={(e) => update({ workplace: e.target.value })}>
            <option value="">Any</option><option value="remote">Remote</option><option value="hybrid">Hybrid</option><option value="onsite">On-site</option><option value="unknown">Not stated</option>
          </select>
        </label>
        <label>Sort
          <select value={query.sort} onChange={(e) => update({ sort: e.target.value === "discovered" ? undefined : e.target.value })}>
            {Object.entries(DISCOVERY_SORTS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </label>
        <button type="button" className="btn btn-small" onClick={reset} disabled={!filtersActive}>Reset filters</button>
        <details className="more-filters" open={MORE_FILTERS.some((k) => params.has(k)) || undefined}>
          <summary>More filters</summary>
          <div className="toolbar">
            <label>Preference match
              <select value={resultChoice} onChange={(e) => setResults(e.target.value as "preferences" | "all" | FilterResult)}>
                <option value="preferences">My preferences (match or not enough information)</option>
                <option value="all">All results</option>
                {RESULTS.map((r) => <option key={r} value={r}>{RESULT_LABELS[r]} only</option>)}
              </select>
            </label>
            <label>Occupations
              <select value={query.occupations} onChange={(e) => update({ occupations: e.target.value === "relevant" ? undefined : e.target.value })}>
                {Object.entries(OCCUPATION_LABELS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
              </select>
            </label>
            <label>Seniority
              <select value={query.seniority} onChange={(e) => update({ seniority: e.target.value })}>
                <option value="">Any</option>
                {SENIORITY_LEVELS.map((l) => <option key={l} value={l}>{l}</option>)}
              </select>
            </label>
            <label>Min annual salary (USD)
              <input type="number" min={0} step={5000} value={query.min_salary} onChange={(e) => update({ min_salary: e.target.value })} />
            </label>
            <label>Posted within
              <select value={query.posted_within_days} onChange={(e) => update({ posted_within_days: e.target.value })}>
                <option value="">Any time</option><option value="1">1 day</option><option value="7">7 days</option><option value="14">14 days</option><option value="30">30 days</option>
              </select>
            </label>
            <label>Source
              <select value={query.provider} onChange={(e) => update({ provider: e.target.value })}>
                <option value="">Any</option>
                {JOB_PROVIDERS.map((p) => <option key={p} value={p}>{PROVIDER_LABELS[p]}</option>)}
              </select>
            </label>
            <label>Saved history
              <select value={query.saved_state} onChange={(e) => update({ saved_state: e.target.value })}>
                <option value="">Any</option><option value="saved">Saved now</option><option value="unsaved">Previously saved, removed</option><option value="never">Never saved</option>
              </select>
            </label>
            <fieldset className="checks employment-types">
              <legend>Employment type</legend>
              {[...EMPLOYMENT_TYPES, "unknown" as const].map((t) => (
                <label key={t} className="inline-check">
                  <input type="checkbox" checked={query.employment_type!.includes(t)}
                    onChange={(e) => {
                      const current = query.employment_type!;
                      const next = e.target.checked ? [...current, t] : current.filter((x) => x !== t);
                      update({ employment_type: next.join(",") });
                    }} />
                  {t === "unknown" ? "Not stated" : t}
                </label>
              ))}
            </fieldset>
            <label className="inline-check">
              <input type="checkbox" checked={!query.hide_duplicates} onChange={(e) => update({ show_duplicates: e.target.checked ? "1" : undefined })} />
              Show possible duplicates
            </label>
            <p className="muted small filter-note">Missing information never hides a job: jobs without a salary, posting date or seniority stay, and jobs without a stated employment type stay unless you pick specific types without "Not stated". Salaries are only compared when they're annual USD.</p>
          </div>
        </details>
      </form>
      {s && (s.excluded_occupations ?? 0) > 0 && query.occupations === "relevant" && (
        <p className="small muted excluded-note">
          {s.excluded_occupations} jobs in excluded occupations (sales, recruiting, management…) are hidden.{" "}
          <button type="button" className="btn btn-small btn-ghost" onClick={() => update({ occupations: "excluded" })}>Show them</button>
        </p>
      )}

      {loading && !rows ? <Loading what="discovered jobs" /> : error ? <ErrorBox message={error} onRetry={refresh} /> :
        jobs.length === 0 ? (
          filtersActive || page > 0 || (s?.total ?? 0) > 0 ? (
            <Empty action={<span className="actions">
              {!allResults && <button type="button" className="btn btn-small" onClick={() => setResults("all")}>Show all jobs</button>}
              {filtersActive && <button type="button" className="btn btn-small" onClick={reset}>Reset filters</button>}
            </span>}>
              No discovered jobs match these filters{preferenceView ? " and your search preferences" : ""}.
            </Empty>
          ) : (
            <Empty>
              No jobs discovered yet. Jobs appear here once an employer's official job board is verified: use{" "}
              <strong>Retry discovery</strong> in <Link to="/companies">Manage sources</Link>, then <strong>Run discovery</strong> to refresh verified boards.
            </Empty>
          )
        ) : (
          <ul className="job-cards" aria-label="Discovered jobs">
            {jobs.map((j) => <li key={j.id}><JobCard job={j} busy={busy !== null} act={act} /></li>)}
          </ul>
        )}
      {(page > 0 || jobs.length > 0) && (
        <nav className="pager" aria-label="Pagination">
          <button type="button" className="btn btn-small" disabled={page === 0 || loading} onClick={() => setPage(page - 1)}>Previous</button>
          <span>Page {page + 1}{s && s.matching > 0 ? ` of ${Math.max(1, Math.ceil(s.matching / PAGE_SIZE))}` : ""}</span>
          <button type="button" className="btn btn-small" disabled={!hasNext || loading} onClick={() => setPage(page + 1)}>Next</button>
        </nav>
      )}

      <div className="discovery-panels">
        <FiltersPanel onSaved={refresh} />
        <details className="card panel coverage" id="sources-coverage" open={sourcesOpen}
          onToggle={(e) => setSourcesOpen((e.target as HTMLDetailsElement).open)}>
          <summary><h2>Sources and coverage</h2></summary>
          {run && <RunSummary run={run} />}
          {s && (s.total > 0 || s.archived > 0) && (
            <p className="small muted source-breakdown" aria-label="Jobs by source">
              {s.total > 0 && <>{s.total.toLocaleString()} current jobs. Sources: {Object.entries(s.by_source).sort(([a], [b]) => a.localeCompare(b)).map(([p, n]) => `${providerLabel(p)} ${n}`).join(" · ")}</>}
              {s.archived > 0 && <>{s.total > 0 ? " · " : ""}{s.archived} earlier postings archived (kept for history and duplicate checks)</>}
              {s.non_vacancies > 0 && <> · {s.non_vacancies} non-vacancy listings hidden (interest forms, talent pools)</>}
            </p>
          )}
          {coverage.data && (
            <>
              <ul className="reasons">
                {coverage.data.providers.map((p) => (
                  <li key={p.provider}>
                    <strong>{p.provider === "ats_boards" ? "Employer ATS boards" : providerLabel(p.provider)}</strong>{" "}
                    <span className={p.available ? "ok-text" : "muted"}>{p.available ? "available" : "unavailable"}</span> — {p.detail}
                  </li>
                ))}
              </ul>
              {coverage.data.warnings.map((w) => <p key={w} className="small warn-text">{w}</p>)}
            </>
          )}
          <p className="small"><Link to="/companies">Manage sources: employers and their job boards</Link></p>
        </details>
      </div>
      {(s?.by_source.himalayas ?? 0) > 0 && (
        <p className="muted small attribution">
          Remote job data from <ExternalLink href="https://himalayas.app">Himalayas</ExternalLink>. Applying always happens on the posting's own page.
        </p>
      )}
    </>
  );
}

type Act = (id: string, fn: () => Promise<unknown>, done?: string) => void;

const LOCATION_FIT_LABELS = { local: "Local (NJ/NYC)", remote: "Remote", relocation: "Relocation" } as const;
const LOCATION_FIT_HINTS = {
  local: "In New Jersey or the New York City area",
  remote: "Remote, as the posting states it (check its eligible locations)",
  relocation: "A US location outside NJ/NYC: you would move. It doesn't mean the employer offers relocation help.",
} as const;

function JobCard({ job: j, busy, act }: { job: DiscoveredJob; busy: boolean; act: Act }) {
  const data = useData();
  const [open, setOpen] = useState(false);
  const posting = j.posting_link && safeExternalUrl(j.posting_link.url) ? j.posting_link : null;
  const application = j.application_url && safeExternalUrl(j.application_url) ? j.application_url : null;
  const salary = salaryText(j);
  // Only what the source states: unknown values are left out here (Details says "Not stated").
  const facts = [
    j.location,
    // The arrangement, unless the location already says it ("Remote - United States").
    j.workplace_type && !(j.location ?? "").toLowerCase().includes(j.workplace_type) && (WORKPLACE_LABELS[j.workplace_type] ?? j.workplace_type),
    j.employment_type,
    j.seniority && `${j.seniority[0].toUpperCase()}${j.seniority.slice(1)} level`,
    salary,
    j.posted_at && `Posted ${formatTimestamp(j.posted_at)}`,
  ].filter(Boolean);
  // Whole sentences in the employer's words, most important first; older data has only the short phrases.
  const experience = j.experience_requirements?.length ? j.experience_requirements : j.experience_required;
  const [showAllExperience, setShowAllExperience] = useState(false);
  const unsaved = j.unsaved_at && j.review_status !== "saved";
  const label = `${j.title} at ${j.company}`;
  const reviewTag = unsaved ? "Removed from saved" : j.review_status === "new" ? null : REVIEW_LABELS[j.review_status];

  return (
    <article className="job-card" aria-labelledby={`job-${j.id}`}>
      <div className="job-card-head">
        <div className="job-identity">
          <h3 id={`job-${j.id}`}>{j.title}</h3>
          <p className="job-company">
            <span className="job-employer">{j.company}</span>
            {j.company_info?.watchlist && <span className="badge badge-review">Watched</span>}
          </p>
          {facts.length > 0 && <p className="job-facts small">{facts.join(" · ")}</p>}
        </div>
        <div className="job-badges">
          {j.location_fit && <span className="badge badge-review" title={LOCATION_FIT_HINTS[j.location_fit]}>{LOCATION_FIT_LABELS[j.location_fit]}</span>}
          {j.filter_result === "match" && <span className="badge badge-offer">{RESULT_LABELS.match}</span>}
          {j.filter_result === "rejected" && <span className="badge badge-review">{RESULT_LABELS.rejected}</span>}
          {reviewTag && <span className="badge badge-review">{reviewTag}</span>}
        </div>
      </div>

      {experience.length > 0 && (
        <div className="job-experience small">
          <span className="muted">Experience required:</span>
          <ul className="experience-list">
            {(showAllExperience ? experience : experience.slice(0, EXPERIENCE_SHOWN)).map((x) => <li key={x}>{x}</li>)}
          </ul>
          {experience.length > EXPERIENCE_SHOWN && (
            <button type="button" className="btn btn-small btn-ghost" aria-expanded={showAllExperience}
              onClick={() => setShowAllExperience(!showAllExperience)}>
              {showAllExperience ? "Show less" : `Show more (${experience.length - EXPERIENCE_SHOWN})`}
              <span className="sr-only"> experience requirements for {label}</span>
            </button>
          )}
        </div>
      )}
      {j.technologies.length > 0 && (
        <ul className="chips" aria-label="Technologies mentioned">
          {j.technologies.slice(0, 8).map((t) => <li key={t}>{t}</li>)}
          {j.technologies.length > 8 && <li className="muted">+{j.technologies.length - 8}</li>}
        </ul>
      )}

      <div className="job-actions">
        <div className="actions review-actions">
          {j.review_status === "saved" ? (
            <Link className="btn btn-small btn-saved" to="/jobs">Saved · View in Saved jobs</Link>
          ) : (
            <>
              <button type="button" className="btn btn-small btn-primary" disabled={busy}
                onClick={() => act(j.id, () => data.saveDiscoveredJob(j.id), `Saved “${j.title}” to your saved jobs.`)}>
                {unsaved ? "Save again" : "Save"}<span className="sr-only"> {label}</span>
              </button>
              {j.review_status !== "skipped" && (
                <button type="button" className="btn btn-small" disabled={busy} onClick={() => act(j.id, () => data.reviewDiscoveredJob(j.id, "skipped"))}>
                  Ignore<span className="sr-only"> {label}</span>
                </button>
              )}
              {j.review_status === "new" && (
                <button type="button" className="btn btn-small btn-ghost" disabled={busy} onClick={() => act(j.id, () => data.reviewDiscoveredJob(j.id, "later"))}>
                  Review later<span className="sr-only"> {label}</span>
                </button>
              )}
              {(j.review_status === "skipped" || j.review_status === "later") && (
                <button type="button" className="btn btn-small" disabled={busy} onClick={() => act(j.id, () => data.reviewDiscoveredJob(j.id, "new"))}>
                  Restore<span className="sr-only"> {label}</span>
                </button>
              )}
            </>
          )}
        </div>
        <div className="actions link-actions">
          {application && (
            <ExternalLink className="btn btn-small" href={application}>
              Open employer application<span className="sr-only"> for {label}</span>
            </ExternalLink>
          )}
          {posting ? (
            <ExternalLink className="btn btn-small" href={posting.url}>
              {posting.kind === "employer" ? "Open employer job posting" : `Open posting (via ${providerLabel(posting.via)})`}<span className="sr-only"> for {label}</span>
            </ExternalLink>
          ) : !application && <span className="muted small">No posting link</span>}
          <button type="button" className="btn btn-small btn-ghost" aria-expanded={open} aria-controls={`details-${j.id}`} onClick={() => setOpen(!open)}>
            {open ? "Hide details" : "Details"}<span className="sr-only"> for {label}</span>
          </button>
        </div>
      </div>
      {open && <JobDetails id={j.id} />}
    </article>
  );
}

function JobDetails({ id }: { id: string }) {
  const data = useData();
  const { data: d, error, loading, reload } = useAsync(() => data.getDiscoveredJob(id), [data, id]);
  if (loading) return <div id={`details-${id}`}><Loading what="details" /></div>;
  if (error || !d) return <div id={`details-${id}`}><ErrorBox message={error ?? "Details unavailable"} onRetry={reload} /></div>;
  const r = d.requirements;
  const salary = salaryText(d);
  const posting = safeExternalUrl(d.posting_url);
  const website = safeExternalUrl(d.company_info?.website);
  const employerSource = ATS_PROVIDERS.includes(d.provider);
  return (
    <div className="job-details" id={`details-${id}`}>
      <section aria-label="Overview">
        <h4>Overview</h4>
        <dl className="facts">
          <dt>Company</dt><dd>{d.company_id ? <Link to={`/companies?company=${encodeURIComponent(d.company_id)}`}>{d.company}<span className="sr-only"> in Manage sources</span></Link> : d.company}{d.company_info && <span className="muted"> · {d.company_info.verification_status === "verified" ? "verified identity" : d.company_info.verification_status === "provider_reported" ? "reported by job feed" : "name only"}</span>}</dd>
          <dt>Company website</dt><dd>{website ? <ExternalLink href={website}>{website}</ExternalLink> : "Not available"}</dd>
          <dt>Employment type</dt><dd>{d.employment_type ?? "Not stated"}</dd>
          <dt>Work arrangement</dt><dd>{d.workplace_type ? WORKPLACE_LABELS[d.workplace_type] ?? d.workplace_type : "Not stated"}</dd>
          <dt>Location</dt><dd>{d.location ?? "Not stated"}</dd>
          <dt>Salary</dt><dd>{salary ?? "Not stated"}</dd>
          <dt>Original posting</dt><dd>{posting ? <ExternalLink href={posting}>{posting}</ExternalLink> : "No link"}</dd>
        </dl>
        <h5>Job description</h5>
        {/* Rendered as plain text: markup from external sources is never interpreted. */}
        {d.description ? <div className="description">{d.description}</div> : <p className="muted">The source didn't include a description.</p>}
      </section>
      <section aria-label="Requirements">
        <h4>Requirements</h4>
        {r && r.sections_found ? (
          <>
            {r.required.length > 0 && <><h5>Listed under requirements / qualifications</h5><ul>{r.required.map((x, i) => <li key={i}>{x}</li>)}</ul></>}
            {r.preferred.length > 0 && <><h5>Listed as preferred / nice to have</h5><ul>{r.preferred.map((x, i) => <li key={i}>{x}</li>)}</ul></>}
          </>
        ) : <p className="muted">The posting doesn't separate required and preferred qualifications. Read the full description above.</p>}
        <h5>Experience mentioned</h5>
        {r && r.experience.length > 0 ? <ul>{r.experience.map((x, i) => <li key={i}>{x}</li>)}</ul> : <p className="muted">No years of experience stated.</p>}
        <h5>Technologies mentioned</h5>
        {r && r.technologies.length > 0 ? <ul className="chips">{r.technologies.map((t) => <li key={t}>{t}</li>)}</ul> : <p className="muted">None recognized in the description.</p>}
        <p className="muted small">Read directly from the posting text, without AI. Nothing is inferred.</p>
      </section>
      <details className="technical">
        <summary>Classification and source details</summary>
        <dl className="facts">
          <dt>Career role</dt><dd>{d.role_eligibility ? ROLE_TEXT[d.role_eligibility] : "Not classified yet"}{d.role_reasons?.[0] && <span className="muted"> · {d.role_reasons[0]}</span>}</dd>
          <dt>Search preferences</dt><dd>{RESULT_LABELS[d.filter_result]}<ul className="reasons">{d.filter_reasons.map((x) => <li key={x}>{x}</li>)}</ul></dd>
          <dt>Source</dt><dd>{providerLabel(d.provider)}{employerSource ? " (employer job board)" : " (job feed)"}</dd>
          <dt>Originally posted</dt><dd>{d.posted_at ? formatTimestamp(d.posted_at) : "Not provided by the source"}</dd>
          <dt>First discovered</dt><dd>{formatTimestamp(d.first_seen_at)}</dd>
          <dt>Last seen</dt><dd>{formatTimestamp(d.last_seen_at)} <span className="muted">(not proof it's still open)</span></dd>
          {d.duplicate_of_id && <><dt>Duplicates</dt><dd>Possible duplicate of a posting seen earlier</dd></>}
        </dl>
      </details>
    </div>
  );
}

const RUN_STATUS: Record<DiscoveryRun["status"], string> = {
  running: "running", succeeded: "completed", partial: "partially completed (some sources failed)", failed: "failed",
};

function RunSummary({ run }: { run: DiscoveryRun }) {
  const problems = run.sources.filter((s) => s.status === "failed");
  const skipped = run.sources.filter((s) => s.status === "skipped");
  const deferred = run.sources.filter((s) => s.status === "deferred");
  const closed = run.sources.reduce((n, s) => n + (s.closed ?? 0), 0);
  const n = (v: number, word: string) => `${v} ${word}${v === 1 ? "" : "s"}`;
  const finished = run.tasks_done + run.tasks_failed;
  return (
    <section className={run.status === "succeeded" || run.status === "running" ? "notice" : "notice notice-warn"}
      aria-label="Discovery run status" aria-live="polite">
      <strong>{run.trigger === "scheduled" ? "Scheduled sync" : "Discovery run"} {formatTimestamp(run.started_at)} — {RUN_STATUS[run.status]}.</strong>{" "}
      {run.tasks_total > 0 && (
        <span className="run-progress">
          {n(run.tasks_total, "source")} queued · {finished} completed · {run.tasks_remaining} remaining
          {run.tasks_failed > 0 && <> · {run.tasks_failed} failed</>}.{" "}
        </span>
      )}
      {run.status === "running" ? <>{run.jobs_inserted} new jobs so far.</> : (
        <>
          {n(run.sources_checked, "source")} checked, {n(run.requests, "API request")}, {run.jobs_retrieved} postings retrieved
          ({run.jobs_unique} unique): {run.jobs_inserted} new, {run.jobs_updated} already known, {n(run.duplicates, "possible duplicate")}.
          {" "}{run.jobs_matched} match your filters, {run.jobs_unknown} unknown.
          {closed > 0 && <> {n(closed, "posting")} no longer listed by the employer (hidden, kept).</>}
          {run.companies_created > 0 && <> {n(run.companies_created, "new employer")} added.</>}
          {run.boards_verified > 0 && <> {n(run.boards_verified, "employer board")} verified.</>}
          {run.sources_failed > 0 && <> {run.sources_failed} failed.</>}
        </>
      )}
      {(problems.length > 0 || skipped.length > 0 || deferred.length > 0 || run.warnings.length > 0) && (
        <ul className="reasons">
          {problems.map((f, i) => <li key={`f${i}`}>Error — {f.company} ({providerLabel(f.provider)}): {f.error}</li>)}
          {deferred.length > 0 && <li>Deferred — {deferred.map((f) => f.company).join(", ")}: {deferred[0].error}</li>}
          {skipped.map((f, i) => <li key={`s${i}`}>Skipped — {providerLabel(f.provider)}: {f.error}</li>)}
          {run.warnings.map((w) => <li key={w}>{w}</li>)}
        </ul>
      )}
    </section>
  );
}

const list = (v: string) => v.split(",").map((s) => s.trim()).filter(Boolean);
type Checks = Pick<DiscoveryFilters, "workplace_types" | "seniority" | "role_families" | "geographies">;

function FiltersPanel({ onSaved }: { onSaved: () => void }) {
  const data = useData();
  const { data: saved, error, loading, reload } = useAsync(() => data.getDiscoveryFilters(), [data]);
  const [form, setForm] = useState<Record<string, string> | null>(null);
  const [checks, setChecks] = useState<Checks>({ workplace_types: [], seniority: [], role_families: [], geographies: [] });
  const [status, setStatus] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);

  useEffect(() => {
    if (!saved) return;
    setForm({
      title_keywords: saved.title_keywords.join(", "), excluded_keywords: saved.excluded_keywords.join(", "),
      locations: saved.locations.join(", "), min_salary: saved.min_salary?.toString() ?? "", salary_currency: saved.salary_currency,
    });
    setChecks({ workplace_types: saved.workplace_types, seniority: saved.seniority, role_families: saved.role_families, geographies: saved.geographies });
  }, [saved]);

  function toggle<K extends keyof Checks>(key: K, value: Checks[K][number], on: boolean) {
    const current = checks[key] as string[];
    setChecks({ ...checks, [key]: on ? [...current, value] : current.filter((v) => v !== value) });
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!form) return;
    setSaveError(null);
    setStatus(null);
    const min = form.min_salary.trim();
    if (min && !/^\d+$/.test(min)) {
      setSaveError("Minimum salary must be a whole number.");
      return;
    }
    try {
      await data.saveDiscoveryFilters({
        title_keywords: list(form.title_keywords), excluded_keywords: list(form.excluded_keywords), locations: list(form.locations),
        ...checks, min_salary: min ? Number(min) : null, salary_currency: form.salary_currency.trim().toUpperCase() || "USD",
      });
      setStatus("Preferences saved. Discovered jobs were re-checked against them.");
      onSaved();
    } catch (err) {
      setSaveError((err as Error).message);
    }
  }

  const text = (k: string) => ({ value: form?.[k] ?? "", onChange: (e: { target: { value: string } }) => setForm({ ...form!, [k]: e.target.value }) });
  const group = <K extends keyof Checks>(key: K, legend: string, options: [Checks[K][number], string][]) => (
    <fieldset className="checks">
      <legend>{legend}</legend>
      {options.map(([value, label]) => (
        <label key={value} className="inline-check">
          <input type="checkbox" checked={(checks[key] as string[]).includes(value)} onChange={(e) => toggle(key, value, e.target.checked)} />{label}
        </label>
      ))}
    </fieldset>
  );

  return (
    <details className="card panel">
      <summary><h2>Search preferences</h2></summary>
      <p className="muted small">Plain rules, no AI. Titles that are close to your role families are marked Unknown rather than filtered out, and missing data (location, seniority, salary) is never guessed. Separate multiple values with commas.</p>
      {loading ? <Loading what="preferences" /> : error ? <ErrorBox message={error} onRetry={reload} /> : (
        <form className="form" onSubmit={submit} aria-label="Search preferences" noValidate>
          {saveError && <ErrorBox message={saveError} />}
          {status && <p className="notice" role="status">{status}</p>}
          {group("role_families", "Role families", Object.entries(ROLE_FAMILIES) as [Checks["role_families"][number], string][])}
          {group("geographies", "Geographies", Object.entries(GEOGRAPHIES) as [Checks["geographies"][number], string][])}
          <div className="form-grid">
            <label>Extra title keywords<input {...text("title_keywords")} placeholder="python, golang" /></label>
            <label>Excluded title keywords<input {...text("excluded_keywords")} placeholder="sales, clearance" /></label>
            <label>Other locations<input {...text("locations")} placeholder="Philadelphia" /></label>
            <label>Minimum annual salary<input inputMode="numeric" {...text("min_salary")} /></label>
            <label>Salary currency<input maxLength={3} {...text("salary_currency")} /></label>
          </div>
          {group("workplace_types", "Workplace", WORKPLACE_TYPES.map((w) => [w, w]))}
          {group("seniority", "Seniority", SENIORITY_LEVELS.map((s) => [s, s]))}
          <div className="form-actions"><button type="submit" className="btn btn-primary">Save preferences</button></div>
        </form>
      )}
    </details>
  );
}
