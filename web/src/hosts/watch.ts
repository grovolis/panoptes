import type { Span } from "./cells";
import type { TroubleBody } from "./views";

const H = 3_600_000;
const WEEK = 7;

// A service's trouble over the 30 days, a day at a time, and what that comes
// to in a few words.
export type Watched = {
  key: string;
  source: { id: number; name: string };
  stream: { id: number; name: string } | null;
  // Days with trouble of its own, of the 30 and of the last 7.
  days: number;
  week: number;
  // Longer each day it had trouble this week.
  rising: boolean;
  needs: boolean;
  trend: string;
  score: number;
};

// What needs the owner leads whatever else had more hours.
const NEED_FIRST = 1_000_000;

type Day = { hours: Set<number>; steady: boolean };

// How many of the hub's hours begin in a day that have begun by now.
function hoursOf(span: Span, now: number): number {
  const end = Math.min(span.end, now - (now % H) + H);
  return Math.ceil(end / H) - Math.ceil(span.start / H);
}

function trendOf(days: Day[], needs: boolean) {
  // Counted back from today, as the sentence reads.
  const back = [...days].reverse();
  const hours = back.map((d) => d.hours.size);
  const hit = back.filter((d) => d.hours.size > 0);
  const sum = (from: number, to: number) =>
    hours.slice(from, to).reduce((n, h) => n + h, 0);
  const last = sum(0, WEEK);
  const before = sum(WEEK, 2 * WEEK);
  const oldest = hours.findLastIndex((h) => h > 0);
  // Seen in every hour of each day it was seen on: steady noise, not a new
  // trouble, however long it has gone on.
  const steady = hit.length >= WEEK && hit.every((d) => d.steady);
  const week = hours
    .slice(0, WEEK)
    .filter((h) => h > 0)
    .reverse();
  const rising =
    week.length >= 3 && week.every((v, i) => i === 0 || v > (week[i - 1] ?? 0));
  const n = hit.length;
  let trend: string;
  if (needs) trend = "Needs you";
  else if (steady) {
    trend =
      n === days.length
        ? "Every day this month"
        : `Every day for ${String(n)} days`;
  } else if (oldest < WEEK) trend = "New this week";
  else if (last > before * 1.5 && last > 0) trend = "More than last week";
  else if (last === 0) trend = "Quiet this week";
  else trend = "About the same";
  const score =
    (needs ? NEED_FIRST : 0) +
    (steady ? n * 0.5 : last * 3 + sum(WEEK, days.length));
  return { trend, rising, score };
}

// Every service, and every host as a whole, that had trouble of its own in
// the 30 days, the one to watch first. `spans` are the 30 days' cells.
export function watchList(
  body: TroubleBody,
  spans: Span[],
  now: number,
): Watched[] {
  const found = new Map<
    string,
    { source: Watched["source"]; stream: Watched["stream"]; days: Day[] }
  >();
  const needing = new Set<string>();
  const dayOf = (offset: number): number => {
    const at = body.first_hour_ms + offset * H;
    return spans.findLastIndex((span) => at >= span.start && at < span.end);
  };
  for (const issue of body.issues) {
    const key =
      issue.stream === null
        ? `host:${String(issue.source.id)}`
        : `stream:${String(issue.stream.id)}`;
    let row = found.get(key);
    if (row === undefined) {
      row = {
        source: issue.source,
        stream: issue.stream,
        days: spans.map(() => ({ hours: new Set<number>(), steady: false })),
      };
      found.set(key, row);
    }
    const own = spans.map(() => 0);
    for (const offset of issue.seen) {
      const d = dayOf(offset);
      if (d < 0) continue;
      own[d] = (own[d] ?? 0) + 1;
      row.days[d]?.hours.add(offset);
    }
    own.forEach((hours, d) => {
      const span = spans[d];
      const day = row.days[d];
      if (span === undefined || day === undefined || hours === 0) return;
      if (hours >= hoursOf(span, now)) day.steady = true;
    });
    const today = spans.length - 1;
    if (issue.bucket === "needs" && (own[today] ?? 0) > 0) needing.add(key);
  }
  return [...found.entries()]
    .map(([key, row]) => {
      const needs = needing.has(key);
      const hit = row.days.filter((d) => d.hours.size > 0).length;
      return {
        key,
        source: row.source,
        stream: row.stream,
        days: hit,
        week: row.days.slice(-WEEK).filter((d) => d.hours.size > 0).length,
        needs,
        ...trendOf(row.days, needs),
      };
    })
    .filter((row) => row.days > 0)
    .sort(
      (a, b) =>
        b.score - a.score ||
        a.source.name.localeCompare(b.source.name, "en-GB") ||
        (a.stream?.name ?? "").localeCompare(b.stream?.name ?? "", "en-GB"),
    );
}

// What a row is called in a sentence.
export function watchedName(row: Watched): string {
  return row.stream === null
    ? `${row.source.name} as a whole`
    : `${row.stream.name} on ${row.source.name}`;
}

// The sentence that leads the 30 days: the one to watch, and why.
export function watchLead(row: Watched): [string, string] {
  return [
    `${watchedName(row)} is the one to watch.`,
    row.week > 0
      ? ` It had trouble on ${String(row.week)} of the last 7 days${row.rising ? ", and for longer each day" : ""}.`
      : ` It had trouble on ${String(row.days)} of the last 30 days, and none this week.`,
  ];
}
