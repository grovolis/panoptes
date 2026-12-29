import { lasting } from "../format";
import { byNetwork } from "../networks";
import type { Ref } from "../today/model";
import {
  type Choice,
  midnightOf,
  type Range,
  type TimelineEvent,
  weekday,
} from "./model";

export const WINDOW = "/api/events/window";

const MIN = 60_000;
const H = 60 * MIN;
const DAY = 24 * H;

export type Host = { id: number; name: string; network: string | null };

export type WindowBody = {
  now_ms: number;
  from_ms: number;
  to_ms: number;
  kept_since_ms: number;
  cut: boolean;
  hosts: Host[];
  events: TimelineEvent[];
};

// The spans a window can have, in hours: what − and + step along.
export const SPANS = [1, 3, 6, 12, 24, 72, 168] as const;
export type Span = (typeof SPANS)[number];

// What the lanes show, as the address holds it: how long a window and, once
// moved off now, when it ends.
export type Lanes = { span: Span; to: number | null };

// How long a window is where the address says nothing: a day beside today's
// list, and beside a longer one the most the hub gives at once.
function usualSpan(range: string | null): Span {
  const longer: Range[] = ["7d", "30d", "all"];
  return (longer as (string | null)[]).includes(range) ? 168 : 24;
}

export function lanesOf(query: URLSearchParams): Lanes {
  const span = Number(query.get("span"));
  const to = query.get("to");
  return {
    span: (SPANS as readonly number[]).includes(span)
      ? (span as Span)
      : usualSpan(query.get("range")),
    to: to !== null && /^\d{1,15}$/.test(to) ? Number(to) : null,
  };
}

// A phone shows a day at a time; the address keeps what a wide window chose.
export function shownLanes(lanes: Lanes, phone: boolean): Lanes {
  return phone ? { span: 24, to: lanes.to } : lanes;
}

// The window's two ends. One that follows now is taken to the minute, so that
// a window read again within the minute is answered from what the hub
// remembers.
export function boundsOf(lanes: Lanes, now: number): [number, number] {
  const to = lanes.to ?? now - (now % MIN);
  return [to - lanes.span * H, to];
}

export function windowPath(choice: Choice, lanes: Lanes, now: number): string {
  const [from, to] = boundsOf(lanes, now);
  const query = new URLSearchParams({
    from_ms: String(from),
    to_ms: String(to),
  });
  if (choice.kind !== "all") query.set("kind", choice.kind);
  if (choice.host !== null) query.set("source_id", String(choice.host));
  if (choice.service !== null) query.set("stream_id", String(choice.service));
  return `${WINDOW}?${query.toString()}`;
}

// What a window's path asks for beside its two ends.
export function filterOf(path: string): string {
  const query = new URLSearchParams(path.split("?")[1]);
  query.delete("from_ms");
  query.delete("to_ms");
  return query.toString();
}

// Earlier and Later move half a window; neither goes past now or before what
// the hub keeps.
export function moved(
  lanes: Lanes,
  by: -1 | 1,
  now: number,
  keptSince: number,
): Lanes {
  const [, to] = boundsOf(lanes, now);
  const span = lanes.span * H;
  const next = Math.max(keptSince + span, to + (by * span) / 2);
  return { span: lanes.span, to: next >= now ? null : Math.round(next) };
}

// The next span along the ladder, centred on `around` when it is in view, so
// that what was chosen stays in the window.
export function zoomed(
  lanes: Lanes,
  by: -1 | 1,
  now: number,
  keptSince: number,
  around: number | null,
): Lanes {
  const at = SPANS.indexOf(lanes.span);
  const span = SPANS[Math.min(SPANS.length - 1, Math.max(0, at + by))] ?? 24;
  if (span === lanes.span) return lanes;
  const [from, to] = boundsOf(lanes, now);
  const centre =
    around !== null && around >= from && around <= to
      ? around
      : (from + to) / 2;
  const end = Math.max(keptSince + span * H, centre + (span * H) / 2);
  return { span, to: end >= now ? null : Math.round(end) };
}

export type Tone =
  | "needs"
  | "on"
  | "quiet"
  | "silent"
  | "maint"
  | "down"
  | "spike"
  | "alert"
  | "new"
  | "gone"
  | "upd";

// Weakest first: a host's lane draws in this order, so the strongest is on top.
const STRENGTH: Tone[] = [
  "silent",
  "quiet",
  "spike",
  "on",
  "maint",
  "down",
  "needs",
  "gone",
  "new",
  "upd",
  "alert",
];

export type Mark = {
  key: string;
  event: TimelineEvent;
  tone: Tone;
  host: number;
  stream: Ref | null;
  start: number;
  // Null for what happened at a moment.
  end: number | null;
};

function spellTone(event: TimelineEvent): Tone {
  const { spell, issue } = event;
  if (event.kind === "service_silent") return "silent";
  if (spell === null || spell === undefined || issue === null || !spell.latest)
    return "quiet";
  if (issue.bucket === "needs") return "needs";
  if (issue.bucket !== null && issue.bucket !== "stopped") return "on";
  return "quiet";
}

