import { render } from "@testing-library/react";
import { App } from "../App";
import { createDemoAdapter } from "../demo/adapter";
import type { DataAdapter, GmailConversation } from "../types";

/** Seeded in-memory adapter with every method spied, so tests assert exact calls. */
export function spiedAdapter(overrides: Partial<DataAdapter> = {}): DataAdapter {
  const base = { ...createDemoAdapter(), mode: "live" as const, ...overrides };
  for (const k of Object.keys(base) as (keyof DataAdapter)[]) {
    if (typeof base[k] === "function") (base as Record<string, unknown>)[k] = vi.fn(base[k] as never);
  }
  return base;
}

export function renderAt(path: string, adapter: DataAdapter) {
  window.history.pushState({}, "", path);
  return render(<App adapter={adapter} />);
}

/** A fictional employment conversation: one received message, linked to nothing. */
export function gmailConversation(over: Partial<GmailConversation> = {}): GmailConversation {
  const last = over.last_message_at ?? "2026-12-20T15:30:00+00:00";
  return {
    id: "x", category: "confirmation", state: "informational", decision: null, message_count: 1, last_message_at: last,
    last_direction: "incoming", in_spam: false, shown_at: last, shown_direction: "incoming", replied_at: null, you_replied: false,
    employer_responded_at: null, asks: null, completed: false, resolved: false, repeated: false, completion_hint_at: null,
    marketing: false, hidden: false, subject: "S", counterpart: { name: "Sam Recruiter", address: "sam@staffing.example" },
    excerpt: null, deadline_on: null, deadline_relative: false, deadline_text: null, interview_at: null, interview_on: null,
    interview_text: null, gmail_url: "https://mail.google.com/mail/u/#all/1", unreadable: false, link: null, suggestions: [],
    rejected: [], ...over,
  };
}
