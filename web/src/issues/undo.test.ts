import { afterEach, describe, expect, test, vi } from "vitest";

import { stubApi } from "../test-helpers";
import type { IssueRow } from "./issue";
import type { ListAction } from "./list-actions";
import { doneWords, undoOf } from "./undo";

afterEach(() => {
  vi.unstubAllGlobals();
});

function issue(overrides: Partial<IssueRow> = {}): IssueRow {
  return {
    id: 7,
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
    topic: null,
    related: 0,
    ...overrides,
  };
}

const ROUTES = {
  "POST /api/issues/7/reopen": { body: { changed: true } },
  "POST /api/issues/7/resolve": { body: { changed: true } },
  "POST /api/issues/7/unmute": { body: {} },
  "POST /api/issues/7/pin": { body: {} },
  "DELETE /api/ignore-rules/31": { status: 204 },
};

async function sent(
  action: ListAction,
  before: IssueRow = issue(),
  answer: { rule_id?: number | null } = {},
): Promise<string[]> {
  const fetched = stubApi(ROUTES);
  const undo = undoOf(action, before, answer);
  expect(undo).not.toBeNull();
  await undo?.();
  return fetched.calls.map((c) => `${c.method} ${c.path}`);
}

describe("doneWords", () => {
  test("says what was done in the row's words", () => {
    expect(doneWords({ kind: "mute", minutes: 60, label: "an hour" })).toBe(
      "Muted for an hour",
    );
    expect(doneWords({ kind: "mute", minutes: 1440, label: "1 day" })).toBe(
      "Muted for a day",
    );
    expect(doneWords({ kind: "mute", minutes: 10080, label: "a week" })).toBe(
      "Muted for a week",
    );
    expect(doneWords({ kind: "resolve" })).toBe("Resolved");
    expect(doneWords({ kind: "reopen" })).toBe("Reopened");
    expect(doneWords({ kind: "ignore" })).toBe("Ignore rule added");
    expect(doneWords("ignore")).toBe("Ignore rule added");
    expect(doneWords({ kind: "pin", pin: "ignore", label: "Noise" })).toBe(
      "Set to Noise",
    );
    expect(
      doneWords({ kind: "pin", pin: "digest", label: "Digest only" }),
    ).toBe("Set to Digest only");
    expect(
      doneWords({ kind: "pin", pin: "alert", label: "Always alert" }),
    ).toBe("Set to Always alert");
    expect(doneWords("copy")).toBe("Details copied");
  });
});

describe("undoOf", () => {
  test("a resolve is undone by reopening", async () => {
    expect(await sent({ kind: "resolve" })).toEqual([
      "POST /api/issues/7/reopen",
    ]);
  });

  test("a reopen is undone by resolving", async () => {
    expect(await sent({ kind: "reopen" })).toEqual([
      "POST /api/issues/7/resolve",
    ]);
  });

  test("a mute is undone by unmuting", async () => {
    expect(
      await sent({ kind: "mute", minutes: 10080, label: "a week" }),
    ).toEqual(["POST /api/issues/7/unmute"]);
  });

  test("a pin is undone by putting back the pin the row had", async () => {
    const fetched = stubApi(ROUTES);
    await undoOf(
      { kind: "pin", pin: "ignore", label: "Noise" },
      issue({ pin: "digest" }),
      {},
    )?.();
    expect(fetched.calls.map((c) => [c.path, c.body])).toEqual([
      ["/api/issues/7/pin", { pin: "digest" }],
    ]);
    const none = stubApi(ROUTES);
    await undoOf(
      { kind: "pin", pin: "alert", label: "Always alert" },
      issue(),
      {},
    )?.();
    expect(none.calls[0]?.body).toEqual({ pin: null });
  });

  test("an ignore is undone by removing its rule, then reopening", async () => {
    expect(await sent({ kind: "ignore" }, issue(), { rule_id: 31 })).toEqual([
      "DELETE /api/ignore-rules/31",
      "POST /api/issues/7/reopen",
    ]);
  });

  test("an ignore whose rule was already there only reopens", async () => {
    expect(await sent({ kind: "ignore" }, issue(), { rule_id: null })).toEqual([
      "POST /api/issues/7/reopen",
    ]);
  });

  test("copied details cannot be undone", () => {
    expect(undoOf("copy", issue(), {})).toBeNull();
  });

  test("a failed request fails the undo", async () => {
    stubApi({
      "POST /api/issues/7/reopen": { status: 409, body: { error: "No." } },
    });
    await expect(
      undoOf({ kind: "resolve" }, issue(), {})?.(),
    ).rejects.toThrow();
  });
});
