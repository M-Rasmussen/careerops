// Where each employment conversation goes on the Dashboard: exactly one section (or none), by fixed rules on the state
// and category the Gmail rules (or your corrections) gave it. Nothing here is inferred beyond what the conversation shows.
import type { GmailCategory, GmailConversation } from "../types";

export type Section = "attention" | "upcoming" | "waiting" | "outreach" | "activity" | "review";

export const RECENT_DAYS = 30;
const DAY = 86_400_000;
const PRIORITY: Partial<Record<GmailCategory, number>> = { offer: 0, interview: 1, assessment: 2, request: 3, follow_up: 4 };

/** The date an item is about: an interview, else a stated deadline (YYYY-MM-DD or ISO time), else null. */
export function eventDate(c: GmailConversation): string | null {
  return c.interview_at ?? c.interview_on ?? c.deadline_on;
}

export function sectionOf(c: GmailConversation, now: number): Section | null {
  if (c.hidden || c.state === "handled" || c.state === "dismissed") return null; // you decided
  if (c.repeated || c.resolved || c.marketing) return null; // another card stands for it, or nobody wrote to you
  if (c.state === "uncertain" || c.state === null) return "review";
  if (c.category === "outreach" && !c.link?.target.application_id) return "outreach"; // no application yet (a saved lead may be linked)
  switch (c.state) {
    case "needs_action": return "attention";
    case "reply_sent": return eventDate(c) ? "upcoming" : "attention"; // a dated open task belongs with the dates
    case "upcoming": return "upcoming";
    case "waiting_for_employer": return "waiting";
    case "informational": return now - Date.parse(c.last_message_at) > RECENT_DAYS * DAY ? null : "activity"; // an unreadable date stays visible
  }
}

const newest = (a: GmailConversation, b: GmailConversation) => b.last_message_at.localeCompare(a.last_message_at);

export function sections(conversations: GmailConversation[], now: number): Record<Section, GmailConversation[]> {
  const out: Record<Section, GmailConversation[]> = { attention: [], upcoming: [], waiting: [], outreach: [], activity: [], review: [] };
  for (const c of conversations) {
    const s = sectionOf(c, now);
    if (s) out[s].push(c);
  }
  out.attention.sort((a, b) => (PRIORITY[a.category ?? "uncertain"] ?? 9) - (PRIORITY[b.category ?? "uncertain"] ?? 9)
    || (a.deadline_on ?? "9").localeCompare(b.deadline_on ?? "9") || newest(a, b));
  out.upcoming.sort((a, b) => (eventDate(a) ?? "").localeCompare(eventDate(b) ?? ""));
  out.waiting.sort((a, b) => (a.replied_at ?? a.last_message_at).localeCompare(b.replied_at ?? b.last_message_at)); // longest first
  for (const k of ["outreach", "activity", "review"] as const) out[k].sort(newest);
  return out;
}

/** Where the conversation stands or what it asks of you, in plain words (from the rules' category; open the email to
 * confirm). Null when the rules couldn't tell. */
export function statusText(c: GmailConversation, now: number): string | null {
  if (c.state === "uncertain" || c.state === null) return null;
  if (c.completed) return "Assessment completed";
  if (c.state === "reply_sent") return "Check whether the requested task is still open";
  if (c.state === "waiting_for_employer") {
    const days = daysSince(c.replied_at ?? c.last_message_at, now);
    return `Waiting for employer${days === null ? "" : days === 0 ? " · since today" : days === 1 ? " · 1 day" : ` · ${days} days`}`;
  }
  if (c.state === "upcoming") return c.interview_at || c.interview_on ? "Interview" : "Deadline";
  if (c.state === "informational") {
    return { confirmation: "Application received", rejection: "Not moving forward", offer: "Offer", interview: "Interview update",
      follow_up: "Employer response", outreach: "Recruiter outreach" }[c.category as string] ?? "Employer message";
  }
  return { offer: "Review the offer", interview: c.asks === "task" ? "Schedule the interview" : "Interview reply requested", assessment: "Complete the assessment",
    request: "Respond to the employer's request", outreach: "Reply to the recruiter", follow_up: "Reply to the employer's question",
  }[c.category as string] ?? "Check this email";
}

/** Whole days since a timestamp, or null when it isn't a valid one. */
export function daysSince(iso: string, now: number): number | null {
  const days = Math.floor((now - Date.parse(iso)) / DAY);
  return Number.isNaN(days) ? null : Math.max(0, days);
}
