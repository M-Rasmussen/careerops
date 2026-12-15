// The career assistant (Stages 2-4): a conversation about this application, saved on the server. Each reply is one
// model call with the job posting, the original resume, My Profile and the current résumé. Facts the applicant states
// are checked on the server and saved to My Profile (shown under the message, with Undo) or wait for confirmation;
// change requests revise the résumé in the background. Polls while résumé work is queued or running.
import { Fragment, useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { dayLabel, formatDateTime, formatTime, localDay } from "../dates";
import { Link } from "react-router";
import { useData } from "../api/context";
import { useAsync } from "../hooks/useAsync";
import { startPreparation } from "./resumePreparation";
import type { Conversation, ConversationMessage, GroupBody, LearnedItem, ResumePreparation } from "../types";

const POLL_MS = 4000;

export function ApplicationAssistant({ applicationId, onPreparation }: {
  applicationId: string; onPreparation?: (p: ResumePreparation) => void;
}) {
  const data = useData();
  const generation = useAsync(() => data.getGenerationStatus(), [data]);
  const loaded = useAsync(() => data.getConversation(applicationId), [data, applicationId]);
  const [messages, setMessages] = useState<ConversationMessage[]>([]);
  const [learned, setLearned] = useState<LearnedItem[]>([]);
  const [preparation, setPreparation] = useState<ResumePreparation | null>(null);
  const [projects, setProjects] = useState<{ id: string; name: string }[]>([]);
  const [jobs, setJobs] = useState<{ id: string; name: string }[]>([]);
  const [text, setText] = useState("");
  const [model, setModel] = useState("");
  const [waiting, setWaiting] = useState<string | null>(null); // the message being answered
  const [error, setError] = useState<{ message: string; retry: boolean } | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const log = useRef<HTMLDivElement>(null);

  const show = (c: Conversation) => {
    setMessages(c.messages);
    setLearned(c.learned);
    setPreparation(c.preparation);
    setProjects(c.projects ?? []);
    setJobs(c.jobs ?? []);
    onPreparation?.(c.preparation);
  };
  useEffect(() => { if (loaded.data) show(loaded.data); }, [loaded.data]); // eslint-disable-line react-hooks/exhaustive-deps
  const busy = preparation?.status === "queued" || preparation?.status === "preparing";
  useEffect(() => {
    if (!busy || waiting !== null) return;
    const t = window.setInterval(() => { data.getConversation(applicationId).then(show).catch(() => undefined); }, POLL_MS);
    return () => window.clearInterval(t);
  }, [busy, waiting, applicationId, data]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { log.current?.scrollTo?.({ top: log.current.scrollHeight }); }, [messages, waiting]);

  const status = generation.data;
  const available = status?.models.filter((m) => m.available) ?? [];
  // A configured assistant model (consultation and conversation) is the one used; otherwise the applicant picks.
  const fixed = status?.assistant_model ? available.find((m) => m.id === status.assistant_model) ?? null : null;
  const chosen = fixed ?? available.find((m) => m.id === (model || status?.default_model)) ?? available[0] ?? null;
  const multiDay = new Set(messages.map((m) => localDay(m.created_at))).size > 1; // date separators only when needed
  const unanswered = messages.length > 0 && messages[messages.length - 1].role === "user";

  const ask = async (content: string | null) => {
    if (!chosen || waiting !== null) return;
    if (!chosen.local && !confirmed) {
      if (!window.confirm(`Chat with ${chosen.model}? Each reply sends this job posting, your original resume, My Profile ` +
        `(no contact details) and the conversation to OpenRouter, and may cost money.\n\n${status?.privacy.disclosure ?? ""}`)) return;
      setConfirmed(true);
    }
    setError(null);
    setWaiting(content ?? "");
    if (content !== null) setText("");
    try {
      show(await data.sendConversationMessage(applicationId, chosen.id, content));
    } catch (e) {
      // The server keeps a message whose reply failed; reload to show it, or give the text back if it wasn't saved.
      const now = await data.getConversation(applicationId).then((c) => c.messages).catch(() => messages);
      setMessages(now);
      const saved = now.length > 0 && now[now.length - 1].role === "user";
      if (!saved && content !== null) setText(content);
      setError({ message: (e as Error).message, retry: saved });
    } finally {
      setWaiting(null);
    }
  };

  const act = async (item: LearnedItem, action: "confirm" | "dismiss" | "undo") => {
    setError(null);
    try {
      show(await data.updateLearned(applicationId, item.id, action));
    } catch (e) {
      setError({ message: (e as Error).message, retry: false });
    }
  };

  const actGroup = async (messageId: string,
    body: GroupBody) => {
    setError(null);
    try {
      show(await data.updateLearnedGroup(applicationId, messageId, body));
    } catch (e) {
      setError({ message: (e as Error).message, retry: false });
    }
  };

  const writeNow = async () => {
    setError(null);
    try {
      const p = await startPreparation(data, status, applicationId, "generate");
      if (!p) return;
      setPreparation(p);
      onPreparation?.(p);
    } catch (e) {
      setError({ message: (e as Error).message, retry: false });
    }
  };

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (text.trim()) void ask(text.trim());
  };
  const onKey = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey) submit(e);
  };

  let body;
  if (data.mode === "demo") {
    body = <p className="notice">The demo doesn't include the assistant; no AI provider is contacted.</p>;
  } else if (loaded.error) {
    body = <p className="error" role="alert">Couldn't load the conversation: {loaded.error}</p>;
  } else if (generation.error) {
    body = <p className="notice notice-warn">Couldn't check whether an AI model is set up: {generation.error}</p>;
  } else if (!status || loaded.loading) {
    body = <p className="muted">Loading…</p>;
  } else if (available.length === 0) {
    body = (
      <p className="notice" role="note">
        The assistant needs a generation model configured on the server (<code>GENERATION_MODELS</code>). Nothing is
        sent to any AI provider until then.
      </p>
    );
  } else {
    body = (
      <>
        <div className="chat-log" ref={log} aria-live="polite">
          {messages.length === 0 && waiting === null && (
            <p className="muted">
              Ask about this job: what the employer values, how your experience fits, what to emphasize in your resume,
              or tell it about experience it should know.
            </p>
          )}
          {messages.map((m, i) => (
            <Fragment key={m.id}>
              {multiDay && (i === 0 || localDay(m.created_at) !== localDay(messages[i - 1].created_at)) && (
                <p className="chat-day" role="separator">{dayLabel(m.created_at)}</p>
              )}
              <div className={`chat-message chat-${m.role}`}>
                <span className="chat-author">
                  {m.role === "user" ? "You" : "Assistant"}{" "}
                  <time dateTime={m.created_at} title={formatDateTime(m.created_at)}>· {formatTime(m.created_at)}</time>
                </span>
                <div className="chat-text">{m.content}</div>
                {learned.some((l) => l.message_id === m.id && l.status !== "dismissed") && (
                  <LearnedGroup items={learned.filter((l) => l.message_id === m.id && l.status !== "dismissed")}
                    projects={projects} jobs={jobs} onItem={(l, a) => void act(l, a)} onGroup={(body) => void actGroup(m.id, body)} />
                )}
              </div>
            </Fragment>
          ))}
          {waiting !== null && (
            <>
              {waiting && (
                <div className="chat-message chat-user">
                  <span className="chat-author">You</span>
                  <div className="chat-text">{waiting}</div>
                </div>
              )}
              <p className="muted chat-thinking" role="status">The assistant is thinking…</p>
            </>
          )}
        </div>
        {preparation?.status === "needs_attention" && (
          <p className="notice notice-warn" role="note">
            Consulting: answer the questions above (in one message or several). Nothing is written until you're ready, or{" "}
            <button type="button" className="btn btn-small" onClick={() => void writeNow()}>Skip and generate résumé</button>
          </p>
        )}
        {preparation?.status === "ready_to_generate" && (
          <p className="notice" role="note">
            Ready to generate: the assistant has what it needs.{" "}
            <button type="button" className="btn btn-small btn-primary" onClick={() => void writeNow()}>Generate résumé</button>
          </p>
        )}
        {busy && (
          <p className="muted small" role="status">
            {preparation?.task === "revise" ? "Revising your résumé…" : preparation?.task === "prepare"
              ? "Reviewing the job and your experience…" : "Generating your résumé…"} You can keep chatting or leave this
            page; it continues in the background.
          </p>
        )}
        {error && (
          <div className="error" role="alert">
            <span>{error.message}</span>{" "}
            {error.retry && <button type="button" className="btn btn-small" onClick={() => void ask(null)}>Try again</button>}
          </div>
        )}
        {!error && unanswered && waiting === null && (
          <p className="notice" role="note">
            Your last message has no reply yet.{" "}
            <button type="button" className="btn btn-small" onClick={() => void ask(null)}>Get a reply</button>
          </p>
        )}
        <form className="chat-form" onSubmit={submit}>
          <label className="chat-input">
            <span>Message</span>
            <textarea value={text} rows={3} maxLength={20000} onChange={(e) => setText(e.target.value)} onKeyDown={onKey}
              placeholder="Ask the assistant… (Enter to send, Shift+Enter for a new line)" />
          </label>
          <div className="chat-actions">
            {available.length > 1 && !fixed && (
              <label>
                <span>Model</span>
                <select value={chosen?.id ?? ""} onChange={(e) => setModel(e.target.value)}>
                  {available.map((m) => <option key={m.id} value={m.id}>{m.model} ({m.local ? "local" : "cloud, paid"})</option>)}
                </select>
              </label>
            )}
            <button type="submit" className="btn btn-primary" disabled={waiting !== null || !text.trim()}>
              {waiting !== null ? "Waiting…" : "Send"}
            </button>
          </div>
        </form>
        <p className="muted small">
          {chosen?.local ? `Replies come from ${chosen.model}, running locally.` :
            `Replies come from ${chosen?.model} through OpenRouter.`}{" "}
          The assistant sees this job, your original resume and <Link to="/profile">My Profile</Link> (no contact
          details). Experience you describe is saved to My Profile for every application (shown under your message,
          with Undo); corrections and anything unclear wait for you to confirm.
        </p>
      </>
    );
  }

  return (
    <section className="card assistant" aria-labelledby="assistant-h">
      <h2 id="assistant-h">Career assistant</h2>
      {body}
    </section>
  );
}

