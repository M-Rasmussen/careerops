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

/** Formats a YYYY-MM-DD date without shifting it through the local time zone. */
export function formatDate(iso: string | null): string {
  if (!iso) return "—";
  return new Date(`${iso}T00:00:00Z`).toLocaleDateString(undefined, {
    year: "numeric", month: "short", day: "numeric", timeZone: "UTC",
  });
}

/** Formats a UTC timestamp as a date in the user's local time zone. */
export function formatTimestamp(iso: string): string {
  return new Date(iso).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
}

const TIME: Intl.DateTimeFormatOptions = { hour: "numeric", minute: "2-digit", hour12: true };

/** "4:05 PM" in the user's local time zone. */
export function formatTime(iso: string): string {
  return new Date(iso).toLocaleTimeString(undefined, TIME);
}

/** "Dec 10, 2026, 4:05 PM" in the user's local time zone. */
export function formatDateTime(iso: string): string {
  return new Date(iso).toLocaleString(undefined, { year: "numeric", month: "short", day: "numeric", ...TIME });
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
