import { act, renderHook } from "@testing-library/preact";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { stubApi, type Reply } from "../test-helpers";
import {
  ASK_EVERY_MS,
  type Check,
  checkWords,
  STILL,
  useCheck,
  WAIT_MS,
} from "./check";
import type { IssueRow } from "./issue";

const NOW = new Date(2026, 10, 11, 22, 51).getTime();

function issue(overrides: Partial<IssueRow> = {}): IssueRow {
  return {
    id: 42,
    kind: "log",
    source: { id: 1, name: "nas" },
    stream: { id: 11, name: "app" },
    ...overrides,
  } as IssueRow;
}

function found(overrides: Partial<Check> = {}): Check {
  return { state: "not_seen", ended_ms: NOW, count: 7, ...overrides };
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(NOW);
});
afterEach(() => {
  vi.useRealTimers();
});

test.each([
  ["log", found(), 7, "Not seen again."],
  ["log", found({ state: "seen" }), 6, "Seen 1 more time since the last read."],
  [
    "log",
    found({ state: "seen" }),
    4,
    "Seen 3 more times since the last read.",
  ],
  // The count before could not be read.
  ["log", found({ state: "seen" }), null, "Seen again."],
  [
    "log",
    found({ state: "not_read" }),
    7,
    "app could not be read in full, so this says nothing about the issue.",
  ],
  ["observation", found({ state: "seen" }), 6, "The problem is still there."],
  [
    "observation",
    found(),
    7,
    "The problem was not found. Panoptes resolves the issue once its scheduled reads agree.",
  ],
] as [string, Check, number | null, string][])(
  "a check of a %s issue, %o from %s, says: %s",
  (kind, answer, before, words) => {
    expect(checkWords(issue({ kind }), answer, before, NOW)).toBe(
      `Checked at 22:51. ${words}`,
    );
  },
);

test("a host's own problem names the host where it could not be read", () => {
  expect(
    checkWords(
      issue({ kind: "observation", stream: null }),
      found({ state: "not_read" }),
      1,
      NOW,
    ),
  ).toContain("nas could not be read in full");
});

const WAITING: Reply = { body: found({ state: "waiting", ended_ms: null }) };

function hook(answers: Reply[]) {
  const fetched = stubApi({
    "GET /api/issues/42/check": answers,
    "GET /api/issues/43/check": WAITING,
    "POST /api/passes": { status: 202, body: { at_ms: NOW } },
  });
  const reload = vi.fn(() => Promise.resolve());
  const view = renderHook(
    (props: { issue: IssueRow }) => useCheck(props.issue, NOW, reload),
    { initialProps: { issue: issue() } },
  );
  return { fetched, reload, view };
}

const pass = (ms: number) =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });

test("a press asks once, waits for the pass and reads the issue again", async () => {
  const { fetched, reload, view } = hook([
    WAITING,
    WAITING,
    { status: 500, body: { detail: "No." } },
    { body: found() },
  ]);
  await act(() => {
    view.result.current.check();
    view.result.current.check();
  });
  expect(view.result.current.checking).toBe(true);
  // Waiting, then a read that failed, then the answer.
  await pass(2 * ASK_EVERY_MS);
  expect(view.result.current.checking).toBe(true);
  expect(reload).not.toHaveBeenCalled();
  await pass(ASK_EVERY_MS);
  expect(view.result.current.said).toBe("Checked at 22:51. Not seen again.");
  expect(view.result.current.checking).toBe(false);
  expect(reload).toHaveBeenCalledTimes(1);
  expect(fetched.to("POST /api/passes")).toHaveLength(1);
});

test("a pass that outlasts the wait is said to be going on, and is asked after no more", async () => {
  const { fetched, view } = hook([WAITING]);
  await act(() => {
    view.result.current.check();
  });
  await pass(WAIT_MS + ASK_EVERY_MS);
  expect(view.result.current.said).toBe(STILL);
  expect(view.result.current.checking).toBe(false);
  const asked = fetched.calls.length;
  await pass(10 * ASK_EVERY_MS);
  expect(fetched.calls).toHaveLength(asked);
});

test("nothing is said of one issue on another's page", async () => {
  const { fetched, view } = hook([WAITING, { body: found() }]);
  await act(() => {
    view.result.current.check();
  });
  await pass(ASK_EVERY_MS / 2);
  view.rerender({ issue: issue({ id: 43 }) });
  expect(view.result.current.checking).toBe(false);
  const asked = fetched.calls.length;
  await pass(3 * ASK_EVERY_MS);
  expect(view.result.current.said).toBeNull();
  expect(fetched.calls).toHaveLength(asked);
  // And the other can be checked itself.
  await act(() => {
    view.result.current.check();
  });
  expect(view.result.current.checking).toBe(true);
});
