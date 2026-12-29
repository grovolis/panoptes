import { beforeEach, expect, test, vi } from "vitest";

import { api } from "./api";
import { readKept } from "./kept";
import { inTime, NoAnswer, readWithin } from "./limit";
import { stubApi } from "./test-helpers";

const SAID = "The hub did not answer.";

beforeEach(() => {
  vi.useFakeTimers();
});

function settled(promise: Promise<unknown>) {
  const seen: { value?: unknown; error?: unknown } = {};
  promise.then(
    (value) => {
      seen.value = value;
    },
    (error: unknown) => {
      seen.error = error;
    },
  );
  return seen;
}

test("a request that never answers is aborted after 30 seconds, and says so", async () => {
  stubApi({ "PUT /api/x": { hang: true } });
  const signals: AbortSignal[] = [];
  const seen = settled(
    inTime((signal) => {
      signals.push(signal);
      return api("PUT", "/api/x", {}, signal);
    }, SAID),
  );
  await vi.advanceTimersByTimeAsync(29_999);
  expect(seen).toEqual({});
  expect(signals[0]?.aborted).toBe(false);
  await vi.advanceTimersByTimeAsync(1);
  expect(seen.error).toBeInstanceOf(NoAnswer);
  expect((seen.error as NoAnswer).detail).toBe(SAID);
  expect(signals[0]?.aborted).toBe(true);
});

test("an answer at 29 seconds stands, and its request is not aborted after", async () => {
  let signal: AbortSignal | undefined;
  const seen = settled(
    inTime((own) => {
      signal = own;
      return new Promise((resolve) => {
        setTimeout(() => {
          resolve("taken");
        }, 29_000);
      });
    }, SAID),
  );
  await vi.advanceTimersByTimeAsync(60_000);
  expect(seen).toEqual({ value: "taken" });
  expect(signal?.aborted).toBe(false);
});

// `api` takes a body that cannot be read for an empty one, which would pass
// for the hub having taken the change.
test("an answer that stops halfway is no answer", async () => {
  vi.stubGlobal("fetch", (_: string, init: RequestInit) =>
    Promise.resolve(
      new Response(
        new ReadableStream({
          start(body) {
            init.signal?.addEventListener("abort", () => {
              body.error(new DOMException("Aborted.", "AbortError"));
            });
          },
        }),
      ),
    ),
  );
  const seen = settled(
    inTime((signal) => api("PUT", "/api/x", {}, signal), SAID),
  );
  await vi.advanceTimersByTimeAsync(30_000);
  expect(seen.error).toBeInstanceOf(NoAnswer);
});

test("a read with an end does not wait on one that has none", async () => {
  const fetched = stubApi({ "GET /api/x": [{ hang: true }, { body: 2 }] });
  void readKept("/api/x");
  const seen = settled(inTime((signal) => readWithin("/api/x", signal), SAID));
  await vi.advanceTimersByTimeAsync(0);
  expect(seen).toEqual({ value: 2 });
  expect(fetched.to("GET /api/x")).toHaveLength(2);
});
