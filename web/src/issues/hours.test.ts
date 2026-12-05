import { expect, test } from "vitest";

import { inZone } from "../test-helpers";

import { hoursSince, hubHoursIn, midnight } from "./hours";

test("whole days never ask for more hours than the hub gives", () => {
  // The Tuesday after the clocks went back, late: the days hold one of 25 hours.
  const back = Date.UTC(2026, 9, 27, 23, 30);
  expect(inZone("Europe/London", () => hoursSince(back, 7))).toBe(169);
  expect(inZone("Europe/London", () => hoursSince(back, 30))).toBe(721);
  // Half an hour off UTC's hours, the first clock hour begins before midnight.
  const kolkata = Date.UTC(2026, 11, 4, 18, 10);
  expect(inZone("Asia/Kolkata", () => hoursSince(kolkata, 7))).toBe(169);
  expect(inZone("Asia/Kolkata", () => hoursSince(kolkata, 30))).toBe(721);
  // Both at once would be one more, of which the oldest begins before the first day does.
  const both = Date.UTC(2026, 10, 4, 3, 10);
  expect(inZone("America/St_Johns", () => hoursSince(both, 7))).toBe(169);
  expect(inZone("America/St_Johns", () => hoursSince(both, 30))).toBe(721);
});

test("whole days with no change of the clocks ask for each hour since midnight", () => {
  const plain = Date.UTC(2026, 11, 4, 12, 30);
  expect(inZone("Europe/London", () => hoursSince(plain, 7))).toBe(6 * 24 + 13);
  expect(inZone("Europe/London", () => hoursSince(plain, 1))).toBe(13);
});

test("a day holds the hub's hours that begin in it, wherever its midnight falls", () => {
  const H = 3_600_000;
  const hourEnd = (now: number) => now - (now % H) + H;
  // 13:26 in Kolkata: the hub's hours of today began at 00:30 up to 12:30.
  const kolkata = Date.UTC(2026, 11, 5, 7, 56);
  expect(
    inZone("Asia/Kolkata", () =>
      hubHoursIn(midnight(kolkata, 0), hourEnd(kolkata)),
    ),
  ).toBe(13);
  expect(
    inZone("Asia/Kolkata", () =>
      hubHoursIn(midnight(kolkata, 1), midnight(kolkata, 0)),
    ),
  ).toBe(24);
  // 13:41 in Kathmandu, three quarters of an hour off: 00:45 up to 12:45.
  expect(
    inZone("Asia/Kathmandu", () =>
      hubHoursIn(midnight(kolkata, 0), hourEnd(kolkata)),
    ),
  ).toBe(13);
  // The day the clocks went back holds 25, and an hour on the hour counts as one.
  const back = Date.UTC(2026, 9, 26, 12, 0);
  expect(
    inZone("Europe/London", () =>
      hubHoursIn(midnight(back, 1), midnight(back, 0)),
    ),
  ).toBe(25);
  const plain = Date.UTC(2026, 11, 4, 12, 30);
  expect(
    inZone("Europe/London", () =>
      hubHoursIn(midnight(plain, 0), hourEnd(plain)),
    ),
  ).toBe(13);
});
