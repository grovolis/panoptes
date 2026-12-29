import { expect, test } from "vitest";

import {
  aroundOf,
  boundsOf,
  changeBefore,
  firstChosen,
  lanesFrom,
  lanesOf,
  marksOf,
  moved,
  pageAddress,
  shownLanes,
  spanParts,
  ticksOf,
  windowPath,
  windowWords,
  zoomed,
} from "./lanes-model";
import { choiceOf, type TimelineEvent } from "./model";

const MIN = 60_000;
const H = 60 * MIN;
const DAY = 24 * H;
const NOW = new Date(2026, 11, 3, 22, 47).getTime();
const KEPT = NOW - 90 * DAY;
const DB = { id: 1, name: "db-1" };
const PG = { id: 7, name: "postgres" };

function issue(overrides: object = {}) {
  return {
    id: 4,
    title: "ERROR disk",
    topic: "Disk nearly full",
    bucket: null,
    reason: null,
    summary: null,
    last_seen_ms: NOW - 5 * MIN,
    resolved_ms: null,
    resolved_by: null,
    count: 1,
    story_id: null,
    ...overrides,
  };
}

function event(overrides: Partial<TimelineEvent>): TimelineEvent {
  return {
    kind: "issue_new",
    at_ms: NOW - 3 * H,
    until_ms: null,
    source: DB,
    stream: PG,
    issue: issue(),
    service: null,
    host: null,
    window: null,
    alert: null,
    spike: null,
    spell: { end_ms: NOW - 2 * H, exact: true, latest: true, worse_ms: [] },
    ...overrides,
  };
}

test("the address holds the span and, off now, the end", () => {
  expect(lanesOf(new URLSearchParams(""))).toEqual({ span: 24, to: null });
  expect(lanesOf(new URLSearchParams("span=6&to=1799"))).toEqual({
    span: 6,
    to: 1799,
  });
  // A span not on the ladder, or an end that is not a time, is the default.
  expect(lanesOf(new URLSearchParams("span=5&to=soon"))).toEqual({
    span: 24,
    to: null,
  });
  expect(pageAddress("/timeline?host=1", { span: 168, to: 1799 })).toBe(
    "/timeline?host=1&span=168&to=1799",
  );
  expect(pageAddress("/timeline", { span: 24, to: null })).toBe("/timeline");
});

test("beside a longer list the lanes show the most the hub gives, unless told", () => {
  for (const range of ["7d", "30d", "all"]) {
    const query = `range=${range}`;
    const week = { span: 168, to: null } as const;
    expect(lanesOf(new URLSearchParams(query))).toEqual(week);
    expect(pageAddress(`/timeline?${query}`, week)).toBe(`/timeline?${query}`);
    // A day chosen there is said, since it is not what silence means.
    const day = { span: 24, to: null } as const;
    const address = pageAddress(`/timeline?${query}`, day);
    expect(address).toBe(`/timeline?${query}&span=24`);
    expect(lanesOf(new URLSearchParams(address.split("?")[1]))).toEqual(day);
  }
});

test("a phone shows a day of the lanes, whatever a wide window chose", () => {
  expect(shownLanes({ span: 168, to: 5 }, true)).toEqual({ span: 24, to: 5 });
  expect(shownLanes({ span: 168, to: 5 }, false)).toEqual({
    span: 168,
    to: 5,
  });
});

test("a window that follows now is read to the minute", () => {
  const now = NOW + 25_000;
  const choice = choiceOf(new URLSearchParams("host=1&kind=issues"));
  expect(boundsOf({ span: 24, to: null }, now)).toEqual([NOW - DAY, NOW]);
  expect(windowPath(choice, { span: 3, to: null }, now)).toBe(
    `/api/events/window?from_ms=${String(NOW - 3 * H)}&to_ms=${String(NOW)}&kind=issues&source_id=1`,
  );
});

