import { render, screen } from "@testing-library/preact";
import { expect, test } from "vitest";

import { App } from "./app";
import { authState, healthy, press, stubApi } from "./test-helpers";

function signedIn(health = healthy) {
  return stubApi({
    "GET /api/auth/state": authState({ signed_in: true }),
    "GET /api/health": health,
  });
}

test("shows the version when the hub is healthy", async () => {
  signedIn();
  render(<App />);
  expect(await screen.findByText("Hub is running")).toBeInTheDocument();
  expect(screen.getByText("0.1.0.dev0")).toBeInTheDocument();
});

test("says so when the hub is degraded", async () => {
  signedIn({
    status: 503,
    body: {
      status: "degraded",
      version: "0.1.0.dev0",
      checks: { database: "error" },
    },
  });
  render(<App />);
  expect(
    await screen.findByText("Hub is running, but its database is unavailable"),
  ).toBeInTheDocument();
});

test("says the dashboard comes later and offers the two sections", async () => {
  signedIn();
  render(<App />);
  expect(
    await screen.findByText(/dashboard arrives in a later version/),
  ).toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Account and security" }),
  ).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Watching" })).toBeInTheDocument();
});

test("a section opens and Back returns to the home page", async () => {
  stubApi({
    "GET /api/auth/state": authState({ signed_in: true }),
    "GET /api/health": healthy,
    "GET /api/settings/pipeline": {
      body: { values: {}, defaults: {}, bounds: {}, after_restart: [] },
    },
  });
  render(<App />);
  await screen.findByText("Hub is running");
  press("Watching");
  expect(
    await screen.findByRole("heading", { name: "Watching" }),
  ).toBeInTheDocument();
  press("Back");
  expect(
    await screen.findByRole("button", { name: "Account and security" }),
  ).toBeInTheDocument();
});
