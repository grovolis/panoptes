import { afterEach, beforeEach, expect, test, vi } from "vitest";

import {
  aheadOn,
  firstReads,
  HOVER_MS,
  pageCode,
  stopWarming,
  warmUp,
  WARMED,
} from "./ahead";
import { kept, readAhead } from "./kept";
import { stubApi } from "./test-helpers";

function pointer(type: string, pointerType: string): PointerEvent {
  const event = new Event(type) as PointerEvent;
  Object.defineProperty(event, "pointerType", { value: pointerType });
  return event;
}

beforeEach(() => {
  vi.stubGlobal("requestIdleCallback", undefined);
  vi.useFakeTimers();
  readAhead(true);
  firstReads((href) => (href === "/things" ? ["/api/things"] : []));
});

afterEach(() => {
  stopWarming();
  firstReads(() => []);
  pageCode(() => null);
});

test("a pointer resting on a link reads its page ahead", async () => {
  const fetched = stubApi({ "GET /api/things": { body: { n: 1 } } });
  const on = aheadOn("/things");
  on.onPointerEnter(pointer("pointerenter", "mouse"));
  await vi.advanceTimersByTimeAsync(HOVER_MS - 1);
  expect(fetched.calls).toHaveLength(0);
  await vi.advanceTimersByTimeAsync(1);
  expect(fetched.to("GET /api/things")).toHaveLength(1);
  await vi.runAllTimersAsync();
  expect(kept("/api/things")).toEqual({ n: 1 });
});

test("a pointer passing over a link reads nothing", async () => {
  const fetched = stubApi({ "GET /api/things": { body: { n: 1 } } });
  const on = aheadOn("/things");
  on.onPointerEnter(pointer("pointerenter", "mouse"));
  await vi.advanceTimersByTimeAsync(HOVER_MS / 2);
  on.onPointerLeave();
  await vi.advanceTimersByTimeAsync(HOVER_MS * 2);
  expect(fetched.calls).toHaveLength(0);
});

test("a sweep across links reads only where the pointer rests", async () => {
  stubApi({
    "GET /api/things": { body: { n: 1 } },
    "GET /api/other": { body: { n: 2 } },
  });
  firstReads((href) => [href === "/things" ? "/api/things" : "/api/other"]);
  aheadOn("/things").onPointerEnter(pointer("pointerenter", "mouse"));
  await vi.advanceTimersByTimeAsync(HOVER_MS / 2);
  aheadOn("/other").onPointerEnter(pointer("pointerenter", "mouse"));
  await vi.runAllTimersAsync();
  expect(vi.mocked(fetch).mock.calls.map((c) => c[0])).toEqual(["/api/other"]);
});

test("focus reads ahead at once, and so does a finger going down", () => {
  const fetched = stubApi({ "GET /api/things": { hang: true } });
  aheadOn("/things").onFocus();
  expect(fetched.to("GET /api/things")).toHaveLength(1);
  // A finger's pointerenter comes with its press, which reads at once.
  stubApi({ "GET /api/things": { hang: true } });
  const touched = stubApi({ "GET /api/other": { hang: true } });
  firstReads(() => ["/api/other"]);
  aheadOn("/other").onPointerEnter(pointer("pointerenter", "touch"));
  expect(touched.calls).toHaveLength(0);
  aheadOn("/other").onPointerDown(pointer("pointerdown", "touch"));
  expect(touched.to("GET /api/other")).toHaveLength(1);
});

test("nothing is read ahead while signed out", async () => {
  const fetched = stubApi({ "GET /api/things": { body: { n: 1 } } });
  readAhead(false);
  aheadOn("/things").onFocus();
  await vi.runAllTimersAsync();
  expect(fetched.calls).toHaveLength(0);
});

test("the warm-up reads one page's first reads after another, never two at once", async () => {
  let release: () => void = () => undefined;
  const first = new Promise<void>((resolve) => {
    release = resolve;
  });
  const fetched = stubApi({
    "GET /api/one": { body: { n: 1 }, after: first },
    "GET /api/two": { body: { n: 2 } },
  });
  firstReads((href) =>
    href === WARMED[0] ? ["/api/one"] : href === WARMED[1] ? ["/api/two"] : [],
  );
  warmUp();
  await vi.runAllTimersAsync();
  expect(fetched.calls.map((c) => c.path)).toEqual(["/api/one"]);
  release();
  await vi.runAllTimersAsync();
  expect(fetched.calls.map((c) => c.path)).toEqual(["/api/one", "/api/two"]);
});

test("the warm-up stops while the tab is hidden", async () => {
  const fetched = stubApi({
    "GET /api/one": { body: { n: 1 } },
    "GET /api/two": { body: { n: 2 } },
  });
  firstReads((href) =>
    href === WARMED[0] ? ["/api/one"] : href === WARMED[1] ? ["/api/two"] : [],
  );
  const hidden = vi
    .spyOn(document, "visibilityState", "get")
    .mockReturnValue("hidden");
  warmUp();
  await vi.runAllTimersAsync();
  expect(fetched.calls).toHaveLength(0);
  hidden.mockRestore();
});

test("a page's own read ahead runs as part of the warm-up", async () => {
  stubApi({});
  const own = vi.fn(() => Promise.resolve());
  firstReads((href) => (href === WARMED[0] ? [own] : []));
  warmUp();
  await vi.runAllTimersAsync();
  expect(own).toHaveBeenCalledTimes(1);
});

test("a page read ahead loads its code as well as its reads", () => {
  const fetched = stubApi({ "GET /api/things": { hang: true } });
  const load = vi.fn(() => Promise.resolve({}));
  pageCode((href) => (href === "/things" ? load : null));
  aheadOn("/things").onFocus();
  expect(load).toHaveBeenCalledTimes(1);
  expect(fetched.to("GET /api/things")).toHaveLength(1);
});

test("the warm-up loads each main page's code", async () => {
  stubApi({});
  const loaded: string[] = [];
  pageCode((href) => () => {
    loaded.push(href);
    return Promise.resolve({});
  });
  warmUp();
  await vi.runAllTimersAsync();
  expect(loaded).toEqual(WARMED);
});

test("reads a page's code names are read once it is in, one at a time in the warm-up", async () => {
  let release: () => void = () => undefined;
  const first = new Promise<void>((resolve) => {
    release = resolve;
  });
  const fetched = stubApi({
    "GET /api/one": { body: { n: 1 }, after: first },
    "GET /api/two": { body: { n: 2 } },
  });
  firstReads((href) =>
    href === WARMED[0]
      ? [{ from: () => Promise.resolve(["/api/one", "/api/two"]) }]
      : [],
  );
  warmUp();
  await vi.runAllTimersAsync();
  expect(fetched.calls.map((c) => c.path)).toEqual(["/api/one"]);
  release();
  await vi.runAllTimersAsync();
  expect(fetched.calls.map((c) => c.path)).toEqual(["/api/one", "/api/two"]);
  expect(kept("/api/two")).toEqual({ n: 2 });
});

test("reads a page's code names are read at once when its link is focused", async () => {
  const fetched = stubApi({
    "GET /api/one": { hang: true },
    "GET /api/two": { hang: true },
  });
  firstReads(() => [{ from: () => Promise.resolve(["/api/one", "/api/two"]) }]);
  aheadOn("/things").onFocus();
  await vi.advanceTimersByTimeAsync(0);
  expect(fetched.calls.map((c) => c.path).sort()).toEqual([
    "/api/one",
    "/api/two",
  ]);
});
