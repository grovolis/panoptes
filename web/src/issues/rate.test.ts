import { describe, expect, it } from "vitest";
import type { IssueRow } from "./issue";
import { rateWords } from "./rate";

// Local times, as the clock in format.ts writes them, so the zone of the
// machine running the tests does not matter.
const NOW = new Date(2026, 10, 20, 14, 55).getTime();
const MIN = 60_000;
const HOUR = 60 * MIN;

function at(h: number, m = 0): number {
  return new Date(2026, 10, 20, h, m).getTime();
}

// 24 counts adding to n, the current clock hour last, and none empty at the
// end so that the issue reads as one seen lately.
function spread(n: number): number[] {
  const hours = Array<number>(24).fill(Math.floor(n / 24));
  const rest = n - hours.reduce((a, b) => a + b, 0);
  for (let i = 0; i < rest; i++) hours[23 - i] = (hours[23 - i] ?? 0) + 1;
  return hours;
}

function row(overrides: Partial<IssueRow> = {}): IssueRow {
  return {
    id: 1,
    title: "Device not responding",
    kind: "log",
    status: "open",
    hard_rule: false,
    level: 40,
    count: 1234,
    first_seen_ms: NOW - 20 * HOUR,
    last_seen_ms: NOW - MIN,
    source: { id: 1, name: "nas" },
    stream: { id: 11, name: "app" },
    muted_until_ms: null,
    muted: false,
    pin: null,
    severity: null,
    stream_pin: null,
    stream_pin_origin: null,
    flapping: false,
    during_learning: false,
    alert_sent_ms: null,
    summary: null,
    fold: null,
    topic: null,
    related: 0,
    last_day: spread(96),
    ...overrides,
  };
}

function observation(present: boolean[], overrides: Partial<IssueRow> = {}) {
  return row({
    kind: "observation",
    last_day: Array<number>(24).fill(0),
    present,
    ...overrides,
  });
}

// Present from the cell given to the current hour.
function run(from: number): boolean[] {
  return Array.from({ length: 24 }, (_, i) => i >= from);
}

describe("a log issue seen in the last hour", () => {
  const cases: [number, string][] = [
    [1440, "Every minute"],
    [288, "Every 5 min"],
    [96, "Every 15 min"],
    [72, "Every 20 min"],
    [30, "Every 45 min"],
    [24, "About hourly"],
    [12, "About every 2 h"],
    [6, "About every 4 h"],
    [3, "3 in 24 h"],
    [1, "1 in 24 h"],
    [720, "Every 2 min"],
    [192, "Every 5 min"],
    [48, "Every 30 min"],
    [28, "Every 45 min"],
    [27, "About hourly"],
    [17, "About hourly"],
    [16, "About every 2 h"],
    [5, "5 in 24 h"],
  ];
  for (const [n, words] of cases) {
    it(`reads ${String(n)} sightings as ${words}`, () => {
      const got = rateWords(row({ last_day: spread(n) }), NOW);
      expect(got.rate).toBe(words);
      expect(got.aside).toBe("1,234 seen");
    });
  }

  it("is live exactly an hour after it was last seen", () => {
    const got = rateWords(row({ last_seen_ms: NOW - HOUR }), NOW);
    expect(got.rate).toBe("Every 15 min");
  });

  it("is live when dated ahead of the clock, with no negative age", () => {
    const got = rateWords(row({ last_seen_ms: NOW + 5 * MIN }), NOW);
    expect(got.rate).toBe("Every 15 min");
  });

  it("reads a row with no hours as seen once", () => {
    expect(rateWords(row({ last_day: undefined }), NOW).rate).toBe("1 in 24 h");
  });
});

describe("a worse issue", () => {
  const hours = spread(96);
  hours[23] = 40;

  it("gives the last clock hour and what it was before", () => {
    const got = rateWords(
      row({ status: "worse", last_day: hours, baseline_per_hour: 3.2 }),
      NOW,
    );
    expect(got).toEqual({ rate: "40 an hour", aside: "Was 3 an hour" });
  });

  it("falls back to the count with no baseline", () => {
    const got = rateWords(row({ status: "worse", last_day: hours }), NOW);
    expect(got).toEqual({ rate: "40 an hour", aside: "1,234 seen" });
    const nulled = rateWords(
      row({ status: "worse", last_day: hours, baseline_per_hour: null }),
      NOW,
    );
    expect(nulled.aside).toBe("1,234 seen");
  });

  it("says under 1 for a baseline that rounds to nothing", () => {
    const got = rateWords(
      row({ status: "worse", last_day: hours, baseline_per_hour: 0.4 }),
      NOW,
    );
    expect(got.aside).toBe("Was under 1 an hour");
    const half = rateWords(
      row({ status: "worse", last_day: hours, baseline_per_hour: 0.5 }),
      NOW,
    );
    expect(half.aside).toBe("Was 1 an hour");
  });

  it("uses the ordinary words when the last hour is empty", () => {
    const quiet = spread(96);
    quiet[23] = 0;
    const got = rateWords(
      row({ status: "worse", last_day: quiet, baseline_per_hour: 3.2 }),
      NOW,
    );
    expect(got).toEqual({ rate: "Every 15 min", aside: "1,234 seen" });
  });

  it("puts the baseline before the alert", () => {
    const got = rateWords(
      row({
        status: "worse",
        last_day: hours,
        baseline_per_hour: 3.2,
        alert_sent_ms: NOW - 12 * MIN,
      }),
      NOW,
    );
    expect(got.aside).toBe("Was 3 an hour");
  });
});

