import { describe, expect, test } from "vitest";

import type { StreamView } from "../dashboard/dashboard";
import type { Lane } from "../dashboard/hosts";
import {
  changeWords,
  type HostChange,
  hostCounts,
  reachOf,
  serviceState,
  sortServices,
  weekParts,
  weekTime,
} from "./model";

const H = 3_600_000;
const DAY = 24 * H;
// Thursday 3 December 2026 at 22:47, on the browser's own clock.
const NOW = new Date(2026, 11, 3, 22, 47).getTime();
// A day of this week: up to the 3rd in December, from the 27th in November.
const at = (day: number, hour: number, minute = 0) =>
  new Date(2026, day <= 3 ? 11 : 10, day, hour, minute).getTime();
// The host was first read on 14 October.
const HOST_FIRST = new Date(2026, 9, 14, 10, 10).getTime();

function stream(overrides: Partial<StreamView> = {}): StreamView {
  return {
    id: 1,
    name: "app",
    key: "name:app",
    state: "reading",
    events_per_hour: 10,
    last_event_ms: NOW - 60_000,
    open_issues: 0,
    no_logs: null,
    error: null,
    pin: null,
    pin_origin: null,
    image: "example/app:1",
    version: null,
    first_seen_ms: HOST_FIRST,
    last_listed_ms: NOW,
    ...overrides,
  };
}

function change(overrides: Partial<HostChange> = {}): HostChange {
  return {
    at_ms: at(3, 2, 14),
    kind: "created",
    first: false,
    stream: { id: 1, name: "app" },
    image: "example/app:1",
    from: null,
    to: null,
    ...overrides,
  };
}

describe("a service's state", () => {
  test("logs as usual", () => {
    expect(serviceState(stream(), HOST_FIRST, [], NOW)).toEqual({
      word: "Logging",
      look: "log",
    });
  });

  test("is gone, without a time of its own", () => {
    expect(
      serviceState(stream({ state: "gone" }), HOST_FIRST, [], NOW),
    ).toEqual({
      word: "Gone",
      look: "gone",
    });
  });

  test("is silent for as long as since its last line", () => {
    const silent = (ms: number | null) =>
      serviceState(
        stream({ state: "silent", last_event_ms: ms }),
        HOST_FIRST,
        [],
        NOW,
      ).word;
    expect(silent(at(27, 21, 2))).toBe("Silent for 6 days");
    expect(silent(NOW - 5 * H)).toBe("Silent for 5 hours");
    expect(silent(NOW - 10 * 60_000)).toBe("Silent for under an hour");
    expect(silent(null)).toBe("Silent");
  });

  test("is new since the day it appeared this week, after its host's first read", () => {
    const seen = (ms: number) =>
      serviceState(stream({ first_seen_ms: ms }), HOST_FIRST, [], NOW);
    expect(seen(at(30, 11, 20))).toEqual({
      word: "New since Monday",
      look: "new",
    });
    expect(seen(at(3, 9))).toEqual({ word: "New today", look: "new" });
    expect(seen(at(2, 9)).word).toBe("New since yesterday");
    // Over a week ago, or found on the host's first read, it is not new.
    expect(seen(NOW - 8 * DAY).look).toBe("log");
    expect(
      serviceState(
        stream({ first_seen_ms: HOST_FIRST + 10 * 60_000 }),
        HOST_FIRST,
        [],
        NOW,
      ).look,
    ).toBe("log");
  });

  test("says what changed in it today", () => {
    const today = (c: HostChange) =>
      serviceState(stream(), HOST_FIRST, [c], NOW);
    expect(today(change())).toEqual({ word: "Recreated today", look: "new" });
    expect(today(change({ kind: "updated" })).word).toBe("Updated today");
    expect(today(change({ kind: "image_changed" })).word).toBe(
      "New image today",
    );
    // Yesterday's change, or another stream's, says nothing.
    expect(today(change({ at_ms: at(2, 23) })).look).toBe("log");
    expect(today(change({ stream: { id: 2, name: "db" } })).look).toBe("log");
  });

  test("otherwise says how it is read", () => {
    const word = (state: string) =>
      serviceState(stream({ state }), HOST_FIRST, [], NOW).word;
    expect(word("attention")).toBe("Logging");
    expect(word("unread")).toBe("Not read");
    expect(word("ignored")).toBe("Ignored");
    expect(word("something_new")).toBe("something_new");
  });
});

test("a host counts what is new, silent and gone", () => {
  const streams = [
    stream({ id: 1 }),
    stream({ id: 2, first_seen_ms: at(30, 11, 20) }),
    stream({ id: 3, state: "silent" }),
    stream({ id: 4, state: "gone", first_seen_ms: at(30, 11) }),
  ];
  expect(hostCounts(streams, NOW)).toEqual({ new: 1, silent: 1, gone: 1 });
  expect(hostCounts([], NOW)).toEqual({ new: 0, silent: 0, gone: 0 });
});

