import { clock, count } from "../format";
import { needState, sourceState } from "../states";
import type { Mark } from "../ui";
import type { Ref } from "./dashboard";

const MIN = 60_000;
const H = 60 * MIN;
const DAY = 24 * H;

// An issue as the timeline draws it, from the hub's timeline route.
export type TimelineIssue = {
  id: number;
  title: string;
  // The model's name for the problem, shown only as text.
  topic: string | null;
  kind: string;
  status: string;
  level: number | null;
  count: number;
  first_seen_ms: number;
  last_seen_ms: number;
  source: Ref;
  stream: Ref | null;
  flapping: boolean;
  alert_sent_ms: number | null;
  bucket: string | null;
  // Its hours on the timeline, as many as the body's, the current one last.
  last_day: number[];
  present: boolean[] | null;
  resolved_ms: number | null;
  // Its story, when two or more of the issues that began with it are shown.
  story?: { id: number; shown: number; title: string } | null;
};

export type TimelineBody = {
  first_hour_ms: number;
  hours: number;
  now_ms: number;
  issues: TimelineIssue[];
  // Each source's lines read in each hour, and what each hour sent to the
  // model across them all.
  volume: { source_id: number; events: number[] }[];
  sent: number[];
  // How many more issues the hub would draw than it sent, the oldest of
  // those that do not need the owner.
  left_out: number;
};

// The overview's two views, by the hours each draws at most.
export type Range = 24 | 168;

export const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

// Midnight where the page is, six days before today's: the week view starts
// on a whole day, as its ticks do.
export function weekStart(now: number): number {
  const at = new Date(now);
  return new Date(at.getFullYear(), at.getMonth(), at.getDate() - 6).getTime();
}

// How many clock hours a view asks the hub for, the current one included. A
// week from midnight holds 169 the week the clocks go back, or in a zone half
// an hour off UTC's hours; both at once would be 170, more than the hub gives,
// and the one left out begins before the week does.
export function rangeHours(range: Range, now: number): number {
  if (range === 24) return 24;
  const current = now - (now % H);
  return Math.min(range + 1, Math.round((current - weekStart(now)) / H) + 1);
}

// Values by the hour summed into columns of `step` hours, from the first.
export function columns(values: number[], step: number): number[] {
  const found: number[] = [];
  values.forEach((v, i) => {
    const at = Math.floor(i / step);
    found[at] = (found[at] ?? 0) + v;
  });
  return found;
}

// The midnights after the first hour, each named by the day it begins.
export function dayTicks(firstHourMs: number, nowMs: number): Tick[] {
  const found: Tick[] = [];
  const at = new Date(firstHourMs);
  for (let d = 1; ; d += 1) {
    const midnight = new Date(
      at.getFullYear(),
      at.getMonth(),
      at.getDate() + d,
    ).getTime();
    if (midnight >= nowMs) break;
    found.push({
      at: midnight,
      label: WEEKDAYS[new Date(midnight).getDay()] ?? "",
    });
  }
  return found;
}

export type IssueType = "obs" | "error" | "warning" | "info";

export const TYPE_NAMES: Record<IssueType, string> = {
  obs: "Observation",
  error: "Error",
  warning: "Warning",
  info: "Info",
};

export function issueType(issue: TimelineIssue): IssueType {
  if (issue.kind === "observation") return "obs";
  const level = issue.level ?? 0;
  if (level >= 40) return "error";
  if (level >= 30) return "warning";
  return "info";
}

// What the overview calls an issue: the model's name for the problem when it
// gave one, else the pattern's own title.
export function issueName(issue: { title: string; topic: string | null }) {
  return issue.topic !== null && issue.topic !== "" ? issue.topic : issue.title;
}

// Each run of hours the issue was seen in, as [first, after last] hour
// indexes. The hub keeps sightings by the hour, so a bar starts and ends on
// one.
export function stretches(issue: TimelineIssue): [number, number][] {
  const held = issue.present ?? issue.last_day.map((n) => n > 0);
  const found: [number, number][] = [];
  let start = -1;
  for (let i = 0; i <= held.length; i += 1) {
    const on = held[i] === true;
    if (on && start < 0) start = i;
    if (!on && start >= 0) {
      found.push([start, i]);
      start = -1;
    }
  }
  return found;
}

