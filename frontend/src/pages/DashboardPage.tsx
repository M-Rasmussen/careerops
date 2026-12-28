import { useState, type ReactNode } from "react";
import { Link } from "react-router";
import { useData } from "../api/context";
import { fetchAll } from "../api/fetchAll";
import { useAsync } from "../hooks/useAsync";
import { ErrorBox, Loading } from "../components/ui";
import { Conversation, type Run } from "../components/GmailConversation";
import { formatDate, formatDateTime, today } from "../dates";
import type { Application, DiscoveredJobQuery, GmailConversation, GmailLinkTarget, GmailState, ResumePreparation } from "../types";
import { daysSince, requiredAction, sections, type Section } from "./dashboardSections";

const ACTIVE = new Set(["applied", "interviewing", "offer"]);
/** The Discover jobs default view: new, matching or undecided by your preferences, technical occupations. */
const NEW_OPPORTUNITIES: DiscoveredJobQuery = { review_status: "new", filter_result: ["match", "unknown"], occupations: "relevant", hide_duplicates: true };

/** "Today", "Tomorrow", "In N days" or "N days overdue" for a YYYY-MM-DD date. */
function dueIn(iso: string, now: string): string {
  const days = Math.round((Date.parse(iso) - Date.parse(now)) / 86_400_000);
  if (days < 0) return days === -1 ? "1 day overdue" : `${-days} days overdue`;
  return days === 0 ? "Today" : days === 1 ? "Tomorrow" : `In ${days} days`;
}

