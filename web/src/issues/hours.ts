import { useEffect, useState } from "preact/hooks";

import { api } from "../api";

const H = 3_600_000;
const DAY = 24 * H;
// The most ids the hub takes in one read.
const CHUNK = 200;
const READ_TIMEOUT_MS = 15_000;

export type IssueHours = {
  first_hour_ms: number;
  hours: number;
  // Each issue's hours with a sighting, as offsets from the first.
  seen: Map<number, number[]>;
};

type HoursBody = {
  first_hour_ms: number;
  hours: number;
  issues: { id: number; seen: number[] }[];
};

// Midnight where the page is, `back` days before today's.
export function midnight(now: number, back: number): number {
  const at = new Date(now);
  return new Date(
    at.getFullYear(),
    at.getMonth(),
    at.getDate() - back,
  ).getTime();
}

// The clock hours from midnight `days - 1` days ago to the current one, which
// is what a view of so many whole days asks the hub for. The hub gives one
// hour more than the days, for a change of the clocks or a zone half an hour
// off UTC's hours; the hour a second one would add begins before the first day.
export function hoursSince(now: number, days: number): number {
  const current = now - (now % H);
  return Math.min(
    days * 24 + 1,
    Math.round((current - midnight(now, days - 1)) / H) + 1,
  );
}

// How many of the hub's hours, which begin on UTC's, begin from `from` up to
// `to`. A day's are those that begin in it: in a zone half an hour off UTC's,
// the one that holds midnight began on the day before.
export function hubHoursIn(from: number, to: number): number {
  return Math.ceil(to / H) - Math.ceil(from / H);
}

// Which of the last `days` days a moment falls on, oldest first, counted by
// the calendar so that a day of 23 or 25 hours falls right; null outside them.
export function dayIndex(at: number, now: number, days: number): number | null {
  const day = days - 1 - Math.round((midnight(now, 0) - midnight(at, 0)) / DAY);
  return day >= 0 && day < days ? day : null;
}

// How many hours of each of the last `days` days, oldest first, hold one of
// the offsets.
export function hoursByDay(
  seen: readonly number[],
  firstHourMs: number,
  now: number,
  days: number,
): number[] {
  const found = Array.from({ length: days }, () => 0);
  for (const offset of seen) {
    const day = dayIndex(firstHourMs + offset * H, now, days);
    if (day !== null) found[day] = (found[day] ?? 0) + 1;
  }
  return found;
}

// The hours of the issues named, read in as few requests as the hub allows
// and again whenever the ids or the hours change; null until read, or while
// nothing is asked.
export function useIssueHours(
  ids: number[],
  hours: number | null,
): IssueHours | null {
  const key = hours === null ? "" : `${String(hours)}:${ids.join(",")}`;
  const [read, setRead] = useState<{ key: string; found: IssueHours } | null>(
    null,
  );
  useEffect(() => {
    if (hours === null || ids.length === 0) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      controller.abort();
    }, READ_TIMEOUT_MS);
    const chunks: number[][] = [];
    for (let i = 0; i < ids.length; i += CHUNK) {
      chunks.push(ids.slice(i, i + CHUNK));
    }
    Promise.all(
      chunks.map((chunk) =>
        api<HoursBody>(
          "GET",
          `/api/issues/hours?ids=${chunk.join(",")}&hours=${String(hours)}`,
          undefined,
          controller.signal,
        ),
      ),
    )
      .then(
        (bodies) => {
          if (controller.signal.aborted) return;
          const seen = new Map<number, number[]>();
          for (const body of bodies) {
            for (const issue of body.issues) seen.set(issue.id, issue.seen);
          }
          setRead({
            key,
            found: {
              first_hour_ms: bodies[0]?.first_hour_ms ?? 0,
              hours,
              seen,
            },
          });
        },
        // Without its hours a view draws what it has, as before they came.
        () => undefined,
      )
      .finally(() => {
        window.clearTimeout(timer);
      });
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [key]);
  if (hours !== null && ids.length === 0) {
    return { first_hour_ms: 0, hours, seen: new Map() };
  }
  return read !== null && read.key === key ? read.found : null;
}

// The hours an issue was seen in as a run of hours from the first, which the
// time axis draws as it draws a row's own last day.
export function dense(seen: readonly number[], hours: number): number[] {
  const found = Array.from({ length: hours }, () => 0);
  for (const offset of seen) if (offset < hours) found[offset] = 1;
  return found;
}
