import { render, screen } from "@testing-library/preact";
import { expect, test, vi } from "vitest";

import { App } from "./app";
import type { Health } from "./api";

function stubHealth(status: number, body: Health) {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(
      new Response(JSON.stringify(body), {
        status,
        headers: { "Content-Type": "application/json" },
      }),
    ),
  );
}

test("shows the version when the hub is healthy", async () => {
  stubHealth(200, {
    status: "ok",
    version: "0.1.0.dev0",
    checks: { database: "ok" },
  });
  render(<App />);
  expect(await screen.findByText("Hub is running")).toBeInTheDocument();
  expect(screen.getByText("0.1.0.dev0")).toBeInTheDocument();
});

test("says so when the hub is degraded", async () => {
  stubHealth(503, {
    status: "degraded",
    version: "0.1.0.dev0",
    checks: { database: "error" },
  });
  render(<App />);
  expect(
    await screen.findByText("Hub is running, but its database is unavailable"),
  ).toBeInTheDocument();
});

test("says so when the hub cannot be reached", async () => {
  vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("network")));
  render(<App />);
  expect(await screen.findByText("Hub is not responding")).toBeInTheDocument();
});
