import { expect, test, vi } from "vitest";

import { api } from "./api";
import {
  FRESH_MS,
  forgetKept,
  keep,
  kept,
  prefetch,
  readAhead,
  readKept,
  written,
} from "./kept";
import { pinClock, stubApi } from "./test-helpers";

test("a read's last good answer is kept by its address, apart from another's", async () => {
  stubApi({
    "GET /api/things?page=1": { body: { n: 1 } },
    "GET /api/things?page=2": { body: { n: 2 } },
  });
  expect(kept("/api/things?page=1")).toBeUndefined();
  await readKept("/api/things?page=1");
  await readKept("/api/things?page=2");
  expect(kept("/api/things?page=1")).toEqual({ n: 1 });
  expect(kept("/api/things?page=2")).toEqual({ n: 2 });
});

test("a failed read leaves the good answer before it", async () => {
  stubApi({
    "GET /api/things": [{ body: { n: 1 } }, { status: 500, body: {} }],
  });
  await readKept("/api/things");
  await expect(readKept("/api/things")).rejects.toThrow();
  expect(kept("/api/things")).toEqual({ n: 1 });
});

test("an action's answer is never kept", async () => {
  stubApi({
    "POST /api/things": { body: { n: 1 } },
    "GET /api/things": { body: { n: 2 } },
  });
  await api("POST", "/api/things", {});
  expect(kept("/api/things")).toBeUndefined();
});

test("a session that ends empties what was kept", async () => {
  stubApi({
    "GET /api/things": { body: { n: 1 } },
    "GET /api/other": { status: 401, body: { detail: "Sign in." } },
  });
  await readKept("/api/things");
  await expect(readKept("/api/other")).rejects.toThrow();
  expect(kept("/api/things")).toBeUndefined();
});

test("another session's token empties what was kept, the same one does not", async () => {
  stubApi({
    "GET /api/auth/state": [
      { body: { csrf: "token-one" } },
      { body: { csrf: "token-one" } },
      { body: { csrf: "token-two" } },
    ],
    "GET /api/things": { body: { n: 1 } },
  });
  await api("GET", "/api/auth/state");
  await readKept("/api/things");
  await api("GET", "/api/auth/state");
  expect(kept("/api/things")).toEqual({ n: 1 });
  await api("GET", "/api/auth/state");
  expect(kept("/api/things")).toBeUndefined();
});

test("a read begun before a forgetting does not put its answer back", async () => {
  let answer: (() => void) | undefined;
  stubApi({
    "GET /api/things": () => ({ body: { n: 1 } }),
  });
  const slow = new Promise<void>((resolve) => {
    answer = resolve;
  });
  const fetchNow = globalThis.fetch;
  globalThis.fetch = async (...args: Parameters<typeof fetch>) => {
    await slow;
    return fetchNow(...args);
  };
  const reading = readKept("/api/things");
  forgetKept();
  answer?.();
  await reading;
  expect(kept("/api/things")).toBeUndefined();
});

test("forgetting empties every answer", () => {
  keep("/api/a", 1);
  keep("/api/b", 2);
  forgetKept();
  expect(kept("/api/a")).toBeUndefined();
  expect(kept("/api/b")).toBeUndefined();
});

// A route whose answer waits until the test lets it go.
function held(body: unknown) {
  let release: () => void = () => undefined;
  const after = new Promise<void>((resolve) => {
    release = resolve;
  });
  return { reply: { body, after }, release };
}

test("a page that reads while a read ahead is out waits for it", async () => {
  const slow = held({ n: 1 });
  const fetched = stubApi({ "GET /api/things": slow.reply });
  readAhead(true);
  const ahead = prefetch("/api/things");
  const page = readKept<{ n: number }>("/api/things");
  slow.release();
  expect(await page).toEqual({ n: 1 });
  await ahead;
  expect(fetched.to("GET /api/things")).toHaveLength(1);
  expect(kept("/api/things")).toEqual({ n: 1 });
});

test("two pages reading one address at once send one request", async () => {
  const slow = held({ n: 1 });
  const fetched = stubApi({ "GET /api/things": slow.reply });
  const one = readKept("/api/things", new AbortController().signal);
  const two = readKept("/api/things");
  slow.release();
  await Promise.all([one, two]);
  expect(fetched.to("GET /api/things")).toHaveLength(1);
});

