import { clock, count, midnight, plural, times } from "../format";
import type { Kind } from "../ui";
import type { HostReach, StreamView } from "./views";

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

// The day something began: by its name within the week, and by its date
// before, where a weekday would be taken for this week's.
function dayName(ms: number, now: number): string {
  if (ms >= midnight(now)) return "today";
  if (ms >= midnight(now) - DAY) return "yesterday";
  const at = new Date(ms);
  if (ms >= midnight(now) - 6 * DAY) return DAYS[at.getDay()] ?? "";
  return `${String(at.getDate())} ${MONTHS[at.getMonth()] ?? ""}`;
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
  return first >= now - WEEK && first > hostFirst + FIRST_READ && !stream.gone;
}

// Its container stopped being listed within the last seven days. One the
// owner chose not to watch is no news when it goes, as in the hub's changes.
export function wentThisWeek(stream: StreamView, now: number): boolean {
  const last = stream.last_listed_ms;
  return (
    stream.gone &&
    stream.state !== "ignored" &&
    last !== undefined &&
    last >= now - WEEK
  );
}

// The latest the hub knows it was there is when it was last listed.
function goneSince(stream: StreamView, now: number): string {
  const last = stream.last_listed_ms;
  return last === undefined ? "Gone" : `Gone since ${dayName(last, now)}`;
}

function silentFor(lastMs: number | null, now: number): string {
  if (lastMs === null) return "Silent";
  const hours = Math.floor((now - lastMs) / H);
  if (hours < 1) return "Silent for under an hour";
  if (hours < 48) return `Silent for ${plural(hours, "hour")}`;
  return `Silent for ${plural(Math.floor(hours / 24), "day")}`;
}

const PLAIN: Record<string, string> = {
  reading: "Logging",
  attention: "Logging",
  unread: "Not read",
  not_read: "Not read yet",
  ignored: "Ignored",
  no_logs: "No logs",
};

// What a service's state says: gone since when it was last listed, silent
// from the hub's state, new from when the stream was first seen, and an
// update made today from the hub's changes; anything else is how it is read.
export function serviceState(
  stream: StreamView,
  hostFirst: number | null,
  updatedToday: boolean,
  now: number,
): ServiceState {
  if (stream.gone) return { word: goneSince(stream, now), look: "gone" };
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
  if (updatedToday) return { word: "Updated today", look: "new" };
  return { word: PLAIN[stream.state] ?? stream.state, look: "log" };
}

export type Counts = { new: number; silent: number; gone: number };

