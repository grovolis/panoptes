import { expect, test } from "vitest";

import type { Lane, LaneMark } from "./hosts";
import { cellReadout } from "./readout";

// Monday 16 Nov, 10:00 in the browser's own zone, as the lanes' hours are.
const MON_10 = new Date(2026, 10, 16, 10).getTime();
const NOW = new Date(2026, 10, 19, 9, 30).getTime();

function lane(
  events: (number | null)[],
  marks: (LaneMark | null)[] = [],
): Lane {
  return {
    source_id: 1,
    events,
    marks: events.map((_, i) => marks[i] ?? null),
    need: null,
    can_wait: 0,
  };
}

test("names the hour and its lines", () => {
  expect(cellReadout(lane([312]), 0, MON_10, NOW)).toEqual({
    when: "Mon 16 Nov, 10:00",
    lines: "312 lines",
    state: "Quiet",
    tone: "quiet",
  });
});

test("counts the hours on from the first one", () => {
  expect(cellReadout(lane([1, 2, 1_204]), 2, MON_10, NOW)).toMatchObject({
    when: "Mon 16 Nov, 12:00",
    lines: "1,204 lines",
  });
  expect(
    cellReadout(lane(Array.from({ length: 20 }, () => 5)), 15, MON_10, NOW)
      .when,
  ).toBe("Tue 17 Nov, 01:00");
});

test("one line is not lines, and none is still a count", () => {
  expect(cellReadout(lane([1, 0]), 0, MON_10, NOW).lines).toBe("1 line");
  expect(cellReadout(lane([1, 0]), 1, MON_10, NOW).lines).toBe("0 lines");
});

test.each<[LaneMark, string, string]>([
  ["now", "Needed attention", "warm"],
  ["earlier", "An issue was open", "quiet"],
  ["maintenance", "Maintenance", "quiet"],
  ["alerted", "Alert sent, since resolved", "quiet"],
  ["down", "Unreachable", "red"],
])("mark %s reads %s", (mark, state, tone) => {
  expect(cellReadout(lane([40], [mark]), 0, MON_10, NOW)).toMatchObject({
    lines: "40 lines",
    state,
    tone,
  });
});

test("an hour before watching has no lines", () => {
  expect(cellReadout(lane([null]), 0, MON_10, NOW)).toMatchObject({
    lines: "No lines",
    state: "Not watched yet",
    tone: "quiet",
  });
});

test("a mark on an hour before watching does not make it watched", () => {
  expect(cellReadout(lane([null], ["down"]), 0, MON_10, NOW)).toMatchObject({
    state: "Not watched yet",
  });
});

test("an hour in another year names it", () => {
  const then = new Date(2025, 11, 31, 23).getTime();
  expect(cellReadout(lane([3]), 0, then, NOW).when).toBe(
    "Wed 31 Dec 2025, 23:00",
  );
});
