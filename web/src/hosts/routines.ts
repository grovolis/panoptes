import { midnight, plural } from "../format";
import { reachFrame } from "./model";

const H = 3_600_000;
const MIN = 60_000;
const DAY_MINUTES = 1440;
const WEEK_MINUTES = 7 * DAY_MINUTES;
const WEEKDAYS = 0b0011111;
const EXACT_MINUTES = 5;
const DAYS = [
  "Sunday",
  "Monday",
  "Tuesday",
  "Wednesday",
  "Thursday",
  "Friday",
  "Saturday",
];
// Monday first, as the hub counts a routine's days.
const PLURALS = [
  "Mondays",
  "Tuesdays",
  "Wednesdays",
  "Thursdays",
  "Fridays",
  "Saturdays",
  "Sundays",
];

export type Schedule = {
  period_minutes: number;
  weekdays: number;
  phase_minute: number;
  tolerance_minutes: number;
  // The clock its slots keep: the digest zone's, UTC's, or either until the
  // next change of the clocks tells which. A UTC schedule's time is UTC's.
  frame?: "local" | "utc" | "either";
  learned_offset_minutes?: number | null;
};

export type RunState = "ok" | "late" | "missed" | "unknown" | "running";
export type Run = {
  slot_ms: number;
  start_ms: number | null;
  end_ms: number | null;
  state: RunState;
};

export type Routine = {
  id: number;
  name: string;
  stream: { id: number; name: string };
  schedule: Schedule;
  usual_minutes: number;
  long_minutes: number;
  on_miss: "digest" | "alert";
  runs: Run[];
  last_run: Run | null;
  issue: { id: number; needs_you: boolean } | null;
};

export type Offered = {
  suggestion_id: number;
  name: string;
  stream: { id: number; name: string };
  schedule: Schedule;
};

export type RoutinesBody = {
  from_ms: number;
  now_ms: number;
  routines: Routine[];
  offered: Offered[];
};

function two(n: number): string {
  return String(n).padStart(2, "0");
}

function clockOf(minute: number): string {
  return `${two(Math.floor(minute / 60))}:${two(minute % 60)}`;
}

export function partOfDay(minute: number): string {
  if (minute < 5 * 60 || minute >= 22 * 60) return "night";
  if (minute < 12 * 60) return "morning";
  if (minute < 17 * 60) return "afternoon";
  return "evening";
}

// The schedule in words: "every hour", "every evening at about 19:10",
// "Wednesdays at 11:00".
export function cadence(s: Schedule): string {
  const period = s.period_minutes;
  if (period < DAY_MINUTES)
    return period === 60 ? "every hour" : `every ${String(period / 60)} hours`;
  const about = s.tolerance_minutes > EXACT_MINUTES ? "about " : "";
  const utc = s.frame === "utc" ? " UTC" : "";
  const at = `at ${about}${clockOf(s.phase_minute)}${utc}`;
  if (period === WEEK_MINUTES) {
    const day = Math.max(0, Math.round(Math.log2(s.weekdays)));
    return `${PLURALS[day] ?? ""} ${at}`;
  }
  if (s.weekdays === WEEKDAYS) return `every weekday ${at}`;
  return `every ${partOfDay(s.phase_minute)} ${at}`;
}

// A routine is overrunning once it has run three times its usual length and
// 30 minutes more than it, whichever is later, and at least 15 minutes.
export function overrunAfter(usualMinutes: number): number {
  return Math.max(3 * usualMinutes, usualMinutes + 30, 15) * MIN;
}

export type Mark =
  "ok" | "miss" | "owed" | "late" | "run" | "going" | "unknown" | "";
export type Day = { label: string; mark: Mark };

function inDays(now: number): { start: number; end: number }[] {
  const { from, to } = reachFrame(now);
  const days = [];
  for (let start = from; start < to; start = midnight(start + 26 * H)) {
    days.push({ start, end: Math.min(midnight(start + 26 * H), to) });
  }
  return days;
}

function running(routine: Routine): Run | null {
  const last = routine.runs.at(-1);
  return last?.state === "running" ? last : null;
}

