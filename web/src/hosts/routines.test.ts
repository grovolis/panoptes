import { describe, expect, test } from "vitest";

import {
  cadence,
  line,
  marks,
  marksLabel,
  overrunAfter,
  type Routine,
  type Run,
  weekWords,
} from "./routines";

const MIN = 60_000;
const H = 60 * MIN;
// Thursday 3 December 2026 at 22:47, on the browser's own clock.
const NOW = new Date(2026, 11, 3, 22, 47).getTime();
// A day of the panel's week: up to the 3rd in December, from the 27th in
// November.
const at = (day: number, hour: number, minute = 0) =>
  new Date(2026, day <= 3 ? 11 : 10, day, hour, minute).getTime();
const WEEK = [27, 28, 29, 30, 1, 2, 3];

function routine(overrides: Partial<Routine> = {}): Routine {
  return {
    id: 1,
    name: "Backup",
    stream: { id: 2, name: "backup" },
    schedule: {
      period_minutes: 1440,
      weekdays: 127,
      phase_minute: 19 * 60 + 10,
      tolerance_minutes: 10,
    },
    usual_minutes: 40,
    long_minutes: 55,
    on_miss: "digest",
    runs: [],
    last_run: null,
    issue: null,
    ...overrides,
  };
}

function ran(slot: number, minutes: number, state: Run["state"] = "ok"): Run {
  return { slot_ms: slot, start_ms: slot, end_ms: slot + minutes * MIN, state };
}

function missed(slot: number): Run {
  return { slot_ms: slot, start_ms: null, end_ms: null, state: "missed" };
}

describe("cadence", () => {
  test.each([
    [60, 127, 5, 2, "every hour"],
    [360, 127, 15, 2, "every 6 hours"],
    [1440, 127, 19 * 60 + 10, 10, "every evening at about 19:10"],
    [1440, 127, 3 * 60 + 30, 5, "every night at 03:30"],
    [1440, 127, 7 * 60, 5, "every morning at 07:00"],
    [1440, 127, 16 * 60, 5, "every afternoon at 16:00"],
    [1440, 31, 7 * 60, 5, "every weekday at 07:00"],
    [10080, 4, 11 * 60, 5, "Wednesdays at 11:00"],
  ])("%i minutes on %i at %i", (period, weekdays, phase, tolerance, words) => {
    expect(
      cadence({
        period_minutes: period,
        weekdays,
        phase_minute: phase,
        tolerance_minutes: tolerance,
      }),
    ).toBe(words);
  });
});

test("a schedule kept by UTC's clock says so", () => {
  const nightly = {
    period_minutes: 1440,
    weekdays: 127,
    phase_minute: 2 * 60,
    tolerance_minutes: 5,
  };
  expect(cadence({ ...nightly, frame: "utc" })).toBe(
    "every night at 02:00 UTC",
  );
  expect(cadence({ ...nightly, frame: "either" })).toBe("every night at 02:00");
});

test("an overrun begins at three times the usual length and half an hour more", () => {
  expect(overrunAfter(40)).toBe(120 * MIN);
  expect(overrunAfter(5)).toBe(35 * MIN);
  expect(overrunAfter(1)).toBe(31 * MIN);
});

describe("the backup still running tonight", () => {
  const running: Run = {
    slot_ms: at(3, 19, 10),
    start_ms: at(3, 19, 10),
    end_ms: null,
    state: "running",
  };
  const runs = [
    ...WEEK.slice(0, 6).map((d) => ran(at(d, 19, 10), 40)),
    running,
  ];

  test("is ringed, not amber, while its overrun can wait", () => {
    const backup = routine({ runs, last_run: running });
    const days = marks(backup, NOW);
    expect(days.map((d) => d.mark)).toEqual([
      "ok",
      "ok",
      "ok",
      "ok",
      "ok",
      "ok",
      "going",
    ]);
    expect(line(backup, NOW)).toBe(
      "Tonight’s is still running after 3 h 37 min",
    );
    expect(marksLabel(days)).toBe("Ran on 6 of the last 6 days, running now");
  });

  test("is amber when its overrun needs the owner", () => {
    const backup = routine({
      runs,
      last_run: running,
      issue: { id: 9, needs_you: true },
    });
    expect(marks(backup, NOW).at(-1)?.mark).toBe("run");
  });

  test("an ordinary run going is running now", () => {
    const early = NOW - 20 * MIN;
    const going: Run = { ...running, slot_ms: early, start_ms: early };
    const backup = routine({ runs: [...runs.slice(0, 6), going] });
    expect(line(backup, NOW)).toBe("Running now");
    expect(marks(backup, NOW).at(-1)?.mark).toBe("going");
  });
});

test("an hourly routine that stopped on Friday last ran six days ago", () => {
  const runs: Run[] = [];
  for (let slot = at(27, 0); slot < NOW - H; slot += H) {
    runs.push(slot <= at(27, 21) ? ran(slot, 2) : missed(slot));
  }
  const wal = routine({
    name: "WAL archive",
    schedule: {
      period_minutes: 60,
      weekdays: 127,
      phase_minute: 0,
      tolerance_minutes: 2,
    },
    usual_minutes: 2,
    runs,
    last_run: ran(at(27, 21), 2),
  });
  expect(marks(wal, NOW).map((d) => d.mark)).toEqual([
    "ok",
    "miss",
    "miss",
    "miss",
    "miss",
    "miss",
    "miss",
  ]);
  expect(line(wal, NOW)).toBe("Last ran 6 days ago");
  expect(marksLabel(marks(wal, NOW))).toBe(
    "Ran on 1 of the last 7 days, missed Saturday, Sunday, Monday, Tuesday, Wednesday and Thursday",
  );
});