test("the page's sentence names each count once, the first with what it counts", () => {
  expect(weekParts({ new: 2, silent: 1, gone: 1 })).toEqual([
    ["2 services are new", " this week, "],
    ["1 is silent", " and "],
    ["1 is gone", "."],
  ]);
  expect(weekParts({ new: 0, silent: 1, gone: 3 })).toEqual([
    ["1 service is silent", " and "],
    ["3 are gone", "."],
  ]);
  expect(weekParts({ new: 1, silent: 0, gone: 0 })).toEqual([
    ["1 service is new", " this week."],
  ]);
  expect(weekParts({ new: 0, silent: 0, gone: 0 })).toEqual([]);
});

describe("the reach line", () => {
  // 72 hours that end with the current one, Thursday 22:00.
  const FIRST = at(30, 23);
  function lane(marks: Record<number, Lane["marks"][number]>): Lane {
    return {
      source_id: 1,
      events: [],
      marks: Array.from({ length: 72 }, (_, i) => marks[i] ?? null),
      need: null,
      can_wait: 0,
    };
  }

  test("names the days that hold enough of the line at their middles", () => {
    const reach = reachOf(lane({}), FIRST, 72, NOW);
    expect(reach.days.map((d) => d.label)).toEqual(["Tue", "Wed", "Thu"]);
    expect(reach.days.map((d) => Math.round(d.at * 72 * 10) / 10)).toEqual([
      13, 37, 60.5,
    ]);
    expect(reach.stretches).toEqual([]);
    expect(reach.words).toBe("In reach for the last 3 days");
  });

  test("draws maintenance and outages as stretches, the hours of each run together", () => {
    const reach = reachOf(
      lane({
        10: "down",
        11: "down",
        12: "maintenance",
        51: "maintenance",
        60: "now",
      }),
      FIRST,
      72,
      NOW,
    );
    expect(reach.stretches).toEqual([
      { from: 10 / 72, to: 12 / 72, kind: "gap" },
      { from: 12 / 72, to: 13 / 72, kind: "mnt" },
      { from: 51 / 72, to: 52 / 72, kind: "mnt" },
    ]);
    expect(reach.words).toBe("Out of reach for about 2 hours on Tuesday");
  });

  test("says when a host is out of reach now or was today", () => {
    expect(reachOf(lane({ 71: "down" }), FIRST, 72, NOW).words).toBe(
      "Out of reach now",
    );
    expect(reachOf(lane({ 60: "down" }), FIRST, 72, NOW).words).toBe(
      "Out of reach for about 1 hour today",
    );
  });

  test("is empty without a lane", () => {
    expect(reachOf(undefined, FIRST, 72, NOW).stretches).toEqual([]);
  });
});

test("a change is told in words", () => {
  expect(
    changeWords(change({ first: true, at_ms: at(30, 11, 20) }), NOW),
  ).toEqual({
    when: "Mon 11:20",
    what: "app appeared",
    more: "A new container, watched from its first line.",
  });
  expect(changeWords(change(), NOW)).toEqual({
    when: "Today 02:14",
    what: "app was recreated",
    more: "A new container in its place, from example/app:1.",
  });
  expect(changeWords(change({ image: null }), NOW).more).toBe(
    "A new container in its place.",
  );
  expect(
    changeWords(change({ kind: "image_changed", image: "pg:17.7" }), NOW),
  ).toMatchObject({
    what: "app moved to another image",
    more: "Now pg:17.7.",
  });
  expect(
    changeWords(change({ kind: "image_changed", image: null }), NOW).more,
  ).toBe("");
  expect(
    changeWords(
      change({ kind: "updated", from: "2026.11.0", to: "2026.12.0" }),
      NOW,
    ).what,
  ).toBe("app updated 2026.11.0 to 2026.12.0");
  expect(changeWords(change({ kind: "updated" }), NOW).what).toBe(
    "app updated",
  );
  expect(changeWords(change({ kind: "other" }), NOW).what).toBe("app changed");
});

test("a time this week is told by its day, an older one by its date", () => {
  expect(weekTime(at(3, 22, 46), NOW)).toBe("22:46");
  expect(weekTime(at(27, 21, 2), NOW)).toBe("Fri 21:02");
  expect(weekTime(new Date(2026, 9, 14, 10, 5).getTime(), NOW)).toBe(
    "14 Oct 10:05",
  );
});

test("the services are ordered by what to look at, or by a column", () => {
  const rows = [
    {
      stream: stream({ id: 1, name: "b", open_issues: 2, events_per_hour: 5 }),
      state: { word: "Logging", look: "log" as const },
    },
    {
      stream: stream({ id: 2, name: "a", open_issues: 0, events_per_hour: 50 }),
      state: { word: "Logging", look: "log" as const },
    },
    {
      stream: stream({ id: 3, name: "c", open_issues: 0, events_per_hour: 0 }),
      state: { word: "Gone", look: "gone" as const },
    },
  ];
  const names = (
    key: Parameters<typeof sortServices>[1]["key"],
    dir: 1 | -1 = 1,
  ) => sortServices(rows, { key, dir }).map((r) => r.stream.name);
  expect(names("look")).toEqual(["c", "b", "a"]);
  expect(names("name")).toEqual(["a", "b", "c"]);
  expect(names("name", -1)).toEqual(["c", "b", "a"]);
  expect(names("rate", -1)).toEqual(["a", "b", "c"]);
  expect(names("issues", -1)).toEqual(["b", "a", "c"]);
  expect(names("state")).toEqual(["c", "a", "b"]);
});
