import { expect, test } from "vitest";

import {
  deliveredState,
  issueState,
  needState,
  sourceState,
  streamState,
  verdictState,
} from "./states";

test.each([
  ["unreachable", "down", "Unreachable"],
  ["hard_rule", "down", "Serious"],
  ["worse", "worse", "Worse"],
  ["urgent", "new", "Urgent"],
  ["returned", "new", "Returned"],
  ["new", "new", "New"],
  ["untriaged", "new", "Untriaged"],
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
  ["quiet", "quiet", "All quiet"],
  ["attention", "new", "Attention"],
  ["learning", "quiet", "Learning"],
  ["reading", "quiet", "Reading"],
  ["empty", "quiet", "Not watching"],
])("a verdict that is %s is %s, %s", (state, mark, word) => {
  expect(verdictState(state)).toEqual([mark, word]);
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
  [{ status: "open", hard_rule: false, severity: "ignore" }, "quiet", "Open"],
  [{ status: "open", hard_rule: false, severity: "alert" }, "new", "Open"],
  [{ status: "open", hard_rule: false, severity: null }, "new", "Open"],
  [{ status: "new", hard_rule: false, severity: null }, "new", "New"],
  [
    { status: "untriaged", hard_rule: false, severity: null },
    "new",
    "Untriaged",
  ],
  [
    { status: "returned", hard_rule: false, severity: "digest" },
    "new",
    "Returned",
  ],
])("an issue %j is %s, %s", (issue, mark, word) => {
  expect(issueState(issue)).toEqual([mark, word]);
});

test("a value the page does not know is quiet and shown as it came", () => {
  expect(needState("later")).toEqual(["quiet", "later"]);
  expect(sourceState("later")).toEqual(["quiet", "later"]);
  expect(streamState("later")).toEqual(["quiet", "later"]);
  expect(verdictState("later")).toEqual(["quiet", "later"]);
  expect(deliveredState("later")).toEqual(["quiet", "later"]);
  expect(
    issueState({ status: "later", hard_rule: true, severity: null }),
  ).toEqual(["quiet", "later"]);
});
