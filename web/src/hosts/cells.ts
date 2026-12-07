import { type Level, shade, type StripCell } from "../charts";
import { clock, count, plural } from "../format";
import { lasted } from "./model";
import type { HostReach, HoursBody, Stretch, TroubleBody } from "./views";

const H = 3_600_000;
const DAYS = [
  "Sunday",
  "Monday",
  "Tuesday",
  "Wednesday",
  "Thursday",
  "Friday",
  "Saturday",
];
const MONTHS = [
  "January",
  "February",
  "March",
  "April",
  "May",
  "June",
  "July",
  "August",
  "September",
  "October",
  "November",
  "December",
];

// What the matrix's strips cover: a cell an hour, a cell for six hours or a
// cell a day.
export type Period = "24h" | "7d" | "30d";
export type Measure = "trouble" | "volume";

export const PERIODS: readonly (readonly [Period, string])[] = [
  ["24h", "24 hours"],
  ["7d", "7 days"],
  ["30d", "30 days"],
];

const LAST: Record<Period, string> = {
  "24h": "the last 24 hours",
  "7d": "the last 7 days",
  "30d": "the last 30 days",
};

export function periodWords(period: Period): string {
  return LAST[period];
}

// The time one cell covers, its end not included.
export type Span = { start: number; end: number };

// Midnight where the page is, `back` days before today's, counted by the
// calendar so that a day of 23 or 25 hours falls right.
function dayStart(now: number, back: number): number {
  const at = new Date(now);
  return new Date(
    at.getFullYear(),
    at.getMonth(),
    at.getDate() - back,
  ).getTime();
}

function days(now: number, n: number): Span[] {
  return Array.from({ length: n }, (_, d) => ({
    start: dayStart(now, n - 1 - d),
    end: dayStart(now, n - 2 - d),
  }));
}

// The cells of a period, oldest first. The hours are the hub's own, the
// current one last; the six-hour cells and the days are the page's, the
// current day last, so that part of it has yet to come.
export function spansOf(period: Period, now: number): Span[] {
  if (period === "24h") {
    const current = now - (now % H);
    return Array.from({ length: 24 }, (_, k) => {
      const start = current - (23 - k) * H;
      return { start, end: start + H };
    });
  }
  if (period === "30d") return days(now, 30);
  return days(now, 7).flatMap((day) =>
    [0, 1, 2, 3].map((q) => ({
      start: day.start + q * 6 * H,
      // The last takes what is left of a day the clocks changed in.
      end: q === 3 ? day.end : day.start + (q + 1) * 6 * H,
    })),
  );
}

function two(n: number): string {
  return String(n).padStart(2, "0");
}

function time(ms: number): string {
  const at = new Date(ms);
  return `${two(at.getHours())}:${two(at.getMinutes())}`;
}

function shortDay(ms: number): string {
  return (DAYS[new Date(ms).getDay()] ?? "").slice(0, 3);
}

export type AxisLabel = { words: string; span: number };

// The words over the strips' column: each covers `span` cells.
export function axisOf(period: Period, spans: Span[]): AxisLabel[] {
  const every = period === "24h" ? 6 : period === "7d" ? 4 : 10;
  const found: AxisLabel[] = [];
  for (let k = 0; k < spans.length; k += every) {
    const start = spans[k]?.start ?? 0;
    const at = new Date(start);
    found.push({
      span: every,
      words:
        period === "24h"
          ? time(start)
          : period === "7d"
            ? shortDay(start)
            : `${String(at.getDate())} ${(MONTHS[at.getMonth()] ?? "").slice(0, 3)}`,
    });
  }
  return found;
}

// When a cell was, as its tooltip begins.
export function when(period: Period, span: Span, now: number): string {
  if (period === "24h") return clock(span.start, now);
  if (period === "7d") {
    return `${shortDay(span.start)} ${time(span.start)} to ${time(span.end)}`;
  }
  const at = new Date(span.start);
  return `${DAYS[at.getDay()] ?? ""} ${String(at.getDate())} ${MONTHS[at.getMonth()] ?? ""}`;
}

// The cell a moment falls in, or -1 outside them all.
function cellAt(spans: Span[], at: number): number {
  let low = 0;
  let high = spans.length - 1;
  while (low <= high) {
    const mid = (low + high) >> 1;
    const span = spans[mid];
    if (span === undefined) return -1;
    if (at < span.start) high = mid - 1;
    else if (at >= span.end) low = mid + 1;
    else return mid;
  }
  return -1;
}

// How many of a cell's hours have passed: all of an earlier one's, and the
// current one's so far, never fewer than one.
function hoursPassed(span: Span, now: number): number {
  const end = Math.min(span.end, now - (now % H) + H);
  return Math.max(1, Math.round((end - span.start) / H));
}

// What the issues of one host or one service came to in a cell: the highest
// shade among them, whether one of them needed the owner then, their names,
// and the windows of maintenance that explained others.
export type Sum = {
  level: Level;
  amber: boolean;
  names: string[];
  windows: string[];
};

