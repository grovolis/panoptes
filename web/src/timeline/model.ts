import { count, lasting, longDate, plural } from "../format";
import type { Ref } from "../today/model";
import { ISSUE_CHANGES, issueName, whereOf } from "../today/model";
import type { Kind } from "../ui";

export const EVENTS = "/api/events";

export type IssueFacts = {
  id: number;
  title: string;
  topic: string | null;
  bucket: string | null;
  reason: string | null;
  summary: string | null;
  last_seen_ms: number;
  resolved_ms: number | null;
  resolved_by: string | null;
  count: number;
  story_id: number | null;
};

export type WindowEvent = {
  kind: string;
  words: string;
  host: Ref;
  at_ms: number;
};

// An issue's spell in a window's read: where its lines were last seen, and
// whether that is to the minute or only the hour.
export type SpellFacts = {
  end_ms: number | null;
  exact: boolean;
  latest: boolean;
  worse_ms: number[];
};

export type TimelineEvent = {
  kind: string;
  at_ms: number;
  until_ms: number | null;
  source: Ref;
  stream: Ref | null;
  issue: IssueFacts | null;
  service: {
    image: string | null;
    from: string | null;
    to: string | null;
  } | null;
  host: { issue_id: number | null; since_ms: number | null } | null;
  window: {
    id: number;
    words: string;
    began: number;
    stopped: number;
    still: number;
    events: WindowEvent[];
    more_events: number;
  } | null;
  alert: {
    id: number;
    sent_ms: number | null;
    channels: string[];
    more: number;
  } | null;
  spike: { lines: number; usual: number; times_usual: number } | null;
  // Only in a window's read; the list's rows carry null.
  spell?: SpellFacts | null;
};

export type EventsBody = {
  now_ms: number;
  since_ms: number;
  kept_since_ms: number;
  next: string | null;
  events: TimelineEvent[];
};

export type Range = "today" | "7d" | "30d" | "all";
export type KindChoice = "all" | "issues" | "changes" | "alerts";

export const RANGES: readonly (readonly [Range, string])[] = [
  ["today", "Today"],
  ["7d", "7 days"],
  ["30d", "30 days"],
  ["all", "Everything kept"],
];

export const KINDS: readonly (readonly [KindChoice, string])[] = [
  ["all", "Everything"],
  ["issues", "Issues"],
  ["changes", "Changes"],
  ["alerts", "Alerts"],
];

// What the page shows, as its address holds it.
export type Choice = {
  range: Range;
  kind: KindChoice;
  host: number | null;
  service: number | null;
};

const DAY = 86_400_000;
const ID = /^[1-9]\d{0,15}$/;

function idOf(text: string | null): number | null {
  return text !== null && ID.test(text) ? Number(text) : null;
}

export function choiceOf(query: URLSearchParams): Choice {
  const range = query.get("range");
  const kind = query.get("kind");
  const host = idOf(query.get("host"));
  return {
    range: RANGES.find(([r]) => r === range)?.[0] ?? "today",
    kind: KINDS.find(([k]) => k === kind)?.[0] ?? "all",
    host,
    // A service is chosen only within its host.
    service: host === null ? null : idOf(query.get("service")),
  };
}

export function addressOf(choice: Choice): string {
  const query = new URLSearchParams();
  if (choice.range !== "today") query.set("range", choice.range);
  if (choice.kind !== "all") query.set("kind", choice.kind);
  if (choice.host !== null) query.set("host", String(choice.host));
  if (choice.service !== null) query.set("service", String(choice.service));
  const search = query.toString();
  return search === "" ? "/timeline" : `/timeline?${search}`;
}

export function midnightOf(ms: number): number {
  const at = new Date(ms);
  at.setHours(0, 0, 0, 0);
  return at.getTime();
}

// When the range begins, in the browser's own day; null for all the hub keeps.
export function sinceOf(range: Range, now: number): number | null {
  if (range === "today") return midnightOf(now);
  if (range === "7d") return now - 7 * DAY;
  if (range === "30d") return now - 30 * DAY;
  return null;
}

// The read of the page from where it is, or of the next page from a cursor.
// Today's since is taken to the minute, so that a page read again within the
// minute is answered from what the hub remembers.
export function eventsPath(
  choice: Choice,
  now: number,
  cursor: string | null = null,
): string {
  const query = new URLSearchParams();
  const since = sinceOf(choice.range, now);
  if (since !== null) query.set("since_ms", String(since - (since % 60_000)));
  if (choice.kind !== "all") query.set("kind", choice.kind);
  if (choice.host !== null) query.set("source_id", String(choice.host));
  if (choice.service !== null) query.set("stream_id", String(choice.service));
  if (cursor !== null) query.set("cursor", cursor);
  const search = query.toString();
  return search === "" ? EVENTS : `${EVENTS}?${search}`;
}

