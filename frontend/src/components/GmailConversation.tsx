// One employment conversation from Gmail, with its job link, suggestions, messages and corrections (Phase 4), shared by
// Gmail settings and the submitted-application page (Phase 5). Email text is untrusted: shown as text only.
import { useState } from "react";
import { Link } from "react-router";
import { useData } from "../api/context";
import { useAsync } from "../hooks/useAsync";
import { ErrorBox, Loading } from "./ui";
import { formatDate, formatDateTime } from "../dates";
import type {
  GmailCategory, GmailConversation, GmailLink, GmailLinkTarget, GmailMessageItem, GmailState, GmailStateChoice,
  GmailTargetRef,
} from "../types";

export const CONVERSATION_STATES: Record<GmailState, string> = {
  needs_action: "Needs your action",
  reply_sent: "Reply sent — still open",
  waiting_for_employer: "Waiting for employer",
  upcoming: "Upcoming",
  informational: "Informational",
  uncertain: "Needs review",
  handled: "Handled",
  dismissed: "Dismissed",
};

export const CATEGORIES: Record<GmailCategory, string> = {
  offer: "Offer",
  interview: "Interview",
  assessment: "Assessment",
  request: "Employer request",
  rejection: "Rejection",
  confirmation: "Application confirmation",
  outreach: "Recruiter outreach",
  follow_up: "Follow-up",
  reply: "Your reply",
  uncertain: "Uncertain",
};

const OPEN_WORK: Partial<Record<GmailCategory, string>> = {
  assessment: "the assessment", request: "the request", offer: "the offer", interview: "booking the time",
};

const STATE_CHOICES: GmailStateChoice[] =
  ["needs_action", "reply_sent", "waiting_for_employer", "informational", "handled", "dismissed"];
const MANUAL_CATEGORIES = (Object.keys(CATEGORIES) as GmailCategory[]).filter((c) => c !== "reply");
const NATURAL_ACTION: Partial<Record<GmailCategory, "reply" | "task">> = {
  offer: "task", assessment: "task", request: "task", interview: "reply", outreach: "reply",
};

const TARGET_KINDS: Record<GmailLinkTarget["kind"], string> = {
  submitted_application: "Application",
  preparing_application: "Application in preparation",
  saved_job: "Saved job",
  discovered_job: "Discovered job",
};

const EVIDENCE: Record<string, string> = {
  url: "posting link", requisition: "requisition ID", employer: "employer", title: "position title",
  correspondent: "earlier conversation with this person",
};

export type Run = (work: () => Promise<unknown>) => Promise<boolean>;

export function person(who: { name: string; address: string } | null): string {
  if (!who) return "—";
  return who.name ? `${who.name} <${who.address}>` : who.address;
}

export function targetRef(t: GmailLinkTarget): GmailTargetRef {
  return t.job_id ? { job_id: t.job_id } : { discovered_job_id: t.discovered_job_id! };
}

export function targetLabel(t: GmailLinkTarget): string {
  return `${t.company} — ${t.title}`;
}

export function Target({ t }: { t: GmailLinkTarget }) {
  const label = `${TARGET_KINDS[t.kind]}: ${targetLabel(t)}${t.closed ? " (closed)" : ""}`;
  if (!t.application_id) return <span>{label}</span>;
  const to = t.kind === "preparing_application" ? `/applications/drafts/${t.application_id}` : `/applications/${t.application_id}`;
  return <Link to={to}>{label}</Link>;
}

function evidence(l: GmailLink): string {
  return l.evidence.map((e) => EVIDENCE[e] ?? e).join(" + ");
}

