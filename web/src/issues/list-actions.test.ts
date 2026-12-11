import { afterEach, describe, expect, test, vi } from "vitest";

import { stubApi } from "../test-helpers";
import type { IssueRow } from "./issue";
import {
  fits,
  groupCopiedText,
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
    stream_pin_origin: null,
    flapping: false,
    baseline: false,
    alert_sent_ms: null,
    summary: null,
    fold: null,
    topic: null,
    related: 0,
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
    expect(outcomeText(FOREVER, done(2))).toBe("Muted 2 until you unmute.");
    expect(outcomeText(IGNORE, done(2))).toBe("Ignored 2 patterns.");
    expect(outcomeText({ kind: "unmute" }, done(2))).toBe("Unmuted 2.");
  });

  test("one issue on its own is told without a count", () => {
    expect(outcomeText(RESOLVE, done(1))).toBe("Resolved.");
    expect(outcomeText(DAY, done(1))).toBe("Muted for 1 day.");
    expect(outcomeText(FOREVER, done(1))).toBe("Muted until you unmute.");
    expect(outcomeText(IGNORE, done(1))).toBe(
      "The pattern is ignored from now on, and its issue is resolved.",
    );
    expect(
      outcomeText(
        { kind: "pin", pin: "digest", label: "Digest only" },
        done(1),
      ),
    ).toBe("Set to Digest only.");
    expect(outcomeText({ kind: "unmute" }, done(1))).toBe("Unmuted.");
    expect(outcomeText({ kind: "reopen" }, done(1))).toBe("Reopened.");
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
      "1 failed: Not a log pattern. Resolved 2.",
    );
    const two = {
      ...done(0),
      failed: [
        { issue: issue({ id: 8 }), message: "First." },
        { issue: issue({ id: 9 }), message: "Second." },
      ],
    };
    expect(outcomeText(RESOLVE, two)).toBe("2 failed, the first: First.");
  });
});

describe("runAction", () => {
  test("acts on every issue that fits in one request, skipping what does not fit and carrying on past a failure", async () => {
    const fetched = stubApi({
      "POST /api/issues/actions": {
        body: {
          results: [
            {
              id: 1,
              outcome: "done",
              issue: issue({ id: 1, status: "resolved" }),
            },
            {
              id: 2,
              outcome: "failed",
              detail: "Only a log pattern can be ignored.",
            },
            {
              id: 4,
              outcome: "skipped",
              issue: issue({ id: 4, status: "resolved" }),
            },
            {
              id: 5,
              outcome: "done",
              issue: issue({ id: 5, status: "resolved" }),
            },
          ],
        },
      },
    });
    const outcome = await runAction(
      [
        issue({ id: 1 }),
        issue({ id: 2 }),
        issue({ id: 3, kind: "observation" }),
        issue({ id: 4 }),
        issue({ id: 5 }),
      ],
      IGNORE,
    );
    expect(fetched.calls.map((c) => [c.path, c.body])).toEqual([
      ["/api/issues/actions", { action: "ignore", ids: [1, 2, 4, 5] }],
    ]);
    expect(outcome.done.map((i) => i.id)).toEqual([1, 5]);
    // The observation, which does not fit, and the one already done.
    expect(outcome.skipped).toBe(2);
    expect(outcome.failed.map((f) => [f.issue.id, f.message])).toEqual([
      [2, "Only a log pattern can be ignored."],
    ]);
  });

  test("a refusal of the whole request fails every issue it named", async () => {
    stubApi({
      "POST /api/issues/actions": {
        status: 403,
        body: { detail: "This page is out of date." },
      },
    });
    const outcome = await runAction(
      [issue({ id: 1 }), issue({ id: 2 })],
      RESOLVE,
    );
    expect(outcome.done).toEqual([]);
    expect(outcome.failed.map((f) => [f.issue.id, f.message])).toEqual([
      [1, "This page is out of date."],
      [2, "This page is out of date."],
    ]);
  });

  test("nothing that fits sends nothing", async () => {
    const fetched = stubApi({});
    const outcome = await runAction(
      [issue({ id: 3, kind: "observation" })],
      IGNORE,
    );
    expect(fetched.calls).toEqual([]);
    expect(outcome.skipped).toBe(1);
  });

  test("a mute sends its minutes, or null for until unmuted, and a why or a reason with it", async () => {
    const fetched = stubApi({
      "POST /api/issues/actions": {
        body: {
          results: [
            { id: 1, outcome: "done", issue: issue({ id: 1, muted: true }) },
          ],
        },
      },
    });
    const two = [issue({ id: 1 }), issue({ id: 2 })];
    await runAction(two, DAY);
    await runAction(two, FOREVER);
    await runAction(two, { ...DAY, why: "noise", reason: "chatty" });
    await runAction(two, { kind: "pin", pin: "digest", label: "Digest" });
    expect(fetched.calls.map((c) => c.body)).toEqual([
      { action: "mute", ids: [1, 2], for_minutes: 1440 },
      { action: "mute", ids: [1, 2], for_minutes: null },
      {
        action: "mute",
        ids: [1, 2],
        for_minutes: 1440,
        reason: "chatty",
        why: "noise",
      },
      { action: "pin", ids: [1, 2], pin: "digest" },
    ]);
  });

  test("one issue alone goes to its own route, with the hub's answer as it is", async () => {
    const fetched = stubApi({
      "POST /api/issues/1/mute": { body: issue({ id: 1, muted: true }) },
    });
    const outcome = await runAction([issue({ id: 1 })], DAY);
    expect(fetched.calls.map((c) => [c.path, c.body])).toEqual([
      ["/api/issues/1/mute", { for_minutes: 1440 }],
    ]);
    expect(outcome.done.map((i) => i.id)).toEqual([1]);
  });
});

describe("groupCopiedText", () => {
  const found = (included: number, unread: number, members = 5) => ({
    text: "x",
    members,
    included,
    unread,
  });

  test("a whole group is counted whole", () => {
    expect(groupCopiedText(found(5, 0), 5)).toBe(
      "Copied the details of all 5 issues for your agent.",
    );
  });

  test("what was not read and what was left out are each told", () => {
    expect(groupCopiedText(found(2, 2), 5)).toBe(
      "Copied the details of 2 of 5 issues for your agent. 2 could not be read. 1 left out to keep it short.",
    );
  });

  test("a row holding more issues than it carries ids counts them all", () => {
    expect(groupCopiedText(found(100, 0, 1000), 1200)).toBe(
      "Copied the details of 100 of 1,200 issues for your agent. 1,100 left out to keep it short.",
    );
  });
});