export type TroubleIndex = {
  sources: Map<number, Sum[]>;
  streams: Map<number, Sum[]>;
};

function sumsOf<K>(map: Map<K, Sum[]>, key: K, cells: number): Sum[] {
  let found = map.get(key);
  if (found === undefined) {
    found = Array.from({ length: cells }, () => ({
      level: 0,
      amber: false,
      names: [],
      windows: [],
    }));
    map.set(key, found);
  }
  return found;
}

// The hours the hub sent laid on a period's cells, for every host and every
// service at once. An issue's cell is shaded by how far what was seen is
// above its usual rate over the cell's hours, and amber from the time the
// issue has needed the owner.
export function indexTrouble(
  body: TroubleBody,
  spans: Span[],
  now: number,
): TroubleIndex {
  const index: TroubleIndex = { sources: new Map(), streams: new Map() };
  const cellOf = (offset: number) =>
    cellAt(spans, body.first_hour_ms + offset * H);
  for (const issue of body.issues) {
    const seen = new Map<number, number>();
    issue.seen.forEach((offset, i) => {
      const k = cellOf(offset);
      if (k >= 0) seen.set(k, (seen.get(k) ?? 0) + (issue.counts[i] ?? 1));
    });
    if (seen.size === 0) continue;
    const name =
      issue.topic !== null && issue.topic !== "" ? issue.topic : issue.title;
    const rows = [sumsOf(index.sources, issue.source.id, spans.length)];
    if (issue.stream !== null) {
      rows.push(sumsOf(index.streams, issue.stream.id, spans.length));
    }
    for (const [k, n] of seen) {
      const span = spans[k];
      if (span === undefined) continue;
      const usual =
        issue.baseline_per_hour === null
          ? null
          : issue.baseline_per_hour * hoursPassed(span, now);
      const level = shade(n, usual);
      const amber =
        issue.needs_from_ms !== null && span.end > issue.needs_from_ms;
      for (const row of rows) {
        const sum = row[k];
        if (sum === undefined) continue;
        if (level > sum.level) sum.level = level;
        if (amber) sum.amber = true;
        if (!sum.names.includes(name)) sum.names.push(name);
      }
    }
  }
  for (const window of body.maintenance) {
    const rows = [sumsOf(index.sources, window.source.id, spans.length)];
    if (window.stream !== null) {
      rows.push(sumsOf(index.streams, window.stream.id, spans.length));
    }
    for (const k of new Set(window.seen.map(cellOf))) {
      for (const row of rows) {
        const sum = row[k];
        if (sum !== undefined && !sum.windows.includes(window.words)) {
          sum.windows.push(window.words);
        }
      }
    }
  }
  return index;
}

function overlap(
  stretches: Stretch[],
  from: number,
  to: number,
  now: number,
): number {
  let ms = 0;
  for (const stretch of stretches) {
    const start = Math.max(stretch.start_ms, from);
    const end = Math.min(stretch.end_ms ?? now, to);
    if (end > start) ms += end - start;
  }
  return ms;
}

// A sentence's worth of words without its stop, so that a list of them can
// be joined with stops.
function bare(words: string): string {
  return words.replace(/[.\s]+$/, "");
}

function named(names: string[]): string {
  const shown = names.slice(0, 2).map(bare).join("; ");
  return names.length > 2
    ? `${shown} and ${count(names.length - 2)} more`
    : shown;
}

export type Update = { at_ms: number; words: string };

// A host's or a service's trouble over a period, a cell for each span. A cell
// is striped when the host was out of reach for most of it, or for any of it
// with nothing else seen, so that a short outage never hides the trouble
// beside it; the tooltip says how long either way. A cell that says anything
// links to the issues of the host or service.
export function troubleCells(props: {
  period: Period;
  spans: Span[];
  now: number;
  sums: Sum[] | undefined;
  reach: HostReach | undefined;
  updates: Update[];
  href?: string;
}): StripCell[] {
  const { period, spans, now, sums, reach } = props;
  return spans.map((span, k) => {
    if (span.start > now) return {};
    const end = Math.min(span.end, now);
    const sum = sums?.[k];
    const level: Level = sum === undefined ? 0 : sum.amber ? 4 : sum.level;
    const out = overlap(reach?.outages ?? [], span.start, end, now);
    const windows = sum?.windows ?? [];
    const work =
      windows.length > 0 ||
      overlap(reach?.maintenance ?? [], span.start, end, now) > 0;
    const updates = props.updates.filter(
      (u) => u.at_ms >= span.start && u.at_ms < span.end,
    );
    const said: string[] = [];
    if (out > 0) {
      said.push(
        out >= end - span.start
          ? "Out of reach"
          : `Out of reach for ${lasted(out)}`,
      );
    }
    if (work) {
      said.push(
        windows.length > 0
          ? `Maintenance: ${windows.map(bare).join("; ")}`
          : "Maintenance",
      );
    }
    for (const update of updates) said.push(bare(update.words));
    if (sum !== undefined && sum.names.length > 0) said.push(named(sum.names));
    if (said.length === 0) return {};
    const cell: StripCell = {
      level,
      tip: [when(period, span, now), ...said].join(". "),
    };
    if (sum?.amber === true) cell.amber = true;
    if (out > 0 && (level === 0 || out * 2 >= end - span.start)) {
      cell.down = true;
    }
    if (work) cell.maint = true;
    if (updates.length > 0) cell.changed = true;
    if (props.href !== undefined) cell.href = props.href;
    return cell;
  });
}