test("earlier and later move half a window, never past now or what is kept", () => {
  const day = { span: 24, to: null } as const;
  expect(moved(day, -1, NOW, KEPT)).toEqual({ span: 24, to: NOW - 12 * H });
  expect(moved({ span: 24, to: NOW - 12 * H }, 1, NOW, KEPT)).toEqual(day);
  expect(moved({ span: 24, to: KEPT + 30 * H }, -1, NOW, KEPT)).toEqual({
    span: 24,
    to: KEPT + DAY,
  });
});

test("zooming steps the ladder around what was chosen", () => {
  const day = { span: 24, to: null } as const;
  expect(zoomed(day, -1, NOW, KEPT, NOW - 12 * H)).toEqual({
    span: 12,
    to: NOW - 6 * H,
  });
  // Ended at now it stays following now.
  expect(zoomed(day, -1, NOW, KEPT, NOW - 2 * H)).toEqual({
    span: 12,
    to: null,
  });
  expect(zoomed(day, 1, NOW, KEPT, null)).toEqual({ span: 72, to: null });
  expect(zoomed({ span: 1, to: null }, -1, NOW, KEPT, null)).toEqual({
    span: 1,
    to: null,
  });
});

test("each kind is a mark, and a spell's tone says what it is now", () => {
  const marks = marksOf(
    [
      event({ issue: issue({ bucket: "needs" }) }),
      event({ issue: issue({ bucket: "wait" }) }),
      event({ issue: issue({ bucket: "stopped" }) }),
      event({
        issue: issue({ bucket: "needs" }),
        spell: {
          end_ms: NOW - 9 * H,
          exact: false,
          latest: false,
          worse_ms: [],
        },
      }),
      event({
        kind: "service_silent",
        spell: { end_ms: null, exact: true, latest: true, worse_ms: [] },
      }),
      event({
        kind: "host_unreachable",
        stream: null,
        until_ms: null,
        spell: null,
      }),
      event({ kind: "alert_sent", spell: null }),
      event({ kind: "service_updated", issue: null, spell: null }),
      event({ kind: "issue_worse", spell: null }),
      event({ kind: "from_a_later_hub", spell: null }),
    ],
    NOW,
  );
  expect(marks.map((m) => [m.tone, m.end])).toEqual([
    ["needs", NOW],
    ["on", NOW],
    ["quiet", NOW - 2 * H],
    ["quiet", NOW - 9 * H],
    ["silent", NOW],
    ["down", NOW],
    ["alert", null],
    ["upd", null],
  ]);
});

test("hosts by network, quiet ones too, and an opened host's services", () => {
  const hosts = [
    { id: 2, name: "web-1", network: "Office" },
    { id: 1, name: "db-1", network: "Office" },
    { id: 5, name: "files-1", network: "Warehouse" },
  ];
  const marks = marksOf(
    [
      event({ issue: issue({ bucket: "needs" }) }),
      event({ stream: { id: 8, name: "backup" } }),
      event({
        kind: "service_silent",
        stream: { id: 9, name: "archiver" },
        spell: { end_ms: null, exact: true, latest: true, worse_ms: [] },
      }),
    ],
    NOW,
  );
  const [office, warehouse] = lanesFrom(hosts, marks, new Set([1]));
  expect(office?.network).toBe("Office");
  expect(office?.rows.map((r) => r.lane.host.name)).toEqual(["db-1", "web-1"]);
  const db = office?.rows[0];
  expect(db?.needs).toBe(true);
  // A silence is drawn on its service's lane only.
  expect(db?.lane.marks.map((m) => m.tone)).toEqual(["quiet", "needs"]);
  expect(db?.services.map((s) => s.stream?.name)).toEqual([
    "archiver",
    "backup",
    "postgres",
  ]);
  expect(office?.rows[1]?.services).toEqual([]);
  expect(warehouse?.rows[0]?.lane.marks).toEqual([]);
});

