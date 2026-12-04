import type { StreamView } from "../dashboard/dashboard";
import type { Lane } from "../dashboard/hosts";
import { count, midnight, plural } from "../format";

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

// A day is named under the line where enough of it is drawn to hold its name.
const NAMED_HOURS = 6;

// The last hours of out-of-reach and maintenance marks as stretches along
// the line, each a share of it, with the days named at their middles.
export function reachOf(
  lane: Lane | undefined,
  firstHourMs: number,
  hours: number,
  now: number,
): Reach {
  const marks = lane?.marks ?? [];
  const stretches: Stretch[] = [];
  marks.forEach((mark, i) => {
    const kind =
      mark === "down" ? "gap" : mark === "maintenance" ? "mnt" : null;
    if (kind === null) return;
    const prev = stretches.at(-1);
    if (prev !== undefined && prev.kind === kind && prev.to === i / hours) {
      prev.to = (i + 1) / hours;
    } else {
      stretches.push({ from: i / hours, to: (i + 1) / hours, kind });
    }
  });
  const down = marks.filter((mark) => mark === "down").length;
  const lastDown = marks.lastIndexOf("down");
  const days: { label: string; at: number }[] = [];
  const end = firstHourMs + hours * H;
  for (
    let start = midnight(firstHourMs);
    start < end;
    start = midnight(start + DAY + 2 * H)
  ) {
    const from = Math.max(start, firstHourMs);
    const to = Math.min(midnight(start + DAY + 2 * H), end);
    if (to - from < NAMED_HOURS * H) continue;
    days.push({
      label: (DAYS[new Date(start).getDay()] ?? "").slice(0, 3),
      at: ((from + to) / 2 - firstHourMs) / (hours * H),
    });
  }
  const span = `the last ${plural(Math.round(hours / 24), "day")}`;
  let words = `In reach for ${span}`;
  if (lastDown !== -1 && lastDown === marks.length - 1) {
    words = "Out of reach now";
  } else if (lastDown !== -1) {
    const at = firstHourMs + lastDown * H;
    words = `Out of reach for about ${plural(down, "hour")} ${dayName(at, now) === "today" ? "today" : `on ${dayName(at, now)}`}`;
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
