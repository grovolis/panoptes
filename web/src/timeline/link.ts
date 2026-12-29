import { ISSUE_CHANGES } from "../today/model";
import { boundsOf, type Lanes, type Mark } from "./lanes-model";
import type { Range, TimelineEvent } from "./model";

const H = 3_600_000;

// The list tells moments and the lanes draw what lasted, so several rows can
// be of one mark: an issue's beginning, its getting worse and its resolve.
const OF_AN_ISSUE = ["ongoing", ...Object.keys(ISSUE_CHANGES)];
const BEGINNINGS = ["issue_new", "issue_returned", "host_unreachable"];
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

// Whether a row of the list and a mark on the lanes tell of one thing.
export function sameThing(row: TimelineEvent, mark: TimelineEvent): boolean {
  if (OF_AN_ISSUE.includes(row.kind)) {
    // An alert's mark carries its issue too, and a silence is one.
    return (
      (OF_AN_ISSUE.includes(mark.kind) || mark.kind === "service_silent") &&
      sameId(row.issue, mark.issue)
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

// How well a mark of the same thing answers for a time: it holds it, it had
// begun by then, or it only began later. An issue is resolved a while after
// its last line, when it may be nearer to the next time it came.
function fit(mark: Mark, at: number): number {
  if (mark.start > at) return 2;
  return at <= (mark.end ?? mark.start) ? 0 : 1;
}

// The mark a row's event is drawn as, or null when the lanes hold none.
export function markFor(row: TimelineEvent, marks: Mark[]): Mark | null {
  const at = row.at_ms;
  return (
    marks
      .filter((mark) => sameThing(row, mark.event))
      .sort(
        (a, b) =>
          fit(a, at) - fit(b, at) ||
          Math.abs(a.start - at) - Math.abs(b.start - at),
      )[0] ?? null
  );
}

// The index of the list's event that a mark stands for, or null: its
// beginning, or where the list no longer reaches that, the next it tells of
// it. A later beginning is of the next time it came.
export function eventFor(mark: Mark, events: TimelineEvent[]): number | null {
  let found: { index: number; event: TimelineEvent } | null = null;
  for (const [index, event] of events.entries()) {
    if (event.at_ms < mark.start || !sameThing(event, mark.event)) continue;
    if (found === null || event.at_ms < found.event.at_ms)
      found = { index, event };
  }
  if (found === null) return null;
  const { index, event } = found;
  return event.at_ms > mark.start && BEGINNINGS.includes(event.kind)
    ? null
    : index;
}

// The lanes' window moved, at the same span, so that it holds a time.
export function windowHolding(atMs: number, lanes: Lanes, now: number): Lanes {
  const [from, to] = boundsOf(lanes, now);
  // One that follows now is read to the minute, and what began since is in it.
  if (atMs >= from && atMs <= (lanes.to === null ? now : to)) return lanes;
  const end = atMs + (lanes.span * H) / 4;
  return { span: lanes.span, to: end >= now ? null : end };
}

// The window a range of the list sets, or the lanes as they are.
export function lanesForRange(range: Range, lanes: Lanes): Lanes {
  if (range === "today") return { span: 24, to: null };
  if (range === "7d") return { span: 168, to: null };
  return lanes;
}