const NATURE: Record<string, string> = {
  experience: "experience", project: "project", familiarity: "familiarity", learning: "currently learning",
};
const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

/** Everything learned from one message: one compact line for what was saved (Details, Undo), and one card for what
 * waits for the applicant (a project chosen once for the whole message, Save / Not now). */
type Ref = { id: string; name: string };

function LearnedGroup({ items, projects, jobs, onItem, onGroup }: {
  items: LearnedItem[]; projects: Ref[]; jobs: Ref[];
  onItem: (item: LearnedItem, action: "confirm" | "dismiss" | "undo") => void;
  onGroup: (body: GroupBody) => void;
}) {
  const saved = items.filter((i) => i.status === "accepted");
  const local = items.filter((i) => i.status === "dismissed" && i.payload.application_only);
  const pending = items.filter((i) => i.status === "pending");
  const undone = items.filter((i) => i.status === "undone");
  return (
    <>
      {saved.length > 0 && <SavedLine items={saved} onItem={onItem} onUndo={() => onGroup({ action: "undo" })} />}
      {local.length > 0 && (
        <div className="learned muted small">
          ✓ Used for this résumé only (not saved to My Profile): {describe(local)}{" "}
          <button type="button" className="btn btn-ghost btn-small" onClick={() => onGroup({ action: "undo" })}>
            Stop using<span className="sr-only"> these details</span>
          </button>
        </div>
      )}
      {pending.length > 0 && <PendingCard items={pending} projects={projects} jobs={jobs} onGroup={onGroup} />}
      {undone.length > 0 && saved.length === 0 && pending.length === 0 && (
        <div className="learned muted small">Removed from My Profile.</div>
      )}
    </>
  );
}

