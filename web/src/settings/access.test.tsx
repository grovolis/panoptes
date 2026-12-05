import { fireEvent, render, screen, within } from "@testing-library/preact";
import { afterEach, expect, test, vi } from "vitest";

import { App } from "../app";
import css from "../style.css?raw";
import { authState, fill, healthy, press, stubApi } from "../test-helpers";
import { PAGES } from "./index";

const DAY = 86_400_000;
const MADE_AT = new Date(2026, 10, 1, 9, 0).getTime();
const TOKEN = `pno_${"a".repeat(43)}`;
const FACTOR = "Code from your authenticator or a recovery code";

type Grant = {
  id: number;
  name: string;
  kind: "token" | "oauth";
  scopes: string[];
  privacy: "standard" | "strict";
  audience: "lan" | "public";
  created_ms: number;
  last_used_ms: number | null;
  last_address: string | null;
  expires_ms: number;
};

function grant(overrides: Partial<Grant> = {}): Grant {
  return {
    id: 7,
    name: "Laptop agent",
    kind: "token",
    scopes: ["read"],
    privacy: "standard",
    audience: "lan",
    created_ms: MADE_AT,
    last_used_ms: null,
    last_address: null,
    expires_ms: MADE_AT + 90 * DAY,
    ...overrides,
  };
}

function listed(grants: Grant[], privacy = "standard") {
  return { body: { grants, privacy, expiries: [30, 90, 365] } };
}

afterEach(() => {
  vi.restoreAllMocks();
});

async function openPage(
  routes: Parameters<typeof stubApi>[0],
  via: "password" | "proxy" = "password",
) {
  const api = stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": authState({
      signed_in: true,
      csrf: "token-session",
      via,
    }),
    ...routes,
  });
  window.history.replaceState(null, "", "/settings/access");
  render(<App />);
  await screen.findByRole("heading", { level: 1, name: "Access" });
  const panel = await screen.findByRole("region", { name: "Tokens" });
  await vi.waitFor(() => {
    expect(within(panel).queryByText("Reading your tokens.")).toBeNull();
  });
  return api;
}

function tokens() {
  return screen.getByRole("region", { name: "Tokens" });
}

test("listed in PAGES with its sentence, after the account", () => {
  const titles = PAGES.map((page) => page.title);
  expect(titles.indexOf("Access")).toBe(
    titles.indexOf("Account and security") + 1,
  );
  expect(PAGES.find((page) => page.title === "Access")).toEqual({
    title: "Access",
    href: "/settings/access",
    sentence: "Tokens and connected assistants, and what each may do.",
  });
});

test("each token is listed with its scopes, level, last use and expiry, its name as text", async () => {
  await openPage({
    "GET /api/access": listed([
      grant(),
      grant({
        id: 8,
        name: "<b>Desktop</b>",
        scopes: ["act", "logs", "read"],
        privacy: "strict",
        last_used_ms: MADE_AT + DAY,
        last_address: "192.0.2.10",
      }),
    ]),
  });
  const rows = within(tokens()).getAllByRole("listitem");
  expect(rows).toHaveLength(2);
  expect(rows[0]).toHaveTextContent("Laptop agent");
  expect(rows[0]).toHaveTextContent("Reads summaries");
  expect(rows[0]).toHaveTextContent("Standard");
  expect(rows[0]).toHaveTextContent("Never used");
  expect(rows[0]).toHaveTextContent(/Expires 30 Jan/);
  expect(rows[1]).toHaveTextContent("<b>Desktop</b>");
  expect(rows[1]?.querySelector("b")).toBeNull();
  expect(rows[1]).toHaveTextContent("Reads summaries and logs, and acts");
  expect(rows[1]).toHaveTextContent("Strict");
  expect(rows[1]).toHaveTextContent(/Last used 2 Nov 09:00 from 192\.0\.2\.10/);
});

test("with no tokens the page says how to make one", async () => {
  await openPage({ "GET /api/access": listed([]) });
  expect(within(tokens()).getByText(/No tokens yet/)).toBeInTheDocument();
});

test("the form leaves logs and act unticked and offers the hub's privacy level", async () => {
  await openPage({ "GET /api/access": listed([], "strict") });
  press("Make a token");
  const read = screen.getByRole("checkbox", { name: /Read/ });
  expect(read).toBeChecked();
  expect(read).toBeDisabled();
  expect(screen.getByRole("checkbox", { name: /Logs/ })).not.toBeChecked();
  expect(screen.getByRole("checkbox", { name: /Act/ })).not.toBeChecked();
  expect(screen.getByLabelText("Privacy")).toHaveValue("strict");
  expect(screen.getByLabelText("Expires after")).toHaveValue("90");
});

test("a token is made with the password and shown once, in a read-only field", async () => {
  const api = await openPage({
    "GET /api/access": listed([]),
    "POST /api/access/tokens": {
      body: { grant: grant({ scopes: ["logs", "read"] }), token: TOKEN },
    },
  });
  const writeText = vi.fn(() => Promise.resolve());
  Object.defineProperty(navigator, "clipboard", {
    value: { writeText },
    configurable: true,
  });
  press("Make a token");
  fill("Name", "Laptop agent");
  fireEvent.click(screen.getByRole("checkbox", { name: /Logs/ }));
  fireEvent.change(screen.getByLabelText("Expires after"), {
    target: { value: "30" },
  });
  const password = screen.getByLabelText<HTMLInputElement>("Password");
  fireEvent.input(password, { target: { value: "the owner's password" } });
  press("Make token");
  const field = await screen.findByLabelText<HTMLInputElement>("New token");
  expect(api.to("POST /api/access/tokens")[0]?.body).toEqual({
    name: "Laptop agent",
    scopes: ["logs"],
    privacy: "standard",
    expires_days: 30,
    password: "the owner's password",
  });
  expect(password.value).toBe("");
  expect(field.readOnly).toBe(true);
  expect(field.value).toBe(TOKEN);
  // Held in the field alone, never as text the page renders.
  expect(screen.queryByText(TOKEN)).toBeNull();
  expect(screen.getByText(/shown only now/)).toBeInTheDocument();
  expect(within(tokens()).getAllByRole("listitem")).toHaveLength(1);
  press("Copy token");
  await vi.waitFor(() => {
    expect(writeText).toHaveBeenCalledWith(TOKEN);
  });
  press("Done");
  expect(field.value).toBe("");
  expect(screen.queryByLabelText("New token")).toBeNull();
});