export function LinkPicker({ busy, onPick }: { busy: boolean; onPick: (t: GmailLinkTarget) => void }) {
  const data = useData();
  const [text, setText] = useState("");
  const [query, setQuery] = useState("");
  const found = useAsync(() => data.searchGmailLinkTargets(query), [data, query]);
  return (
    <div className="gmail-panel">
      <form className="gmail-row" onSubmit={(e) => { e.preventDefault(); setQuery(text.trim()); }}>
        <label>Find a job <input value={text} onChange={(e) => setText(e.target.value)} placeholder="Company or title" /></label>
        <button type="submit" className="btn btn-small">Search</button>
      </form>
      <p className="muted small">Your applications and saved jobs are listed; search to include discovered jobs.</p>
      {found.error && <ErrorBox message={found.error} onRetry={found.reload} />}
      {found.data && found.data.length === 0 && <p className="muted small">No matching jobs.</p>}
      {found.data && found.data.length > 0 && (
        <ul className="gmail-targets">
          {found.data.map((t) => (
            <li key={t.job_id ?? t.discovered_job_id}>
              <Target t={t} />{" "}
              <button type="button" className="btn btn-small" disabled={busy} aria-label={`Link to ${targetLabel(t)}`}
                onClick={() => onPick(t)}>Link</button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function LeadForm({ busy, onSave }: {
  busy: boolean; onSave: (lead: { company: string; title: string; posting_url: string | null }) => void;
}) {
  const [company, setCompany] = useState("");
  const [title, setTitle] = useState("");
  const [url, setUrl] = useState("");
  return (
    <form className="gmail-panel" onSubmit={(e) => {
      e.preventDefault();
      onSave({ company: company.trim(), title: title.trim(), posting_url: url.trim() || null });
    }}>
      <p className="muted small">Adds the job to Saved jobs and links this conversation. No application is created.</p>
      <div className="gmail-row">
        <label>Company <input required maxLength={200} value={company} onChange={(e) => setCompany(e.target.value)} /></label>
        <label>Position <input required maxLength={300} value={title} onChange={(e) => setTitle(e.target.value)} /></label>
        <label>Posting link (optional) <input type="url" value={url} onChange={(e) => setUrl(e.target.value)} /></label>
        <button type="submit" className="btn btn-small" disabled={busy || !company.trim() || !title.trim()}>Save job lead</button>
      </div>
    </form>
  );
}

function JobLink({ c, busy, run }: { c: GmailConversation; busy: boolean; run: Run }) {
  const data = useData();
  const [mode, setMode] = useState<"pick" | "lead" | null>(null);
  const done = (ok: boolean) => { if (ok) setMode(null); };
  return (
    <div className="gmail-link small">
      {c.link ? (
        <p>
          <strong>Linked to</strong> <Target t={c.link.target} />
          <span className="muted"> · {c.link.source === "manual" ? "by you" : `automatically, by ${evidence(c.link)}`}</span>
        </p>
      ) : c.suggestions.length > 0 ? (
        <>
          <p><strong>Possible {c.suggestions.length === 1 ? "match" : "matches"}</strong>
            <span className="muted"> — not linked: the evidence isn't conclusive</span></p>
          <ul className="gmail-targets">
            {c.suggestions.map((s) => (
              <li key={s.target.job_id ?? s.target.discovered_job_id}>
                <Target t={s.target} /> <span className="muted">({evidence(s)})</span>{" "}
                <button type="button" className="btn btn-small" disabled={busy} aria-label={`Link to ${targetLabel(s.target)}`}
                  onClick={() => void run(() => data.linkGmailConversation(c.id, targetRef(s.target)))}>Link</button>{" "}
                <button type="button" className="btn btn-small btn-ghost" disabled={busy}
                  aria-label={`Not ${targetLabel(s.target)}`}
                  onClick={() => void run(() => data.rejectGmailSuggestion(c.id, targetRef(s.target)))}>Not this one</button>
              </li>
            ))}
          </ul>
        </>
      ) : (
        <p className="muted">Not linked to a job.</p>
      )}
      <div className="gmail-row">
        <button type="button" className="btn btn-small btn-ghost" aria-expanded={mode === "pick"}
          onClick={() => setMode(mode === "pick" ? null : "pick")}>{c.link ? "Link to another job" : "Link to a job"}</button>
        {c.link && (
          <button type="button" className="btn btn-small btn-ghost" disabled={busy}
            title="This job won't be linked or suggested again for this conversation."
            onClick={() => void run(() => data.unlinkGmailConversation(c.id))}>Unlink</button>
        )}
        {!c.link && (
          <button type="button" className="btn btn-small btn-ghost" aria-expanded={mode === "lead"}
            onClick={() => setMode(mode === "lead" ? null : "lead")}>Save as job lead</button>
        )}
      </div>
      {mode === "pick" && (
        <LinkPicker busy={busy} onPick={(t) => void run(() => data.linkGmailConversation(c.id, targetRef(t))).then(done)} />
      )}
      {mode === "lead" && <LeadForm busy={busy} onSave={(lead) => void run(() => data.saveGmailLead(c.id, lead)).then(done)} />}
    </div>
  );
}

function Correction({ m, busy, save }: {
  m: GmailMessageItem; busy: boolean; save: (category: GmailCategory | null, action: "reply" | "task" | null) => void;
}) {
  const [category, setCategory] = useState<GmailCategory | "">(m.corrected ? m.category ?? "" : "");
  const [action, setAction] = useState<"reply" | "task" | "">(m.corrected ? m.action ?? "" : "");
  return (
    <div className="gmail-row small">
      <label>Category{" "}
        <select value={category} onChange={(e) => {
          const next = e.target.value as GmailCategory | "";
          setCategory(next);
          setAction(next ? NATURAL_ACTION[next] ?? "" : "");
        }}>
          <option value="">Automatic{m.automatic_category ? ` (${CATEGORIES[m.automatic_category]})` : ""}</option>
          {MANUAL_CATEGORIES.map((k) => <option key={k} value={k}>{CATEGORIES[k]}</option>)}
        </select>
      </label>
      {category && (
        <label>Asks you for{" "}
          <select value={action} onChange={(e) => setAction(e.target.value as "reply" | "task" | "")}>
            <option value="">Nothing</option>
            <option value="reply">A reply</option>
            <option value="task">A task</option>
          </select>
        </label>
      )}
      <button type="button" className="btn btn-small" disabled={busy}
        onClick={() => save(category || null, category ? action || null : null)}>Save correction</button>
    </div>
  );
}

function Messages({ id, busy, run }: { id: string; busy: boolean; run: Run }) {
  const data = useData();
  const detail = useAsync(() => data.getGmailConversation(id), [data, id]);
  if (detail.error) return <ErrorBox message={detail.error} onRetry={detail.reload} />;
  if (!detail.data) return <Loading what="messages" />;
  return (
    <ul className="gmail-messages gmail-thread">
      {detail.data.messages.map((m) => (
        <li key={m.id}>
          <div className="gmail-message-head small">
            <span>{m.direction === "incoming" ? "Received" : "Sent"} {formatDateTime(m.internal_date)}</span>
            {m.category && <span className="badge">{CATEGORIES[m.category]}{m.corrected && " (corrected)"}</span>}
            {m.in_spam && <span className="badge badge-spam">From Spam — may be unsafe</span>}
            <a className="card-link" href={m.gmail_url} target="_blank" rel="noreferrer">Open in Gmail</a>
          </div>
          {m.unreadable ? <p className="muted small">This message can't be decrypted.</p> : (
            <>
              <div className="muted small">{m.direction === "incoming" ? "From " : "To "}{person(m.counterpart)}</div>
              {m.excerpt && <p className="small gmail-excerpt">{m.excerpt}</p>}
            </>
          )}
          {m.direction === "incoming" && (
            <Correction m={m} busy={busy} save={(category, action) =>
              void run(() => data.correctGmailMessage(m.id, category, action)).then((ok) => ok && detail.reload())} />
          )}
        </li>
      ))}
    </ul>
  );
}

export function Conversation({ c, busy, run }: { c: GmailConversation; busy: boolean; run: Run }) {
  const data = useData();
  const [open, setOpen] = useState(false);
  const state = c.state ?? "uncertain";
  const name = c.subject || "conversation";
  const decide = (action: "handled" | "dismiss" | "reopen") => void run(() => data.decideGmailConversation(c.id, action));
  return (
    <li id={`conversation-${c.id}`}>
      <div className="gmail-message-head">
        <span className={`badge badge-gmail-${state}`}>{CONVERSATION_STATES[state]}</span>
        {c.category && <span className="badge">{c.completed ? "Assessment completed" : CATEGORIES[c.category]}</span>}
        {c.hidden && <span className="badge">Hidden from the Dashboard</span>}
        <span className="muted small">
          {formatDateTime(c.last_message_at)} · {c.message_count} {c.message_count === 1 ? "message" : "messages"}
        </span>
        {c.in_spam && <span className="badge badge-spam" title="Gmail put this in Spam">From Spam — may be unsafe</span>}
        <a className="card-link" href={c.gmail_url} target="_blank" rel="noreferrer">Open in Gmail</a>
      </div>
      {c.unreadable ? (
        <p className="muted">This conversation can't be decrypted (the encryption key changed).</p>
      ) : (
        <>
          <strong>{c.subject || "(no subject)"}</strong>
          <div className="muted small">
            {c.last_direction === "outgoing" ? "Your latest message, to " : "From "}{person(c.counterpart)}
          </div>
          {c.excerpt && <p className="small gmail-excerpt">{c.excerpt}</p>}
        </>
      )}
      {c.deadline_on && (
        <p className="small">
          <strong>Deadline: {formatDate(c.deadline_on)}</strong>
          {c.deadline_relative && " (computed from the message date)"}
          {c.deadline_text && <span className="muted"> — as written: “{c.deadline_text}”</span>}
        </p>
      )}
      {!c.deadline_on && c.deadline_text && <p className="small">Deadline as written: “{c.deadline_text}”</p>}
      {(c.interview_at || c.interview_on) && (
        <p className="small">
          <strong>Interview: {c.interview_at ? formatDateTime(c.interview_at) : `${formatDate(c.interview_on)} (time not stated)`}</strong>
          {c.interview_text && <span className="muted"> — {c.interview_text}</span>}
        </p>
      )}
      {c.repeated && <p className="small muted">A newer reminder asks for the same task; the Dashboard shows that one.</p>}
      {c.resolved && <p className="small muted">Completed: the employer's confirmation came in another conversation.</p>}
      {state === "reply_sent" && (
        <p className="small muted">
          You replied, but {OPEN_WORK[c.category ?? "request"] ?? "the request"} isn't done by replying. Mark it handled
          when it is.
        </p>
      )}
      {state === "uncertain" && (
        <p className="small muted">CareerOps couldn't tell what this is. Check it in Gmail, then mark it handled or dismiss it.</p>
      )}
      {c.in_spam && <p className="small warn-text">Don't open links or attachments unless you trust the sender.</p>}
      <JobLink c={c} busy={busy} run={run} />
      <div className="chatgpt-actions">
        {c.decision ? (
          <button type="button" className="btn btn-small" disabled={busy} aria-label={`Reopen: ${name}`}
            onClick={() => decide("reopen")}>Reopen</button>
        ) : (
          <>
            <button type="button" className="btn btn-small" disabled={busy} aria-label={`Mark handled: ${name}`}
              onClick={() => decide("handled")}>Mark handled</button>
            <button type="button" className="btn btn-small btn-ghost" disabled={busy} aria-label={`Dismiss: ${name}`}
              onClick={() => decide("dismiss")}>Dismiss</button>
          </>
        )}
        {c.hidden && (
          <button type="button" className="btn btn-small" disabled={busy} aria-label={`Show on the Dashboard: ${name}`}
            onClick={() => void run(() => data.unhideGmailConversation(c.id))}>Show on the Dashboard</button>
        )}
        <label className="small">Correct the state{" "}
          <select aria-label={`Correct the state: ${name}`} value="" disabled={busy} onChange={(e) => {
            const next = e.target.value as GmailStateChoice;
            if (next) void run(() => data.setGmailConversationState(c.id, next));
          }}>
            <option value="">Choose…</option>
            {STATE_CHOICES.map((k) => <option key={k} value={k}>{CONVERSATION_STATES[k]}</option>)}
          </select>
        </label>
      </div>
      <details onToggle={(e) => setOpen(e.currentTarget.open)}>
        <summary className="small">Messages ({c.message_count}) and corrections</summary>
        {open && <Messages id={c.id} busy={busy} run={run} />}
      </details>
    </li>
  );
}