const POINTS: Record<string, Tone> = {
  alert_sent: "alert",
  service_new: "new",
  service_gone: "gone",
  service_updated: "upd",
};

// Each event as a mark, from when it began to when it ended, or to now while
// it goes on. A kind the page does not know is left out.
export function marksOf(events: TimelineEvent[], now: number): Mark[] {
  const marks: Mark[] = [];
  events.forEach((event, index) => {
    const base = {
      key: `${event.kind}:${String(event.at_ms)}:${String(index)}`,
      event,
      host: event.source.id,
      stream: event.stream,
      start: event.at_ms,
    };
    const point = POINTS[event.kind];
    if (point !== undefined) {
      marks.push({ ...base, tone: point, end: null });
      return;
    }
    switch (event.kind) {
      case "issue_new":
      case "issue_returned":
      case "service_silent": {
        if (event.spell === null || event.spell === undefined) return;
        const tone = spellTone(event);
        const going = tone === "needs" || tone === "on";
        const end = event.spell.end_ms ?? now;
        marks.push({ ...base, tone, end: going ? Math.max(end, now) : end });
        return;
      }
      case "maintenance":
        marks.push({
          ...base,
          tone: "maint",
          stream: null,
          end: event.until_ms ?? now,
        });
        return;
      case "host_unreachable":
        marks.push({
          ...base,
          tone: "down",
          stream: null,
          end: event.until_ms ?? now,
        });
        return;
      case "spike":
        marks.push({ ...base, tone: "spike", end: event.until_ms ?? now });
        return;
      default:
        return;
    }
  });
  return marks;
}

export type Lane = {
  key: string;
  host: Host;
  // Null for the host's own lane.
  stream: Ref | null;
  marks: Mark[];
};

export type LaneGroup = {
  network: string | null;
  rows: { lane: Lane; services: Lane[]; needs: boolean }[];
};

function byStrength(a: Mark, b: Mark): number {
  return (
    STRENGTH.indexOf(a.tone) - STRENGTH.indexOf(b.tone) || a.start - b.start
  );
}

// The hosts by network, each with its lane and, when opened, a lane for each
// of its services with something to draw.
export function lanesFrom(
  hosts: Host[],
  marks: Mark[],
  open: ReadonlySet<number>,
): LaneGroup[] {
  return byNetwork(hosts, () => false).map((group) => ({
    network: group.network,
    rows: group.hosts.map((host) => {
      const theirs = marks.filter((mark) => mark.host === host.id);
      const services = new Map<number, Ref>();
      for (const mark of theirs) {
        if (mark.stream !== null) services.set(mark.stream.id, mark.stream);
      }
      return {
        lane: {
          key: `h${String(host.id)}`,
          host,
          stream: null,
          marks: theirs
            .filter((mark) => mark.tone !== "silent")
            .sort(byStrength),
        },
        services: open.has(host.id)
          ? [...services.values()]
              .sort((a, b) =>
                a.name.localeCompare(b.name, "en-GB", { numeric: true }),
              )
              .map((stream) => ({
                key: `s${String(stream.id)}`,
                host,
                stream,
                marks: theirs
                  .filter((mark) => mark.stream?.id === stream.id)
                  .sort(byStrength),
              }))
          : [],
        needs: theirs.some((mark) => mark.tone === "needs"),
      };
    }),
  }));
}

function two(n: number): string {
  return String(n).padStart(2, "0");
}

export function clockOf(ms: number): string {
  const at = new Date(ms);
  return `${two(at.getHours())}:${two(at.getMinutes())}`;
}

// A day as a sentence says it: today, yesterday, a weekday within the week,
// else its date.
function dayWords(ms: number, now: number, short = false): string {
  const day = midnightOf(ms);
  const today = midnightOf(now);
  if (day === today) return "today";
  if (day === midnightOf(today - 1)) return "yesterday";
  const name = weekday(ms);
  if (today - day < 7 * DAY) return short ? name.slice(0, 3) : name;
  const at = new Date(ms);
  return `${name.slice(0, 3)} ${String(at.getDate())}`;
}

function capital(words: string): string {
  return words.charAt(0).toUpperCase() + words.slice(1);
}

export function whenOf(ms: number, now: number): string {
  return `${dayWords(ms, now)} ${clockOf(ms)}`;
}

export function windowWords(from: number, to: number, now: number): string {
  return `${capital(whenOf(from, now))} to ${whenOf(to, now)}`;
}

export type Tick = { at: number; words: string };

const STEPS: [number, number][] = [
  [2 * H, 15 * MIN],
  [6 * H, H],
  [12 * H, 2 * H],
  [24 * H, 3 * H],
  [72 * H, 12 * H],
];

