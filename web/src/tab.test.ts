import { expect, test, vi } from "vitest";

import { faviconHref, setBadge, tabTitle } from "./tab";

test("puts the count first", () => {
  expect(tabTitle("Overview", 3)).toBe("(3) Overview · Panoptes");
});

test("leaves a quiet day without a count", () => {
  expect(tabTitle("Overview", 0)).toBe("Overview · Panoptes");
  expect(tabTitle("Overview", undefined)).toBe("Overview · Panoptes");
  expect(faviconHref(0)).toBe("/favicon.svg");
  expect(faviconHref(2)).toBe("/favicon-attention.svg");
});

test("the badge is set and cleared", () => {
  const set = vi.fn(() => Promise.resolve());
  const clear = vi.fn(() => Promise.resolve());
  setBadge(3, { setAppBadge: set, clearAppBadge: clear });
  expect(set).toHaveBeenCalledWith(3);
  setBadge(0, { setAppBadge: set, clearAppBadge: clear });
  expect(clear).toHaveBeenCalledTimes(1);
  // A browser without the Badging API is left alone.
  expect(() => {
    setBadge(1, {});
  }).not.toThrow();
});

test("a refused badge is not an error", () => {
  const set = vi.fn(() => Promise.reject(new Error("not installed")));
  expect(() => {
    setBadge(2, { setAppBadge: set });
  }).not.toThrow();
});
