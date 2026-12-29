import { ISSUE_CHANGES } from "../today/model";
import { boundsOf, type Lanes, type Mark } from "./lanes-model";
import type { Range, TimelineEvent } from "./model";

const H = 3_600_000;

// The list tells moments and the lanes draw what lasted, so several rows can
// be of one mark: an issue's beginning, its getting worse and its resolve.
const OF_AN_ISSUE = Object.keys(ISSUE_CHANGES);
const BEGINNINGS = ["issue_new", "issue_returned"];
const OF_A_SERVICE = [
  "service_new",
  "service_gone",
  "service_updated",
  "service_silent",
  "spike",
];

// One event told apart from every other, whichever read gave it and when.
export function keyOf(event: TimelineEvent): string {
  const { stream, issue, alert, window } = event;
  return [event.kind, event.at_ms, event.source.id]
    .concat([stream, issue, alert, window].map((of) => of?.id ?? 0))
    .join(":");
}

function sameId(a: { id: number } | null, b: { id: number } | null): boolean {
  return a !== null && b !== null && a.id === b.id;
}

// Whether what is told of an issue at a time is of this time it came: the same
// issue comes again and again, each time with a bar of its own. The hub gives
// the bar the resolve that ended it, a while after its last line.
function ofThisTime(row: TimelineEvent, mark: TimelineEvent): boolean {
  if (BEGINNINGS.includes(row.kind)) return row.at_ms === mark.at_ms;
  if (row.at_ms < mark.at_ms) return false;
  // Not resolved as the lanes were read, so that whatever is told since is of
  // it, unless the issue has come again.
  if (mark.until_ms === null) return mark.spell?.latest !== false;
  return row.kind === "issue_resolved"
    ? row.at_ms === mark.until_ms
    : row.at_ms <= mark.until_ms;
}

// Whether a row of the list and a mark on the lanes tell of one thing.
export function sameThing(row: TimelineEvent, mark: TimelineEvent): boolean {
  if (OF_AN_ISSUE.includes(row.kind)) {
    // An alert's mark carries its issue too, and a silence is one.
    return (
      [...BEGINNINGS, "service_silent"].includes(mark.kind) &&
      sameId(row.issue, mark.issue) &&
      ofThisTime(row, mark)
    );
  }
  if (OF_A_SERVICE.includes(row.kind)) {
    return (
      row.kind === mark.kind &&
      row.at_ms === mark.at_ms &&
      sameId(row.stream, mark.stream)
    );
  }
  switch (row.kind) {
    case "alert_sent":
      return mark.kind === row.kind && sameId(row.alert, mark.alert);
    case "maintenance":
      return mark.kind === row.kind && sameId(row.window, mark.window);
    case "host_unreachable":
    case "host_back":
      return (
        mark.kind === "host_unreachable" &&
        sameId(row.source, mark.source) &&
        row.at_ms >= mark.at_ms &&
        row.at_ms <= (mark.until_ms ?? Infinity)
      );
    default:
      return false;
  }
}

// The mark a row's event is drawn as, or null when the lanes hold none: of
// several, the latest that had begun by then.
export function markFor(row: TimelineEvent, marks: Mark[]): Mark | null {
  return (
    marks
      .filter((mark) => sameThing(row, mark.event))
      .sort((a, b) => b.start - a.start)[0] ?? null
  );
}

// The index of the list's event that a mark stands for, or null: its
// beginning, or where the list no longer reaches that, the next it tells of
// it.
export function eventFor(mark: Mark, events: TimelineEvent[]): number | null {
  let found: { index: number; at: number } | null = null;
  for (const [index, event] of events.entries()) {
    if (event.at_ms < mark.start || !sameThing(event, mark.event)) continue;
    if (found === null || event.at_ms < found.at)
      found = { index, at: event.at_ms };
  }
  return found?.index ?? null;
}

// What was chosen as the reads now have it, with when the hub said so, or null
// while neither holds it as new as what is known of it, told at `since`: the
// bar leaves the lanes with their window, and the list may be the older read.
// It stays the thing that was chosen, an ending an ending, though the lanes
// know its issue only by the bar it ends.
export function asRead(
  chosen: TimelineEvent,
  list: { events: TimelineEvent[]; now: number },
  lanes: { marks: Mark[]; now: number },
  since: number,
): { event: TimelineEvent; now: number } | null {
  const key = keyOf(chosen);
  const listed =
    list.now < since
      ? undefined
      : list.events.find((event) => keyOf(event) === key);
  const mark = lanes.now < since ? null : markFor(chosen, lanes.marks);
  if (mark === null || (listed !== undefined && list.now >= lanes.now))
    return listed === undefined ? null : { event: listed, now: list.now };
  const { now } = lanes;
  if (keyOf(mark.event) === key) return { event: mark.event, now };
  const own = listed ?? chosen;
  if (own.issue === null || mark.event.issue === null)
    return { event: own, now };
  const issue = { ...mark.event.issue, resolved_by: own.issue.resolved_by };
  return { event: { ...own, issue }, now };
}

// The lanes' window moved, at the same span, so that it holds a time.
export function windowHolding(atMs: number, lanes: Lanes, now: number): Lanes {
  const [from, to] = boundsOf(lanes, now);
  // One that follows now is read to the minute, and what began since is in it.
  if (atMs >= from && atMs <= (lanes.to === null ? now : to)) return lanes;
  const end = atMs + (lanes.span * H) / 4;
  return { span: lanes.span, to: end >= now ? null : end };
}

// The window a range of the list sets: its latest time, a week at the most.
export function lanesForRange(range: Range): Lanes {
  return { span: range === "today" ? 24 : 168, to: null };
}
