import { expect, test } from "vitest";

import { deliveredState, itemState } from "./states";

test("how far a digest got is a kind and a word", () => {
  expect(deliveredState("sent")).toEqual(["ok", "Sent"]);
  expect(deliveredState("failed")).toEqual(["needs", "Failed"]);
  expect(deliveredState("pending")).toEqual(["quiet", "Waiting"]);
  expect(deliveredState("logged")).toEqual(["aside", "Logged (dry run)"]);
  expect(deliveredState("none")).toEqual(["aside", "Not sent"]);
});

test("a word the hub added later still shows, in its own words", () => {
  expect(deliveredState("queued")).toEqual(["quiet", "queued"]);
  expect(itemState("merged", "alert")).toEqual(["quiet", "merged"]);
  expect(deliveredState("toString")).toEqual(["quiet", "toString"]);
});

test("an item is amber only where it asked for the owner", () => {
  expect(itemState("new", "alert")).toEqual(["needs", "New"]);
  expect(itemState("worse", "alert")).toEqual(["needs", "Worse"]);
  expect(itemState("open", "alert")).toEqual(["needs", "Still open"]);
  // Not assessed, so nothing has said it can wait.
  expect(itemState("new", null)).toEqual(["needs", "New"]);
});

test("an item that waits for the digest is ongoing, and a fixed one resolved", () => {
  expect(itemState("new", "digest")).toEqual(["ongoing", "New"]);
  expect(itemState("worse", "digest")).toEqual(["ongoing", "Worse"]);
  expect(itemState("open", "digest")).toEqual(["ongoing", "Still open"]);
  expect(itemState("open", "ignore")).toEqual(["ongoing", "Still open"]);
  expect(itemState("fixed", "alert")).toEqual(["resolved", "Fixed"]);
  expect(itemState("fixed", null)).toEqual(["resolved", "Fixed"]);
});
