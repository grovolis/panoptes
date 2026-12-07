import { expect, test } from "vitest";

import type { IssueRow } from "./issue";
import {
  dayCells,
  dayClock,
  dayWords,
  firstHour,
  issueName,
  lastWords,
  placeOf,
  rateLines,
  sinceWords,
  stateOf,
  tabOf,
} from "./words";

const MIN = 60_000;
const H = 60 * MIN;
// 22:47 local time on Thursday 3 December.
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

test("since when and when last are said in as few words as a column holds", () => {
  const at = (...when: [number, number, number, number, number]) =>
    new Date(...when).getTime();
  expect(sinceWords(at(2026, 11, 3, 19, 10), NOW)).toBe("19:10");
  expect(sinceWords(at(2026, 11, 1, 2, 40), NOW)).toBe("Tue 02:40");
  expect(sinceWords(at(2026, 10, 15, 9, 0), NOW)).toBe("18 days");
  expect(lastWords(NOW - 2 * MIN, NOW)).toBe("now");
  expect(lastWords(at(2026, 11, 3, 22, 38), NOW)).toBe("22:38");
  expect(lastWords(at(2026, 11, 1, 2, 40), NOW)).toBe("Tue 02:40");
  expect(lastWords(at(2026, 10, 15, 9, 0), NOW)).toBe("18 days ago");
});

test("an issue is called by its topic where the model gave one, and placed by its service and host", () => {
  expect(issueName(row())).toBe("job <n> failed");
  expect(issueName(row({ topic: "" }))).toBe("job <n> failed");
  expect(issueName(row({ topic: "Failed jobs" }))).toBe("Failed jobs");
  expect(placeOf(row())).toBe("worker on web-1");
  expect(placeOf(row({ stream: null }))).toBe("web-1");
});

test("each group of the hub falls under one tab, and a resolved issue under the last", () => {
  expect(tabOf(row({ bucket: "needs" }))).toBe("needs");
  expect(tabOf(row({ bucket: "live" }))).toBe("ongoing");
  expect(tabOf(row({ bucket: "wait" }))).toBe("ongoing");
  expect(tabOf(row({ bucket: "stopped" }))).toBe("quiet");
  expect(tabOf(row({ bucket: "aside" }))).toBe("aside");
  expect(tabOf(row({ status: "resolved", bucket: null }))).toBe("resolved");
});

test("a state is a mark and a word for what the issue asks of the owner", () => {
  const needs = (overrides: Partial<IssueRow>) =>
    stateOf(row({ bucket: "needs", ...overrides }));
  expect(needs({ status: "new" })).toEqual(["needs", "New"]);
  expect(needs({ status: "worse" })).toEqual(["needs", "Worse"]);
  expect(needs({ status: "returned" })).toEqual(["needs", "Came back"]);
  expect(needs({ status: "untriaged" })).toEqual(["needs", "Not assessed yet"]);
  expect(needs({ status: "open" })).toEqual(["needs", "Needs you"]);
  // Red is for what is serious, whatever its status.
  expect(needs({ status: "worse", hard_rule: true })).toEqual([
    "serious",
    "Serious",
  ]);
  expect(stateOf(row({ bucket: "live" }))).toEqual(["ongoing", "Ongoing"]);
  expect(stateOf(row({ bucket: "stopped" }))).toEqual(["quiet", "Gone quiet"]);
  expect(stateOf(row({ status: "resolved", bucket: null }))).toEqual([
    "resolved",
    "Resolved",
  ]);
});

test("what is set aside says why", () => {
  const aside = (overrides: Partial<IssueRow>) =>
    stateOf(row({ bucket: "aside", ...overrides }))[1];
  expect(stateOf(row({ bucket: "aside" }))[0]).toBe("aside");
  expect(aside({ muted: true, severity: "ignore" })).toBe("Muted");
  expect(aside({ pin: "ignore" })).toBe("Set to Noise");
  expect(aside({ stream_pin: "ignore" })).toBe("Set to Noise");
  expect(aside({ severity: "ignore" })).toBe("Judged harmless");
  expect(aside({})).toBe("Set aside");
});

const QUIET = Array.from({ length: 24 }, () => 0);

