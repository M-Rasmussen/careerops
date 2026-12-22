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
  if (c.state === "handled" || c.state === "dismissed") return null; // you decided
  if (c.state === "uncertain" || c.state === null) return "review";
  if (c.category === "outreach" && !c.link?.target.application_id) return "outreach"; // no application yet (a saved lead may be linked)
  switch (c.state) {
    case "needs_action": return "attention";
    case "reply_sent": return eventDate(c) ? "upcoming" : "attention"; // a dated open task belongs with the dates
    case "upcoming": return "upcoming";
    case "waiting_for_employer": return "waiting";
    case "informational": return now - Date.parse(c.last_message_at) <= RECENT_DAYS * DAY ? "activity" : null;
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

/** What the item asks of you, in plain words (from the rules' category; open the email to confirm). */
export function requiredAction(c: GmailConversation): string {
  if (c.state === "reply_sent") return "You replied: check whether the requested task is still open";
  if (c.state === "waiting_for_employer") return "Waiting for the employer";
  if (c.state === "upcoming") return c.interview_at || c.interview_on ? "Interview" : "Deadline";
  if (c.state === "informational") {
    return { confirmation: "Application received", rejection: "Not moving forward", offer: "Offer", interview: "Interview update",
      follow_up: "Employer response" }[c.category as string] ?? "Employer message";
  }
  return { offer: "Review the offer", interview: "Reply to schedule the interview", assessment: "Complete the assessment",
    request: "Respond to the employer's request", outreach: "Reply to the recruiter", follow_up: "Reply to the employer's question",
  }[c.category as string] ?? "Check this email";
}

export function daysSince(iso: string, now: number): number {
  return Math.max(0, Math.floor((now - Date.parse(iso)) / DAY));
}
