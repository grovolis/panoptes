import {
  act,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/preact";
import { expect, test, vi } from "vitest";

import { firstReads, readPageAhead } from "./ahead";
import { api } from "./api";
import { App } from "./app";
import { firstReadsOf } from "./first-reads";
import { kept, readAhead } from "./kept";
import { signedInRoutes, stubApi } from "./test-helpers";

test("an issue's pane reads its issue first, and a group's pane its group", () => {
  expect(firstReadsOf("/issues/7")).toEqual(["/api/issues/7"]);
  expect(firstReadsOf("/issues/7?tab=needs&as=group")).toEqual([
    "/api/issues/7/group",
  ]);
  expect(firstReadsOf("/hosts/3")).toEqual(["/api/sources/3/changes"]);
  expect(firstReadsOf("/logs")).toEqual(["/api/sources/streams?rates=1"]);
  expect(firstReadsOf("/settings/spending")).toEqual(["/api/settings/spend"]);
});

test("the timeline reads its list and its lanes as its address chooses, and the hosts", async () => {
  const [ahead] = firstReadsOf("/timeline?kind=alerts&host=3");
  if (typeof ahead !== "object")
    throw new Error("the timeline's reads load its code");
  const reads = await ahead.from();
  expect(reads).toHaveLength(3);
  expect(reads[0]).toMatch(
    /^\/api\/events\?since_ms=\d+&kind=alerts&source_id=3$/,
  );
  expect(reads[1]).toMatch(
    /^\/api\/events\/window\?from_ms=\d+&to_ms=\d+&kind=alerts&source_id=3$/,
  );
  expect(reads[2]).toBe("/api/sources");
});

test("a page the table does not know, or another site's, is read by no one", () => {
  expect(firstReadsOf("/settings/appearance")).toEqual([]);
  expect(firstReadsOf("https://example.invalid/issues/7")).toEqual([]);
  expect(firstReadsOf("//example.invalid/issues/7")).toEqual([]);
});

test("a page opened while its read ahead is out sends no second read", async () => {
  let release: () => void = () => undefined;
  const after = new Promise<void>((resolve) => {
    release = resolve;
  });
  const spend = {
    cap_usd: null,
    token_cap: null,
    spent_usd: "0.001",
    spent_known: true,
    tokens: 10,
    month: "2026-11",
    state: "ok",
    gate: null,
    priced: true,
    model: {
      state: "on",
      reason: null,
      sentence: null,
      preset: "anthropic",
      model: "small-model",
      priced: true,
      last_error: null,
    },
    months: [],
    days: [],
  };
  const fetched = stubApi(
    signedInRoutes({ "GET /api/settings/spend": { body: spend, after } }),
  );
  // The session the page will be drawn in, so that reading its state does
  // not end the session the read ahead belongs to.
  await api("GET", "/api/auth/state");
  firstReads(firstReadsOf);
  readAhead(true);
  readPageAhead("/settings/spending");
  window.history.replaceState(null, "", "/settings/spending");
  render(<App />);
  await screen.findByRole("heading", { level: 1, name: "Spending" });
  // Preact runs a page's effects, where it reads, after the next paint.
  await act(() => new Promise((resolve) => setTimeout(resolve, 50)));
  release();
  await screen.findByText("Spent this month");
  expect(fetched.to("GET /api/settings/spend")).toHaveLength(1);
});

test("a link of the bar reached by the keyboard reads its page ahead", async () => {
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/sources/streams": { body: { sources: [] } },
      "GET /api/diagnostics": { hang: true },
      "GET /api/doctor": { hang: true },
    }),
  );
  firstReads(firstReadsOf);
  window.history.replaceState(null, "", "/settings");
  render(<App />);
  const [nav] = await screen.findAllByRole("navigation", { name: "Pages" });
  if (nav === undefined) throw new Error("no bar of pages");
  fireEvent.focus(within(nav).getByRole("link", { name: /Logs/ }));
  await vi.waitFor(() => {
    expect(kept("/api/sources/streams?rates=1")).toEqual({ sources: [] });
  });
  expect(fetched.to("GET /api/sources/streams")).toHaveLength(1);
});

test("nothing is read ahead before sign-in", async () => {
  const fetched = stubApi({
    "GET /api/health": { body: { status: "ok", checks: {} } },
    "GET /api/auth/state": {
      body: {
        account: true,
        signed_in: false,
        setup_complete: true,
        csrf: "token-signed-out",
        passkey: false,
        passkeys_possible: false,
        via: null,
        proxy_mismatch: null,
      },
    },
  });
  firstReads(firstReadsOf);
  render(<App />);
  await screen.findByRole("button", { name: /sign in/i });
  readPageAhead("/logs");
  expect(fetched.to("GET /api/sources/streams")).toHaveLength(0);
});