/** Employer email and applications first (from the Gmail rules, your links and corrections), then the job search. Reads
 * existing endpoints only: nothing here sends email, calls a model or changes an application. */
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
  const mail = useAsync(() => Promise.all([optional(data.getGmailStatus()),
    // shortcut: the API's maximum of 200, most urgent first; page through if a mailbox ever holds more open conversations.
    optional(data.listGmailConversations(MAIL_STATES, { limit: 200 }))]), [data]);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const run: Run = async (work) => {
    setBusy(true);
    setActionError(null);
    try {
      await work();
      mail.reload();
      return true;
    } catch (e) {
      setActionError((e as Error).message);
      return false;
    } finally {
      setBusy(false);
    }
  };

  const head = (
    <div className="page-head">
      <div>
        <h1>Dashboard</h1>
        <p className="page-sub">Your applications and employer email first, then the job search.</p>
      </div>
    </div>
  );

  if (loading) return <>{head}<Loading what="dashboard" /></>;
  if (error || !result) return <>{head}<ErrorBox message={error ?? "No data"} onRetry={reload} /></>;

  const [jobs, apps, drafts, preps, discovery, pending] = result;
  const [gmail, conversations] = mail.data ?? [null, null];
  const now = today();
  const nowMs = Date.now();
  const mailBy = sections(conversations ?? [], nowMs);
  const started = new Set([...apps, ...drafts].map((a) => a.job_id));
  const notStarted = jobs.filter((j) => !started.has(j.id)).length;
  const prepOf = new Map((preps ?? []).map((p) => [p.application_id, p]));
  const draftsWhere = (test: (p: ResumePreparation) => boolean) => drafts.filter((d) => { const p = prepOf.get(d.id); return p && test(p); });
  const consulting = draftsWhere((p) => p.status === "ready_to_generate");
  const ready = draftsWhere((p) => p.status === "ready" && !(p.requests?.length));
  const changes = draftsWhere((p) => (p.requests?.length ?? 0) > 0 && p.status !== "queued" && p.status !== "preparing");
  const waiting = pending?.groups.reduce((n, g) => n + g.learned.filter((l) => l.status === "pending").length, 0) ?? 0;
  const followUps = apps.filter((a) => a.follow_up_date && ACTIVE.has(a.status));
  const active = apps.filter((a) => ACTIVE.has(a.status)).length;
  const workspace = (a: Application, tab?: string) => `/applications/drafts/${a.id}${tab ? `?tab=${tab}` : ""}#workspace`;
  const nothing = !discovery?.matching && !notStarted && !consulting.length && !ready.length && !changes.length && !waiting;
  const mailItem = (c: GmailConversation, label?: string) => (
    <MailItem key={c.id} c={c} now={nowMs} busy={busy} run={run} label={label} />
  );
  // Section 2 mixes the email's dated items with the follow-up dates you set, soonest first.
  const dated: { date: string; key: string; node: ReactNode }[] = [
    ...mailBy.upcoming.map((c) => ({ date: c.interview_at ?? c.interview_on ?? c.deadline_on ?? "", key: c.id, node: mailItem(c) })),
    ...followUps.map((a) => ({ date: a.follow_up_date!, key: `f-${a.id}`, node: <FollowUp key={`f-${a.id}`} app={a} now={now} /> })),
  ].sort((a, b) => a.date.localeCompare(b.date));
  const connected = gmail?.state === "connected" && gmail.sync.enabled;

  return (
    <>
      {head}
      {actionError && <ErrorBox message={actionError} />}
      {!connected && (
        <p className="notice">Employer email isn't shown here: {gmail?.state === "connected" ? "the Gmail import hasn't been started" : "Gmail isn't connected"}.
          {" "}<Link to="/settings/gmail">Gmail settings</Link></p>
      )}
      {mail.data && conversations && (
        <p className="muted small">Sorted by fixed rules from your email (and your corrections). Open the email to confirm before acting.</p>
      )}

      <DashSection id="attention" title="Needs your attention" count={mailBy.attention.length}
        empty={connected ? "Nothing in your email needs your action." : null}>
        {mailBy.attention.map((c) => mailItem(c))}
      </DashSection>

      <DashSection id="upcoming" title="Upcoming interviews and follow-ups" count={dated.length}
        empty={apps.length ? "No interviews, deadlines or follow-ups coming up. Set a follow-up date on an application's page." : "No upcoming interviews or follow-ups."}>
        {dated.map((d) => d.node)}
      </DashSection>

      <DashSection id="waiting" title="Waiting for employer" count={mailBy.waiting.length}>
        {mailBy.waiting.map((c) => mailItem(c))}
      </DashSection>

      <DashSection id="outreach" title="Recruiter outreach" count={mailBy.outreach.length}
        note="Not tied to an application yet. Review to link it to a job, save it as a job lead, mark it handled or dismiss it.">
        {mailBy.outreach.map((c) => mailItem(c, "Recruiter outreach"))}
      </DashSection>

      <DashSection id="activity" title="Recent application activity" count={mailBy.activity.length}
        note={`The last ${30} days: confirmations, responses and decisions from employers.`}>
        {mailBy.activity.map((c) => mailItem(c))}
      </DashSection>

      <DashSection id="review" title="To review" count={mailBy.review.length}
        note="CareerOps couldn't tell what these are. Check each one, then correct it, mark it handled or dismiss it.">
        {mailBy.review.map((c) => mailItem(c, "Unclassified: check this email"))}
      </DashSection>

      <section className="card" aria-labelledby="search-h">
        <div className="section-head">
          <h2 id="search-h">Job search and preparation</h2>
          <span className="actions">
            <Link className="btn btn-small" to="/jobs?add=1">Add job</Link>
            <Link className="btn btn-small btn-primary" to="/discovery">Discover jobs</Link>
          </span>
        </div>
        <ul className="stat-strip" aria-label="Totals">
          <li><Link to="/jobs"><strong>{jobs.length}</strong> saved jobs</Link></li>
          <li><Link to="/applications"><strong>{drafts.length}</strong> preparing</Link></li>
          <li><Link to="/applications?view=submitted"><strong>{apps.length}</strong> submitted</Link> <span className="muted">({active} active)</span></li>
        </ul>
        {nothing ? (
          <p className="muted">You're up to date. <Link to="/discovery">Discover jobs</Link> or <Link to="/jobs?add=1">add a job</Link> to keep going.</p>
        ) : (
          <ul className="action-list">
            {consulting.length > 0 && (
              <ActionItem tone="attention" count={consulting.length} label={consulting.length === 1 ? "résumé waiting for your input" : "résumés waiting for your input"}
                items={consulting.map((d) => ({ key: d.id, text: `${d.job.company} — ${d.job.title}`, to: workspace(d, "assistant"),
                  meta: "Ready to generate" }))} />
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
    </>
  );
}

const MAIL_STATES: GmailState[] = ["needs_action", "reply_sent", "upcoming", "waiting_for_employer", "informational", "uncertain"];
const SHOWN = 5;

/** A Dashboard section: hidden when empty unless it has an `empty` message; long lists show the first few. */
function DashSection({ id, title, count, note, empty, children }: {
  id: Section; title: string; count: number; note?: string; empty?: string | null; children: ReactNode[];
}) {
  const [all, setAll] = useState(false);
  if (count === 0 && !empty) return null;
  return (
    <section className="card" aria-labelledby={`dash-${id}`}>
      <div className="section-head">
        <h2 id={`dash-${id}`}>{title}</h2>
        {count > 0 && <span className="tab-count" aria-label={`${count} items`}>{count}</span>}
      </div>
      {count === 0 ? <p className="muted small">{empty}</p> : (
        <>
          {note && <p className="muted small">{note}</p>}
          <ul className="dash-items">{all ? children : children.slice(0, SHOWN)}</ul>
          {count > SHOWN && (
            <button type="button" className="btn btn-small btn-ghost" aria-expanded={all} onClick={() => setAll(!all)}>
              {all ? "Show fewer" : `Show all ${count}`}</button>
          )}
        </>
      )}
    </section>
  );
}

function sender(who: GmailConversation["counterpart"]): string {
  if (!who) return "unknown sender";
  return who.name || who.address.split("@")[1] || who.address;
}

function clip(text: string, max = 180): string {
  return text.length > max ? `${text.slice(0, max).trimEnd()}…` : text;
}

function ApplicationLink({ t }: { t: GmailLinkTarget | undefined }) {
  if (!t?.application_id && t?.kind !== "saved_job") return null;
  if (t.kind === "submitted_application") return <Link to={`/applications/${t.application_id}`}>Open application</Link>;
  if (t.kind === "preparing_application") return <Link to={`/applications/drafts/${t.application_id}#workspace`}>Open application workspace</Link>;
  return <Link to="/jobs">Saved job lead</Link>;
}

/** When: the interview or the stated deadline (computed ones labelled), else how long you've waited, else when it came. */
function When({ c, now }: { c: GmailConversation; now: number }) {
  const day = today();
  if (c.interview_at) return <span className="due">Interview {formatDateTime(c.interview_at)}</span>;
  if (c.interview_on) return <span className="due">Interview {formatDate(c.interview_on)} (time not stated)</span>;
  if (c.deadline_on) {
    const past = c.deadline_on < day;
    return <span className={past ? "due warn-text" : "due"}>{past ? "Deadline passed" : "Due"} {formatDate(c.deadline_on)}
      <span className="muted small">{c.deadline_relative ? " (computed from the message date)" : " (as stated)"}</span></span>;
  }
  if (c.state === "waiting_for_employer" && c.replied_at) {
    const days = daysSince(c.replied_at, now);
    return <span className="due">Waiting {days === 0 ? "since today" : days === 1 ? "1 day" : `${days} days`}</span>;
  }
  return <span className="muted small">{c.last_direction === "outgoing" ? "Your last message" : "Received"} {formatDate(c.last_message_at)}</span>;
}

function MailItem({ c, now, busy, run, label }: { c: GmailConversation; now: number; busy: boolean; run: Run; label?: string }) {
  const [open, setOpen] = useState(false);
  const t = c.link?.target;
  return (
    <li className="dash-item">
      <div className="dash-item-head">
        <span>{t ? <><strong>{t.company}</strong> — {t.title}</> : <strong>From {sender(c.counterpart)}</strong>}</span>
        <When c={c} now={now} />
      </div>
      <div className="dash-action">
        <strong>{label ?? requiredAction(c)}</strong>
        {!t && c.category !== "outreach" && c.state !== "uncertain" && <span className="muted small"> · not linked to an application</span>}
      </div>
      {c.unreadable ? <p className="muted small">This conversation can't be decrypted.</p> : (
        <>
          {c.subject && <div className="small">{c.subject}</div>}
          {c.excerpt && <p className="small gmail-excerpt">{clip(c.excerpt)}</p>}
          {c.deadline_text && <p className="small muted">Deadline as written: “{c.deadline_text}”</p>}
        </>
      )}
      {c.in_spam && <p className="small warn-text">From Spam — may be unsafe. Don't open links unless you trust the sender.</p>}
      <div className="gmail-row small">
        <ApplicationLink t={t} />
        <a href={c.gmail_url} target="_blank" rel="noreferrer">Open in Gmail</a>
        <button type="button" className="btn btn-small btn-ghost" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? "Close" : "Review"}<span className="sr-only"> {c.subject || "conversation"}</span></button>
      </div>
      {open && <ul className="gmail-messages"><Conversation c={c} busy={busy} run={run} /></ul>}
    </li>
  );
}

function FollowUp({ app, now }: { app: Application; now: string }) {
  const overdue = app.follow_up_date! < now;
  return (
    <li className="dash-item">
      <div className="dash-item-head">
        <span><strong>{app.job.company}</strong> — {app.job.title}</span>
        <span className={overdue ? "due warn-text" : "due"}>{dueIn(app.follow_up_date!, now)}</span>
      </div>
      <div className="dash-action"><strong>{overdue ? "Follow-up overdue" : "Follow up"}</strong>
        <span className="muted small"> · the date you set: {formatDate(app.follow_up_date)}</span></div>
      <div className="gmail-row small"><Link to={`/applications/${app.id}`}>Open application</Link></div>
    </li>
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
