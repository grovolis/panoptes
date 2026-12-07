import { describe, expect, test } from "vitest";

import {
  axisOf,
  hoursBack,
  indexTrouble,
  lastDay,
  reachCells,
  spansOf,
  troubleCells,
  troubleWords,
  volumeCells,
  volumeOf,
  volumeWords,
  when,
} from "./cells";
import type { HostReach, TroubleBody, TroubleIssue } from "./views";

const H = 3_600_000;
const MIN = 60_000;
// Thursday 3 December 2026 at 22:47, on the browser's own clock.
const NOW = new Date(2026, 11, 3, 22, 47).getTime();
const HOUR = NOW - (NOW % H);
const at = (day: number, hour: number, minute = 0) =>
  new Date(2026, day <= 3 ? 11 : 10, day, hour, minute).getTime();

// The hub's hours over the day: 24, the current one last.
const FIRST = HOUR - 23 * H;

function issue(overrides: Partial<TroubleIssue> = {}): TroubleIssue {
  return {
    id: 1,
    title: "connection refused",
    topic: null,
    kind: "log",
    level: 40,
    status: "open",
    bucket: "live",
    source: { id: 1, name: "db-1" },
    stream: { id: 11, name: "postgres" },
    seen: [],
    counts: [],
    baseline_per_hour: null,
    needs_from_ms: null,
    ...overrides,
  };
}

function body(overrides: Partial<TroubleBody> = {}): TroubleBody {
  return {
    first_hour_ms: FIRST,
    hours: 24,
    issues: [],
    more: 0,
    maintenance: [],
    services: 3,
    ...overrides,
  };
}

describe("a period's cells", () => {
  test("24 hours are the hub's hours, the current one last", () => {
    const spans = spansOf("24h", NOW);
    expect(spans).toHaveLength(24);
    expect(spans.at(-1)).toEqual({ start: HOUR, end: HOUR + H });
    expect(spans[0]?.start).toBe(FIRST);
  });

  test("7 days are four cells a day from midnight six days back", () => {
    const spans = spansOf("7d", NOW);
    expect(spans).toHaveLength(28);
    expect(spans[0]).toEqual({ start: at(27, 0), end: at(27, 6) });
    expect(spans[3]?.end).toBe(at(28, 0));
    expect(spans.at(-1)).toEqual({
      start: at(3, 18),
      end: new Date(2026, 11, 4).getTime(),
    });
  });

  test("30 days are a cell a day, today last", () => {
    const spans = spansOf("30d", NOW);
    expect(spans).toHaveLength(30);
    expect(spans[0]?.start).toBe(new Date(2026, 10, 4).getTime());
    expect(spans.at(-1)).toEqual({
      start: at(3, 0),
      end: new Date(2026, 11, 4).getTime(),
    });
  });

  test("a few of their times are written over the column", () => {
    const day = axisOf("24h", spansOf("24h", NOW));
    expect(day).toHaveLength(4);
    expect(day.every((label) => label.span === 6)).toBe(true);
    expect(day[0]?.words).toMatch(/^\d\d:\d\d$/);
    expect(axisOf("7d", spansOf("7d", NOW))).toEqual(
      ["Fri", "Sat", "Sun", "Mon", "Tue", "Wed", "Thu"].map((words) => ({
        words,
        span: 4,
      })),
    );
    expect(
      axisOf("30d", spansOf("30d", NOW)).map((label) => label.words),
    ).toEqual(["4 Nov", "14 Nov", "24 Nov"]);
  });

  test("a cell says when it was", () => {
    const week = spansOf("7d", NOW);
    expect(when("7d", week[17] ?? { start: 0, end: 0 }, NOW)).toBe(
      "Tue 06:00 to 12:00",
    );
    const month = spansOf("30d", NOW);
    expect(when("30d", month[27] ?? { start: 0, end: 0 }, NOW)).toBe(
      "Tuesday 1 December",
    );
  });
});