// What the page's sentence counts as the week's drift: the changes of a day
// are left to the host's own table, and what went before the week to nobody.
export function hostCounts(streams: StreamView[], now: number): Counts {
  const first = firstRead(streams);
  return {
    new: streams.filter((s) => isNew(s, first, now)).length,
    silent: streams.filter((s) => !s.gone && s.state === "silent").length,
    gone: streams.filter((s) => wentThisWeek(s, now)).length,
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

// The week's reach in words, and whether a window of maintenance fell in it.
export type Reach = { words: string; maintenance: boolean };

// The week: from midnight six days back to the coming midnight.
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

// The week's periods out of reach in a sentence's words: none, one going
// now, the one that is over, or how many with the last.
export function reachOf(host: HostReach | undefined, now: number): Reach {
  const { from, to } = reachFrame(now);
  const inWeek = (p: { start_ms: number; end_ms: number | null }) =>
    (p.end_ms === null || p.end_ms >= from) && p.start_ms <= to;
  const outages = (host?.outages ?? []).filter(inWeek);
  const last = lastOutage(host, now);
  let words = "In reach all week";
  if (outages.at(-1)?.end_ms === null) words = "Out of reach now";
  else if (last !== null && outages.length > 1) {
    words = `Out of reach ${times(outages.length)} this week, last for ${last.lasted} ${last.day}`;
  } else if (last !== null) {
    words = `Out of reach for ${last.lasted} ${last.day}`;
  }
  return {
    words,
    maintenance: (host?.maintenance ?? []).some(inWeek),
  };
}

// A host's state in the matrix and its pane: a mark's kind and a word.
export type HostState = { kind: Kind; word: string };

// What a host asks of the owner, most pressing first: out of reach, then
// something of its own that needs them, then why it is not read, that it is
// learning, and otherwise that it is quiet, with what can wait.
export function hostState(
  source: {
    enabled: boolean;
    state: string;
    learning_until_ms: number;
  },
  found: { waiting: boolean; needs: boolean; canWait: number },
  now: number,
): HostState {
  if (found.waiting) return { kind: "quiet", word: "Waiting for pairing" };
  if (!source.enabled || source.state === "off") {
    return { kind: "aside", word: "Not watched" };
  }
  if (source.state === "unreachable") {
    return { kind: "serious", word: "Out of reach" };
  }
  if (found.needs || source.state === "attention") {
    return { kind: "needs", word: "Needs you" };
  }
  if (source.state === "not_read") {
    return { kind: "quiet", word: "Not read yet" };
  }
  if (source.state !== "healthy") return { kind: "quiet", word: source.state };
  if (source.learning_until_ms > now) {
    return {
      kind: "quiet",
      word: `Learning until ${clock(source.learning_until_ms, now)}`,
    };
  }
  return {
    kind: "quiet",
    word:
      found.canWait > 0 ? `Quiet, ${count(found.canWait)} can wait` : "Quiet",
  };
}

// How an update reads on the cell it was made in: the versions it moved
// between where the hub knows them, which are the source's own text.
export function updateWords(change: {
  stream: { name: string } | null;
  from: string | null;
  to: string | null;
}): string {
  const name = change.stream?.name ?? "A service";
  if (change.from !== null && change.to !== null) {
    return `${name} updated ${change.from} to ${change.to}`;
  }
  return change.to !== null
    ? `${name} updated to ${change.to}`
    : `${name} was updated`;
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
    case "gone":
      return {
        when,
        what: `${name} is gone`,
        more:
          change.image === null
            ? "Its container is no longer on the host."
            : `Its container, from ${change.image}, is no longer on the host.`,
      };
    default:
      return { when, what: `${name} changed`, more: "" };
  }
}

export type SortKey = "look" | "name" | "state" | "rate" | "issues";
export type Sort = { key: SortKey; dir: 1 | -1 };

export type Service = {
  stream: StreamView;
  state: ServiceState;
  // An issue of its own needs the owner now.
  needs?: boolean;
};

// What needs the owner first, then those that changed or went silent, then
// by open issues and lines.
export function sortServices(rows: Service[], sort: Sort): Service[] {
  const value = (r: Service): number | string => {
    switch (sort.key) {
      case "look":
        return (
          (r.needs === true ? -1e13 : 0) +
          (r.state.look === "log" ? 1 : 0) * 1e12 -
          r.stream.open_issues * 1e6 -
          r.stream.events_per_hour
        );
      case "name":
        return r.stream.name.toLocaleLowerCase("en-GB");
      case "state":
        return r.needs === true
          ? "0"
          : `${r.state.look === "log" ? "2" : "1"}${r.state.word}`;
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

// How a service's state is shown in the matrix and its pane: a mark and a
// word, or a quiet word alone for one that just logs. A service of a host
// out of reach is not read, whatever it was doing; one that is not read
// though its host is, or that needs the owner, says so before what else is
// true of it. `read` is the hub's own state of the stream.
export function serviceShown(
  state: ServiceState,
  host: HostState,
  needs: boolean,
  read = "reading",
): { kind: Kind | null; word: string } {
  if (state.look === "gone") return { kind: "aside", word: state.word };
  if (host.kind === "serious") return { kind: "quiet", word: "Not read" };
  if (read === "unread") return { kind: "needs", word: "Not read" };
  if (needs || read === "attention")
    return { kind: "needs", word: "Needs you" };
  if (state.look === "silent") return { kind: "ongoing", word: state.word };
  if (state.look === "new") return { kind: "ok", word: state.word };
  return { kind: null, word: state.word };
}

// Plain logging is what most services do, so where room is short its word is
// left out and only a state worth reading is drawn.
export function saysNothing(
  shown: { kind: Kind | null },
  read = "reading",
): boolean {
  return shown.kind === null && read === "reading";
}