// Where the time is written across the top: a step that suits the span, on
// the local clock; a window of a day or more names each day at its midnight.
export function ticksOf(from: number, to: number, now: number): Tick[] {
  const span = to - from;
  const step = STEPS.find(([most]) => span <= most)?.[1] ?? DAY;
  const ticks: Tick[] = [];
  // Stepped on the local clock, which a change of the clocks moves.
  const at = new Date(from);
  at.setSeconds(0, 0);
  if (step >= DAY) at.setHours(0, 0);
  else {
    const minutes = at.getHours() * 60 + at.getMinutes();
    const stepMin = step / MIN;
    const next = Math.ceil(minutes / stepMin) * stepMin;
    at.setHours(0, next);
  }
  while (at.getTime() < from) {
    if (step >= DAY) at.setDate(at.getDate() + 1);
    else at.setTime(at.getTime() + step);
  }
  for (; at.getTime() < to;) {
    const ms = at.getTime();
    const midnight = at.getHours() === 0 && at.getMinutes() === 0;
    ticks.push({
      at: ms,
      words:
        span >= 24 * H && midnight
          ? capital(dayWords(ms, now, true))
          : clockOf(ms),
    });
    if (step >= DAY) at.setDate(at.getDate() + 1);
    else {
      const minutes = at.getHours() * 60 + at.getMinutes() + step / MIN;
      at.setHours(0, minutes);
    }
  }
  return ticks;
}

const NEAR = 30 * MIN;
const MOST_AROUND = 8;

export type Around = { mark: Mark; words: string };

// What was chosen, as what else was going on is found from it: its key is no
// mark's where the lanes do not draw it.
export type Moment = Pick<Mark, "key" | "host" | "start">;

// What else was going on when something began: what began within half an hour
// of it, or was going on through its start, nearest first.
export function aroundOf(chosen: Moment, marks: Mark[], now: number): Around[] {
  return marks
    .filter(
      (mark) =>
        mark.key !== chosen.key &&
        (Math.abs(mark.start - chosen.start) <= NEAR ||
          (mark.start < chosen.start &&
            mark.end !== null &&
            mark.end >= chosen.start)),
    )
    .sort(
      (a, b) =>
        Math.abs(a.start - chosen.start) - Math.abs(b.start - chosen.start) ||
        a.key.localeCompare(b.key),
    )
    .slice(0, MOST_AROUND)
    .map((mark) => {
      const minutes = Math.round((mark.start - chosen.start) / MIN);
      const words =
        minutes === 0
          ? "Same minute"
          : Math.abs(mark.start - chosen.start) <= NEAR
            ? `${String(Math.abs(minutes))} min ${minutes < 0 ? "before" : "after"}`
            : midnightOf(mark.start) === midnightOf(chosen.start)
              ? `Since ${clockOf(mark.start)}`
              : `Since ${whenOf(mark.start, now)}`;
      return { mark, words };
    });
}

const CHANGES: Tone[] = ["upd", "maint", "new", "gone", "down"];

// The last change to what a host runs before a moment, within the window.
export function changeBefore(chosen: Moment, marks: Mark[]): Mark | null {
  return (
    marks
      .filter(
        (mark) =>
          mark.host === chosen.host &&
          mark.key !== chosen.key &&
          CHANGES.includes(mark.tone) &&
          mark.start < chosen.start,
      )
      .sort((a, b) => b.start - a.start)[0] ?? null
  );
}

// When it was and how long it lasted, a chip for each on its sheet.
export function spanParts(mark: Mark, now: number): string[] {
  const { event } = mark;
  const spell = event.spell ?? null;
  if (mark.end === null) return [`At ${whenOf(mark.start, now)}`];
  // The clock alone would say that it ended the day it began.
  const until = (ms: number) =>
    midnightOf(ms) === midnightOf(mark.start) ? clockOf(ms) : whenOf(ms, now);
  if (spell !== null && spell.end_ms !== null && !spell.exact) {
    const hour = spell.end_ms - H;
    return [
      `From ${whenOf(mark.start, now)}`,
      `Last seen between ${until(hour)} and ${clockOf(spell.end_ms)}`,
    ];
  }
  const going =
    mark.tone === "needs" ||
    mark.tone === "on" ||
    ((mark.tone === "silent" ||
      mark.tone === "maint" ||
      mark.tone === "down" ||
      mark.tone === "spike") &&
      (spell?.end_ms ?? event.until_ms) === null);
  if (going)
    return [
      `Since ${whenOf(mark.start, now)}`,
      `${lasting(mark.start, now)} so far`,
    ];
  return [
    `${capital(whenOf(mark.start, now))} to ${until(mark.end)}`,
    lasting(mark.start, mark.end),
  ];
}

// The newest mark that still needs the owner, which the page opens on.
export function firstChosen(marks: Mark[]): Mark | null {
  return (
    marks
      .filter((mark) => mark.tone === "needs")
      .sort((a, b) => b.start - a.start)[0] ?? null
  );
}

// The page's address: the list's choice, with the lanes' window where it is
// not the usual one beside that list.
export function pageAddress(base: string, lanes: Lanes): string {
  const [path = "/timeline", asked = ""] = base.split("?");
  const query = new URLSearchParams(asked);
  if (lanes.span !== usualSpan(query.get("range")))
    query.set("span", String(lanes.span));
  if (lanes.to !== null) query.set("to", String(lanes.to));
  const search = query.toString();
  return search === "" ? path : `${path}?${search}`;
}