describe("trouble on the cells", () => {
  const spans = spansOf("24h", NOW);
  const cellsOf = (
    found: TroubleBody,
    where: { source?: number; stream?: number },
    more: Partial<Parameters<typeof troubleCells>[0]> = {},
  ) => {
    const index = indexTrouble(found, spans, NOW);
    return troubleCells({
      period: "24h",
      spans,
      now: NOW,
      sums:
        where.stream === undefined
          ? index.sources.get(where.source ?? 1)
          : index.streams.get(where.stream),
      reach: undefined,
      updates: [],
      ...more,
    });
  };

  test("an issue is shaded by how far it is above its usual rate", () => {
    const cells = cellsOf(
      body({
        issues: [
          issue({
            seen: [0, 1, 2, 3],
            counts: [10, 25, 60, 200],
            baseline_per_hour: 10,
          }),
        ],
      }),
      { stream: 11 },
    );
    expect(cells.slice(0, 5).map((c) => c.level ?? 0)).toEqual([1, 2, 3, 4, 0]);
  });

  test("an issue with no usual rate is shaded by how often it was seen", () => {
    const cells = cellsOf(
      body({
        issues: [issue({ seen: [0, 1, 2], counts: [2, 20, 21] })],
      }),
      { stream: 11 },
    );
    expect(cells.slice(0, 3).map((c) => c.level)).toEqual([2, 3, 4]);
  });

  test("a host's cell is the highest of its issues, and names them", () => {
    const found = body({
      issues: [
        issue({ id: 1, seen: [5], counts: [1], topic: "Database refuses" }),
        issue({
          id: 2,
          title: "disk nearly full",
          stream: { id: 12, name: "backup" },
          seen: [5],
          counts: [30],
        }),
        issue({ id: 3, title: "slow query", seen: [5], counts: [1] }),
        issue({
          id: 4,
          title: "another host's",
          source: { id: 2, name: "web-1" },
          stream: null,
          seen: [5],
          counts: [500],
        }),
      ],
    });
    const host = cellsOf(found, { source: 1 });
    expect(host[5]?.level).toBe(4);
    expect(host[5]?.tip).toMatch(
      /\. Database refuses; disk nearly full and 1 more$/,
    );
    // A service's own row leaves the rest of its host out.
    expect(cellsOf(found, { stream: 11 })[5]?.level).toBe(2);
    expect(cellsOf(found, { source: 2 })[5]?.tip).toMatch(/another host's$/);
  });

  test("amber takes the ramp's place from when an issue has needed the owner", () => {
    const cells = cellsOf(
      body({
        issues: [
          issue({
            bucket: "needs",
            seen: [20, 21, 22, 23],
            counts: [1, 1, 1, 1],
            needs_from_ms: FIRST + 22 * H + 5 * MIN,
          }),
        ],
      }),
      { stream: 11 },
    );
    expect(cells.slice(20).map((c) => c.amber === true)).toEqual([
      false,
      false,
      true,
      true,
    ]);
    expect(cells[23]?.level).toBe(4);
  });

  test("a window of maintenance is hatched and named, on its service and its host", () => {
    const found = body({
      maintenance: [
        {
          id: 3,
          words: "Docker was upgraded.",
          source: { id: 1, name: "db-1" },
          stream: { id: 11, name: "postgres" },
          issues: 4,
          seen: [9, 10],
        },
      ],
    });
    for (const where of [{ source: 1 }, { stream: 11 }]) {
      const cells = cellsOf(found, where);
      expect(cells[9]).toMatchObject({ level: 0, maint: true });
      expect(cells[9]?.tip).toMatch(/\. Maintenance: Docker was upgraded$/);
      expect(cells[11]).toEqual({});
    }
  });

  test("a cell is striped when the host was out of reach for most of it, or with nothing else seen", () => {
    const reach: HostReach = {
      source_id: 1,
      outages: [
        {
          start_ms: FIRST + 2 * H + 10 * MIN,
          end_ms: FIRST + 2 * H + 20 * MIN,
        },
        {
          start_ms: FIRST + 4 * H + 10 * MIN,
          end_ms: FIRST + 4 * H + 20 * MIN,
        },
        { start_ms: FIRST + 6 * H, end_ms: FIRST + 8 * H },
      ],
      maintenance: [{ start_ms: FIRST + 12 * H, end_ms: FIRST + 12 * H + MIN }],
    };
    const cells = cellsOf(
      body({ issues: [issue({ seen: [4, 6], counts: [3, 3] })] }),
      { stream: 11 },
      { reach },
    );
    // Ten minutes with nothing else seen.
    expect(cells[2]).toMatchObject({ down: true, level: 0 });
    expect(cells[2]?.tip).toMatch(/\. Out of reach for 10 minutes$/);
    // Ten minutes beside trouble: the trouble shows, and the words say both.
    expect(cells[4]?.down).toBeUndefined();
    expect(cells[4]?.tip).toMatch(
      /\. Out of reach for 10 minutes\. connection refused$/,
    );
    // The whole hour.
    expect(cells[6]).toMatchObject({ down: true });
    expect(cells[6]?.tip).toMatch(/\. Out of reach\. connection refused$/);
    expect(cells[12]).toMatchObject({ maint: true });
    expect(cells[12]?.tip).toMatch(/\. Maintenance$/);
  });

  test("an update is marked over its cell, and a cell that says something links to the issues", () => {
    const cells = cellsOf(
      body(),
      { stream: 11 },
      {
        updates: [
          {
            at_ms: FIRST + 9 * H + 12 * MIN,
            words: "postgres updated to 17.7",
          },
        ],
        href: "/issues?stream=11",
      },
    );
    expect(cells[9]).toMatchObject({
      changed: true,
      href: "/issues?stream=11",
    });
    expect(cells[9]?.tip).toMatch(/\. postgres updated to 17\.7$/);
    expect(cells[8]).toEqual({});
  });

  test("a cell that has yet to come is empty", () => {
    const week = spansOf("7d", NOW);
    const cells = troubleCells({
      period: "7d",
      spans: week,
      now: at(3, 10),
      sums: undefined,
      reach: {
        source_id: 1,
        outages: [{ start_ms: at(3, 9), end_ms: null }],
        maintenance: [],
      },
      updates: [],
    });
    expect(cells[25]).toMatchObject({ down: true });
    expect(cells[26]).toEqual({});
  });

  test("a longer cell holds its hours' sightings against its usual rate over them", () => {
    const month = spansOf("30d", NOW);
    const first = (month[0]?.start ?? 0) - ((month[0]?.start ?? 0) % H);
    const offset = (ms: number) => Math.round((ms - first) / H);
    const found = body({
      first_hour_ms: first,
      hours: 721,
      issues: [
        issue({
          // 24 sightings on a day that usually has 24: nothing unusual.
          seen: [offset(at(1, 3)), offset(at(1, 15))],
          counts: [12, 12],
          baseline_per_hour: 1,
        }),
      ],
    });
    const index = indexTrouble(found, month, NOW);
    expect(index.streams.get(11)?.[27]?.level).toBe(1);
  });

  test("the strip is said in words", () => {
    expect(troubleWords([{}, {}], "24h")).toBe(
      "No trouble in the last 24 hours",
    );
    expect(
      troubleWords(
        [{ level: 2 }, { level: 4, amber: true }, { down: true }, {}],
        "24h",
      ),
    ).toBe(
      "Trouble in 2 of the last 24 hours, out of reach in 1 of them, needs you",
    );
    expect(troubleWords([{ level: 1 }], "30d")).toBe(
      "Trouble on 1 of the last 30 days",
    );
    expect(troubleWords([{ level: 1 }], "7d")).toBe(
      "Trouble in 1 of the 28 six-hour periods of the last 7 days",
    );
  });
});

describe("lines read on the cells", () => {
  const spans = spansOf("24h", NOW);
  const hours = {
    first_hour_ms: FIRST,
    hours: 24,
    streams: [
      {
        id: 11,
        events: Array.from({ length: 24 }, (_, i) => (i === 3 ? 1000 : 10)),
      },
      { id: 12, events: Array.from({ length: 24 }, () => 5) },
    ],
  };

  test("a host's cells sum its services, and a service's are its own", () => {
    expect(volumeOf(hours, null, spans)?.[3]).toBe(1005);
    expect(volumeOf(hours, [12], spans)?.[3]).toBe(5);
    expect(volumeOf(hours, [99], spans)).toBeNull();
    expect(volumeOf(undefined, null, spans)).toBeNull();
  });

  test("each cell is shaded against the row's busiest, and says its lines", () => {
    const lines = volumeOf(hours, [11], spans);
    const cells = volumeCells(lines, "24h", spans, NOW);
    expect(cells[3]?.level).toBe(5);
    expect(cells[4]?.level).toBe(1);
    const shape = volumeCells([5, 20, 50, 70, 100], "24h", spans, NOW);
    expect(shape.slice(0, 5).map((c) => c.level)).toEqual([1, 2, 3, 4, 5]);
    expect(cells[3]?.tip).toMatch(/\. 1,000 lines$/);
    expect(volumeCells(null, "24h", spans, NOW)[3]).toEqual({});
    expect(volumeWords(lines, "24h")).toBe(
      "1,230 lines read in the last 24 hours",
    );
    expect(volumeWords([0, 0], "7d")).toBe("No lines read in the last 7 days");
    expect(volumeWords(null, "7d")).toBe(
      "The lines read in the last 7 days are not known",
    );
  });

  test("a stream's last day is its last 24 hours, whatever was read", () => {
    const week = {
      first_hour_ms: FIRST - 6 * H,
      hours: 30,
      streams: [{ id: 11, events: Array.from({ length: 30 }, (_, i) => i) }],
    };
    expect(lastDay(week, 11)).toEqual(
      Array.from({ length: 24 }, (_, i) => i + 6),
    );
    expect(
      lastDay({ ...week, streams: [{ id: 11, events: [7] }] }, 11),
    ).toEqual([...Array.from({ length: 23 }, () => 0), 7]);
    expect(lastDay(week, 12)).toBeNull();
  });
});

test("a host's reach is striped where it was out of reach and hatched for maintenance", () => {
  const spans = spansOf("7d", NOW);
  const cells = reachCells(
    spans,
    {
      source_id: 1,
      outages: [{ start_ms: at(1, 9, 20), end_ms: at(1, 10) }],
      maintenance: [{ start_ms: at(2, 2), end_ms: at(2, 2, 20) }],
    },
    NOW,
    at(28, 3),
  );
  // Before the host was watched, and what has yet to come.
  expect(cells[0]).toEqual({});
  expect(cells[3]).toEqual({});
  expect(cells[4]).toEqual({ level: 3 });
  expect(cells[17]).toEqual({
    down: true,
    tip: "Tue 06:00 to 12:00. Out of reach for 40 minutes",
  });
  expect(cells[20]).toEqual({
    maint: true,
    tip: "Wed 00:00 to 06:00. Maintenance",
  });
  expect(cells[27]).toEqual({ level: 3 });
  expect(reachCells(spans, undefined, at(3, 10), undefined)[26]).toEqual({});
});

test("a read asks for the hours back to a moment, and no more than the hub gives", () => {
  expect(hoursBack(HOUR, NOW, 721)).toBe(1);
  expect(hoursBack(HOUR - 23 * H, NOW, 721)).toBe(24);
  expect(hoursBack(HOUR - 23 * H - 1, NOW, 721)).toBe(25);
  expect(hoursBack(NOW - 40 * 24 * H, NOW, 721)).toBe(721);
});
