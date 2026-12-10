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
import type { Conversation, ConversationMessage, LearnedItem, ResumePreparation } from "../types";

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
    body: { action: "confirm" | "dismiss" | "undo"; project_id?: string; new_project?: string }) => {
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
                    projects={projects} onItem={(l, a) => void act(l, a)} onGroup={(body) => void actGroup(m.id, body)} />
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
function LearnedGroup({ items, projects, onItem, onGroup }: {
  items: LearnedItem[]; projects: { id: string; name: string }[];
  onItem: (item: LearnedItem, action: "confirm" | "dismiss" | "undo") => void;
  onGroup: (body: { action: "confirm" | "dismiss" | "undo"; project_id?: string; new_project?: string }) => void;
}) {
  const saved = items.filter((i) => i.status === "accepted");
  const pending = items.filter((i) => i.status === "pending");
  const undone = items.filter((i) => i.status === "undone");
  return (
    <>
      {saved.length > 0 && <SavedLine items={saved} onItem={onItem} onUndo={() => onGroup({ action: "undo" })} />}
      {pending.length > 0 && <PendingCard items={pending} projects={projects} onGroup={onGroup} />}
      {undone.length > 0 && saved.length === 0 && pending.length === 0 && (
        <div className="learned muted small">Removed from My Profile.</div>
      )}
    </>
  );
}

function describe(items: LearnedItem[]): string {
  const projects = items.filter((i) => i.action === "project");
  const facts = items.filter((i) => i.action !== "project");
  const parts = projects.map((p) => p.payload.new ? `new project “${p.payload.name}”` : `project “${p.payload.name}” updated`);
  if (facts.length === 1 && projects.length === 0) {
    const f = facts[0];
    parts.push(`${f.action === "correct" ? "correction" : NATURE[f.payload.nature ?? ""] ?? "fact"}: “${f.payload.text}”`);
  } else if (facts.length) parts.push(plural(facts.length, "detail"));
  const tech = [...new Set(items.flatMap((i) => [...(i.payload.fields?.technologies ?? []),
    ...((i.payload.changes?.technologies as string[] | undefined) ?? []), ...(i.payload.technologies ?? [])]))];
  if (tech.length) parts.push(tech.slice(0, 6).join(", ") + (tech.length > 6 ? ` +${tech.length - 6}` : ""));
  return parts.join(" · ");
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

function PendingCard({ items, projects, onGroup }: {
  items: LearnedItem[]; projects: { id: string; name: string }[];
  onGroup: (body: { action: "confirm" | "dismiss"; project_id?: string; new_project?: string }) => void;
}) {
  const facts = items.filter((i) => i.action !== "project");
  const needsProject = facts.some((f) => f.payload.needs_record === "projects");
  const [choice, setChoice] = useState(projects.length ? "" : NEW);
  const [name, setName] = useState("");
  const reasons = [...new Set(items.map((i) => i.reason).filter((r): r is string => !!r && !r.startsWith("Which job or project")))];
  const ready = !needsProject || (choice === NEW ? name.trim() !== "" : choice !== "");
  const save = () => onGroup(!needsProject ? { action: "confirm" }
    : choice === NEW ? { action: "confirm", new_project: name.trim() } : { action: "confirm", project_id: choice });
  return (
    <div className="learned learned-pending">
      <span>Save to My Profile? {describe(items)}</span>
      <ul className="learned-list">
        {facts.map((f) => (
          <li key={f.id}>{f.action === "correct" ? `“${f.payload.old_text}” → ` : ""}“{f.payload.text}”</li>
        ))}
      </ul>
      {reasons.map((r) => <div key={r} className="muted small">{r}</div>)}
      {needsProject && (
        <div className="learned-project">
          <label>
            <span>Project</span>
            <select value={choice} onChange={(e) => setChoice(e.target.value)}>
              {projects.length > 0 && <option value="">Choose a project…</option>}
              {projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
              <option value={NEW}>New project…</option>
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
        <button type="button" className="btn btn-small" disabled={!ready} onClick={save}>Save</button>{" "}
        <button type="button" className="btn btn-small" onClick={() => onGroup({ action: "dismiss" })}>Not now</button>
      </div>
    </div>
  );
}
