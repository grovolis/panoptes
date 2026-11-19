import { expect, test } from "vitest";

import type { Lane } from "./hosts";
import { hostInitials, watchedSince } from "./tiles";

const H = 3_600_000;

test.each([
  ["Home Assistant", "HA"],
  ["web-1", "W1"],
  ["web-2", "W2"],
  ["db-primary", "DP"],
  ["db-replica", "DR"],
  ["edge", "ED"],
  ["7", "7"],
  ["---", "?"],
  ["", "?"],
  ["nas_backup.local", "NB"],
  ["  spaced   out  ", "SO"],
  ["élan", "ÉL"],
  ["x".repeat(80), "XX"],
  // A numbered host takes the last digit of its number, so that a row of
  // them tells apart.
  ["web-10", "W0"],
  ["web-11", "W1"],
  ["docker-host-01", "D1"],
  ["docker-host-02", "D2"],
  ["production-web-2", "P2"],
])("%s is %s", (name, tile) => {
  expect(hostInitials(name)).toBe(tile);
});

function lane(events: (number | null)[]): Lane {
  return { source_id: 1, events, marks: [], need: null, can_wait: 0 };
}

// Mon 16 Nov 2026, 10:00 in the browser's zone.
const FIRST = new Date(2026, 10, 16, 10, 0).getTime();
const THURSDAY = new Date(2026, 10, 19, 9, 0).getTime();

test("a lane that starts empty says when it was first watched, with the day", () => {
  const events = Array.from({ length: 72 }, (_, i) => (i < 29 ? null : 5));
  expect(watchedSince(lane(events), FIRST, THURSDAY)).toBe(
    "Watched since Tue 15:00",
  );
});

test("an hour of today is given without its day", () => {
  const events = Array.from({ length: 72 }, (_, i) => (i < 71 ? null : 5));
  const now = FIRST + 71 * H + 1000;
  expect(watchedSince(lane(events), FIRST, now)).toBe("Watched since 09:00");
});

test("a lane watched throughout, or never, says nothing", () => {
  expect(watchedSince(lane([1, 2, 3]), FIRST, THURSDAY)).toBeNull();
  expect(watchedSince(lane([null, null]), FIRST, THURSDAY)).toBeNull();
  expect(watchedSince(lane([]), FIRST, THURSDAY)).toBeNull();
});