describe("the count slot", () => {
  it("says when an alert was sent, and rates by the sightings", () => {
    const got = rateWords(row({ alert_sent_ms: NOW - 12 * MIN }), NOW);
    expect(got).toEqual({ rate: "Every 15 min", aside: "Alerted 12 min ago" });
  });

  it("says just now for an alert dated ahead of the clock", () => {
    const got = rateWords(row({ alert_sent_ms: NOW + 3 * MIN }), NOW);
    expect(got.aside).toBe("Alerted just now");
  });

  it("reads a missing alert time as none", () => {
    const got = rateWords(
      row({ alert_sent_ms: undefined as unknown as null }),
      NOW,
    );
    expect(got.aside).toBe("1,234 seen");
  });

  it("counts the issues of a fold", () => {
    const got = rateWords(row({ last_day: spread(72) }), NOW, { members: 7 });
    expect(got).toEqual({ rate: "Every 20 min", aside: "7 issues" });
  });

  it("counts the issues of a fold whatever its first member's status", () => {
    const got = rateWords(
      row({ status: "worse", alert_sent_ms: NOW - MIN, last_day: spread(24) }),
      NOW,
      { members: 3 },
    );
    expect(got).toEqual({ rate: "About hourly", aside: "3 issues" });
  });
});

describe("an observation", () => {
  it("is there all day when present in every hour", () => {
    const got = rateWords(observation(run(0)), NOW);
    expect(got.rate).toBe("All day");
  });

  it("is there since the first hour of its unbroken run", () => {
    const got = rateWords(
      observation(run(15), { first_seen_ms: NOW - 30 * HOUR }),
      NOW,
    );
    expect(got.rate).toBe("Since 06:00");
  });

  it("is there since it was first seen when that was inside the run", () => {
    const got = rateWords(
      observation(run(23), { first_seen_ms: at(14, 31) }),
      NOW,
    );
    expect(got.rate).toBe("Since 14:31");
  });

  it("gives the time alone for a run that began yesterday, within 24 hours", () => {
    const got = rateWords(
      observation(run(1), { first_seen_ms: NOW - 30 * HOUR }),
      NOW,
    );
    expect(got.rate).toBe("Since 16:00");
  });

  it("gives the time alone up to 24 hours back, then the day too", () => {
    const present = Array.from({ length: 26 }, (_, i) => i >= 1);
    const since = (first: number) =>
      rateWords(observation(present, { first_seen_ms: first }), NOW).rate;
    expect(since(NOW - 24 * HOUR + MIN)).toBe("Since 14:56");
    expect(since(NOW - 24 * HOUR - MIN)).toBe("Since 19 Nov 14:54");
  });

  it("counts the hours when a gap lies between earlier presence and now", () => {
    const present = run(0);
    present[10] = false;
    const got = rateWords(
      observation(present, { first_seen_ms: NOW - 40 * HOUR }),
      NOW,
    );
    expect(got.rate).toBe("23 of 24 h");
  });

  it("counts the hours when present on and off", () => {
    const present = Array<boolean>(24).fill(false);
    for (const i of [2, 7, 12, 20, 23]) present[i] = true;
    const got = rateWords(observation(present), NOW);
    expect(got.rate).toBe("5 of 24 h");
  });

  it("counts the hours when it has gone away again within the hour", () => {
    const present = run(15);
    present[23] = false;
    const got = rateWords(observation(present), NOW);
    expect(got.rate).toBe("8 of 24 h");
  });

  it("says when an alert was sent", () => {
    const got = rateWords(
      observation(run(0), { alert_sent_ms: NOW - 12 * MIN }),
      NOW,
    );
    expect(got.aside).toBe("Alerted 12 min ago");
  });
});

describe("an issue not seen in the last hour", () => {
  it("says when it was last seen", () => {
    const got = rateWords(row({ last_seen_ms: NOW - 3 * HOUR }), NOW);
    expect(got.rate).toBe("Last 3 h ago");
    expect(got.aside).toBe("1,234 seen");
  });

  it("says so for an observation too", () => {
    const got = rateWords(
      observation(run(0), { last_seen_ms: NOW - 3 * HOUR }),
      NOW,
    );
    expect(got.rate).toBe("Last 3 h ago");
  });
});