// Gone on since before the hours shown and still going, or coming and going.
export function recurring(issue: TimelineIssue, firstHourMs: number): boolean {
  if (issue.flapping) return true;
  return issue.status !== "resolved" && issue.first_seen_ms < firstHourMs;
}

// Where a moment falls along the axis, from the first hour to now, in per cent.
export function share(ms: number, firstHourMs: number, nowMs: number): number {
  const whole = nowMs - firstHourMs;
  if (whole <= 0) return 100;
  return Math.max(0, Math.min(100, ((ms - firstHourMs) / whole) * 100));
}

export type Tick = { at: number; label: string };

// The whole clock hours that are a multiple of `every`, after the first hour.
export function ticks(
  firstHourMs: number,
  nowMs: number,
  every: number,
): Tick[] {
  const found: Tick[] = [];
  for (let at = firstHourMs + H; at < nowMs; at += H) {
    const hour = new Date(at).getHours();
    if (hour % every === 0) found.push({ at, label: clock(at, at) });
  }
  return found;
}

export function stateWord(issue: {
  status: string;
  bucket: string | null;
}): string {
  if (issue.status === "resolved") return "Resolved";
  switch (issue.bucket) {
    case "needs":
      return "Needs you";
    case "aside":
      return "Set aside";
    case "stopped":
      return "Stopped";
    default:
      return "Can wait";
  }
}

function lasted(ms: number): string {
  const minutes = Math.max(0, Math.floor(ms / MIN));
  const hours = Math.floor(minutes / 60);
  if (hours === 0) return `${String(minutes)} min`;
  return `${String(hours)} h ${String(minutes % 60)} min`;
}

// How often a long-running issue is seen, from its count over its whole life.
function often(issue: TimelineIssue, nowMs: number): string {
  const days = Math.max(1, (nowMs - issue.first_seen_ms) / DAY);
  const perDay = issue.count / days;
  if (perDay >= 48) return `About ${count(Math.round(perDay / 24))} an hour`;
  return `About ${count(Math.max(1, Math.round(perDay)))} a day`;
}

const DAY_NAMES = [
  "Sunday",
  "Monday",
  "Tuesday",
  "Wednesday",
  "Thursday",
  "Friday",
  "Saturday",
];

// Today by its time, else this week by its day, as the week's view says it.
export function resolvedWhen(ms: number, nowMs: number): string {
  const at = new Date(ms);
  const now = new Date(nowMs);
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  if (ms >= today.getTime()) return clock(ms, nowMs);
  if (ms >= today.getTime() - 6 * DAY) return DAY_NAMES[at.getDay()] ?? "";
  return clock(ms, nowMs);
}

// The words at the end of an issue's row.
export function issueTail(
  issue: TimelineIssue,
  firstHourMs: number,
  nowMs: number,
): string {
  if (issue.status === "resolved") {
    return `Resolved ${resolvedWhen(issue.resolved_ms ?? issue.last_seen_ms, nowMs)}`;
  }
  if (issue.bucket === "needs") {
    return `Since ${clock(issue.first_seen_ms, nowMs)}`;
  }
  if (recurring(issue, firstHourMs)) return often(issue, nowMs);
  if (issue.bucket === "live") {
    return `${lasted(nowMs - issue.first_seen_ms)} so far`;
  }
  return `Since ${clock(issue.first_seen_ms, nowMs)}`;
}

// A host's words at the end of its row: what needs the owner, else why it is
// not read, else that it is learning, else what can wait.
export function hostWords(
  source: { state: string; learning_until_ms: number },
  lane: { need: { reason: string } | null; can_wait: number } | undefined,
  nowMs: number,
): [Mark, string] {
  const need = lane?.need ?? null;
  if (need !== null) {
    const [mark, word] = needState(need.reason);
    return mark === "down" ? [mark, word] : ["new", "Needs you"];
  }
  if (source.state !== "healthy" && source.state !== "attention") {
    return sourceState(source.state);
  }
  if (source.learning_until_ms > nowMs) {
    return [
      "quiet",
      `Learning until ${clock(source.learning_until_ms, nowMs)}`,
    ];
  }
  const waiting = lane?.can_wait ?? 0;
  return ["quiet", waiting > 0 ? `Quiet, ${count(waiting)} can wait` : "Quiet"];
}
