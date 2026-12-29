import { expect, test } from "vitest";

import type { Mark } from "./lanes-model";
import {
  asRead,
  eventFor,
  keyOf,
  lanesForRange,
  markFor,
  sameThing,
  windowHolding,
} from "./link";
import type { SpellFacts, TimelineEvent } from "./model";

const H = 3_600_000;
const T0 = new Date(2026, 11, 3, 10, 0).getTime();

type Extra = Partial<{
  issue: { id: number };
  alert: { id: number };
  window: { id: number };
  source: { id: number };
  stream: { id: number };
  until_ms: number | null;
  spell: SpellFacts;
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

test("a range sets the lanes to its latest time, a week at the most", () => {
  expect(lanesForRange("today")).toEqual({ span: 24, to: null });
  for (const range of ["7d", "30d", "all"] as const)
    expect(lanesForRange(range), range).toEqual({ span: 168, to: null });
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

// An issue that came twice, as a window's read gives it: resolved a while
// after its last line, and back since.
function twice() {
  const issue = { id: 7 };
  const spell = (latest: boolean, worse_ms: number[] = []) => ({
    end_ms: null,
    exact: true,
    latest,
    worse_ms,
  });
  return {
    issue,
    first: mark(
      event("issue_new", T0, {
        issue,
        until_ms: T0 + 3 * H,
        spell: spell(false, [T0 + 2 * H]),
      }),
      { start: T0, end: T0 + H },
    ),
    second: mark(
      event("issue_returned", T0 + 9 * H, {
        issue,
        spell: spell(true, [T0 + 10 * H]),
      }),
      { start: T0 + 9 * H, end: T0 + 12 * H },
    ),
  };
}

test("what is told of an issue is of the time it came then, and of no other", () => {
  const { issue, first, second } = twice();
  const told: [string, number, "first" | "second"][] = [
    ["issue_new", T0, "first"],
    ["issue_worse", T0 + 2 * H, "first"],
    ["issue_resolved", T0 + 3 * H, "first"],
    ["issue_returned", T0 + 9 * H, "second"],
    ["issue_worse", T0 + 10 * H, "second"],
    ["issue_stopped", T0 + 12 * H, "second"],
    // Read since the lanes were, which do not know of it yet.
    ["issue_resolved", T0 + 13 * H, "second"],
  ];
  for (const [kind, at, which] of told) {
    const row = event(kind, at, { issue });
    const [own, other] = which === "first" ? [first, second] : [second, first];
    const said = `${kind} of the ${which}`;
    expect(markFor(row, [second, first]), said).toBe(own);
    expect(eventFor(own, [row]), said).toBe(0);
    // With only the other time on the lanes, or in the list, there is none.
    expect(markFor(row, [other]), said).toBeNull();
    expect(eventFor(other, [row]), said).toBeNull();
  }
});

test("what was last seen of a thing gives way only to an answer that is no older", () => {
  const told = (until_ms: number | null) =>
    event("issue_new", T0, { issue: { id: 7 }, until_ms });
  const [older, newer] = [told(null), told(T0 + H)];
  const none = { marks: [], now: 0 };
  const list = (now: number) => ({ events: [older], now });
  const lanes = (now: number) => ({
    marks: [mark(newer, { start: T0, end: T0 + H })],
    now,
  });
  expect(asRead(older, list(10), lanes(20), 10)).toEqual({
    event: newer,
    now: 20,
  });
  // The bar is out of the window, and the list was read before it was in it.
  expect(asRead(newer, list(10), { ...none, now: 30 }, 20)).toBeNull();
  // A window read before what was last seen, drawn again from what was kept.
  expect(asRead(older, { events: [], now: 30 }, lanes(15), 20)).toBeNull();
  // Read again since, the list is the newer.
  expect(asRead(newer, list(40), { ...none, now: 30 }, 20)).toEqual({
    event: older,
    now: 40,
  });
});