test("the rate is the hour now over the usual one, and for what is quiet the day's sum", () => {
  const day = {
    last_day: QUIET.map((_, at) => (at >= 22 ? 6 : 0)),
    present: null,
    baseline_per_hour: 2,
  };
  expect(rateLines(day, "ongoing")).toEqual(["6 an hour", "usually 2"]);
  const usually = (usual: number) =>
    rateLines({ ...day, baseline_per_hour: usual }, "ongoing")[1];
  expect(usually(1234.4)).toBe("usually 1,234");
  expect(usually(3.84)).toBe("usually 3.8");
  expect(usually(0.3)).toBe("usually 0.3");
  expect(usually(0.01)).toBe("usually under 0.1");
  expect(usually(0)).toBe("usually 0");
  // Without a usual rate there is nothing true to set beside the hour's.
  expect(rateLines({ ...day, baseline_per_hour: null }, "needs")).toEqual([
    "6 an hour",
    "",
  ]);
  expect(rateLines(day, "quiet")).toEqual(["12 in 24 h", ""]);
  expect(rateLines({ ...day, last_day: QUIET }, "resolved")).toEqual([
    "None in 24 h",
    "",
  ]);
});

test("an hour that saw none says under 1 an hour, not 0", () => {
  const day = {
    last_day: QUIET.map((_, at) => (at === 20 ? 3 : 0)),
    present: null,
    baseline_per_hour: null,
  };
  expect(rateLines(day, "ongoing")).toEqual(["Under 1 an hour", ""]);
  expect(rateLines({ ...day, baseline_per_hour: 0.3 }, "needs")).toEqual([
    "Under 1 an hour",
    "usually 0.3",
  ]);
  expect(rateLines({ ...day, last_day: QUIET }, "ongoing")[0]).toBe(
    "Under 1 an hour",
  );
});

test("an observation's rate is the hours its condition held", () => {
  const held = (n: number) => ({
    last_day: QUIET,
    present: QUIET.map((_, at) => at < n),
    baseline_per_hour: null,
  });
  expect(rateLines(held(24), "needs")).toEqual(["All day", ""]);
  expect(rateLines(held(5), "needs")).toEqual(["5 of 24 h", ""]);
  expect(rateLines(held(0), "quiet")).toEqual(["None in 24 h", ""]);
});

test("the day's cells are shaded against the usual rate, and amber from the hour it needed the owner", () => {
  const first = firstHour(NOW);
  const day = {
    last_day: QUIET.map((_, at) => (at === 20 ? 2 : at === 22 ? 30 : 0)),
    present: null,
    baseline_per_hour: 2,
  };
  const calm = dayCells(day, NOW, null);
  expect(calm).toHaveLength(24);
  expect(calm[0]).toEqual({});
  expect(calm[20]).toMatchObject({ level: 1, amber: false });
  expect(calm[22]).toMatchObject({ level: 4, amber: false });
  expect(calm[22]?.tip).toMatch(/^\d\d:\d\d\. 30 seen$/);
  // From 21 hours into the day on: the hour before it stays on the ramp.
  const hot = dayCells(day, NOW, first + 21 * H + 5 * MIN);
  expect(hot[20]).toMatchObject({ level: 1, amber: false });
  expect(hot[22]).toMatchObject({ level: 4, amber: true });
});

test("an observation's cells are the hours it held", () => {
  const day = {
    last_day: QUIET,
    present: QUIET.map((_, at) => at >= 22),
    baseline_per_hour: null,
  };
  const cells = dayCells(day, NOW, null);
  expect(cells[21]).toEqual({});
  expect(cells[23]).toMatchObject({ level: 3 });
  expect(cells[23]?.tip).toMatch(/It held$/);
  expect(dayWords(day)).toBe("Last 24 hours: it held in 2 of them");
});

test("the cells are said in words", () => {
  const day = { last_day: QUIET, present: null, baseline_per_hour: null };
  expect(dayWords(day)).toBe("Last 24 hours: not seen");
  expect(
    dayWords({ ...day, last_day: QUIET.map((_, at) => (at > 21 ? 7 : 0)) }),
  ).toBe("Last 24 hours: seen 14 times in 2 of them");
});
