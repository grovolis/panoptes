import {
  issueName,
  issueTail,
  recurring,
  stretches,
  type TimelineIssue,
} from "../dashboard/timeline-model";
import { clock } from "../format";
import type { IssueRow } from "./issue";

export type Bucket = "needs" | "live" | "wait" | "stopped" | "aside";

// The groups the page shows as rows, in its order; Set aside is a sentence
// until it is opened.
export const SHOWN: Exclude<Bucket, "aside">[] = [
  "needs",
  "live",
  "wait",
  "stopped",
];

export const TITLES: Record<Bucket, string> = {
  needs: "Needs you",
  live: "Still happening",
  wait: "Can wait",
  stopped: "Stopped",
  aside: "Set aside",
};

const ORDER: Record<string, number> = {
  needs: 0,
  live: 1,
  wait: 2,
  stopped: 3,
  aside: 4,
};

const H = 3_600_000;
const DAY = 24 * H;
// The axis's 24 clock hours: the current one and the 23 before it.
const HOURS = 24;
// Within this the table says "Now".
const NOW_MS = 3 * 60_000;
const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

function two(n: number): string {
  return String(n).padStart(2, "0");
}

function startOfDay(ms: number): number {
  const at = new Date(ms);
  return new Date(at.getFullYear(), at.getMonth(), at.getDate()).getTime();
}

// Which of the last seven days, by its name, else its date.
function within(ms: number, now: number): "today" | "week" | "older" {
  const today = startOfDay(now);
  if (ms >= today) return "today";
  return ms >= today - 6 * DAY ? "week" : "older";
}

function hhmm(ms: number): string {
  const at = new Date(ms);
  return `${two(at.getHours())}:${two(at.getMinutes())}`;
}

// "19:10" today, "Tue 02:40" this week, else the date.
export function dayClock(ms: number, now: number): string {
  switch (within(ms, now)) {
    case "today":
      return hhmm(ms);
    case "week":
      return `${WEEKDAYS[new Date(ms).getDay()] ?? ""} ${hhmm(ms)}`;
    case "older":
      return clock(ms, now);
  }
}

// The table's Began and Last seen.
export function whenWords(ms: number, now: number): string {
  if (now - ms < NOW_MS) return "Now";
  switch (within(ms, now)) {
    case "today":
      return `Today ${hhmm(ms)}`;
    case "week":
      return dayClock(ms, now);
    case "older":
      return `${String(Math.round((now - ms) / DAY))} days ago`;
  }
}

export function firstHour(now: number): number {
  const at = new Date(now);
  at.setMinutes(0, 0, 0);
  return at.getTime() - (HOURS - 1) * H;
}

export function asTimeline(issue: IssueRow): TimelineIssue {
  return {
    ...issue,
    bucket: issue.bucket ?? null,
    last_day: issue.last_day ?? [],
    present: issue.present ?? null,
    resolved_ms: null,
  };
}

export type Tail = { lead: string; need: boolean; under: string };

// The words at the end of a row: what needs the owner says so over since
// when, what still happens how long or how often, the rest when last seen.
export function tailOf(issue: IssueRow, now: number): Tail {
  const drawn = asTimeline(issue);
  const first = firstHour(now);
  if (issue.status === "resolved" || issue.bucket === "live") {
    return { lead: issueTail(drawn, first, now), need: false, under: "" };
  }
  if (issue.bucket === "needs") {
    return {
      lead: "Needs you",
      need: true,
      under: issueTail(drawn, first, now),
    };
  }
  return {
    lead: `Last seen ${dayClock(issue.last_seen_ms, now)}`,
    need: false,
    under: "",
  };
}

// Said on the axis of a row with nothing in its hours: the day's, or the
// week's, before which nothing is "this week".
export function quietWords(issue: IssueRow, now: number, week = false): string {
  return !week && now - issue.last_seen_ms < 7 * DAY
    ? "Earlier this week"
    : "Earlier";
}

// The row's bars over the axis its `last_day` holds, which starts at `first`:
// the day's by default, or a week's when the list draws one.
export function onAxis(
  issue: IssueRow,
  now: number,
  first: number = firstHour(now),
): { bars: [number, number][]; recurring: boolean } {
  const drawn = asTimeline(issue);
  // Dashed only while it is still going: one that began before the axis and
  // has gone quiet is drawn as the hours it was seen in.
  const going =
    issue.status !== "resolved" &&
    (issue.bucket === "live" || issue.bucket === "needs");
  return {
    bars: stretches(drawn),
    recurring: drawn.flapping || (going && recurring(drawn, first)),
  };
}

export function stateName(issue: {
  status: string;
  bucket?: string | null;
}): string {
  if (issue.status === "resolved") return "Resolved";
  const bucket = issue.bucket ?? null;
  return bucket !== null && bucket in TITLES
    ? TITLES[bucket as Bucket]
    : "Open";
}

export type SortKey =
  "issue" | "host" | "svc" | "state" | "began" | "last" | "seen";

export type Sort = { key: SortKey; dir: 1 | -1 };

function serviceOf(issue: IssueRow): string {
  return issue.stream?.name ?? "";
}

const BY: Record<SortKey, (issue: IssueRow) => number | string> = {
  // What to do first, and within it the newest first.
  state: (r) => (ORDER[r.bucket ?? ""] ?? 5) * 1e15 - r.first_seen_ms,
  issue: (r) => issueName(r).toLowerCase(),
  host: (r) => r.source.name.toLowerCase(),
  svc: (r) => serviceOf(r).toLowerCase(),
  began: (r) => r.first_seen_ms,
  last: (r) => r.last_seen_ms,
  seen: (r) => r.count,
};

export function sortRows(rows: IssueRow[], sort: Sort): IssueRow[] {
  const by = BY[sort.key];
  return [...rows].sort((a, b) => {
    const p = by(a);
    const q = by(b);
    return (p < q ? -1 : p > q ? 1 : a.id - b.id) * sort.dir;
  });
}

// A new column sorts the figures and times largest first, words from A.
export function nextSort(sort: Sort, key: SortKey): Sort {
  if (sort.key === key) return { key, dir: sort.dir === 1 ? -1 : 1 };
  return {
    key,
    dir: key === "seen" || key === "began" || key === "last" ? -1 : 1,
  };
}

export function groupOrder(bucket: string | null | undefined): number {
  return ORDER[bucket ?? ""] ?? 5;
}