test("the time across the top suits the span and names each day", () => {
  const evening = ticksOf(NOW - 2 * H, NOW, NOW).map((t) => t.words);
  expect(evening[0]).toBe("21:00");
  expect(evening).toContain("22:45");
  const week = ticksOf(NOW - 7 * DAY, NOW, NOW).map((t) => t.words);
  expect(week).toEqual([
    "Fri",
    "Sat",
    "Sun",
    "Mon",
    "Tue",
    "Yesterday",
    "Today",
  ]);
  const day = ticksOf(NOW - DAY, NOW, NOW).map((t) => t.words);
  expect(day).toEqual([
    "Today",
    "03:00",
    "06:00",
    "09:00",
    "12:00",
    "15:00",
    "18:00",
    "21:00",
  ]);
  expect(windowWords(NOW - DAY, NOW, NOW)).toBe(
    "Yesterday 22:47 to today 22:47",
  );
});

test("what else was going on around a mark, nearest first", () => {
  const marks = marksOf(
    [
      event({ at_ms: NOW - 3 * H, issue: issue({ bucket: "needs" }) }),
      event({ at_ms: NOW - 3 * H, stream: { id: 8, name: "backup" } }),
      event({
        at_ms: NOW - 3 * H + 20 * MIN,
        kind: "alert_sent",
        spell: null,
      }),
      event({
        kind: "maintenance",
        at_ms: NOW - 5 * H,
        until_ms: NOW - 2 * H,
        stream: null,
        spell: null,
        window: {
          id: 9,
          words: "runner-2 recreated",
          began: 4,
          stopped: 4,
          still: 0,
          events: [],
          more_events: 0,
        },
      }),
      event({
        at_ms: NOW - 9 * H,
        spell: null,
        kind: "service_updated",
        issue: null,
      }),
    ],
    NOW,
  );
  const disk = marks[0];
  if (disk === undefined) throw new Error("no mark");
  expect(aroundOf(disk, marks, NOW).map((a) => a.words)).toEqual([
    "Same minute",
    "20 min after",
    "Since 17:47",
  ]);
  expect(changeBefore(disk, marks)?.tone).toBe("maint");
  // What began another day says which.
  const tuesday = marksOf(
    [
      event({
        at_ms: NOW - 2 * DAY - 22 * H,
        spell: { end_ms: NOW, exact: true, latest: true, worse_ms: [] },
      }),
    ],
    NOW,
  );
  expect(aroundOf(disk, tuesday, NOW).map((a) => a.words)).toEqual([
    "Since Tuesday 00:47",
  ]);
  expect(firstChosen(marks)).toBe(disk);
  expect(spanParts(disk, NOW)).toEqual(["Since today 19:47", "3 h so far"]);
  const earlier = marksOf(
    [
      event({
        spell: {
          end_ms: NOW - 2 * H,
          exact: false,
          latest: false,
          worse_ms: [],
        },
      }),
    ],
    NOW,
  )[0];
  if (earlier === undefined) throw new Error("no mark");
  expect(spanParts(earlier, NOW)).toEqual([
    "From today 19:47",
    "Last seen between 19:47 and 20:47",
  ]);
});

test("a span that ends on another day names the day", () => {
  const over = (exact: boolean) => {
    const mark = marksOf(
      [
        event({
          at_ms: new Date(2026, 11, 1, 8, 0).getTime(),
          spell: {
            end_ms: new Date(2026, 11, 2, 13, 0).getTime(),
            exact,
            latest: false,
            worse_ms: [],
          },
        }),
      ],
      NOW,
    )[0];
    if (mark === undefined) throw new Error("no mark");
    return spanParts(mark, NOW)[exact ? 0 : 1];
  };
  expect(over(true)).toBe("Tuesday 08:00 to yesterday 13:00");
  expect(over(false)).toBe("Last seen between yesterday 12:00 and 13:00");
});