const techOf = (i: LearnedItem) => [...(i.payload.fields?.technologies ?? []),
  ...((i.payload.changes?.technologies as string[] | undefined) ?? []), ...(i.payload.technologies ?? [])];
const techList = (t: string[]) => t.slice(0, 6).join(", ") + (t.length > 6 ? ` +${t.length - 6}` : "");

/** One part per place it's saved (a job's client group, a project, general knowledge), so details of different jobs
 * and projects never read as one record's. */
function describe(items: LearnedItem[]): string {
  const places = new Map<string, LearnedItem[]>();
  for (const i of items) {
    const at = i.action === "project" ? i.payload.name ?? "a project" : i.payload.where ?? "";
    places.set(at, [...(places.get(at) ?? []), i]);
  }
  return [...places].map(([at, group]) => {
    const project = group.find((i) => i.action === "project");
    const facts = group.filter((i) => i.action !== "project");
    const parts: string[] = [];
    if (project) parts.push(project.payload.new ? "new project" : "updated");
    if (facts.length === 1) {
      const f = facts[0];
      const what = f.payload.retract ? "removed" : f.action === "correct" ? "correction" : NATURE[f.payload.nature ?? ""] ?? "fact";
      parts.push(`${what}: “${f.payload.text}”`);
    } else if (facts.length) parts.push(plural(facts.length, "detail"));
    const tech = [...new Set(group.flatMap(techOf))];
    if (tech.length) parts.push(techList(tech));
    const head = at || (facts.some((f) => f.payload.needs_record) ? "not yet assigned" : "general knowledge");
    return `${head}: ${parts.join(", ")}`;
  }).join(" · ");
}

