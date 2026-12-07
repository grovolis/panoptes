import { expect, test } from "vitest";

import { spansOf } from "./cells";
import type { TroubleBody, TroubleIssue } from "./views";
import { watchedName, watchLead, watchList } from "./watch";

const H = 3_600_000;
// Thursday 3 December 2026 at 22:47, on the browser's own clock.
const NOW = new Date(2026, 11, 3, 22, 47).getTime();
const SPANS = spansOf("30d", NOW);
const FIRST = (SPANS[0]?.start ?? 0) - ((SPANS[0]?.start ?? 0) % H);

// The offsets of `hours` of the hub's hours of a day, `back` days before
// today, from the first that begins in it.
function on(back: number, hours: number): number[] {
  const day = SPANS[SPANS.length - 1 - back];
  const from = Math.ceil((day?.start ?? 0) / H) * H;
  return Array.from({ length: hours }, (_, i) => (from - FIRST) / H + i);
}

function issue(
  id: number,
  seen: number[],
  overrides: Partial<TroubleIssue> = {},
): TroubleIssue {
  return {
    id,
    title: `issue ${String(id)}`,
    topic: null,
    kind: "log",
    level: 40,
    status: "open",
    bucket: "live",
    source: { id: 1, name: "db-1" },
    stream: { id: 11, name: "postgres" },
    seen,
    counts: seen.map(() => 1),
    baseline_per_hour: null,
    needs_from_ms: null,
    ...overrides,
  };
}

function body(issues: TroubleIssue[], services = 5): TroubleBody {
  return {
    first_hour_ms: FIRST,
    hours: 721,
    issues,
    more: 0,
    maintenance: [],
    services,
  };
}

const backup = { stream: { id: 12, name: "backup" } };
const whole = { stream: null, source: { id: 2, name: "web-1" } };

test("what needs the owner today is the one to watch", () => {
  const rows = watchList(
    body([
      issue(1, [...on(3, 8), ...on(2, 8), ...on(1, 8)]),
      issue(2, on(0, 1), { ...backup, bucket: "needs" }),
    ]),
    SPANS,
    NOW,
  );
  expect(rows.map((r) => [watchedName(r), r.trend])).toEqual([
    ["backup on db-1", "Needs you"],
    ["postgres on db-1", "New this week"],
  ]);
  expect(rows[0] === undefined ? [] : watchLead(rows[0])).toEqual([
    "backup on db-1 is the one to watch.",
    " It had trouble on 1 of the last 7 days.",
  ]);
});

test("a service with longer trouble each day is said to be rising", () => {
  const [top] = watchList(
    body([issue(1, [...on(3, 1), ...on(2, 3), ...on(1, 6)])]),
    SPANS,
    NOW,
  );
  expect(top).toMatchObject({ days: 3, week: 3, rising: true });
  expect(top === undefined ? [] : watchLead(top)).toEqual([
    "postgres on db-1 is the one to watch.",
    " It had trouble on 3 of the last 7 days, and for longer each day.",
  ]);
});

test("the trend says whether the week is new, more, quiet or about the same", () => {
  const trend = (seen: number[]) =>
    watchList(body([issue(1, seen)]), SPANS, NOW)[0]?.trend;
  expect(trend(on(2, 2))).toBe("New this week");
  expect(trend([...on(10, 2), ...on(2, 6)])).toBe("More than last week");
  expect(trend(on(20, 4))).toBe("Quiet this week");
  expect(trend([...on(10, 4), ...on(2, 4)])).toBe("About the same");
});

test("trouble in every hour of each day it was seen is steady, however long", () => {
  const days = Array.from({ length: 9 }, (_, i) => on(i + 1, 24)).flat();
  const [row] = watchList(body([issue(1, days)]), SPANS, NOW);
  expect(row?.trend).toBe("Every day for 9 days");
  // A new trouble of a few hours leads steady noise.
  const rows = watchList(
    body([issue(1, days), issue(2, on(1, 5), backup)]),
    SPANS,
    NOW,
  );
  expect(rows.map((r) => r.stream?.name)).toEqual(["backup", "postgres"]);
});

test("a host's own trouble is a row of its own, and one with none this week says so", () => {
  const rows = watchList(body([issue(1, on(12, 3), whole)]), SPANS, NOW);
  expect(rows.map(watchedName)).toEqual(["web-1 as a whole"]);
  expect(rows[0] === undefined ? [] : watchLead(rows[0])).toEqual([
    "web-1 as a whole is the one to watch.",
    " It had trouble on 1 of the last 30 days, and none this week.",
  ]);
});

test("nothing seen in the 30 days is no row", () => {
  expect(watchList(body([issue(1, [])]), SPANS, NOW)).toEqual([]);
});
