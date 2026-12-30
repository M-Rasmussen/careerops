/** Today as YYYY-MM-DD in the user's local time zone (the backend allows one day of slack ahead of UTC). */
export function today(): string {
  const d = new Date();
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
}

export function addDays(iso: string, days: number): string {
  const d = new Date(`${iso}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
}

const DATE: Intl.DateTimeFormatOptions = { year: "numeric", month: "short", day: "numeric" };
export const NO_DATE = "Date unavailable";

/** The moment of a timestamp, or null when it isn't a valid one. */
export function parseTimestamp(iso: string | null | undefined): Date | null {
  const d = new Date(iso ?? "");
  return Number.isNaN(d.getTime()) ? null : d;
}

/** "Dec 21, 2026". A calendar date (YYYY-MM-DD) is shown as written, never shifted through a time zone; a full
 * timestamp is shown as its day in the user's local time zone. */
export function formatDate(iso: string | null): string {
  if (!iso) return "—";
  const calendar = /^\d{4}-\d{2}-\d{2}$/.test(iso);
  const d = parseTimestamp(calendar ? `${iso}T00:00:00Z` : iso);
  return d ? d.toLocaleDateString(undefined, calendar ? { ...DATE, timeZone: "UTC" } : DATE) : NO_DATE;
}

/** Formats a UTC timestamp as a date in the user's local time zone. */
export function formatTimestamp(iso: string): string {
  return parseTimestamp(iso)?.toLocaleDateString(undefined, DATE) ?? NO_DATE;
}

const TIME: Intl.DateTimeFormatOptions = { hour: "numeric", minute: "2-digit", hour12: true };

/** "4:05 PM" in the user's local time zone. */
export function formatTime(iso: string): string {
  return parseTimestamp(iso)?.toLocaleTimeString(undefined, TIME) ?? NO_DATE;
}

/** "Dec 10, 2026 · 4:05 PM" in the user's local time zone. */
export function formatDateTime(iso: string | null): string {
  return parseTimestamp(iso) ? `${formatTimestamp(iso!)} · ${formatTime(iso!)}` : NO_DATE;
}

/** "Dec 21 at 2:15 PM" in the user's local time zone (the year only when it isn't this one). */
export function formatMoment(iso: string | null, now: Date = new Date()): string {
  const d = parseTimestamp(iso);
  if (!d) return NO_DATE;
  const day = d.toLocaleDateString(undefined, d.getFullYear() === now.getFullYear() ? { month: "short", day: "numeric" } : DATE);
  return `${day} at ${formatTime(iso!)}`;
}

/** The local calendar day of a timestamp (for grouping). */
export function localDay(iso: string): string {
  const d = new Date(iso);
  return `${d.getFullYear()}-${d.getMonth() + 1}-${d.getDate()}`;
}

/** "Today", "Yesterday" or "Wednesday, Dec 9, 2026" (local time zone). */
export function dayLabel(iso: string, now: Date = new Date()): string {
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  if (localDay(iso) === localDay(now.toISOString())) return "Today";
  if (localDay(iso) === localDay(yesterday.toISOString())) return "Yesterday";
  return new Date(iso).toLocaleDateString(undefined, { weekday: "long", year: "numeric", month: "short", day: "numeric" });
}
