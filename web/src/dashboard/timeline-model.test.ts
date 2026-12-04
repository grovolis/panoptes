import { expect, test } from "vitest";

import { inZone } from "../test-helpers";

import {
  type TimelineIssue,
  hostWords,
  issueTail,
  issueType,
  rangeHours,
  recurring,
  share,
  stateWord,
  stretches,
  ticks,
} from "./timeline-model";

const MIN = 60_000;
const H = 60 * MIN;
// 22:47 local time on a Thursday, as the reference stands.
const NOW = new Date(2026, 11, 3, 22, 47).getTime();
const FIRST = new Date(2026, 11, 2, 23, 0).getTime();

function issue(overrides: Partial<TimelineIssue> = {}): TimelineIssue {
  return {
    id: 1,
    title: "ERROR <n> timed out",
    topic: null,
    kind: "log",
    status: "open",
    level: 30,
    count: 12,
    first_seen_ms: NOW - 3 * H,
    last_seen_ms: NOW - 2 * MIN,
    source: { id: 1, name: "db-1" },
    stream: { id: 11, name: "backup" },
    flapping: false,
    alert_sent_ms: null,
    bucket: "live",
    last_day: Array.from({ length: 24 }, () => 0),
    present: null,
    resolved_ms: null,
    ...overrides,
  };
}

test("an issue's type is its kind, else its level", () => {
  expect(issueType(issue({ kind: "observation", level: null }))).toBe("obs");
  expect(issueType(issue({ level: 50 }))).toBe("error");
  expect(issueType(issue({ level: 40 }))).toBe("error");
  expect(issueType(issue({ level: 30 }))).toBe("warning");
  expect(issueType(issue({ level: 20 }))).toBe("info");
  expect(issueType(issue({ level: null }))).toBe("info");
});

test("a bar is each run of hours with a sighting, an observation's from its hours held", () => {
  const hours = Array.from({ length: 24 }, (_, i) =>
    i === 3 || i >= 20 ? 2 : 0,
  );
  expect(stretches(issue({ last_day: hours }))).toEqual([
    [3, 4],
    [20, 24],
  ]);
  const held = Array.from({ length: 24 }, (_, i) => i >= 22);
  expect(stretches(issue({ kind: "observation", present: held }))).toEqual([
    [22, 24],
  ]);
  expect(stretches(issue())).toEqual([]);
});

test("an issue that has gone on since before the 24 hours keeps recurring, as does a flapping one", () => {
  expect(recurring(issue({ first_seen_ms: FIRST - 9 * 24 * H }), FIRST)).toBe(
    true,
  );
  expect(recurring(issue(), FIRST)).toBe(false);
  expect(recurring(issue({ flapping: true }), FIRST)).toBe(true);
  expect(
    recurring(
      issue({ first_seen_ms: FIRST - 2 * H, status: "resolved" }),
      FIRST,
    ),
  ).toBe(false);
});

test("a moment is placed along the axis, which ends now", () => {
  expect(share(FIRST, FIRST, NOW)).toBe(0);
  expect(share(NOW, FIRST, NOW)).toBe(100);
  expect(share(FIRST - H, FIRST, NOW)).toBe(0);
  expect(share(NOW + H, FIRST, NOW)).toBe(100);
  expect(share(FIRST + (NOW - FIRST) / 2, FIRST, NOW)).toBeCloseTo(50);
});

test("the ticks fall every three hours of the clock, or six on a narrow screen", () => {
  expect(ticks(FIRST, NOW, 3).map((t) => t.label)).toEqual([
    "00:00",
    "03:00",
    "06:00",
    "09:00",
    "12:00",
    "15:00",
    "18:00",
    "21:00",
  ]);
  expect(ticks(FIRST, NOW, 6).map((t) => t.label)).toEqual([
    "00:00",
    "06:00",
    "12:00",
    "18:00",
  ]);
});

test("an issue's state is said as the overview says it", () => {
  expect(stateWord(issue({ bucket: "needs" }))).toBe("Needs you");
  expect(stateWord(issue({ bucket: "live" }))).toBe("Can wait");
  expect(stateWord(issue({ bucket: "wait" }))).toBe("Can wait");
  expect(stateWord(issue({ bucket: "aside" }))).toBe("Set aside");
  expect(stateWord(issue({ status: "resolved", bucket: null }))).toBe(
    "Resolved",
  );
});

test("the words at a row's end say since when, for how long, how often or when it was resolved", () => {
  expect(
    issueTail(
      issue({ bucket: "needs", first_seen_ms: NOW - 3 * H - 37 * MIN }),
      FIRST,
      NOW,
    ),
  ).toBe("Since 19:10");
  expect(
    issueTail(issue({ first_seen_ms: NOW - 3 * H - 37 * MIN }), FIRST, NOW),
  ).toBe("3 h 37 min so far");
  expect(issueTail(issue({ first_seen_ms: NOW - 40 * MIN }), FIRST, NOW)).toBe(
    "40 min so far",
  );
  expect(
    issueTail(
      issue({ first_seen_ms: NOW - 9 * 24 * H, count: 955 }),
      FIRST,
      NOW,
    ),
  ).toBe("About 4 an hour");
  expect(
    issueTail(
      issue({ first_seen_ms: NOW - 30 * 24 * H, count: 90 }),
      FIRST,
      NOW,
    ),
  ).toBe("About 3 a day");
  expect(
    issueTail(
      issue({
        status: "resolved",
        bucket: null,
        resolved_ms: new Date(2026, 11, 3, 10, 5).getTime(),
      }),
      FIRST,
      NOW,
    ),
  ).toBe("Resolved 10:05");
});

test("a host says what needs the owner, else why it is not read, else what can wait", () => {
  const host = { state: "healthy", learning_until_ms: 0 };
  expect(
    hostWords(host, { need: { reason: "urgent" }, can_wait: 0 }, NOW),
  ).toEqual(["new", "Needs you"]);
  expect(
    hostWords(host, { need: { reason: "unreachable" }, can_wait: 0 }, NOW),
  ).toEqual(["down", "Unreachable"]);
  expect(hostWords(host, { need: null, can_wait: 19 }, NOW)).toEqual([
    "quiet",
    "Quiet, 19 can wait",
  ]);
  expect(hostWords(host, undefined, NOW)).toEqual(["quiet", "Quiet"]);
  expect(
    hostWords({ state: "healthy", learning_until_ms: NOW + H }, undefined, NOW),
  ).toEqual(["quiet", "Learning until 23:47"]);
});

test("a week never asks for more hours than the hub gives", () => {
  // The Tuesday after the clocks went back, late: the week holds a day of 25 hours.
  const back = Date.UTC(2026, 9, 27, 23, 30);
  expect(inZone("Europe/London", () => rangeHours(168, back))).toBe(169);
  // Half an hour off UTC's hours, the first clock hour begins before midnight.
  const kolkata = Date.UTC(2026, 11, 4, 18, 10);
  expect(inZone("Asia/Kolkata", () => rangeHours(168, kolkata))).toBe(169);
  expect(inZone("Asia/Kolkata", () => new Date(kolkata).getHours())).toBe(23);
  // Both at once would be 170, of which the oldest begins before the week does.
  const both = Date.UTC(2026, 10, 4, 3, 10);
  expect(inZone("America/St_Johns", () => rangeHours(168, both))).toBe(169);
  expect(rangeHours(24, back)).toBe(24);
});
