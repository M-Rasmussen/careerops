import { formatDate, formatDateTime, formatMoment, formatTime, formatTimestamp } from "../dates";

const local = (iso: string) => new Date(iso);

describe("dates", () => {
  it("shows a full timestamp in the local time zone, whatever its offset", () => {
    const iso = "2026-12-21T15:30:00.123000+00:00"; // as the API sends it
    const at = local(iso);
    const time = at.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit", hour12: true });
    const day = at.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
    expect(formatDateTime(iso)).toBe(`${day} · ${time}`);
    expect(formatDateTime("2026-12-21T10:30:00.123-05:00")).toBe(formatDateTime(iso)); // the same moment
    expect(formatDate(iso)).toBe(day); // was "Invalid Date": a timestamp given to the calendar-date formatter
    expect(formatMoment(iso, new Date("2026-12-28T12:00:00Z"))).toMatch(/^Dec 2[01] at \d{1,2}:30 [AP]M$/);
    expect(formatMoment(iso, new Date("2027-02-01T12:00:00Z"))).toContain("2026"); // another year is named
  });

  it("never shifts a calendar date through a time zone", () => {
    expect(formatDate("2026-12-28")).toBe("Dec 28, 2026");
    expect(formatDate("2026-01-01")).toBe("Jan 1, 2026");
  });

  it("says a date is unavailable instead of Invalid Date or NaN", () => {
    for (const bad of ["", "not a date", "2026-13-45T99:00:00Z"]) {
      for (const f of [formatDateTime, formatTimestamp, formatTime, formatMoment]) expect(f(bad)).toBe("Date unavailable");
    }
    expect(formatDate("2026-99-99")).toBe("Date unavailable");
    expect(formatDateTime(null)).toBe("Date unavailable");
    expect(formatDate(null)).toBe("—"); // nothing was recorded: not an error
  });
});
