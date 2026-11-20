import { ago, clock, count } from "../format";
import type { IssueRow } from "./issue";
import { isLive } from "./row";

const MINUTES_A_DAY = 1440;
const STEPS = [1, 2, 5, 10, 15, 20, 30, 45];
// Past this gap the nearest step would call a sparser issue busier than it is.
const LAST_STEP_MAX = 52;
const HOURLY_BELOW = 90;
const HOURS_FROM = 6;

function every(n: number): string {
  const gap = MINUTES_A_DAY / n;
  if (gap <= LAST_STEP_MAX) {
    let nearest = 1;
    for (const step of STEPS) {
      if (Math.abs(step - gap) < Math.abs(nearest - gap)) nearest = step;
    }
    return nearest === 1 ? "Every minute" : `Every ${String(nearest)} min`;
  }
  if (gap < HOURLY_BELOW) return "About hourly";
  if (n >= HOURS_FROM) {
    return `About every ${String(Math.round(gap / 60))} h`;
  }
  return `${count(n)} in 24 h`;
}

// The start of the clock hour `back` hours before the one `now` is in, by the
// browser's clock, which is also what the hub's hours are laid out against.
function hourStart(now: number, back: number): number {
  const at = new Date(now);
  at.setMinutes(0, 0, 0);
  at.setHours(at.getHours() - back);
  return at.getTime();
}

function observed(row: IssueRow, present: boolean[], now: number): string {
  let from = present.length;
  while (from > 0 && present[from - 1] === true) from--;
  if (from === 0) return "All day";
  // A run that follows earlier hours of presence is one of several, which
  // "Since" would hide.
  const alone = present.slice(0, from).every((p) => !p);
  if (from < present.length && alone) {
    const start = hourStart(now, present.length - 1 - from);
    // The hour is only as exact as the cells, so a first sighting inside it
    // is the better answer.
    return `Since ${clock(Math.max(start, row.first_seen_ms), now)}`;
  }
  return `${String(present.filter(Boolean).length)} of 24 h`;
}

// How often an issue is seen, in words, and what the row's count slot says
// beside it. A fold is given the first member's row with its hours summed.
export function rateWords(
  row: IssueRow,
  now: number,
  fold?: { members: number },
): { rate: string; aside: string } {
  const seen = `${count(row.count)} seen`;
  const alerted =
    row.alert_sent_ms === null
      ? null
      : `Alerted ${ago(row.alert_sent_ms, now)}`;
  const aside = fold ? `${count(fold.members)} issues` : (alerted ?? seen);

  if (!isLive(row.last_seen_ms, now)) {
    return { rate: `Last ${ago(row.last_seen_ms, now)}`, aside };
  }
  if (row.present) {
    return { rate: observed(row, row.present, now), aside };
  }

  const hours = row.last_day ?? [];
  if (row.status === "worse" && !fold) {
    const baseline = row.baseline_per_hour;
    return {
      rate: `${count(hours[hours.length - 1] ?? 0)} an hour`,
      aside:
        baseline === null || baseline === undefined
          ? aside
          : `Was ${count(Math.round(baseline))} an hour`,
    };
  }
  // A row the hub has not counted hours for was still seen at least once.
  const n = Math.max(
    hours.reduce((sum, h) => sum + h, 0),
    1,
  );
  return { rate: every(n), aside };
}