function overran(routine: Routine, now: number): boolean {
  const run = running(routine);
  return (
    run?.start_ms != null &&
    now - run.start_ms >= overrunAfter(routine.usual_minutes)
  );
}

// One mark for each of the panel's seven days: filled for a day it ran,
// hollow for a miss, ringed for late, nothing on a day it was not due. A
// routine of a period under a day is filled on a day it ran in at least 90 %
// of its judged slots, hollow when it ran in none and ringed otherwise. A run
// going now is amber only when its overrun needs the owner, since amber is
// only that; and so a miss is owed, which is drawn in amber, only while the
// routine's issue needs the owner and no run has come since.
export function marks(routine: Routine, now: number): Day[] {
  const days = judgedDays(routine, now);
  if (routine.issue?.needs_you !== true) return days;
  for (let at = days.length - 1; at >= 0; at -= 1) {
    const day = days[at];
    if (day === undefined || day.mark === "" || day.mark === "unknown")
      continue;
    // A run ends a miss, so the issue is not about one before it.
    if (day.mark !== "miss") break;
    days[at] = { ...day, mark: "owed" };
  }
  return days;
}

function judgedDays(routine: Routine, now: number): Day[] {
  return inDays(now).map(({ start, end }): Day => {
    const label = DAYS[new Date(start).getDay()] ?? "";
    const runs = routine.runs.filter(
      (r) => r.slot_ms >= start && r.slot_ms < end,
    );
    const day = { label };
    if (runs.some((r) => r.state === "running")) {
      const amber = overran(routine, now) && routine.issue?.needs_you === true;
      return { ...day, mark: amber ? "run" : "going" };
    }
    const judged = runs.filter((r) => r.state !== "unknown");
    if (judged.length === 0)
      return { ...day, mark: runs.length > 0 ? "unknown" : "" };
    const ran = judged.filter(
      (r) => r.state === "ok" || r.state === "late",
    ).length;
    if (routine.schedule.period_minutes < DAY_MINUTES) {
      if (ran === 0) return { ...day, mark: "miss" };
      return { ...day, mark: ran >= 0.9 * judged.length ? "ok" : "late" };
    }
    if (ran === 0) return { ...day, mark: "miss" };
    return {
      ...day,
      mark: judged.some((r) => r.state === "late") ? "late" : "ok",
    };
  });
}

function dayWord(ms: number, now: number): string {
  if (ms >= midnight(now)) return "today";
  if (ms >= midnight(midnight(now) - 2 * H)) return "yesterday";
  return `on ${DAYS[new Date(ms).getDay()] ?? ""}`;
}

function evening(s: Schedule): boolean {
  const part = partOfDay(s.phase_minute);
  return part === "night" || part === "evening";
}

// What a day of the routine is called in its line: nights for one that runs
// at night or in the evening.
function unit(s: Schedule): [string, string] {
  if (s.weekdays === WEEKDAYS) return ["weekday", "weekdays"];
  return evening(s) ? ["night", "nights"] : ["day", "days"];
}

function hoursMinutes(ms: number): string {
  const minutes = Math.max(1, Math.round(ms / MIN));
  if (minutes < 60) return `${String(minutes)} min`;
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return rest === 0
    ? `${String(hours)} h`
    : `${String(hours)} h ${String(rest)} min`;
}

function daysAgo(ms: number, now: number): string {
  const days = Math.round((midnight(now) - midnight(ms)) / (24 * H));
  if (days <= 0) {
    const hours = Math.max(1, Math.round((now - ms) / H));
    return `${plural(hours, "hour")} ago`;
  }
  return days === 1 ? "yesterday" : `${String(days)} days ago`;
}

function list(words: string[]): string {
  if (words.length <= 1) return words.join("");
  return `${words.slice(0, -1).join(", ")} and ${words.at(-1) ?? ""}`;
}

