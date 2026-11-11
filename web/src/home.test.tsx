import { fireEvent, render, screen, within } from "@testing-library/preact";
import { expect, test } from "vitest";

import { App } from "./app";
import { authState, healthy, stubApi } from "./test-helpers";

function signedIn(health = healthy) {
  return stubApi({
    "GET /api/auth/state": authState({ signed_in: true }),
    "GET /api/health": health,
    "GET /api/settings/pipeline": {
      body: { values: {}, defaults: {}, bounds: {}, after_restart: [] },
    },
  });
}

test("shows the version when the hub is healthy", async () => {
  signedIn();
  render(<App />);
  expect(await screen.findByText("Hub is running")).toBeInTheDocument();
  const hub = screen.getByRole("region", { name: "Hub" });
  expect(within(hub).getByText("Running")).toHaveClass("badge", "ok");
  expect(await within(hub).findByText("0.1.0.dev0")).toBeInTheDocument();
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
  expect(screen.getByText("Degraded")).toHaveClass("badge", "att");
});

test("says the dashboard comes later, inside the shell", async () => {
  signedIn();
  render(<App />);
  expect(
    await screen.findByText(/dashboard arrives in a later version/),
  ).toBeInTheDocument();
  expect(
    screen.getByRole("heading", { level: 1, name: "Dashboard" }),
  ).toBeInTheDocument();
  expect(document.title).toBe("Dashboard · Panoptes");
  const side = screen.getByRole("complementary", { name: "Panoptes" });
  expect(within(side).getByRole("link", { name: "Dashboard" })).toHaveAttribute(
    "aria-current",
    "page",
  );
});

test("settings lead to account and security, and the breadcrumb leads back", async () => {
  signedIn();
  render(<App />);
  await screen.findByText("Hub is running");
  const side = screen.getByRole("complementary", { name: "Panoptes" });
  fireEvent.click(within(side).getByRole("link", { name: "Settings" }));
  expect(
    await screen.findByRole("heading", { level: 1, name: "Settings" }),
  ).toBeInTheDocument();
  expect(
    await screen.findByRole("region", { name: "Watching" }),
  ).toBeInTheDocument();
  fireEvent.click(screen.getByRole("link", { name: "Account and security" }));
  expect(
    await screen.findByRole("heading", {
      level: 1,
      name: "Account and security",
    }),
  ).toBeInTheDocument();
  expect(window.location.pathname).toBe("/settings/account");
  expect(within(side).getByRole("link", { name: "Settings" })).toHaveAttribute(
    "aria-current",
    "page",
  );
  const crumbs = screen.getByRole("navigation", { name: "Breadcrumb" });
  fireEvent.click(within(crumbs).getByRole("link", { name: "Settings" }));
  expect(
    await screen.findByRole("heading", { level: 1, name: "Settings" }),
  ).toBeInTheDocument();
});
