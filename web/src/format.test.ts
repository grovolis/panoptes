import { expect, test } from "vitest";

import {
  ago,
  clock,
  count,
  every,
  lasting,
  midnight,
  plural,
  rate,
  sourceLabel,
  times,
} from "./format";

test("ago and clock format as the design shows", () => {
  const now = new Date(2026, 10, 11, 14, 5, 30).getTime();
  expect(ago(now - 12_000, now)).toBe("12 s ago");
  expect(ago(now - 4 * 60_000 - 59_000, now)).toBe("4 min ago");
  expect(ago(now - 3 * 3_600_000, now)).toBe("3 h ago");
  expect(ago(now - 2 * 86_400_000 - 5_000, now)).toBe("2 d ago");
  expect(ago(now - 400, now)).toBe("just now");
  // A clock a little ahead of the hub's is not a time in the future.
  expect(ago(now + 5_000, now)).toBe("just now");

  expect(clock(new Date(2026, 10, 11, 14, 5).getTime(), now)).toBe("14:05");
  expect(clock(new Date(2026, 10, 11, 0, 0).getTime(), now)).toBe("00:00");
  expect(clock(new Date(2026, 10, 3, 9, 12).getTime(), now)).toBe(
    "3 Nov 09:12",
  );
  expect(clock(new Date(2025, 8, 30, 23, 59).getTime(), now)).toBe(
    "30 Sep 2025 23:59",
  );
});

test("counts group thousands and intervals read as the shell shows them", () => {
  expect(count(184302)).toBe("184,302");
  expect(count(0)).toBe("0");
  expect(every(300)).toBe("5 min");
  expect(every(45)).toBe("45 s");
  expect(every(90)).toBe("90 s");
  expect(every(7200)).toBe("2 h");
});

test("lasting, rate, times and midnight", () => {
  const now = new Date(2026, 10, 11, 14, 5, 30).getTime();
  expect(lasting(now - 14 * 60_000, now)).toBe("14 min");
  expect(lasting(now - 26 * 3_600_000, now)).toBe("26 h");
  expect(lasting(now - 3 * 86_400_000, now)).toBe("3 d");
  expect(lasting(now - 20_000, now)).toBe("20 s");
  expect(lasting(now + 1_000, now)).toBe("0 s");

  expect(rate(null)).toBe("not known yet");
  expect(rate(0)).toBe("none");
  expect(rate(1 / 24)).toBe("about 1 a day");
  expect(rate(0.01)).toBe("less than 1 a day");
  expect(rate(0.5)).toBe("about 12 a day");
  expect(rate(3.4)).toBe("about 3 an hour");

  expect(times(1)).toBe("once");
  expect(times(41)).toBe("41 times");
  expect(times(1200)).toBe("1,200 times");

  expect(midnight(now)).toBe(new Date(2026, 10, 11).getTime());
});

test("plural and source labels", () => {
  expect(plural(1, "stream")).toBe("1 stream");
  expect(plural(1200, "stream")).toBe("1,200 streams");
  expect(plural(2, "is", "are")).toBe("2 are");
  expect(sourceLabel("docker_local", "nas")).toBe("docker · nas");
  expect(sourceLabel("other", "nas")).toBe("other · nas");
  expect(sourceLabel(undefined, "nas")).toBe("nas");
});
