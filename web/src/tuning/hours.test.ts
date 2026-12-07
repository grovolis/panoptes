import { expect, test } from "vitest";

import { clockOf, days, times, weekCells } from "./hours";

test("names the days, or says every day", () => {
  expect(days(0b1111111)).toBe("Every day");
  expect(days(0b0000001)).toBe("Mondays");
  expect(days(0b1100000)).toBe("Saturdays and Sundays");
  expect(days(0b0010101)).toBe("Mondays, Wednesdays and Fridays");
  expect(days(0)).toBe("");
});

test("writes the times, wrapping past midnight", () => {
  expect(clockOf(65)).toBe("01:05");
  expect(times({ weekdays: 127, start_minute: 175, minutes: 15 })).toBe(
    "02:55–03:10",
  );
  expect(times({ weekdays: 1, start_minute: 23 * 60 + 30, minutes: 60 })).toBe(
    "23:30–00:30",
  );
});

function on(week: boolean[][]): string[] {
  return week.flatMap((row, day) =>
    row.flatMap((cell, hour) =>
      cell ? [`${String(day)}:${String(hour)}`] : [],
    ),
  );
}

test("marks each hour the quiet hours touch, on each of their days", () => {
  // Tuesdays and Thursdays 02:55 to 03:10 touch the hours from 02:00 and 03:00.
  expect(
    on(weekCells({ weekdays: 0b0001010, start_minute: 175, minutes: 15 })),
  ).toEqual(["1:2", "1:3", "3:2", "3:3"]);
  // Up to the hour is that hour alone.
  expect(
    on(weekCells({ weekdays: 0b0000001, start_minute: 60, minutes: 60 })),
  ).toEqual(["0:1"]);
});

test("carries hours past midnight into the next day, and Sunday's into Monday", () => {
  expect(
    on(
      weekCells({
        weekdays: 0b1000000,
        start_minute: 23 * 60 + 30,
        minutes: 60,
      }),
    ),
  ).toEqual(["0:0", "6:23"]);
});
