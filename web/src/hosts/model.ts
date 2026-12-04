import type { StreamView } from "../dashboard/dashboard";
import { count, midnight, plural, times } from "../format";

const H = 3_600_000;
const DAY = 24 * H;
const WEEK = 7 * DAY;
// A stream first seen within this of its host's first is one the hub found
// on its first read of the host, not one that appeared later.
const FIRST_READ = H;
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
  "Jan",
  "Feb",
  "Mar",
  "Apr",
  "May",
  "Jun",
  "Jul",
  "Aug",
  "Sep",
  "Oct",
  "Nov",
  "Dec",
];

export type HostChange = {
  at_ms: number;
  kind: string;
  first: boolean;
  stream: { id: number; name: string };
  image: string | null;
  from: string | null;
  to: string | null;
};

// How a service's state cell reads: `look` is anything but plain logging,
// which the page lists first and counts on its chip.
export type Look = "log" | "new" | "silent" | "gone";
export type ServiceState = { word: string; look: Look };

function two(n: number): string {
  return String(n).padStart(2, "0");
}

function time(at: Date): string {
  return `${two(at.getHours())}:${two(at.getMinutes())}`;
}

// "22:46" today, "Fri 21:02" this week, "14 Oct 10:05" before.
export function weekTime(ms: number, now: number, today = ""): string {
  const at = new Date(ms);
  if (ms >= midnight(now))
    return today === "" ? time(at) : `${today} ${time(at)}`;
  if (ms >= midnight(now) - 6 * DAY) {
    return `${(DAYS[at.getDay()] ?? "").slice(0, 3)} ${time(at)}`;
  }
  return `${String(at.getDate())} ${MONTHS[at.getMonth()] ?? ""} ${time(at)}`;
}

function dayName(ms: number, now: number): string {
  if (ms >= midnight(now)) return "today";
  if (ms >= midnight(now) - DAY) return "yesterday";
  return DAYS[new Date(ms).getDay()] ?? "";
}

// When the host's first streams were seen: its first read.
export function firstRead(streams: StreamView[]): number | null {
  const seen = streams
    .map((s) => s.first_seen_ms)
    .filter((ms): ms is number => ms !== undefined);
  return seen.length === 0 ? null : Math.min(...seen);
}

// Appeared this week, after the hub first read its host.
export function isNew(
  stream: StreamView,
  hostFirst: number | null,
  now: number,
): boolean {
  const first = stream.first_seen_ms;
  if (first === undefined || hostFirst === null) return false;
  return (
    first >= now - WEEK &&
    first > hostFirst + FIRST_READ &&
    stream.state !== "gone"
  );
}

function silentFor(lastMs: number | null, now: number): string {
  if (lastMs === null) return "Silent";
  const hours = Math.floor((now - lastMs) / H);
  if (hours < 1) return "Silent for under an hour";
  if (hours < 48) return `Silent for ${plural(hours, "hour")}`;
  return `Silent for ${plural(Math.floor(hours / 24), "day")}`;
}

const CHANGED_TODAY: Record<string, string> = {
  updated: "Updated today",
  image_changed: "New image today",
  created: "Recreated today",
};

const PLAIN: Record<string, string> = {
  reading: "Logging",
  attention: "Logging",
  unread: "Not read",
  not_read: "Not read yet",
  ignored: "Ignored",
  no_logs: "No logs",
};

// What the State column says: gone and silent from the hub's state, new
// from when the stream was first seen, and a change made today from the
// host's changes; anything else is how it is read.
export function serviceState(
  stream: StreamView,
  hostFirst: number | null,
  changes: HostChange[],
  now: number,
): ServiceState {
  if (stream.state === "gone") return { word: "Gone", look: "gone" };
  if (stream.state === "silent") {
    return { word: silentFor(stream.last_event_ms, now), look: "silent" };
  }
  if (isNew(stream, hostFirst, now)) {
    const first = stream.first_seen_ms ?? now;
    const day = dayName(first, now);
    return {
      word: day === "today" ? "New today" : `New since ${day}`,
      look: "new",
    };
  }
  const today = changes.find(
    (c) => c.stream.id === stream.id && c.at_ms >= midnight(now) && !c.first,
  );
  if (today !== undefined && Object.hasOwn(CHANGED_TODAY, today.kind)) {
    return { word: CHANGED_TODAY[today.kind] ?? "", look: "new" };
  }
  return { word: PLAIN[stream.state] ?? stream.state, look: "log" };
}

export type Counts = { new: number; silent: number; gone: number };

// What the roster's notes and the page's sentence count: the changes of a
// day are left to the host's own table.
export function hostCounts(streams: StreamView[], now: number): Counts {
  const first = firstRead(streams);
  return {
    new: streams.filter((s) => isNew(s, first, now)).length,
    silent: streams.filter((s) => s.state === "silent").length,
    gone: streams.filter((s) => s.state === "gone").length,
  };
}

// The page's sentence after the hosts and services: each part is a phrase
// to set in bold, then the words that follow it.
export function weekParts(counts: Counts): [string, string][] {
  const found: [string, string, number][] = [];
  if (counts.new > 0) found.push(["new", " this week", counts.new]);
  if (counts.silent > 0) found.push(["silent", "", counts.silent]);
  if (counts.gone > 0) found.push(["gone", "", counts.gone]);
  return found.map(([word, after, n], i) => {
    const verb = n === 1 ? "is" : "are";
    const what =
      i === 0 ? `${plural(n, "service")} ${verb}` : `${count(n)} ${verb}`;
    const joint =
      i === found.length - 1 ? "." : i === found.length - 2 ? " and " : ", ";
    return [`${what} ${word}`, `${after}${joint}`];
  });
}

