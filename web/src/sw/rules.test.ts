import { expect, test } from "vitest";

import { handling, safePath, shown } from "./rules";

const ORIGIN = "https://hub.example.test";
// The build's list: the entry and each page's chunk, by the names a browser
// asks for, never the compressed copies the hub picks between.
const FILES = new Set([
  "/assets/main-abc.js",
  "/assets/ui-def.js",
  "/assets/page-ghi.js",
  "/fonts/red-hat-text-latin.woff2",
]);

function how(path: string, method = "GET", navigate = false, origin = ORIGIN) {
  return handling(new URL(path, origin), ORIGIN, method, navigate, FILES);
}

test("keeps the app's own files and nothing the hub answers", () => {
  expect(how("/assets/main-abc.js")).toBe("file");
  expect(how("/fonts/red-hat-text-latin.woff2")).toBe("file");
  // What the hub answers holds what was read from logs, and is never kept.
  expect(how("/api/attention")).toBeNull();
  expect(how("/api/issues", "GET", true)).toBeNull();
  expect(how("/mcp", "POST")).toBeNull();
  expect(how("/oauth/authorize", "GET", true)).toBeNull();
  expect(how("/.well-known/oauth-authorization-server")).toBeNull();
  // A file asked for with a query is not the file kept.
  expect(how("/assets/main-abc.js?v=2")).toBeNull();
  expect(how("/assets/main-abc.js", "POST")).toBeNull();
  expect(
    how("/assets/main-abc.js", "GET", false, "https://other.example.test"),
  ).toBeNull();
});

test("keeps each page's chunk, and no compressed copy of one", () => {
  expect(how("/assets/ui-def.js")).toBe("file");
  expect(how("/assets/page-ghi.js")).toBe("file");
  expect(how("/assets/page-ghi.js.br")).toBeNull();
  expect(how("/assets/page-ghi.js.gz")).toBeNull();
});

test("a page comes from the hub, and the app's page stands in only when it cannot", () => {
  expect(how("/issues/7", "GET", true)).toBe("page");
  expect(how("/issues/7")).toBeNull();
});

test("a push opens only a path on the app's own address", () => {
  expect(safePath("/issues/7?tab=log")).toBe("/issues/7?tab=log");
  for (const bad of [
    "https://evil.example.test/",
    "//evil.example.test",
    "/\\evil",
    7,
    null,
  ]) {
    expect(safePath(bad)).toBe("/");
  }
});

test("a push is always shown, in the app's own words when it cannot be read", () => {
  expect(
    shown({ title: "Disk full", body: "On db-1", path: "/issues/3" }),
  ).toEqual({
    title: "Disk full",
    body: "On db-1",
    path: "/issues/3",
  });
  const fallback = {
    title: "Panoptes",
    body: "Something needs your attention.",
    path: "/",
  };
  expect(shown(null)).toEqual(fallback);
  expect(shown("text")).toEqual(fallback);
  expect(shown({ title: 3 })).toEqual(fallback);
  expect(shown({ body: "Only words", path: "//x" })).toEqual({
    title: "Panoptes",
    body: "Only words",
    path: "/",
  });
});