test("a session the proxy opened makes a token with a code", async () => {
  const api = await openPage(
    {
      "GET /api/access": listed([]),
      "POST /api/access/tokens": { body: { grant: grant(), token: TOKEN } },
    },
    "proxy",
  );
  press("Make a token");
  fill("Name", "Laptop agent");
  expect(screen.queryByLabelText("Password")).toBeNull();
  fireEvent.input(screen.getByLabelText(FACTOR), {
    target: { value: "123456" },
  });
  press("Make token");
  await screen.findByLabelText("New token");
  expect(api.to("POST /api/access/tokens")[0]?.body).toMatchObject({
    code: "123456",
  });
});

test("a refusal is shown and no token field appears", async () => {
  await openPage({
    "GET /api/access": listed([]),
    "POST /api/access/tokens": {
      status: 403,
      body: { detail: "The current password is not right." },
    },
  });
  press("Make a token");
  fill("Name", "Laptop agent");
  fireEvent.input(screen.getByLabelText("Password"), {
    target: { value: "wrong" },
  });
  press("Make token");
  expect(
    await screen.findByText("The current password is not right."),
  ).toBeInTheDocument();
  expect(screen.queryByLabelText("New token")).toBeNull();
});

test("revoking a token asks first, and Cancel keeps it", async () => {
  const api = await openPage({
    "GET /api/access": listed([grant()]),
    "DELETE /api/access/7": { status: 204 },
  });
  press("Revoke Laptop agent");
  expect(screen.getByText(/refused from its next call/)).toBeInTheDocument();
  press("Cancel");
  expect(api.to("DELETE /api/access/7")).toHaveLength(0);
  press("Revoke Laptop agent");
  press("Revoke token");
  await vi.waitFor(() => {
    expect(within(tokens()).queryAllByRole("listitem")).toHaveLength(0);
  });
  expect(api.to("DELETE /api/access/7")).toHaveLength(1);
});

test("revoke all asks for the password and empties the list", async () => {
  const api = await openPage({
    "GET /api/access": listed([grant(), grant({ id: 8, name: "Desktop" })]),
    "POST /api/access/revoke-all": { body: { ended: 2 } },
  });
  press("Revoke all");
  const box = screen.getByRole("group", { name: "Revoke every token?" });
  fireEvent.input(within(box).getByLabelText("Password"), {
    target: { value: "the owner's password" },
  });
  press("Revoke every token");
  expect(await screen.findByText("2 tokens were revoked.")).toBeInTheDocument();
  expect(api.to("POST /api/access/revoke-all")[0]?.body).toEqual({
    password: "the owner's password",
  });
  expect(within(tokens()).queryAllByRole("listitem")).toHaveLength(0);
});

test("a token's activity lists its recent calls", async () => {
  await openPage({
    "GET /api/access": listed([grant()]),
    "GET /api/access/7/activity": {
      body: {
        calls: [
          {
            tool: "get",
            target: "issue:42",
            outcome: "refused",
            error_code: "scope",
            result_bytes: 120,
            at_ms: MADE_AT + 60_000,
          },
          {
            tool: "overview",
            target: null,
            outcome: "ok",
            error_code: null,
            result_bytes: 900,
            at_ms: MADE_AT,
          },
        ],
      },
    },
  });
  press("Activity of Laptop agent");
  const list = await screen.findByRole("list", {
    name: "Recent calls of Laptop agent",
  });
  const calls = within(list).getAllByRole("listitem");
  expect(calls).toHaveLength(2);
  expect(calls[0]).toHaveTextContent("get");
  expect(calls[0]).toHaveTextContent("issue:42");
  expect(calls[0]).toHaveTextContent("Refused: scope");
  expect(calls[1]).toHaveTextContent("overview");
  expect(calls[1]).toHaveTextContent("Answered");
});

test("a token with no calls says so", async () => {
  await openPage({
    "GET /api/access": listed([grant()]),
    "GET /api/access/7/activity": { body: { calls: [] } },
  });
  press("Activity of Laptop agent");
  expect(await screen.findByText("No calls yet.")).toBeInTheDocument();
});

test("its styles keep a phone's width and a touch screen's targets", () => {
  const plain = css.replace(/\s+/g, " ");
  const rule = (selector: string) =>
    [
      ...plain.matchAll(
        new RegExp(
          `(?:^|\\}) ${selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")} \\{([^}]*)\\}`,
          "g",
        ),
      ),
    ]
      .map((m) => m[1] ?? "")
      .join("");
  expect(rule(".token-once")).toContain("min-width: 0;");
  expect(rule(".activity li")).toContain("overflow-wrap: anywhere;");
  expect(rule(".activity li")).toContain("min-width: 0;");
  // Buttons, fields and boxes to tick are 44 px on a touch screen already.
  expect(rule(".check")).toContain("min-height: 44px;");
});
