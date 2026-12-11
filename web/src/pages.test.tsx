import { act, render, screen } from "@testing-library/preact";
import { expect, test, vi } from "vitest";

import { App } from "./app";
import {
  codeOf,
  DIGESTS,
  HOSTS,
  ISSUES,
  REVIEW,
  SETTINGS,
  TUNING,
} from "./pages";
import { navigate } from "./router";
import { signedInRoutes, stubApi } from "./test-helpers";

// The logs view's code arrives only when the test lets it, as it would over a
// slow first load.
const held = vi.hoisted(() => {
  let release: () => void = () => undefined;
  const until = new Promise<void>((resolve) => {
    release = resolve;
  });
  return {
    until,
    release: () => {
      release();
    },
  };
});

vi.mock("./logs/logs", async (actual) => {
  await held.until;
  return actual();
});

test("each page's address names its code, and Today needs none", () => {
  expect(codeOf("/")).toBeNull();
  expect(codeOf("/issues?tab=needs")).toBe(ISSUES);
  expect(codeOf("/issues/7")).toBe(ISSUES);
  expect(codeOf("/issues/review")).toBe(REVIEW);
  expect(codeOf("/hosts/3/services/app")).toBe(HOSTS);
  expect(codeOf("/digests/4")).toBe(DIGESTS);
  expect(codeOf("/tuning/facts")).toBe(TUNING);
  expect(codeOf("/settings/spending#top")).toBe(SETTINGS);
  expect(codeOf("//example.invalid/issues")).toBeNull();
  expect(codeOf("https://example.invalid/issues")).toBeNull();
});

test("the page before stays drawn until the next page's code is in", async () => {
  stubApi(
    signedInRoutes({
      "GET /api/sources/streams": { body: { sources: [] } },
    }),
  );
  window.history.replaceState(null, "", "/settings/appearance");
  render(<App />);
  await screen.findByRole("heading", { level: 1, name: "Appearance" });

  await act(() => {
    navigate("/logs");
  });
  // Nothing new and nothing gone while the code is on its way.
  expect(
    screen.getByRole("heading", { level: 1, name: "Appearance" }),
  ).toBeVisible();

  held.release();
  expect(
    await screen.findByRole("heading", { level: 1, name: "Logs" }),
  ).toBeVisible();
  expect(
    screen.queryByRole("heading", { level: 1, name: "Appearance" }),
  ).toBeNull();
});