test("a nightly routine that ran every night", () => {
  const runs = WEEK.map((d) => ran(at(d, 3, 30), 1));
  const vacuum = routine({
    name: "Vacuum",
    schedule: {
      period_minutes: 1440,
      weekdays: 127,
      phase_minute: 210,
      tolerance_minutes: 5,
    },
    usual_minutes: 1,
    runs,
    last_run: runs.at(-1) ?? null,
  });
  expect(marks(vacuum, NOW).every((d) => d.mark === "ok")).toBe(true);
  expect(line(vacuum, NOW)).toBe("Ran 7 of the last 7 nights");
});

test("a missed night is named with what ran", () => {
  const runs = WEEK.map((d) =>
    d === 1 ? missed(at(d, 3)) : ran(at(d, 3), 10),
  );
  const backup = routine({
    schedule: {
      period_minutes: 1440,
      weekdays: 127,
      phase_minute: 180,
      tolerance_minutes: 5,
    },
    runs,
    last_run: runs.at(-1) ?? null,
  });
  expect(line(backup, NOW)).toBe(
    "Missed on Tuesday; ran 6 of the last 7 nights",
  );
  expect(marks(backup, NOW)[4]?.mark).toBe("miss");
});

describe("a run that did not come", () => {
  const nightly = {
    period_minutes: 1440,
    weekdays: 127,
    phase_minute: 180,
    tolerance_minutes: 5,
  };
  // Ran until Monday, then missed Tuesday, Wednesday and Thursday.
  const stopped = WEEK.map((d) =>
    d >= 1 && d <= 3 ? missed(at(d, 3)) : ran(at(d, 3), 10),
  );

  test("is owed from the last run on while its issue needs the owner", () => {
    const backup = routine({
      schedule: nightly,
      runs: stopped,
      last_run: ran(at(30, 3), 10),
      issue: { id: 9, needs_you: true },
    });
    const days = marks(backup, NOW);
    expect(days.map((d) => d.mark)).toEqual([
      "ok",
      "ok",
      "ok",
      "ok",
      "owed",
      "owed",
      "owed",
    ]);
    // In words it is a miss either way.
    expect(marksLabel(days)).toBe(
      "Ran on 4 of the last 7 days, missed Tuesday, Wednesday and Thursday",
    );
    expect(line(backup, NOW)).toBe("Last ran 3 days ago");
  });

  test("is only a miss while its issue can wait, or there is none", () => {
    for (const issue of [null, { id: 9, needs_you: false }]) {
      const backup = routine({
        schedule: nightly,
        runs: stopped,
        last_run: ran(at(30, 3), 10),
        issue,
      });
      expect(
        marks(backup, NOW)
          .slice(4)
          .map((d) => d.mark),
      ).toEqual(["miss", "miss", "miss"]);
    }
  });

  test("is only a miss once a run has come since, whatever needs the owner now", () => {
    const runs = WEEK.map((d) =>
      d === 1 ? missed(at(d, 3)) : ran(at(d, 3), 10),
    );
    const backup = routine({
      schedule: nightly,
      runs,
      last_run: runs.at(-1) ?? null,
      issue: { id: 9, needs_you: true },
    });
    expect(marks(backup, NOW).map((d) => d.mark)).toEqual([
      "ok",
      "ok",
      "ok",
      "ok",
      "miss",
      "ok",
      "ok",
    ]);
  });

  test("stays owed over the days after it on which it was not due", () => {
    const weekly = routine({
      schedule: { ...nightly, period_minutes: 10080, weekdays: 2 },
      runs: [missed(at(1, 3))],
      issue: { id: 9, needs_you: true },
    });
    expect(marks(weekly, NOW).map((d) => d.mark)).toEqual([
      "",
      "",
      "",
      "",
      "owed",
      "",
      "",
    ]);
  });
});

test("a late last run says how long it took", () => {
  const runs = WEEK.map((d) =>
    ran(at(d, 4, 30), d === 3 ? 14 : 5, d === 3 ? "late" : "ok"),
  );
  const scan = routine({
    schedule: {
      period_minutes: 1440,
      weekdays: 127,
      phase_minute: 270,
      tolerance_minutes: 5,
    },
    usual_minutes: 5,
    runs,
    last_run: runs.at(-1) ?? null,
  });
  expect(line(scan, NOW)).toBe(
    "Took 14 minutes last night; it usually takes 5",
  );
  expect(marks(scan, NOW).at(-1)?.mark).toBe("late");
});

test("a weekly routine marks only its day", () => {
  const runs = [ran(at(2, 11), 4)];
  const prune = routine({
    schedule: {
      period_minutes: 10080,
      weekdays: 4,
      phase_minute: 660,
      tolerance_minutes: 5,
    },
    runs,
    last_run: runs[0] ?? null,
  });
  expect(marks(prune, NOW).map((d) => d.mark)).toEqual([
    "",
    "",
    "",
    "",
    "",
    "ok",
    "",
  ]);
  expect(line(prune, NOW)).toBe("Ran this week");
});

test("a slot whose logs were not read is told apart from a miss", () => {
  const runs: Run[] = [
    { slot_ms: at(2, 3), start_ms: null, end_ms: null, state: "unknown" },
    ran(at(3, 3), 1),
  ];
  const days = marks(routine({ runs, last_run: runs[1] ?? null }), NOW);
  expect(days[5]?.mark).toBe("unknown");
  expect(marksLabel(days)).toContain("could not tell");
});

test("a routine just accepted has nothing judged yet", () => {
  expect(line(routine(), NOW)).toBe("Watched from its next run");
});

test("the week runs from six days back to today", () => {
  expect(weekWords(NOW)).toBe("Fri to Thu");
});
