const H = 3_600_000;
const DAY = 24 * H;
// Midnight where the page is, `back` days before today's.
export function midnight(now: number, back: number): number {
  const at = new Date(now);
  return new Date(
    at.getFullYear(),
    at.getMonth(),
    at.getDate() - back,
  ).getTime();
}

// The clock hours from midnight `days - 1` days ago to the current one, which
// is what a view of so many whole days asks the hub for. The hub gives one
// hour more than the days, for a change of the clocks or a zone half an hour
// off UTC's hours; the hour a second one would add begins before the first day.
export function hoursSince(now: number, days: number): number {
  const current = now - (now % H);
  return Math.min(
    days * 24 + 1,
    Math.round((current - midnight(now, days - 1)) / H) + 1,
  );
}

// Which of the last `days` days a moment falls on, oldest first, counted by
// the calendar so that a day of 23 or 25 hours falls right; null outside them.
export function dayIndex(at: number, now: number, days: number): number | null {
  const day = days - 1 - Math.round((midnight(now, 0) - midnight(at, 0)) / DAY);
  return day >= 0 && day < days ? day : null;
}

// How many hours of each of the last `days` days, oldest first, hold one of
// the offsets.
export function hoursByDay(
  seen: readonly number[],
  firstHourMs: number,
  now: number,
  days: number,
): number[] {
  const found = Array.from({ length: days }, () => 0);
  for (const offset of seen) {
    const day = dayIndex(firstHourMs + offset * H, now, days);
    if (day !== null) found[day] = (found[day] ?? 0) + 1;
  }
  return found;
}
