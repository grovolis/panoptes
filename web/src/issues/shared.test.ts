import { expect, test, vi } from "vitest";

import { forgetKept, kept } from "../kept";
import { stubApi } from "../test-helpers";
import { share } from "./shared";

function gets(fetched: { calls: { method: string; path: string }[] }) {
  return fetched.calls.filter((c) => c.method === "GET").map((c) => c.path);
}

test("a read of a path in flight is joined, not sent again", async () => {
  const fetched = stubApi({ "GET /api/issues/7": { body: { id: 7 } } });
  const one = share("/api/issues/7");
  const two = share("/api/issues/7");
  expect(await one).toEqual({ id: 7 });
  expect(await two).toEqual({ id: 7 });
  expect(gets(fetched)).toEqual(["/api/issues/7"]);
  expect(kept("/api/issues/7")).toEqual({ id: 7 });
});

test("a read that has just landed is used again, until it is old", async () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  const fetched = stubApi({ "GET /api/issues/7": { body: { id: 7 } } });
  await share("/api/issues/7");
  await share("/api/issues/7");
  expect(gets(fetched)).toHaveLength(1);
  vi.setSystemTime(Date.now() + 60_000);
  await share("/api/issues/7");
  expect(gets(fetched)).toHaveLength(2);
});

test("a forced read is sent whatever has just landed", async () => {
  const fetched = stubApi({
    "GET /api/issues/7": [{ body: { n: 1 } }, { body: { n: 2 } }],
  });
  await share("/api/issues/7");
  expect(await share("/api/issues/7", { force: true })).toEqual({ n: 2 });
  expect(gets(fetched)).toHaveLength(2);
  expect(kept("/api/issues/7")).toEqual({ n: 2 });
});

test("a read of the session before is neither joined nor kept", async () => {
  const answers: ((value: Response) => void)[] = [];
  const fetch = vi.fn(
    () =>
      new Promise<Response>((resolve) => {
        answers.push(resolve);
      }),
  );
  vi.stubGlobal("fetch", fetch);
  const before = share("/api/issues/7");
  forgetKept();
  void share("/api/issues/7");
  expect(fetch).toHaveBeenCalledTimes(2);
  answers[0]?.(Response.json({ id: 7 }));
  await before;
  expect(kept("/api/issues/7")).toBeUndefined();
  // Nor is it used again by a read of the session after.
  answers[1]?.(Response.json({ id: 8 }));
  expect(await share("/api/issues/7")).toEqual({ id: 8 });
});

test("a failed read is not used again", async () => {
  const fetched = stubApi({
    "GET /api/issues/7": [{ status: 500, body: {} }, { body: { id: 7 } }],
  });
  await expect(share("/api/issues/7")).rejects.toThrow();
  expect(await share("/api/issues/7")).toEqual({ id: 7 });
  expect(gets(fetched)).toHaveLength(2);
});
