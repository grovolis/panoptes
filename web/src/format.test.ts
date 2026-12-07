import { expect, test } from "vitest";

import {
  approx,
  costText,
  ago,
  clock,
  count,
  dateOf,
  dayAt,
  every,
  everyWords,
  lasting,
  midnight,
  localInput,
  plural,
  precise,
  rate,
  kindName,
  sourceLabel,
  times,
  usd,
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

test("dateOf names the day, with its year only when it is not this one", () => {
  const now = new Date(2026, 10, 11, 14, 5).getTime();
  expect(dateOf(new Date(2026, 10, 11, 8, 0).getTime(), now)).toBe("11 Nov");
  expect(dateOf(new Date(2026, 0, 2, 23, 59).getTime(), now)).toBe("2 Jan");
  expect(dateOf(new Date(2025, 11, 31, 8, 0).getTime(), now)).toBe(
    "31 Dec 2025",
  );
});

test("dayAt writes the month out, with its year only when it is not this one", () => {
  const now = new Date(2026, 10, 20, 14, 55).getTime();
  expect(dayAt(new Date(2026, 10, 17, 9, 12).getTime(), now)).toBe(
    "17 November at 09:12",
  );
  expect(dayAt(new Date(2025, 8, 3, 23, 5).getTime(), now)).toBe(
    "3 September 2025 at 23:05",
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

test("an interval in words is in the largest unit that keeps it whole", () => {
  expect(everyWords(300)).toBe("5 minutes");
  expect(everyWords(60)).toBe("1 minute");
  expect(everyWords(3600)).toBe("1 hour");
  expect(everyWords(7200)).toBe("2 hours");
  expect(everyWords(45)).toBe("45 seconds");
  expect(everyWords(90)).toBe("90 seconds");
  expect(everyWords(1)).toBe("1 second");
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

test("usd keeps two significant digits under a cent", () => {
  expect(usd("0.000000")).toBe("$0.00");
  expect(usd("0.000040")).toBe("under $0.0001");
  expect(usd("0.004213")).toBe("$0.0042");
  expect(usd("0.000123")).toBe("$0.00012");
  expect(usd("0.010000")).toBe("$0.01");
  expect(usd("1.234567")).toBe("$1.23");
  expect(usd("12.000000")).toBe("$12.00");
});

test("plural and source labels", () => {
  expect(plural(1, "stream")).toBe("1 stream");
  expect(plural(1200, "stream")).toBe("1,200 streams");
  expect(plural(2, "is", "are")).toBe("2 are");
  expect(sourceLabel("docker_local", "nas")).toBe("docker · nas");
  expect(sourceLabel("docker_agent", "media-box")).toBe("docker · media-box");
  expect(sourceLabel("other", "nas")).toBe("other · nas");
  expect(sourceLabel("home_assistant", "house")).toBe("Home Assistant · house");
  // The kind is not said twice when the name already is it.
  expect(sourceLabel("home_assistant", "Home Assistant")).toBe(
    "Home Assistant",
  );
  expect(kindName("docker_local")).toBe("Docker");
  expect(kindName("docker_agent")).toBe("Docker");
  expect(kindName("home_assistant")).toBe("Home Assistant");
  expect(kindName("other")).toBe("other");
  expect(sourceLabel(undefined, "nas")).toBe("nas");
});

test("precise gives the second and millisecond, and the day when not today", () => {
  const now = new Date(2026, 10, 11, 14, 5, 30).getTime();
  expect(precise(new Date(2026, 10, 11, 9, 4, 3, 7).getTime(), now)).toBe(
    "09:04:03.007",
  );
  expect(precise(new Date(2026, 10, 3, 23, 59, 59, 999).getTime(), now)).toBe(
    "3 Nov 23:59:59.999",
  );
  expect(precise(new Date(2025, 0, 1, 0, 0, 0, 0).getTime(), now)).toBe(
    "1 Jan 2025 00:00:00.000",
  );
});

test("localInput writes a time as a datetime-local field reads it", () => {
  const at = new Date(2026, 1, 3, 4, 5, 6, 700).getTime();
  expect(localInput(at)).toBe("2026-02-03T04:05:06");
  expect(new Date(localInput(at)).getTime()).toBe(at - 700);
});

test("costText never writes an unknown cost as a figure", () => {
  expect(costText("0.004213", true)).toBe("$0.0042");
  expect(costText("0.000000", true)).toBe("$0.00");
  expect(costText("0.000000", false)).toBe("cost unknown");
  expect(costText("0.004213", false)).toBe("cost unknown");
});

test("approx says about, except where usd already says under", () => {
  expect(approx("0.012000")).toBe("about $0.01");
  expect(approx("0.000420")).toBe("about $0.00042");
  expect(approx("0.000040")).toBe("under $0.0001");
  expect(approx("0.000100")).toBe("about $0.00010");
});
