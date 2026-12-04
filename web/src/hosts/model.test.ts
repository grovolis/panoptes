import { describe, expect, test } from "vitest";

import type { StreamView } from "../dashboard/dashboard";
import {
  changeWords,
  type HostChange,
  hostCounts,
  type HostReach,
  lastOutage,
  reachFrame,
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
  // Friday 27 November at midnight to the midnight after Thursday.
  const FROM = at(27, 0);
  const TO = new Date(2026, 11, 4).getTime();
  function host(
    outages: HostReach["outages"],
    maintenance: HostReach["maintenance"] = [],
  ): HostReach {
    return { source_id: 1, outages, maintenance };
  }

  test("draws the week from midnight six days back, each day named at its middle", () => {
    expect(reachFrame(NOW)).toEqual({ from: FROM, to: TO });
    const reach = reachOf(host([]), NOW);
    expect(reach.days.map((d) => d.label)).toEqual([
      "Fri",
      "Sat",
      "Sun",
      "Mon",
      "Tue",
      "Wed",
      "Thu",
    ]);
    expect(reach.days.map((d) => Math.round(d.at * 14))).toEqual([
      1, 3, 5, 7, 9, 11, 13,
    ]);
    expect(reach.stretches).toEqual([]);
    expect(reach.words).toBe("In reach all week");
  });

  test("draws each period and window to the minute, and names the last period", () => {
    const span = TO - FROM;
    const reach = reachOf(
      host(
        [{ start_ms: at(30, 9, 20), end_ms: at(30, 10) }],
        [{ start_ms: at(29, 3), end_ms: at(29, 4) }],
      ),
      NOW,
    );
    expect(reach.stretches).toEqual([
      {
        from: (at(29, 3) - FROM) / span,
        to: (at(29, 4) - FROM) / span,
        kind: "mnt",
      },
      {
        from: (at(30, 9, 20) - FROM) / span,
        to: (at(30, 10) - FROM) / span,
        kind: "gap",
      },
    ]);
    expect(reach.words).toBe("Out of reach for 40 minutes on Monday");
    expect(
      lastOutage(host([{ start_ms: at(30, 9, 20), end_ms: at(30, 10) }]), NOW),
    ).toEqual({
      lasted: "40 minutes",
      day: "on Monday",
    });
  });

  test("clips what began before the week, and leaves out what ended before it", () => {
    const reach = reachOf(
      host([
        { start_ms: at(20, 0), end_ms: at(21, 0) },
        { start_ms: at(26, 22), end_ms: at(27, 2) },
      ]),
      NOW,
    );
    expect(reach.stretches.map((s) => [s.from, s.kind])).toEqual([[0, "gap"]]);
  });

  test("says when a host is out of reach now, was today, or was more than once", () => {
    expect(
      reachOf(host([{ start_ms: NOW - H, end_ms: null }]), NOW).words,
    ).toBe("Out of reach now");
    expect(
      lastOutage(host([{ start_ms: NOW - H, end_ms: null }]), NOW),
    ).toBeNull();
    expect(
      reachOf(host([{ start_ms: at(3, 8), end_ms: at(3, 11) }]), NOW).words,
    ).toBe("Out of reach for about 3 hours today");
    expect(
      reachOf(
        host([
          { start_ms: at(28, 8), end_ms: at(28, 8, 5) },
          { start_ms: at(2, 8), end_ms: at(2, 8, 1) },
        ]),
        NOW,
      ).words,
    ).toBe("Out of reach 2 times this week, last for 1 minute yesterday");
  });

  test("is empty without the host", () => {
    expect(reachOf(undefined, NOW).stretches).toEqual([]);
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