test("a read afresh joins no read already on its way, and its answer is the one kept", async () => {
  const before = held({ n: 1 });
  const fetched = stubApi({
    "GET /api/things": [before.reply, { body: { n: 2 } }],
  });
  const old = readKept<{ n: number }>("/api/things");
  const fresh = readKept<{ n: number }>("/api/things", undefined, {
    afresh: true,
  });
  expect(await fresh).toEqual({ n: 2 });
  expect(fetched.to("GET /api/things")).toHaveLength(2);
  before.release();
  await old;
  // The older read, landing last, does not put its answer back over it.
  expect(kept("/api/things")).toEqual({ n: 2 });
});

test("one caller giving up leaves the read to another still waiting", async () => {
  const slow = held({ n: 1 });
  stubApi({ "GET /api/things": slow.reply });
  const leaving = new AbortController();
  const one = readKept("/api/things", leaving.signal);
  const two = readKept("/api/things", new AbortController().signal);
  leaving.abort();
  await expect(one).rejects.toThrow();
  slow.release();
  expect(await two).toEqual({ n: 1 });
});

test("the last caller giving up stops the read", async () => {
  stubApi({ "GET /api/things": { hang: true } });
  const leaving = new AbortController();
  const one = readKept("/api/things", leaving.signal);
  leaving.abort();
  await expect(one).rejects.toThrow();
  const init = vi.mocked(fetch).mock.calls[0]?.[1];
  expect(init?.signal?.aborted).toBe(true);
  // The next read is a new one, not the one that was stopped.
  stubApi({ "GET /api/things": { body: { n: 2 } } });
  expect(await readKept("/api/things")).toEqual({ n: 2 });
});

test("a read ahead is skipped for an answer kept in the last ten seconds", async () => {
  pinClock();
  const fetched = stubApi({ "GET /api/things": { body: { n: 1 } } });
  readAhead(true);
  await prefetch("/api/things");
  await prefetch("/api/things");
  expect(fetched.to("GET /api/things")).toHaveLength(1);
  vi.setSystemTime(Date.now() + FRESH_MS + 1);
  await prefetch("/api/things");
  expect(fetched.to("GET /api/things")).toHaveLength(2);
});

test("a read ahead that fails says nothing and keeps nothing", async () => {
  stubApi({ "GET /api/things": { status: 500, body: {} } });
  readAhead(true);
  await expect(prefetch("/api/things")).resolves.toBeUndefined();
  expect(kept("/api/things")).toBeUndefined();
});

test("no read ahead is made while signed out", async () => {
  const fetched = stubApi({ "GET /api/things": { body: { n: 1 } } });
  await prefetch("/api/things");
  readAhead(true);
  readAhead(false);
  await prefetch("/api/things");
  expect(fetched.calls).toHaveLength(0);
});

test("a read ahead begun before a forgetting keeps nothing, and is not joined", async () => {
  const slow = held({ n: 1 });
  const fetched = stubApi({
    "GET /api/things": [slow.reply, { body: { n: 2 } }],
  });
  readAhead(true);
  const ahead = prefetch("/api/things");
  forgetKept();
  // The read of the new session is its own.
  const page = readKept("/api/things");
  slow.release();
  await ahead;
  expect(await page).toEqual({ n: 2 });
  expect(fetched.to("GET /api/things")).toHaveLength(2);
  expect(kept("/api/things")).toEqual({ n: 2 });
});

test("what a write made old is let go, and a read it overtook is made again", async () => {
  let land: () => void = () => undefined;
  const after = new Promise<void>((resolve) => {
    land = resolve;
  });
  const fetched = stubApi({
    "GET /api/things": [{ body: { n: 1 }, after }, { body: { n: 2 } }],
    "GET /api/other": { body: { n: 9 } },
  });
  keep("/api/things", { n: 0 });
  await readKept("/api/other");
  const reading = readKept("/api/things");
  written("/api/things");
  expect(kept("/api/things")).toBeUndefined();
  expect(kept("/api/other")).toEqual({ n: 9 });
  land();
  expect(await reading).toEqual({ n: 2 });
  expect(kept("/api/things")).toEqual({ n: 2 });
  expect(fetched.to("GET /api/things")).toHaveLength(2);
});
