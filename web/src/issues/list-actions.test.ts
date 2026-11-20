import { afterEach, describe, expect, test, vi } from "vitest";

import { stubApi } from "../test-helpers";
import type { IssueRow } from "./issue";
import {
  fits,
  type ListAction,
  type Outcome,
  outcomeText,
  runAction,
} from "./list-actions";

afterEach(() => {
  vi.unstubAllGlobals();
});

function issue(overrides: Partial<IssueRow> = {}): IssueRow {
  return {
    id: 1,
    title: "Device not responding",
    kind: "log",
    status: "open",
    hard_rule: false,
    level: 40,
    count: 1,
    first_seen_ms: 0,
    last_seen_ms: 0,
    source: { id: 1, name: "nas" },
    stream: { id: 11, name: "app" },
    muted_until_ms: null,
    muted: false,
    pin: null,
    severity: null,
    stream_pin: null,
    flapping: false,
    during_learning: false,
    alert_sent_ms: null,
    summary: null,
    fold: null,
    ...overrides,
  };
}

const RESOLVE: ListAction = { kind: "resolve" };
const IGNORE: ListAction = { kind: "ignore" };
const DAY: ListAction = { kind: "mute", minutes: 1440, label: "1 day" };
const FOREVER: ListAction = {
  kind: "mute",
  minutes: null,
  label: "Until I unmute",
};

describe("fits", () => {
  test("ignore needs an open log issue of a stream", () => {
    expect(fits(issue(), IGNORE)).toBe(true);
    expect(fits(issue({ kind: "observation" }), IGNORE)).toBe(false);
    expect(fits(issue({ stream: null }), IGNORE)).toBe(false);
    expect(fits(issue({ status: "resolved" }), IGNORE)).toBe(false);
  });

  test("resolve and mute need an issue not resolved, of any kind", () => {
    for (const action of [RESOLVE, DAY]) {
      expect(fits(issue({ kind: "observation", stream: null }), action)).toBe(
        true,
      );
      expect(fits(issue({ status: "worse" }), action)).toBe(true);
      expect(fits(issue({ status: "resolved" }), action)).toBe(false);
    }
  });
});

describe("outcomeText", () => {
  const done = (n: number): Outcome => ({
    done: Array.from({ length: n }, (_, i) => issue({ id: i + 1 })),
    skipped: 0,
    failed: [],
  });

  test("says what was done", () => {
    expect(outcomeText(RESOLVE, done(3))).toBe("Resolved 3.");
    expect(outcomeText(DAY, done(2))).toBe("Muted 2 for 1 day.");
    expect(outcomeText(FOREVER, done(1))).toBe("Muted 1 until you unmute.");
    expect(outcomeText(IGNORE, done(2))).toBe("Ignored 2 patterns.");
    expect(outcomeText(IGNORE, done(1))).toBe("Ignored 1 pattern.");
  });

  test("counts what was skipped and names the failure", () => {
    expect(outcomeText(IGNORE, { ...done(1), skipped: 1 })).toBe(
      "Ignored 1 pattern. 1 skipped.",
    );
    const failed = {
      ...done(2),
      failed: [{ issue: issue({ id: 9 }), message: "Not a log pattern." }],
    };
    expect(outcomeText(RESOLVE, failed)).toBe(
      "Resolved 2. 1 failed: Not a log pattern.",
    );
    const two = {
      ...done(0),
      failed: [
        { issue: issue({ id: 8 }), message: "First." },
        { issue: issue({ id: 9 }), message: "Second." },
      ],
    };
    expect(outcomeText(RESOLVE, two)).toBe(
      "Resolved 0. 2 failed, the first: First.",
    );
  });
});

describe("runAction", () => {
  test("acts on each issue in turn, skipping what does not fit and carrying on past a failure", async () => {
    const fetched = stubApi({
      "POST /api/issues/1/ignore": {
        body: issue({ id: 1, status: "resolved" }),
      },
      "POST /api/issues/2/ignore": {
        status: 409,
        body: { detail: "The pattern changed." },
      },
      "POST /api/issues/4/ignore": {
        body: issue({ id: 4, status: "resolved" }),
      },
    });
    const outcome = await runAction(
      [
        issue({ id: 1 }),
        issue({ id: 2 }),
        issue({ id: 3, kind: "observation" }),
        issue({ id: 4 }),
      ],
      IGNORE,
    );
    expect(fetched.calls.map((c) => c.path)).toEqual([
      "/api/issues/1/ignore",
      "/api/issues/2/ignore",
      "/api/issues/4/ignore",
    ]);
    expect(outcome.done.map((i) => i.id)).toEqual([1, 4]);
    expect(outcome.skipped).toBe(1);
    expect(outcome.failed).toEqual([
      {
        issue: expect.objectContaining({ id: 2 }),
        message: "The pattern changed.",
      },
    ]);
  });

  test("a mute sends its minutes, or null for until unmuted", async () => {
    const fetched = stubApi({
      "POST /api/issues/1/mute": { body: issue({ id: 1, muted: true }) },
    });
    await runAction([issue({ id: 1 })], DAY);
    await runAction([issue({ id: 1 })], FOREVER);
    expect(fetched.calls.map((c) => c.body)).toEqual([
      { for_minutes: 1440 },
      { for_minutes: null },
    ]);
  });
});
