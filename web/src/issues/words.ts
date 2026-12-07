import { type Level, shade, type StripCell } from "../charts";
import { clock, count } from "../format";
import type { Kind } from "../ui";
import type { TabName } from "./address";
import type { IssueRow } from "./issue";

// The hub's groups of open issues, which the tabs gather: what still happens
// and what can wait are both Ongoing.
export type Bucket = "needs" | "live" | "wait" | "stopped" | "aside";

const H = 3_600_000;
const DAY = 24 * H;
const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

function two(n: number): string {
  return String(n).padStart(2, "0");
}

function startOfDay(ms: number): number {
  const at = new Date(ms);
  return new Date(at.getFullYear(), at.getMonth(), at.getDate()).getTime();
}

// The time of day alone, as a chart's ticks and a cell's words say an hour.
export function hhmm(ms: number): string {
  const at = new Date(ms);
  return `${two(at.getHours())}:${two(at.getMinutes())}`;
}

// "19:10" today, "Tue 02:40" within the week, else the date.
export function dayClock(ms: number, now: number): string {
  const today = startOfDay(now);
  if (ms >= today) return hhmm(ms);
  if (ms >= today - 6 * DAY) {
    return `${WEEKDAYS[new Date(ms).getDay()] ?? ""} ${hhmm(ms)}`;
  }
  return clock(ms, now);
}

// Since when, in as few words as a narrow column holds: the time today, the
// day within the week, and before that how many days.
export function sinceWords(ms: number, now: number): string {
  const today = startOfDay(now);
  if (ms >= today - 6 * DAY) return dayClock(ms, now);
  return `${count(Math.round((today - startOfDay(ms)) / DAY))} days`;
}

// When last, likewise: "now" within a few minutes, and "ago" once it is days.
export function lastWords(ms: number, now: number): string {
  if (now - ms < 3 * 60_000) return "now";
  const since = sinceWords(ms, now);
  return since.endsWith(" days") ? `${since} ago` : since;
}

// What the page calls an issue: the model's name for the problem when it
// gave one, else the pattern's own title. Either way it is shown as text.
export function issueName(issue: {
  title: string;
  topic: string | null;
}): string {
  return issue.topic !== null && issue.topic !== "" ? issue.topic : issue.title;
}

// "worker on web-1", or the host alone for what is true of all of it.
export function placeOf(issue: Pick<IssueRow, "source" | "stream">): string {
  return issue.stream === null
    ? issue.source.name
    : `${issue.stream.name} on ${issue.source.name}`;
}

export function tabOf(issue: {
  status: string;
  bucket?: string | null;
}): TabName {
  if (issue.status === "resolved") return "resolved";
  switch (issue.bucket) {
    case "needs":
      return "needs";
    case "stopped":
      return "quiet";
    case "aside":
      return "aside";
    default:
      return "ongoing";
  }
}

// Why an issue needs the owner, where its status says.
const NEEDS: Record<string, string> = {
  new: "New",
  worse: "Worse",
  returned: "Came back",
  untriaged: "Not assessed yet",
};

function asideWord(issue: IssueRow): string {
  if (issue.muted) return "Muted";
  if ((issue.pin ?? issue.stream_pin) === "ignore") return "Set to Noise";
  if (issue.severity === "ignore") return "Judged harmless";
  return "Set aside";
}

// An issue's state as a mark and a word: what it asks of the owner, never
// its log level.
export function stateOf(issue: IssueRow): [Kind, string] {
  switch (tabOf(issue)) {
    case "resolved":
      return ["resolved", "Resolved"];
    case "needs":
      return issue.hard_rule
        ? ["serious", "Serious"]
        : ["needs", NEEDS[issue.status] ?? "Needs you"];
    case "ongoing":
      return ["ongoing", "Ongoing"];
    case "quiet":
      return ["quiet", "Gone quiet"];
    case "aside":
      return ["aside", asideWord(issue)];
  }
}

// What the hours of a day hold of a problem, for its rate and its strip: its
// lead's own, or for several patterns their sum.
export type Day = {
  last_day: number[];
  present: boolean[] | null;
  baseline_per_hour: number | null;
};

// A usual rate as a figure to set beside the hour's own: whole from ten up,
// to one place below it.
function perHour(usual: number): string {
  if (usual >= 9.95) return count(Math.round(usual));
  if (usual < 0.05) return usual <= 0 ? "0" : "under 0.1";
  return String(Math.round(usual * 10) / 10);
}

// The rate now against the usual one, in two short lines. An observation is
// a condition that holds or does not, so it says for how many hours it held.
export function rateLines(day: Day, tab: TabName): [string, string] {
  if (day.present !== null) {
    const held = day.present.filter(Boolean).length;
    if (held === 0) return ["None in 24 h", ""];
    return [
      held >= day.present.length ? "All day" : `${count(held)} of 24 h`,
      "",
    ];
  }
  const usual = day.baseline_per_hour;
  // With no usual rate yet the second line has nothing true to add.
  const usually = usual === null ? "" : `usually ${perHour(usual)}`;
  if (tab === "quiet" || tab === "resolved") {
    const total = day.last_day.reduce((sum, n) => sum + n, 0);
    return [total === 0 ? "None in 24 h" : `${count(total)} in 24 h`, ""];
  }
  const hour = day.last_day.at(-1) ?? 0;
  // An issue still under way that missed the hour is rare, not absent.
  return [hour === 0 ? "Under 1 an hour" : `${count(hour)} an hour`, usually];
}

function hourOf(firstHourMs: number, at: number): string {
  return hhmm(firstHourMs + at * H);
}

// The start of the first of the 24 clock hours a row's day holds.
export function firstHour(now: number): number {
  return now - (now % H) - 23 * H;
}

// A problem's 24 hours as cells: shaded by how far each hour is above the
// usual rate, and amber from the hour it began to need the owner.
export function dayCells(
  day: Day,
  now: number,
  needsFrom: number | null,
): StripCell[] {
  const first = firstHour(now);
  const from = needsFrom === null ? null : Math.floor((needsFrom - first) / H);
  return Array.from({ length: 24 }, (_, at) => {
    const seen = day.present === null ? (day.last_day[at] ?? 0) : 0;
    const held = day.present?.[at] === true;
    // A condition that held has no count to weigh against a usual one.
    const level: Level = held ? 3 : shade(seen, day.baseline_per_hour);
    if (level === 0) return {};
    return {
      level,
      amber: from !== null && at >= from,
      tip: held
        ? `${hourOf(first, at)}. It held`
        : `${hourOf(first, at)}. ${count(seen)} seen`,
    };
  });
}

// In words what the cells draw, for a screen reader.
export function dayWords(day: Day): string {
  if (day.present !== null) {
    const held = day.present.filter(Boolean).length;
    return `Last 24 hours: it held in ${count(held)} of them`;
  }
  const total = day.last_day.reduce((sum, n) => sum + n, 0);
  const hours = day.last_day.filter((n) => n > 0).length;
  return total === 0
    ? "Last 24 hours: not seen"
    : `Last 24 hours: seen ${count(total)} times in ${count(hours)} of them`;
}
