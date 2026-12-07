// Quiet hours as the hub keeps them: the days as bits, Monday being bit 0,
// the minute of the day they start at and how many minutes they last.
export type Span = { weekdays: number; start_minute: number; minutes: number };

export const DAY_NAMES = [
  "Mondays",
  "Tuesdays",
  "Wednesdays",
  "Thursdays",
  "Fridays",
  "Saturdays",
  "Sundays",
];

const ALL_DAYS = 0b1111111;
const DAY_MINUTES = 1440;

export function days(weekdays: number): string {
  if (weekdays === ALL_DAYS) return "Every day";
  const named = DAY_NAMES.filter((_, bit) => (weekdays >> bit) & 1);
  const last = named.pop();
  if (last === undefined) return "";
  return named.length === 0 ? last : `${named.join(", ")} and ${last}`;
}

export function clockOf(minute: number): string {
  const day = ((minute % DAY_MINUTES) + DAY_MINUTES) % DAY_MINUTES;
  const two = (n: number) => String(n).padStart(2, "0");
  return `${two(Math.floor(day / 60))}:${two(day % 60)}`;
}

// Hours that run past midnight end on the next day's clock, so the end time
// simply wraps.
export function times(span: Span): string {
  return `${clockOf(span.start_minute)}–${clockOf(span.start_minute + span.minutes)}`;
}

// The week as seven rows of 24 hours, Monday first: whether the hours touch
// each hour of each day. What runs past midnight goes on into the next day's
// row, and Sunday's into Monday's.
export function weekCells(span: Span): boolean[][] {
  const week = Array.from({ length: 7 }, () =>
    Array.from({ length: 24 }, () => false),
  );
  const length = Math.max(1, Math.min(span.minutes, DAY_MINUTES));
  for (let day = 0; day < 7; day++) {
    if (((span.weekdays >> day) & 1) === 0) continue;
    const first = Math.floor(span.start_minute / 60);
    const last = Math.floor((span.start_minute + length - 1) / 60);
    for (let hour = first; hour <= last; hour++) {
      const row = week[(day + Math.floor(hour / 24)) % 7];
      if (row !== undefined) row[hour % 24] = true;
    }
  }
  return week;
}
