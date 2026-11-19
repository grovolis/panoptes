import { expect, test } from "vitest";

import { isReading, nextReadLabel, ringProgress } from "./run";

const t = { lastMs: 0, nextMs: 300_000, intervalS: 300 };

test("counts down to the next read", () => {
  expect(nextReadLabel(t, 108_000)).toBe("Next read in 3:12");
});

test("rounds a part second up, so that the count never shows 0:00", () => {
  expect(nextReadLabel(t, 299_500)).toBe("Next read in 0:01");
});

test("says it is reading once the time has passed", () => {
  expect(nextReadLabel(t, 300_000)).toBe("Reading your hosts");
  expect(nextReadLabel(t, 301_000)).toBe("Reading your hosts");
});

test("says nothing before a run is known", () => {
  expect(nextReadLabel(null, 5)).toBeNull();
  expect(
    nextReadLabel({ lastMs: null, nextMs: null, intervalS: 300 }, 5),
  ).toBeNull();
});

test("fills the ring with the share of the interval gone", () => {
  expect(ringProgress(t, 150_000)).toBeCloseTo(0.5);
  expect(ringProgress(t, 400_000)).toBe(1);
  expect(ringProgress(t, -5_000)).toBe(0);
  expect(ringProgress(null, 1)).toBe(0);
});

test("takes the interval from the two runs when the setting is not known", () => {
  expect(
    ringProgress({ lastMs: 0, nextMs: 600_000, intervalS: null }, 150_000),
  ).toBeCloseTo(0.25);
  expect(
    ringProgress({ lastMs: null, nextMs: 600_000, intervalS: null }, 150_000),
  ).toBe(0);
});

test("says nothing and empties the ring once the timing is more than an interval old", () => {
  // Due at 300 s with a 300 s interval, so stale from 600 s on.
  expect(nextReadLabel(t, 600_000)).toBe("Reading your hosts");
  expect(ringProgress(t, 600_000)).toBe(1);
  expect(nextReadLabel(t, 600_001)).toBeNull();
  expect(ringProgress(t, 600_001)).toBe(0);
  expect(isReading(t, 600_001)).toBe(false);
});