export type Stretch = { from: number; to: number; kind: "gap" | "mnt" };
export type Reach = {
  stretches: Stretch[];
  days: { label: string; at: number }[];
  words: string;
};

// A period, or a window of maintenance, as the hub returns it; a period
// still going has no end.
export type Period = { start_ms: number; end_ms: number | null };
export type HostReach = {
  source_id: number;
  outages: Period[];
  maintenance: Period[];
};
export type ReachBody = { from_ms: number; now_ms: number; hosts: HostReach[] };

// The line's week: from midnight six days back to the coming midnight.
export function reachFrame(now: number): { from: number; to: number } {
  const from = midnight(midnight(now) - 6 * DAY + 2 * H);
  return { from, to: midnight(midnight(now) + DAY + 2 * H) };
}

// How long a period lasted, in the words the line ends with.
export function lasted(ms: number): string {
  const minutes = Math.max(1, Math.round(ms / 60_000));
  if (minutes < 60) return plural(minutes, "minute");
  const hours = Math.round(minutes / 60);
  if (hours < 48) return `about ${plural(hours, "hour")}`;
  return `about ${plural(Math.round(hours / 24), "day")}`;
}

function onDay(ms: number, now: number): string {
  const day = dayName(ms, now);
  return day === "today" || day === "yesterday" ? day : `on ${day}`;
}

// The latest period over within the week, how long it lasted and on which
// day ("40 minutes", "on Monday"); null when there was none or one is still
// going.
export function lastOutage(
  host: HostReach | undefined,
  now: number,
): { lasted: string; day: string } | null {
  const { from } = reachFrame(now);
  const periods = (host?.outages ?? []).filter(
    (p) => p.end_ms === null || p.end_ms >= from,
  );
  const last = periods.at(-1);
  if (last === undefined || last.end_ms === null) return null;
  return {
    lasted: lasted(last.end_ms - last.start_ms),
    day: onDay(last.start_ms, now),
  };
}

// The week's periods out of reach and windows of maintenance as stretches
// along the line, each a share of it, with each day named at its middle.
export function reachOf(host: HostReach | undefined, now: number): Reach {
  const { from, to } = reachFrame(now);
  const span = to - from;
  const share = (ms: number) => Math.min(1, Math.max(0, (ms - from) / span));
  const stretch = (p: Period, kind: Stretch["kind"]): Stretch => ({
    from: share(p.start_ms),
    to: share(p.end_ms ?? now),
    kind,
  });
  const inWeek = (p: Period) =>
    (p.end_ms === null || p.end_ms >= from) && p.start_ms <= to;
  const outages = (host?.outages ?? []).filter(inWeek);
  const stretches = [
    ...(host?.maintenance ?? []).filter(inWeek).map((p) => stretch(p, "mnt")),
    ...outages.map((p) => stretch(p, "gap")),
  ];
  const days: { label: string; at: number }[] = [];
  for (let start = from; start < to; start = midnight(start + DAY + 2 * H)) {
    const end = Math.min(midnight(start + DAY + 2 * H), to);
    days.push({
      label: (DAYS[new Date(start).getDay()] ?? "").slice(0, 3),
      at: ((start + end) / 2 - from) / span,
    });
  }
  const last = lastOutage(host, now);
  let words = "In reach all week";
  if (outages.at(-1)?.end_ms === null) words = "Out of reach now";
  else if (last !== null && outages.length > 1) {
    words = `Out of reach ${times(outages.length)} this week, last for ${last.lasted} ${last.day}`;
  } else if (last !== null) {
    words = `Out of reach for ${last.lasted} ${last.day}`;
  }
  return { stretches, days, words };
}

export type ChangeWords = { when: string; what: string; more: string };

export function changeWords(change: HostChange, now: number): ChangeWords {
  const name = change.stream.name;
  const when = weekTime(change.at_ms, now, "Today");
  switch (change.kind) {
    case "created":
      return change.first
        ? {
            when,
            what: `${name} appeared`,
            more: "A new container, watched from its first line.",
          }
        : {
            when,
            what: `${name} was recreated`,
            more:
              change.image === null
                ? "A new container in its place."
                : `A new container in its place, from ${change.image}.`,
          };
    case "image_changed":
      return {
        when,
        what: `${name} moved to another image`,
        more: change.image === null ? "" : `Now ${change.image}.`,
      };
    case "updated":
      return {
        when,
        what:
          change.from !== null && change.to !== null
            ? `${name} updated ${change.from} to ${change.to}`
            : `${name} updated`,
        more: "",
      };
    default:
      return { when, what: `${name} changed`, more: "" };
  }
}

export type SortKey = "look" | "name" | "state" | "rate" | "issues";
export type Sort = { key: SortKey; dir: 1 | -1 };

export type Service = { stream: StreamView; state: ServiceState };

// Those that changed or went silent first, then by open issues and lines.
export function sortServices(rows: Service[], sort: Sort): Service[] {
  const value = (r: Service): number | string => {
    switch (sort.key) {
      case "look":
        return (
          (r.state.look === "log" ? 1 : 0) * 1e12 -
          r.stream.open_issues * 1e6 -
          r.stream.events_per_hour
        );
      case "name":
        return r.stream.name.toLocaleLowerCase("en-GB");
      case "state":
        return `${r.state.look === "log" ? "1" : "0"}${r.state.word}`;
      case "rate":
        return r.stream.events_per_hour;
      case "issues":
        return r.stream.open_issues;
    }
  };
  return [...rows].sort((a, b) => {
    const p = value(a);
    const q = value(b);
    const by = p < q ? -1 : p > q ? 1 : 0;
    return by * sort.dir || a.stream.name.localeCompare(b.stream.name, "en-GB");
  });
}
