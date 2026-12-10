// The career assistant on the Preparation page (Stage 2): a conversation about this application, saved on the server.
// Each reply is one model call with the job posting, the original resume and My Profile; nothing changes My Profile.
import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { Link } from "react-router";
import { useData } from "../api/context";
import { useAsync } from "../hooks/useAsync";
import type { ConversationMessage } from "../types";

export function ApplicationAssistant({ applicationId }: { applicationId: string }) {
  const data = useData();
  const generation = useAsync(() => data.getGenerationStatus(), [data]);
  const loaded = useAsync(() => data.getConversation(applicationId), [data, applicationId]);
  const [messages, setMessages] = useState<ConversationMessage[]>([]);
  const [text, setText] = useState("");
  const [model, setModel] = useState("");
  const [waiting, setWaiting] = useState<string | null>(null); // the message being answered
  const [error, setError] = useState<{ message: string; retry: boolean } | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const log = useRef<HTMLDivElement>(null);

  useEffect(() => { if (loaded.data) setMessages(loaded.data.messages); }, [loaded.data]);
  useEffect(() => { log.current?.scrollTo?.({ top: log.current.scrollHeight }); }, [messages, waiting]);

  const status = generation.data;
  const available = status?.models.filter((m) => m.available) ?? [];
  const chosen = available.find((m) => m.id === (model || status?.default_model)) ?? available[0] ?? null;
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
      setMessages((await data.sendConversationMessage(applicationId, chosen.id, content)).messages);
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
          {messages.map((m) => (
            <div key={m.id} className={`chat-message chat-${m.role}`}>
              <span className="chat-author">{m.role === "user" ? "You" : "Assistant"}</span>
              <div className="chat-text">{m.content}</div>
            </div>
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
            {available.length > 1 && (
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
          details). What you tell it stays in this conversation; it doesn't change My Profile.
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
