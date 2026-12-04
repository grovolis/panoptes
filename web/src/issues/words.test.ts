import { expect, test } from "vitest";

import type { IssueRow } from "./issue";
import {
  dayClock,
  firstHour,
  onAxis,
  quietWords,
  sortRows,
  stateName,
  tailOf,
  whenWords,
} from "./words";

const MIN = 60_000;
const H = 60 * MIN;
const DAY = 24 * H;
// 22:47 local time on Thursday 3 December, as the reference stands.
const NOW = new Date(2026, 11, 3, 22, 47).getTime();

function row(overrides: Partial<IssueRow> = {}): IssueRow {
  return {
    id: 1,
    title: "job <n> failed",
    kind: "log",
    status: "open",
    hard_rule: false,
    level: 30,
    count: 9,
    first_seen_ms: NOW - 3 * H,
    last_seen_ms: NOW - 2 * H,
    source: { id: 1, name: "web-1" },
    stream: { id: 11, name: "worker" },
    muted_until_ms: null,
    muted: false,
    pin: null,
    severity: "digest",
    stream_pin: null,
    stream_pin_origin: null,
    flapping: false,
    during_learning: false,
    alert_sent_ms: null,
    summary: null,
    fold: null,
    topic: null,
    related: 0,
    bucket: "wait",
    last_day: Array.from({ length: 24 }, () => 0),
    present: null,
    ...overrides,
  };
}

test("a time of today is its clock, of this week its day, and older its date", () => {
  expect(dayClock(new Date(2026, 11, 3, 19, 10).getTime(), NOW)).toBe("19:10");
  expect(dayClock(new Date(2026, 11, 1, 2, 40).getTime(), NOW)).toBe(
    "Tue 02:40",
  );
  expect(dayClock(new Date(2026, 10, 24, 9, 0).getTime(), NOW)).toBe(
    "24 Nov 09:00",
  );
});

test("the table says when as the reference does", () => {
  expect(whenWords(NOW - 2 * MIN, NOW)).toBe("Now");
  expect(whenWords(new Date(2026, 11, 3, 19, 10).getTime(), NOW)).toBe(
    "Today 19:10",
  );
  expect(whenWords(new Date(2026, 11, 1, 2, 10).getTime(), NOW)).toBe(
    "Tue 02:10",
  );
  expect(whenWords(NOW - 9 * DAY, NOW)).toBe("9 days ago");
});

test("the axis starts 23 clock hours before the current one", () => {
  expect(firstHour(NOW)).toBe(new Date(2026, 11, 2, 23, 0).getTime());
});

test("a row's tail: what needs the owner says so over since when", () => {
  const need = row({ bucket: "needs", first_seen_ms: NOW - 3 * H - 37 * MIN });
  expect(tailOf(need, NOW)).toEqual({
    lead: "Needs you",
    need: true,
    under: "Since 19:10",
  });
});

test("a row's tail: what still happens says for how long or how often", () => {
  expect(tailOf(row({ bucket: "live" }), NOW)).toEqual({
    lead: "3 h 0 min so far",
    need: false,
    under: "",
  });
  const old = row({ bucket: "live", first_seen_ms: NOW - 9 * DAY, count: 900 });
  expect(tailOf(old, NOW).lead).toBe("About 4 an hour");
});

test("a row's tail: what is quiet says when it was last seen", () => {
  expect(tailOf(row(), NOW).lead).toBe("Last seen 20:47");
  const stopped = row({
    bucket: "stopped",
    last_seen_ms: new Date(2026, 11, 1, 2, 50).getTime(),
  });
  expect(tailOf(stopped, NOW).lead).toBe("Last seen Tue 02:50");
  const done = row({ status: "resolved", bucket: null });
  expect(tailOf(done, NOW).lead).toBe("Resolved 20:47");
});

test("a row with nothing in the 24 hours says when it was", () => {
  expect(quietWords(row({ last_seen_ms: NOW - 2 * DAY }), NOW)).toBe(
    "Earlier this week",
  );
  expect(quietWords(row({ last_seen_ms: NOW - 9 * DAY }), NOW)).toBe("Earlier");
});

test("a row's bars are its runs of hours, an observation's from the hours it held", () => {
  const hours = Array.from({ length: 24 }, (_, i) => (i >= 20 ? 3 : 0));
  expect(onAxis(row({ last_day: hours }), NOW).bars).toEqual([[20, 24]]);
  const held = Array.from({ length: 24 }, (_, i) => i === 7);
  expect(onAxis(row({ kind: "observation", present: held }), NOW).bars).toEqual(
    [[7, 8]],
  );
  const old = row({ bucket: "live", first_seen_ms: NOW - 2 * DAY });
  expect(onAxis(old, NOW).recurring).toBe(true);
  const quiet = row({ bucket: "wait", first_seen_ms: NOW - 2 * DAY });
  expect(onAxis(quiet, NOW).recurring).toBe(false);
  expect(onAxis(row({ last_day: undefined }), NOW).bars).toEqual([]);
});

test("each state has its name", () => {
  expect(stateName(row({ bucket: "needs" }))).toBe("Needs you");
  expect(stateName(row({ bucket: "live" }))).toBe("Still happening");
  expect(stateName(row({ bucket: "wait" }))).toBe("Can wait");
  expect(stateName(row({ bucket: "stopped" }))).toBe("Stopped");
  expect(stateName(row({ bucket: "aside" }))).toBe("Set aside");
  expect(stateName(row({ status: "resolved", bucket: null }))).toBe("Resolved");
});

test("rows sort by what to do, then by the newest first, and by any column either way", () => {
  const disk = row({ id: 1, bucket: "needs", topic: "Disk", count: 44 });
  const lag = row({
    id: 2,
    bucket: "wait",
    topic: "Lag",
    first_seen_ms: NOW - 9 * H,
    count: 38,
  });
  const slow = row({
    id: 3,
    bucket: "wait",
    topic: "slow queries",
    first_seen_ms: NOW - 8 * H,
    count: 186,
  });
  const ids = (rows: IssueRow[]) => rows.map((r) => r.id);
  expect(ids(sortRows([lag, slow, disk], { key: "state", dir: 1 }))).toEqual([
    1, 3, 2,
  ]);
  expect(ids(sortRows([lag, slow, disk], { key: "issue", dir: 1 }))).toEqual([
    1, 2, 3,
  ]);
  expect(ids(sortRows([lag, slow, disk], { key: "seen", dir: -1 }))).toEqual([
    3, 1, 2,
  ]);
});