const UNITS: Record<Period, string> = {
  "24h": "in {n} of the last 24 hours",
  "7d": "in {n} of the 28 six-hour periods of the last 7 days",
  "30d": "on {n} of the last 30 days",
};

// The strip in words, for a screen reader: how much of the period had
// trouble, how much of it the host was out of reach, and whether anything
// there needs the owner.
export function troubleWords(cells: StripCell[], period: Period): string {
  const troubled = cells.filter((c) => (c.level ?? 0) > 0).length;
  const down = cells.filter((c) => c.down === true).length;
  const said =
    troubled === 0
      ? `No trouble in ${LAST[period]}`
      : `Trouble ${UNITS[period].replace("{n}", count(troubled))}`;
  const out = down === 0 ? "" : `, out of reach in ${count(down)} of them`;
  const needs = cells.some((c) => c.amber === true) ? ", needs you" : "";
  return `${said}${out}${needs}`;
}

// A cell's shade by its share of the row's busiest, so that a row shows the
// shape of its day whether it reads ten lines an hour or ten thousand.
function volumeLevel(lines: number, busiest: number): Level {
  if (lines <= 0 || busiest <= 0) return 0;
  const share = lines / busiest;
  return share <= 0.1
    ? 1
    : share <= 0.3
      ? 2
      : share <= 0.55
        ? 3
        : share <= 0.8
          ? 4
          : 5;
}

// The lines read in each cell, for one stream of the host's or, with no
// stream named, for all of them; null where the hours hold none of the
// streams asked for.
export function volumeOf(
  body: HoursBody | undefined,
  streams: number[] | null,
  spans: Span[],
): number[] | null {
  if (body === undefined) return null;
  const wanted = body.streams.filter(
    (s) => streams === null || streams.includes(s.id),
  );
  if (streams !== null && wanted.length === 0) return null;
  const lines = spans.map(() => 0);
  for (const stream of wanted) {
    stream.events.forEach((n, offset) => {
      const k = cellAt(spans, body.first_hour_ms + offset * H);
      if (k >= 0) lines[k] = (lines[k] ?? 0) + n;
    });
  }
  return lines;
}

export function volumeCells(
  lines: number[] | null,
  period: Period,
  spans: Span[],
  now: number,
): StripCell[] {
  const busiest = Math.max(0, ...(lines ?? []));
  return spans.map((span, k) => {
    const n = lines?.[k] ?? 0;
    if (span.start > now || n <= 0) return {};
    return {
      level: volumeLevel(n, busiest),
      tip: `${when(period, span, now)}. ${plural(n, "line")}`,
    };
  });
}

export function volumeWords(lines: number[] | null, period: Period): string {
  if (lines === null) return `The lines read in ${LAST[period]} are not known`;
  const total = lines.reduce((sum, n) => sum + n, 0);
  return total === 0
    ? `No lines read in ${LAST[period]}`
    : `${plural(total, "line")} read in ${LAST[period]}`;
}

// The last 24 of a stream's hours, oldest first, for its bars; null when the
// read does not hold the stream.
export function lastDay(
  body: HoursBody | undefined,
  stream: number,
): number[] | null {
  const events = body?.streams.find((s) => s.id === stream)?.events;
  if (events === undefined) return null;
  const day = events.slice(-24);
  return [...Array.from({ length: 24 - day.length }, () => 0), ...day];
}

// A host's reach over the week, a cell for six hours: striped where it was
// out of reach for any of the cell, hatched for maintenance, and filled
// where it was in reach throughout.
export function reachCells(
  spans: Span[],
  reach: HostReach | undefined,
  now: number,
  since: number | undefined,
): StripCell[] {
  return spans.map((span) => {
    if (span.start > now || (since !== undefined && span.end <= since)) {
      return {};
    }
    const end = Math.min(span.end, now);
    const out = overlap(reach?.outages ?? [], span.start, end, now);
    const at = when("7d", span, now);
    if (out > 0) {
      return {
        down: true,
        tip: `${at}. Out of reach${out >= end - span.start ? "" : ` for ${lasted(out)}`}`,
      };
    }
    if (overlap(reach?.maintenance ?? [], span.start, end, now) > 0) {
      return { maint: true, tip: `${at}. Maintenance` };
    }
    return { level: 3 };
  });
}

// How many of the hub's clock hours a read must ask for to reach back to a
// moment, the current hour included, and no more than the hub gives.
export function hoursBack(from: number, now: number, most: number): number {
  const current = now - (now % H);
  return Math.max(1, Math.min(most, Math.ceil((current + H - from) / H)));
}
