import { expect, test } from "vitest";

import { api } from "./api";
import { forgetKept, keep, kept, readKept } from "./kept";
import { stubApi } from "./test-helpers";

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
  globalThis.fetch = (async (...args: Parameters<typeof fetch>) => {
    await slow;
    return fetchNow(...args);
  }) as typeof fetch;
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
