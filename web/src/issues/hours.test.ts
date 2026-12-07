import { expect, test } from "vitest";

import { inZone } from "../test-helpers";

import { hoursSince } from "./hours";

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
