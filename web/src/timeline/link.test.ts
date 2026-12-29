import { expect, test } from "vitest";

import type { Mark } from "./lanes-model";
import {
  eventFor,
  keyOf,
  lanesForRange,
  markFor,
  sameThing,
  windowHolding,
} from "./link";
import type { TimelineEvent } from "./model";

const H = 3_600_000;
const T0 = new Date(2026, 11, 3, 10, 0).getTime();

type Extra = Partial<{
  issue: { id: number };
  alert: { id: number };
  window: { id: number };
  source: { id: number };
  stream: { id: number };
  until_ms: number | null;
}>;

function event(kind: string, at: number, extra: Extra = {}): TimelineEvent {
  return {
    kind,
    at_ms: at,
    until_ms: null,
    source: { id: 1, name: "db-1" },
    stream: null,
    issue: null,
    service: null,
    host: null,
    window: null,
    alert: null,
    spike: null,
    ...extra,
  } as TimelineEvent;
}

function mark(
  of: TimelineEvent,
  { start, end }: { start: number; end: number | null },
): Mark {
  return {
    key: `${of.kind}:${String(start)}`,
    event: of,
    tone: "quiet",
    host: of.source.id,
    stream: of.stream,
    start,
    end,
  };
}

test("a resolve in the list is the end of its issue's bar on the lanes", () => {
  const began = mark(event("issue_new", T0, { issue: { id: 7 } }), {
    start: T0,
    end: T0 + 3 * H,
  });
  expect(
    markFor(event("issue_resolved", T0 + 3 * H, { issue: { id: 7 } }), [began]),
  ).toBe(began);
});

test("two issues are not one thing", () => {
  expect(
    sameThing(
      event("issue_new", T0, { issue: { id: 7 } }),
      event("issue_new", T0, { issue: { id: 8 } }),
    ),
  ).toBe(false);
});

test("a host coming back in reach is the end of the time it was out of reach", () => {
  const out = mark(
    event("host_unreachable", T0, { source: { id: 3 }, until_ms: T0 + H }),
    { start: T0, end: T0 + H },
  );
  expect(
    markFor(event("host_back", T0 + H, { source: { id: 3 } }), [out]),
  ).toBe(out);
  // Another host's, or one of another time, is not.
  expect(
    markFor(event("host_back", T0 + H, { source: { id: 4 } }), [out]),
  ).toBeNull();
  expect(
    markFor(event("host_unreachable", T0 + 5 * H, { source: { id: 3 } }), [
      out,
    ]),
  ).toBeNull();
});

test("a host still out of reach holds every time since", () => {
  expect(
    sameThing(
      event("host_unreachable", T0 + 9 * H, { source: { id: 3 } }),
      event("host_unreachable", T0, { source: { id: 3 } }),
    ),
  ).toBe(true);
});

test("alerts, windows and what happened to a service are told by what they are", () => {
  const alert = event("alert_sent", T0, { alert: { id: 2 }, issue: { id: 7 } });
  expect(sameThing(alert, { ...alert })).toBe(true);
  expect(
    sameThing(
      alert,
      event("alert_sent", T0, { alert: { id: 3 }, issue: { id: 7 } }),
    ),
  ).toBe(false);
  expect(
    sameThing(
      event("maintenance", T0, { window: { id: 9 } }),
      event("maintenance", T0 - H, { window: { id: 9 } }),
    ),
  ).toBe(true);
  const spike = event("spike", T0, { stream: { id: 5 } });
  expect(sameThing(spike, { ...spike })).toBe(true);
  expect(sameThing(spike, event("spike", T0 + 1, { stream: { id: 5 } }))).toBe(
    false,
  );
  expect(
    sameThing(spike, event("service_updated", T0, { stream: { id: 5 } })),
  ).toBe(false);
});

