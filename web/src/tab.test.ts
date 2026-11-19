import { expect, test } from "vitest";

import { faviconHref, tabTitle } from "./tab";

test("puts the count first", () => {
  expect(tabTitle("Overview", 3)).toBe("(3) Overview · Panoptes");
});

test("leaves a quiet day without a count", () => {
  expect(tabTitle("Overview", 0)).toBe("Overview · Panoptes");
  expect(tabTitle("Overview", undefined)).toBe("Overview · Panoptes");
  expect(faviconHref(0)).toBe("/favicon.svg");
  expect(faviconHref(2)).toBe("/favicon-attention.svg");
});