// The line under a routine, in this order: an overrun, a run going now, a
// routine that has not run for two of its periods, the week's misses, a late
// last run, and otherwise how often it ran.
export function line(routine: Routine, now: number): string {
  const s = routine.schedule;
  const run = running(routine);
  if (run?.start_ms != null) {
    const going = hoursMinutes(now - run.start_ms);
    if (overran(routine, now)) {
      if (s.period_minutes < DAY_MINUTES) return `Still running after ${going}`;
      const which = evening(s) ? "Tonight’s" : "Today’s";
      return `${which} is still running after ${going}`;
    }
    return "Running now";
  }
  const { from } = reachFrame(now);
  const week = routine.runs.filter((r) => r.slot_ms >= from);
  const judged = week.filter((r) => r.state !== "unknown");
  const latest = judged.at(-1);
  if (latest === undefined) return "Watched from its next run";
  const last = routine.last_run;
  const period = Math.min(s.period_minutes, WEEK_MINUTES) * MIN;
  if (latest.state === "missed") {
    if (last?.start_ms == null) return "Has not run since it was learned";
    if (now - last.start_ms > 2 * period + s.tolerance_minutes * MIN)
      return `Last ran ${daysAgo(last.start_ms, now)}`;
  }
  const missed = judged.filter((r) => r.state === "missed");
  if (s.period_minutes < DAY_MINUTES) {
    if (missed.length > 0)
      return `Missed ${plural(missed.length, "run")} of ${String(judged.length)} this week`;
    const days = marks(routine, now).filter((d) => d.mark !== "");
    const full = days.filter((d) => d.mark === "ok").length;
    return full === days.length
      ? `Ran on each of the last ${plural(days.length, "day")}`
      : `Ran on ${String(full)} of the last ${plural(days.length, "day")}`;
  }
  if (s.period_minutes === WEEK_MINUTES)
    return missed.length > 0 ? "Missed this week" : "Ran this week";
  const [one, many] = unit(s);
  const ran = judged.length - missed.length;
  const of = `ran ${String(ran)} of the last ${plural(judged.length, one, many)}`;
  if (missed.length > 0) {
    const when =
      missed.length > 2
        ? `${String(missed.length)} times`
        : list(missed.map((r) => dayWord(r.slot_ms, now)));
    return `Missed ${when}; ${of}`;
  }
  if (
    latest.state === "late" &&
    latest.start_ms !== null &&
    latest.end_ms !== null
  ) {
    const took = plural(
      Math.round((latest.end_ms - latest.start_ms) / MIN),
      "minute",
    );
    const when =
      evening(s) && latest.slot_ms >= midnight(now) - 26 * H
        ? "last night"
        : dayWord(latest.slot_ms, now);
    return `Took ${took} ${when}; it usually takes ${String(routine.usual_minutes)}`;
  }
  return of.charAt(0).toUpperCase() + of.slice(1);
}

// The dots' row for a screen reader: "Ran on 6 of the last 7 days, missed
// Tuesday".
export function marksLabel(days: Day[]): string {
  const due = days.filter(
    (d) =>
      d.mark !== "" &&
      d.mark !== "unknown" &&
      d.mark !== "run" &&
      d.mark !== "going",
  );
  const ran = due.filter((d) => d.mark === "ok" || d.mark === "late");
  const missed = due
    .filter((d) => d.mark === "miss" || d.mark === "owed")
    .map((d) => d.label);
  const going = days.some((d) => d.mark === "run" || d.mark === "going");
  let said = `Ran on ${String(ran.length)} of the last ${plural(due.length, "day")}`;
  if (missed.length > 0) said += `, missed ${list(missed)}`;
  if (going) said += ", running now";
  if (days.some((d) => d.mark === "unknown"))
    said += ", and could not tell on a day its logs were not read";
  return said;
}

// The week the dots cover, as the panel's heading says it: "Fri to Thu".
export function weekWords(now: number): string {
  const days = inDays(now);
  const short = (ms: number) => (DAYS[new Date(ms).getDay()] ?? "").slice(0, 3);
  const first = days[0];
  const last = days.at(-1);
  return first === undefined || last === undefined
    ? ""
    : `${short(first.start)} to ${short(last.start)}`;
}
