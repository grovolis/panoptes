import { describe, expect, test } from "vitest";

import type { IssueRow } from "./issue";
import {
  answered,
  type Change,
  expected,
  outlasting,
  overlay,
  restored,
} from "./pending";
import type { Problem, ProblemsBody } from "./problems";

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
    bucket: "needs",
    ...overrides,
  };
}

function problem(lead: IssueRow, ids: number[] = [lead.id]): Problem {
  return {
    lead,
    ids,
    members: ids.length,
    patterns: [],
    count: 1,
    last_day: [],
    baseline_per_hour: null,
    first_seen_ms: 0,
    last_seen_ms: 0,
  };
}

function body(problems: Problem[]): ProblemsBody {
  return {
    problems,
    total: problems.length,
    offset: 0,
    tab: "needs",
    tabs: {
      needs: problems.length,
      ongoing: 0,
      quiet: 0,
      aside: 0,
      resolved: 4,
    },
    now_ms: 0,
  };
}

const one = issue();
const two = issue({ id: 2 });

describe("overlay", () => {
  test("a resolved row leaves its tab, and its count goes with it", () => {
    const changes = new Map([[1, expected(one, { kind: "resolve" }, 0, 1)]]);
    const drawn = overlay(body([problem(one), problem(two)]), changes);
    expect(drawn.problems.map((p) => p.lead.id)).toEqual([2]);
    expect(drawn.tabs.needs).toBe(1);
    expect(drawn.tabs.resolved).toBe(5);
    expect(drawn.total).toBe(1);
  });

  test("a row stays until every issue in it has left", () => {
    const changes = new Map([[1, expected(one, { kind: "resolve" }, 0, 1)]]);
    const drawn = overlay(body([problem(one, [1, 2])]), changes);
    expect(drawn.problems).toHaveLength(1);
    expect(drawn.problems[0]?.lead.status).toBe("resolved");
  });

  test("a pin that keeps the row in its tab shows on it", () => {
    const changes = new Map([
      [
        1,
        expected(
          one,
          { kind: "pin", pin: "alert", label: "Always alert" },
          0,
          1,
        ),
      ],
    ]);
    const drawn = overlay(body([problem(one)]), changes);
    expect(drawn.problems[0]?.lead.pin).toBe("alert");
  });

  test("a reopened row leaves Resolved", () => {
    const shut = issue({ status: "resolved", bucket: null });
    const resolved = { ...body([problem(shut)]), tab: "resolved" as const };
    const changes = new Map([[1, expected(shut, { kind: "reopen" }, 0, 1)]]);
    expect(overlay(resolved, changes).problems).toEqual([]);
  });

  test("the hub's answer puts the row where the hub says", () => {
    const changes = new Map([
      [1, answered(issue({ bucket: "needs", muted: false }), 1, 0)],
    ]);
    expect(overlay(body([problem(one)]), changes).problems).toHaveLength(1);
  });

  test("an undo draws the row as it was", () => {
    const changes = new Map([[1, restored(one, 2)]]);
    expect(overlay(body([problem(one)]), changes).problems[0]?.lead).toEqual(
      one,
    );
  });
});

test("a read begun after the answer ends the change, one before keeps it", () => {
  const settled: Change = { ...answered(one, 1, 3) };
  const changes = new Map([[1, settled]]);
  expect(outlasting(changes, 3).size).toBe(1);
  expect(outlasting(changes, 4).size).toBe(0);
  const open = new Map([[1, expected(one, { kind: "resolve" }, 0, 1)]]);
  expect(outlasting(open, 99)).toBe(open);
});

test("a mute is drawn muted until the minutes are up", () => {
  const change = expected(
    one,
    { kind: "mute", minutes: 60, label: "an hour" },
    1_000,
    1,
  );
  expect(change.row?.muted).toBe(true);
  expect(change.row?.muted_until_ms).toBe(1_000 + 3_600_000);
  expect(change.to).toBe("aside");
});