export type RowLink = { words: string; href: string };

export type EventRow = {
  key: string;
  atMs: number;
  kind: Kind;
  word: string;
  name: string;
  where: string | null;
  // What is known of it now, in the second ink unless it needs the owner.
  now: string | null;
  nowNeeds: boolean;
  // What opening the row says and where it leads.
  detail: string | null;
  links: RowLink[];
  // The windows' own events, listed when the row is opened.
  steps: string[];
  storyId: number | null;
};

const AROUND_MS = 5 * 60_000;

function logsFrom(stream: Ref | null, at: number): RowLink | null {
  if (stream === null) return null;
  const query = new URLSearchParams({
    stream: String(stream.id),
    from: String(at - AROUND_MS),
    to: String(at + AROUND_MS),
  });
  const time = new Date(at - AROUND_MS);
  const hhmm = `${String(time.getHours()).padStart(2, "0")}:${String(time.getMinutes()).padStart(2, "0")}`;
  return {
    words: `Read the logs from ${hhmm}`,
    href: `/logs?${query.toString()}`,
  };
}

function hostHref(source: Ref): string {
  return `/hosts/${String(source.id)}`;
}

function serviceHref(source: Ref, stream: Ref | null): string {
  return stream === null
    ? hostHref(source)
    : `${hostHref(source)}/services/${String(stream.id)}`;
}

function clockOf(ms: number): string {
  const at = new Date(ms);
  return `${String(at.getHours()).padStart(2, "0")}:${String(at.getMinutes()).padStart(2, "0")}`;
}

function took(from: number, to: number): string {
  return lasting(from, to);
}

const RESOLVED_BY: Record<string, string> = {
  owner: "Resolved by you",
  assistant: "Resolved by an assistant",
};

function issueNow(
  event: TimelineEvent,
  issue: IssueFacts,
): [string | null, boolean] {
  if (event.kind === "issue_resolved") {
    return [RESOLVED_BY[issue.resolved_by ?? ""] ?? "Stopped by itself", false];
  }
  if (issue.bucket === "needs") return ["Needs you", true];
  if (event.until_ms !== null) {
    return [`Resolved after ${took(event.at_ms, event.until_ms)}`, false];
  }
  if (issue.resolved_ms !== null)
    return [`Resolved ${clockOf(issue.resolved_ms)}`, false];
  return [`Last seen ${clockOf(issue.last_seen_ms)}`, false];
}

function windowNow(window: NonNullable<TimelineEvent["window"]>): string {
  if (window.still === 0) {
    return `${plural(window.began, "issue")} came and went with it`;
  }
  return `${plural(window.began, "issue")} began with it, ${count(window.still)} still going`;
}

