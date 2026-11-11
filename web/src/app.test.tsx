import { render, screen } from "@testing-library/preact";
import { expect, test } from "vitest";

import { App } from "./app";
import { authState, healthy, press, stubApi } from "./test-helpers";

test("says so when the hub cannot be reached", async () => {
  stubApi({});
  render(<App />);
  expect(await screen.findByText("Hub is not responding")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
});

test("says so when the hub is up but cannot read its database", async () => {
  stubApi({
    "GET /api/auth/state": { status: 500, body: { detail: "Internal error" } },
    "GET /api/health": {
      status: 503,
      body: {
        status: "degraded",
        version: "0.1.0.dev0",
        checks: { database: "error" },
      },
    },
  });
  render(<App />);
  expect(
    await screen.findByText("Hub is running, but its database is unavailable"),
  ).toBeInTheDocument();
});

test("try again reads the state once more", async () => {
  stubApi({
    "GET /api/auth/state": [{ status: 502 }, authState({ account: false })],
    "GET /api/health": { status: 502 },
  });
  render(<App />);
  await screen.findByRole("button", { name: "Try again" });
  press("Try again");
  expect(
    await screen.findByRole("heading", { name: "1. Your account" }),
  ).toBeInTheDocument();
});

test("an account that is signed out gets the sign-in form", async () => {
  stubApi({ "GET /api/auth/state": authState() });
  render(<App />);
  expect(
    await screen.findByRole("button", { name: "Sign in" }),
  ).toBeInTheDocument();
});

test("a 401 from a protected call returns to sign-in", async () => {
  const fetched = stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": [
      authState({ signed_in: true, csrf: "token-session" }),
      authState({ csrf: "token-after" }),
    ],
    "GET /api/settings/pipeline": {
      status: 401,
      body: { detail: "Sign in first." },
    },
  });
  render(<App />);
  await screen.findByText("Hub is running");
  press("Watching");
  expect(
    await screen.findByRole("button", { name: "Sign in" }),
  ).toBeInTheDocument();
  expect(
    screen.getByText("Your session has ended. Sign in again."),
  ).toBeInTheDocument();
  expect(fetched.to("GET /api/auth/state")).toHaveLength(2);
});

test("sign out everywhere posts and returns to sign-in", async () => {
  const fetched = stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": [
      authState({ signed_in: true, csrf: "token-session" }),
      authState({ csrf: "token-after" }),
    ],
    "POST /api/auth/sign-out-everywhere": { status: 204 },
  });
  render(<App />);
  await screen.findByText("Hub is running");
  press("Account and security");
  press("Sign out everywhere");
  expect(
    await screen.findByRole("button", { name: "Sign in" }),
  ).toBeInTheDocument();
  const [call] = fetched.to("POST /api/auth/sign-out-everywhere");
  expect(call?.headers.get("X-CSRF-Token")).toBe("token-session");
  expect(fetched.to("GET /api/auth/state")).toHaveLength(2);
});

test("sign out posts and returns to sign-in", async () => {
  const fetched = stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": [
      authState({ signed_in: true }),
      authState({ csrf: "token-after" }),
    ],
    "POST /api/auth/sign-out": { status: 204 },
  });
  render(<App />);
  await screen.findByText("Hub is running");
  press("Account and security");
  press("Sign out");
  expect(
    await screen.findByRole("button", { name: "Sign in" }),
  ).toBeInTheDocument();
  expect(fetched.to("POST /api/auth/sign-out")).toHaveLength(1);
});