test("an issue's row is never its alert's mark", () => {
  const alert = mark(
    event("alert_sent", T0, { alert: { id: 2 }, issue: { id: 7 } }),
    { start: T0, end: null },
  );
  expect(
    markFor(event("issue_new", T0, { issue: { id: 7 } }), [alert]),
  ).toBeNull();
});

test("a silent service's issue ends its silence", () => {
  const silent = mark(event("service_silent", T0, { issue: { id: 7 } }), {
    start: T0,
    end: T0 + H,
  });
  expect(
    markFor(event("issue_resolved", T0 + H, { issue: { id: 7 } }), [silent]),
  ).toBe(silent);
});

test("a row the lanes do not draw has no mark", () => {
  expect(
    markFor(event("service_new", T0, { stream: { id: 5 } }), []),
  ).toBeNull();
});

test("of an issue's several bars a row's is the one that holds it, then the one before it", () => {
  const issue = { id: 7 };
  const first = mark(event("issue_new", T0, { issue }), {
    start: T0,
    end: T0 + H,
  });
  const second = mark(event("issue_returned", T0 + 4 * H, { issue }), {
    start: T0 + 4 * H,
    end: T0 + 6 * H,
  });
  const marks = [second, first];
  expect(markFor(event("issue_returned", T0 + 4 * H, { issue }), marks)).toBe(
    second,
  );
  // Resolved a while after its last line, nearer to when it came back.
  expect(markFor(event("issue_resolved", T0 + 3 * H, { issue }), marks)).toBe(
    first,
  );
  expect(markFor(event("issue_resolved", T0 + 7 * H, { issue }), marks)).toBe(
    second,
  );
});

test("a mark's row is its beginning, else what the list still tells of it", () => {
  const issue = { id: 7 };
  const first = mark(event("issue_new", T0, { issue }), {
    start: T0,
    end: T0 + H,
  });
  const events = [
    event("issue_returned", T0 + 4 * H, { issue }),
    event("issue_resolved", T0 + H, { issue }),
    event("issue_new", T0, { issue: { id: 8 } }),
    event("issue_new", T0, { issue }),
  ];
  expect(eventFor(first, events)).toBe(3);
  expect(eventFor(first, events.slice(0, 3))).toBe(1);
  // What is left is of the next time it came, not of this one.
  expect(eventFor(first, events.slice(0, 1))).toBeNull();
  expect(eventFor(first, [])).toBeNull();
});

test("the window moves to hold an old row and keeps its span", () => {
  const now = T0 + 30 * 24 * H;
  const next = windowHolding(T0, { span: 24, to: null }, now);
  expect(next.span).toBe(24);
  expect(next.to).toBe(T0 + 6 * H);
  expect(windowHolding(now - H, { span: 24, to: null }, now)).toEqual({
    span: 24,
    to: null,
  });
  // Never past now: a window moved back that has to reach a late row.
  expect(windowHolding(now - H, { span: 24, to: T0 }, now)).toEqual({
    span: 24,
    to: null,
  });
});

test("today and seven days set the lanes; the longer ranges leave them", () => {
  expect(lanesForRange("today", { span: 72, to: 5 })).toEqual({
    span: 24,
    to: null,
  });
  expect(lanesForRange("7d", { span: 24, to: null })).toEqual({
    span: 168,
    to: null,
  });
  expect(lanesForRange("30d", { span: 72, to: 5 })).toEqual({
    span: 72,
    to: 5,
  });
  expect(lanesForRange("all", { span: 72, to: 5 })).toEqual({
    span: 72,
    to: 5,
  });
});

test("an event is the same one in a later read, and no other", () => {
  const issue = { id: 7 };
  const first = event("issue_new", T0, { issue });
  expect(keyOf({ ...first, until_ms: T0 + H })).toBe(keyOf(first));
  // A story's members begin in one millisecond, on one host.
  expect(keyOf(event("issue_new", T0, { issue: { id: 8 } }))).not.toBe(
    keyOf(first),
  );
  expect(keyOf(event("issue_worse", T0, { issue }))).not.toBe(keyOf(first));
});