function SavedLine({ items, onItem, onUndo }: {
  items: LearnedItem[]; onItem: (item: LearnedItem, action: "undo") => void; onUndo: () => void;
}) {
  const [open, setOpen] = useState(false);
  const facts = items.filter((i) => i.action !== "project");
  const expandable = facts.length > 1 || (facts.length === 1 && items.length > 1);
  return (
    <div className="learned muted small">
      ✓ Saved to My Profile: {describe(items)}{" "}
      {expandable && (
        <button type="button" className="btn btn-ghost btn-small" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? "Hide" : "Details"}
        </button>
      )}
      <button type="button" className="btn btn-ghost btn-small" onClick={onUndo}>Undo</button>
      {open && (
        <ul className="learned-list">
          {facts.map((f) => (
            <li key={f.id}>
              “{f.payload.text}”{" "}
              <button type="button" className="btn btn-ghost btn-small" onClick={() => onItem(f, "undo")}>
                Undo<span className="sr-only"> this detail</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

const NEW = "__new__";

/** Waiting details of one message. Any that has no job or project yet gets one inline choice (My Profile's jobs and
 * projects, or a new project), so Save always works. */
export function PendingCard({ items, projects, jobs, onGroup }: {
  items: LearnedItem[]; projects: Ref[]; jobs: Ref[];
  onGroup: (body: GroupBody) => void;
}) {
  const facts = items.filter((i) => i.action !== "project");
  const unassigned = facts.filter((f) => f.payload.needs_record);
  const places = new Set(facts.map((f) => f.payload.where ?? "")).size; // show each line's place only when they differ
  const [choice, setChoice] = useState("");
  const [name, setName] = useState("");
  const reasons = [...new Set(items.map((i) => i.reason).filter((r): r is string => !!r && !r.startsWith("Which job or project")))];
  const ready = !unassigned.length || (choice === NEW ? name.trim() !== "" : choice !== "");
  const save = (scope: "profile" | "application") => onGroup({ action: "confirm", scope, ...(!unassigned.length ? {}
    : choice === NEW ? { new_project: name.trim() }
    : choice.startsWith("job:") ? { experience_id: choice.slice(4) } : { project_id: choice.slice(8) }) });
  // Only for this résumé changes nothing in My Profile, so a new project or a correction can't be kept that way.
  const localOk = ready && choice !== NEW && items.every((i) => i.action === "add");
  return (
    <div className="learned learned-pending">
      <span>Save to My Profile? {describe(items)}</span>
      <ul className="learned-list">
        {facts.map((f) => (
          <li key={f.id}>
            {f.action === "correct" ? `“${f.payload.old_text}” → ` : ""}
            {f.payload.retract ? "removed" : `“${f.payload.text}”`}
            {f.payload.where && places > 1 && <span className="muted"> ({f.payload.where})</span>}
          </li>
        ))}
      </ul>
      {reasons.map((r) => <div key={r} className="muted small">{r}</div>)}
      {unassigned.length > 0 && (
        <div className="learned-project">
          <label>
            <span>{unassigned.length === facts.length ? "Where does this belong?" : `Where do the ${plural(unassigned.length, "unassigned detail")} belong?`}</span>
            <select value={choice} onChange={(e) => setChoice(e.target.value)}>
              <option value="">Choose a job or project…</option>
              {jobs.length > 0 && (
                <optgroup label="Jobs">
                  {jobs.map((j) => <option key={j.id} value={`job:${j.id}`}>{j.name}</option>)}
                </optgroup>
              )}
              <optgroup label="Projects">
                {projects.map((p) => <option key={p.id} value={`project:${p.id}`}>{p.name}</option>)}
                <option value={NEW}>New project…</option>
              </optgroup>
            </select>
          </label>
          {choice === NEW && (
            <label>
              <span>New project name</span>
              <input value={name} maxLength={200} onChange={(e) => setName(e.target.value)} />
            </label>
          )}
        </div>
      )}
      <div>
        <button type="button" className="btn btn-small" disabled={!ready} onClick={() => save("profile")}>Save</button>{" "}
        <button type="button" className="btn btn-small" disabled={!localOk} onClick={() => save("application")}
          title="True, but don't save it to My Profile: only this application's résumés use it">
          Only for this résumé
        </button>{" "}
        <button type="button" className="btn btn-small" onClick={() => onGroup({ action: "dismiss" })}>Not now</button>
      </div>
    </div>
  );
}
