import { expect, test } from "vitest";

import { isReading, timeToRead, ringProgress } from "./run";

const t = { lastMs: 0, nextMs: 300_000, intervalS: 300 };

test("counts down to the next read", () => {
  expect(timeToRead(t, 108_000)).toBe("3:12");
});

test("rounds a part second up, so that the count never shows 0:00", () => {
  expect(timeToRead(t, 299_500)).toBe("0:01");
});

test("says it is reading once the time has passed", () => {
  expect(isReading(t, 299_999)).toBe(false);
  expect(isReading(t, 300_000)).toBe(true);
  expect(isReading(t, 301_000)).toBe(true);
  expect(timeToRead(t, 300_000)).toBeNull();
});

test("says nothing before a run is known", () => {
  expect(timeToRead(null, 5)).toBeNull();
  expect(
    timeToRead({ lastMs: null, nextMs: null, intervalS: 300 }, 5),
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
  expect(isReading(t, 600_000)).toBe(true);
  expect(ringProgress(t, 600_000)).toBe(1);
  expect(timeToRead(t, 600_001)).toBeNull();
  expect(ringProgress(t, 600_001)).toBe(0);
  expect(isReading(t, 600_001)).toBe(false);
});