// One event as a row: its state, its name, where, what is known now and
// where it leads. A kind the hub added after this page was built is left out.
export function eventRow(event: TimelineEvent, index: number): EventRow | null {
  const base = {
    key: `${event.kind}:${String(event.at_ms)}:${String(index)}`,
    atMs: event.at_ms,
    now: null,
    nowNeeds: false,
    detail: null,
    links: [] as RowLink[],
    steps: [] as string[],
    storyId: null,
  };
  const { source, stream, issue } = event;
  const host = source.name;
  const service = stream?.name ?? "A service";
  if (Object.hasOwn(ISSUE_CHANGES, event.kind) && issue !== null) {
    const [kind, word] = ISSUE_CHANGES[event.kind] as [Kind, string];
    const [now, nowNeeds] = issueNow(event, issue);
    const logs = logsFrom(stream, event.at_ms);
    return {
      ...base,
      kind: nowNeeds && kind === "ongoing" ? "needs" : kind,
      word,
      name: issueName(issue),
      where: whereOf(source, stream),
      now,
      nowNeeds,
      detail: issue.summary,
      links: [
        { words: "Open the issue", href: `/issues/${String(issue.id)}` },
        ...(logs === null ? [] : [logs]),
      ],
      storyId: issue.story_id,
    };
  }
  switch (event.kind) {
    case "service_new":
      return {
        ...base,
        kind: "ongoing",
        word: "New service",
        name: `${service} appeared on ${host}`,
        where: null,
        links: [
          { words: "Open the service", href: serviceHref(source, stream) },
        ],
      };
    case "service_gone":
      return {
        ...base,
        kind: "aside",
        word: "Gone",
        name: `${service} is no longer on ${host}`,
        where: null,
        links: [{ words: "Open the host", href: hostHref(source) }],
      };
    case "service_updated": {
      const to = event.service?.to ?? null;
      return {
        ...base,
        kind: "ongoing",
        word: "Updated",
        name:
          to === null || to === ""
            ? `${service} on ${host} was updated`
            : `${service} on ${host} moved to ${to}`,
        where: null,
        now:
          event.service?.from !== null && event.service?.from !== undefined
            ? `From ${event.service.from}`
            : null,
        links: [
          { words: "Open the service", href: serviceHref(source, stream) },
        ],
      };
    }
    case "service_silent":
      return {
        ...base,
        kind: "ongoing",
        word: "Silent",
        name: `${service} on ${host} went silent`,
        where: null,
        now:
          event.until_ms === null
            ? "Still silent"
            : `Logging again after ${took(event.at_ms, event.until_ms)}`,
        links: [
          { words: "Open the service", href: serviceHref(source, stream) },
        ],
      };
    case "host_unreachable":
      return {
        ...base,
        kind: "serious",
        word: "Out of reach",
        name: `${host} stopped answering`,
        where: null,
        links: [{ words: "Open the host", href: hostHref(source) }],
      };
    case "host_back": {
      const since = event.host?.since_ms ?? null;
      return {
        ...base,
        kind: "ok",
        word: "Back",
        name: `${host} answers again`,
        where: null,
        now: since === null ? null : `After ${took(since, event.at_ms)}`,
        links: [{ words: "Open the host", href: hostHref(source) }],
      };
    }
    case "alert_sent": {
      const alert = event.alert;
      if (alert === null || issue === null) return null;
      const more = alert.more > 0 ? ` and ${plural(alert.more, "other")}` : "";
      return {
        ...base,
        kind: "ongoing",
        word: "Alert sent",
        name: `${issueName(issue)}${more}`,
        where: whereOf(source, stream),
        now:
          alert.sent_ms === null
            ? "Not delivered"
            : alert.channels.length === 0
              ? "Delivered"
              : `Delivered to ${alert.channels.join(", ")}`,
        links: [
          { words: "Open the issue", href: `/issues/${String(issue.id)}` },
        ],
      };
    }
    case "maintenance": {
      const window = event.window;
      if (window === null) return null;
      return {
        ...base,
        kind: "quiet",
        word: "Maintenance",
        name: window.words,
        where: null,
        now: windowNow(window),
        steps: [
          ...window.events.map(
            (step) => `${clockOf(step.at_ms)} ${step.words}`,
          ),
          ...(window.more_events > 0
            ? [`And ${plural(window.more_events, "more event")}`]
            : []),
        ],
        links: [
          {
            words: `See the ${plural(window.began, "issue")}`,
            href: `/issues?maintenance=${String(window.id)}`,
          },
        ],
      };
    }
    case "spike": {
      const spike = event.spike;
      if (spike === null) return null;
      const logs = logsFrom(stream, event.at_ms);
      return {
        ...base,
        kind: "ongoing",
        word: "Busier",
        name: `${service} on ${host} logged ${count(spike.times_usual)} times its usual`,
        where: null,
        now:
          event.until_ms === null
            ? "Still busier than usual"
            : `For ${took(event.at_ms, event.until_ms)}`,
        detail: `${count(spike.lines)} lines in its busiest hour, against a usual ${count(spike.usual)}.`,
        links: logs === null ? [] : [logs],
      };
    }
    default:
      return null;
  }
}

const WEEKDAYS = [
  "Sunday",
  "Monday",
  "Tuesday",
  "Wednesday",
  "Thursday",
  "Friday",
  "Saturday",
];

export function weekday(ms: number): string {
  return WEEKDAYS[new Date(ms).getDay()] ?? "";
}

// The heading a row is listed under: the part of today it fell in, then
// yesterday, then each earlier day by name.
export function groupOf(at: number, now: number): string {
  const today = midnightOf(now);
  if (at >= today) {
    const hour = new Date(at).getHours();
    if (hour >= 18) return "This evening";
    if (hour >= 12) return "This afternoon";
    if (hour >= 6) return "This morning";
    return "In the night";
  }
  const yesterday = midnightOf(today - 1);
  if (at >= yesterday) return `Yesterday, ${weekday(at)} ${longDate(at, now)}`;
  return `${weekday(at)} ${longDate(at, now)}`;
}

export function headingOf(range: Range, now: number): string {
  if (range === "today") return `${weekday(now)} so far`;
  if (range === "7d") return "The last 7 days";
  if (range === "30d") return "The last 30 days";
  return "Everything Panoptes keeps";
}

// What the rows read so far say, for the sentence under the heading.
export function ledeOf(rows: EventRow[], more: boolean, range: Range): string {
  if (rows.length === 0) return "";
  const needs = new Set(
    rows.filter((row) => row.nowNeeds).map((row) => row.name),
  ).size;
  const told = more
    ? `The newest ${count(rows.length)} things that happened.`
    : `${plural(rows.length, "thing")} happened${range === "today" ? " since midnight" : ""}.`;
  if (needs === 0) return `${told} Nothing in them needs you now.`;
  return `${told} ${needs === 1 ? "One" : count(needs)} still ${needs === 1 ? "needs" : "need"} you.`;
}
