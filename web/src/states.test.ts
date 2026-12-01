import { expect, test } from "vitest";

import {
  deliveredState,
  digestItemState,
  issueState,
  learningState,
  needState,
  reachState,
  ruleState,
  sourceState,
  streamState,
} from "./states";

test.each([
  ["unreachable", "down", "Unreachable"],
  ["hard_rule", "down", "Serious"],
  ["worse", "worse", "Worse"],
  ["urgent", "new", "Urgent"],
  ["returned", "new", "Returned"],
  ["new", "new", "New"],
  ["untriaged", "new", "Not assessed yet"],
  ["unread", "new", "Not read"],
  ["silent", "quiet", "Silent"],
  ["digest", "quiet", "Digest"],
])("a need for %s is %s, %s", (reason, mark, word) => {
  expect(needState(reason)).toEqual([mark, word]);
});

test.each([
  ["healthy", "quiet", "Quiet"],
  ["attention", "new", "Attention"],
  ["unreachable", "down", "Unreachable"],
  ["not_read", "quiet", "Not read yet"],
  ["off", "quiet", "Off"],
])("a source that is %s is %s, %s", (state, mark, word) => {
  expect(sourceState(state)).toEqual([mark, word]);
});

test.each([
  ["attention", "new", "Attention"],
  ["unread", "new", "Not read"],
  ["silent", "quiet", "Silent"],
  ["reading", "quiet", "Reading"],
  ["ignored", "quiet", "Ignored"],
  ["no_logs", "quiet", "No logs"],
  ["gone", "quiet", "Gone"],
  ["not_read", "quiet", "Not read yet"],
])("a stream that is %s is %s, %s", (state, mark, word) => {
  expect(streamState(state)).toEqual([mark, word]);
});

test.each([
  ["sent", "done", "Sent"],
  ["failed", "new", "Failed"],
  ["pending", "quiet", "Waiting"],
  ["logged", "quiet", "Logged (dry run)"],
  ["none", "quiet", "Not sent"],
])("a digest delivery that is %s is %s, %s", (state, mark, word) => {
  expect(deliveredState(state)).toEqual([mark, word]);
});

test.each([
  [
    { status: "resolved", hard_rule: true, severity: "alert" },
    "done",
    "Resolved",
  ],
  [{ status: "new", hard_rule: true, severity: null }, "down", "New"],
  [{ status: "worse", hard_rule: true, severity: "alert" }, "down", "Worse"],
  [{ status: "worse", hard_rule: false, severity: "alert" }, "worse", "Worse"],
  [{ status: "open", hard_rule: false, severity: "digest" }, "quiet", "Digest"],
  [{ status: "open", hard_rule: false, severity: "ignore" }, "quiet", "Noise"],
  [{ status: "open", hard_rule: false, severity: "alert" }, "new", "Open"],
  [{ status: "open", hard_rule: false, severity: null }, "new", "Open"],
  [{ status: "new", hard_rule: false, severity: null }, "new", "New"],
  [
    { status: "untriaged", hard_rule: false, severity: null },
    "new",
    "Not assessed yet",
  ],
  [
    { status: "returned", hard_rule: false, severity: "digest" },
    "new",
    "Returned",
  ],
])("an issue %j is %s, %s", (issue, mark, word) => {
  expect(issueState(issue)).toEqual([mark, word]);
});

test.each([
  ["new", null, "new", "New"],
  ["worse", "alert", "worse", "Worse"],
  ["open", "alert", "new", "Still open"],
  ["open", null, "new", "Still open"],
  ["open", "digest", "quiet", "Still open"],
  ["fixed", "alert", "done", "Fixed"],
])(
  "a digest item that is %s at severity %s is %s, %s",
  (category, severity, mark, word) => {
    expect(digestItemState(category, severity)).toEqual([mark, word]);
  },
);

test.each([
  [true, "quiet", "Learning"],
  [false, "done", "Finished"],
])("a source whose learning is %s is %s, %s", (learning, mark, word) => {
  expect(learningState(learning)).toEqual([mark, word]);
});

test.each([
  [true, "quiet", "Reachable"],
  [false, "down", "Not reachable"],
  [null, "quiet", "Not checked yet"],
])("a Docker host whose reach is %s is %s, %s", (reachable, mark, word) => {
  expect(reachState(reachable)).toEqual([mark, word]);
});

test("a rule with a problem is new, Problem", () => {
  expect(ruleState("problem")).toEqual(["new", "Problem"]);
});

test("a value the page does not know is quiet and shown as it came", () => {
  expect(digestItemState("later", null)).toEqual(["quiet", "later"]);
  expect(ruleState("later")).toEqual(["quiet", "later"]);
  expect(needState("later")).toEqual(["quiet", "later"]);
  expect(sourceState("later")).toEqual(["quiet", "later"]);
  expect(streamState("later")).toEqual(["quiet", "later"]);
  expect(deliveredState("later")).toEqual(["quiet", "later"]);
  expect(
    issueState({ status: "later", hard_rule: true, severity: null }),
  ).toEqual(["quiet", "later"]);
});
