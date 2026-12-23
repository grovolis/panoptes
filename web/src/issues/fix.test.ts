import { expect, test } from "vitest";

import { stubApi } from "../test-helpers";
import { awayFor, keepFix } from "./fix";

const MIN = 60_000;

test.each([
  [10_000, "1 minute"],
  [59 * MIN, "59 minutes"],
  [47 * 60 * MIN, "47 hours"],
  [48 * 60 * MIN, "2 days"],
])("%d ms away is %s", (ms, words) => {
  expect(awayFor(ms)).toBe(words);
});

const NOT_YOURS = {
  status: 409,
  body: { detail: "Only an issue you resolved can say what fixed it." },
};

test("a note is kept with each issue that can have one, and the words say how many", async () => {
  const fetched = stubApi({
    "PUT /api/issues/1/fix": { body: {} },
    "PUT /api/issues/2/fix": NOT_YOURS,
    "PUT /api/issues/3/fix": { body: {} },
  });
  const three = [{ id: 1 }, { id: 2 }, { id: 3 }];
  expect(await keepFix(three, "New disk.")).toBe("Note kept with 2 of 3.");
  expect(fetched.calls).toHaveLength(3);
});

test("a note no issue can have says why", async () => {
  stubApi({ "PUT /api/issues/2/fix": NOT_YOURS });
  await expect(keepFix([{ id: 2 }], "New disk.")).rejects.toThrow(
    "Only an issue you resolved",
  );
});
