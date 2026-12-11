import { fireEvent, render, screen, within } from "@testing-library/preact";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { App } from "../app";
import { keep } from "../kept";
import css from "../style.css?raw";
import {
  authState,
  fill,
  healthy,
  pinClock,
  press,
  stubApi,
} from "../test-helpers";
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
  client_id: string | null;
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
    client_id: null,
    ...overrides,
  };
}

type Ended = Grant & { ended: "revoked" | "expired"; ended_ms: number };

type Connector = {
  client_id: string;
  name: string;
  redirect_uris: string[];
  created_ms: number;
  last_used_ms: number | null;
};

const CLIENT_ID = `connector-${"0123456789abcdef".repeat(2)}`;
const CLAUDE_CALLBACK = "https://claude.ai/api/mcp/auth_callback";
const CLAUDE_COM_CALLBACK = "https://claude.com/api/mcp/auth_callback";

function connector(overrides: Partial<Connector> = {}): Connector {
  return {
    client_id: CLIENT_ID,
    name: "Claude",
    redirect_uris: [CLAUDE_CALLBACK],
    created_ms: MADE_AT,
    last_used_ms: null,
    ...overrides,
  };
}

function listed(
  grants: Grant[],
  privacy = "standard",
  ended: Ended[] = [],
  clients: Connector[] = [],
  registration = false,
  registered: Connector[] = [],
) {
  return {
    body: {
      grants,
      ended,
      clients,
      callbacks: { claude: [CLAUDE_CALLBACK, CLAUDE_COM_CALLBACK] },
      registration,
      registered,
      privacy,
      expiries: [30, 90, 365],
    },
  };
}

// Dates read with the year only outside the current one, so the clock is held.
beforeEach(() => {
  pinClock();
});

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
    group: "Access",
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

test("a grant made through OAuth shows its client id beside the name it chose", async () => {
  await openPage({
    "GET /api/access": listed([
      grant({
        kind: "oauth",
        name: "Claude Code",
        client_id: "https://claude.ai/oauth/claude-code-client-metadata",
        audience: "public",
      }),
    ]),
  });
  const [row] = within(tokens()).getAllByRole("listitem");
  expect(row).toHaveTextContent("Claude Code");
  expect(
    within(row as HTMLElement).getByText(
      "https://claude.ai/oauth/claude-code-client-metadata",
    ),
  ).toHaveClass("set-id");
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
  // Back on the button that started it, which was not there while the token was.
  await vi.waitFor(() => {
    expect(screen.getByRole("button", { name: "Make a token" })).toHaveFocus();
  });
});

test("each scope's box is described by what it allows", async () => {
  await openPage({ "GET /api/access": listed([]) });
  press("Make a token");
  expect(
    screen.getByRole("checkbox", { name: /Logs/ }),
  ).toHaveAccessibleDescription(/Recent log lines/);
  expect(
    screen.getByRole("checkbox", { name: /Act/ }),
  ).toHaveAccessibleDescription(
    /a pass asked for now and, with Logs, an assessment previewed at the model's cost and never saved, none of which can keep an alert from being sent\. A pass asked for never counts a check as clear/,
  );
});

test("revoking every token takes a token still shown away too", async () => {
  await openPage({
    "GET /api/access": [listed([]), listed([])],
    "POST /api/access/tokens": { body: { grant: grant(), token: TOKEN } },
    "POST /api/access/revoke-all": { body: { ended: 1 } },
  });
  press("Make a token");
  fill("Name", "Laptop agent");
  fireEvent.input(screen.getByLabelText("Password"), {
    target: { value: "the owner's password" },
  });
  press("Make token");
  const field = await screen.findByLabelText<HTMLInputElement>("New token");
  press("Revoke all");
  const box = screen.getByRole("group", { name: "Revoke every token?" });
  fireEvent.input(within(box).getByLabelText("Password"), {
    target: { value: "the owner's password" },
  });
  press("Revoke every token");
  expect(await screen.findByText("1 token was revoked.")).toBeInTheDocument();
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
    "GET /api/access": [listed([grant()]), listed([])],
    "DELETE /api/access/7": { status: 204 },
  });
  press("Revoke Laptop agent");
  expect(screen.getByText(/refused from its next call/)).toBeInTheDocument();
  expect(screen.getByText(/stays readable under Ended/)).toBeInTheDocument();
  press("Cancel");
  expect(api.to("DELETE /api/access/7")).toHaveLength(0);
  press("Revoke Laptop agent");
  press("Revoke token");
  const empty = await screen.findByText(/No tokens yet/);
  expect(api.to("DELETE /api/access/7")).toHaveLength(1);
  // The row that held the focus is gone; it goes to what stands in the list's place.
  await vi.waitFor(() => {
    expect(empty).toHaveFocus();
  });
});

test("ended tokens are listed apart, collapsed, with their activity only", async () => {
  await openPage({
    "GET /api/access": listed([grant()], "standard", [
      {
        ...grant({ id: 9, name: "Old laptop" }),
        ended: "revoked",
        ended_ms: MADE_AT + DAY,
      },
      {
        ...grant({ id: 10, name: "Spare" }),
        ended: "expired",
        ended_ms: MADE_AT + 2 * DAY,
      },
    ]),
    "GET /api/access/9/activity": { body: { calls: [] } },
  });
  const section = screen.getByText("Ended tokens (2)").closest("details");
  expect(section).not.toBeNull();
  expect(section?.open).toBe(false);
  const live = screen.getByRole("list", { name: "Your tokens" });
  expect(within(live).getAllByRole("listitem")).toHaveLength(1);
  const ended = within(section as HTMLElement).getAllByRole("listitem");
  expect(ended[0]).toHaveTextContent("Old laptop");
  expect(ended[0]).toHaveTextContent("Revoked 2 Nov");
  expect(ended[1]).toHaveTextContent("Expired 3 Nov");
  expect(
    within(section as HTMLElement).queryByRole("button", { name: /Revoke/ }),
  ).toBeNull();
  fireEvent.click(
    within(section as HTMLElement).getByRole("button", {
      name: "Activity of Old laptop",
    }),
  );
  expect(await screen.findByText("No calls yet.")).toBeInTheDocument();
});

test("revoke all asks for the password and empties the list", async () => {
  const api = await openPage({
    "GET /api/access": [
      listed([grant(), grant({ id: 8, name: "Desktop" })]),
      listed([]),
    ],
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

test("a sign-in's steps are told in words, a replay and a reuse as what ended it", async () => {
  const at = (n: number) => MADE_AT + n * 60_000;
  const step = (
    tool: string,
    outcome: string,
    code: string | null,
    n: number,
  ) => ({
    tool,
    target: tool === "oauth/token" ? "code" : null,
    outcome,
    error_code: code,
    result_bytes: null,
    at_ms: at(n),
  });
  await openPage({
    "GET /api/access": listed([
      grant({
        kind: "oauth",
        name: "Claude Code",
        client_id: "https://claude.ai/c",
      }),
    ]),
    "GET /api/access/7/activity": {
      body: {
        calls: [
          step("oauth/refresh", "refused", "reused", 4),
          step("oauth/token", "refused", "replayed", 3),
          step("revoke", "ok", null, 2),
          step("oauth/refresh", "ok", null, 1),
          step("oauth/token", "ok", null, 0),
        ],
      },
    },
  });
  press("Activity of Claude Code");
  const list = await screen.findByRole("list", {
    name: "Recent calls of Claude Code",
  });
  const calls = within(list).getAllByRole("listitem");
  expect(calls[0]).toHaveTextContent(
    "Refused: a refresh token was used again, so access ended",
  );
  expect(calls[1]).toHaveTextContent(
    "Refused: a sign-in code was used again, so access ended",
  );
  expect(calls[2]).toHaveTextContent("Access ended by the program");
  expect(calls[3]).toHaveTextContent("Access renewed");
  expect(calls[4]).toHaveTextContent("Signed in");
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

// Every block that opens with this media query, joined, each led by a brace
// so that its first rule is found as the rest are.
function withinMedia(text: string, media: string): string {
  const opening = `@media ${media} {`;
  const blocks: string[] = [];
  for (
    let start = text.indexOf(opening);
    start >= 0;
    start = text.indexOf(opening, start + 1)
  ) {
    const body = start + opening.length;
    let depth = 1;
    for (let i = body; i < text.length; i += 1) {
      if (text[i] === "{") depth += 1;
      if (text[i] === "}") depth -= 1;
      if (depth === 0) {
        blocks.push(`{${text.slice(body, i)}`);
        break;
      }
    }
  }
  return blocks.join(" ");
}

test("its styles keep a phone's width and a touch screen's targets", () => {
  const plain = css.replace(/\/\*[\s\S]*?\*\//g, "").replace(/\s+/g, " ");
  const rule = (selector: string, within = plain) =>
    [
      ...within.matchAll(
        new RegExp(
          `[{}] ${selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")} \\{([^}]*)\\}`,
          "g",
        ),
      ),
    ]
      .map((m) => m[1] ?? "")
      .join("");
  const coarse = withinMedia(plain, "(pointer: coarse)");
  expect(rule(".set-token")).toContain("min-width: 0;");
  // A long name in "Revoke … ?" wraps rather than widening the page.
  expect(rule(".set-confirm h3")).toContain("overflow-wrap: anywhere;");
  expect(rule(".set-activity li")).toContain("overflow-wrap: anywhere;");
  expect(rule(".set-activity li")).toContain("min-width: 0;");
  // A client ID or a callback, each one long word, wraps on a phone.
  expect(rule(".set-id")).toContain("overflow-wrap: anywhere;");
  // Buttons, boxes to tick and the fold of ended tokens are 44 px for a finger.
  expect(rule(".set-ended summary", coarse)).toContain("min-height: 44px;");
  expect(
    rule("label.set-check, .set .field label.set-check", coarse),
  ).toContain("min-height: 44px;");
});

function connectors() {
  return screen.getByRole("region", { name: "Connectors" });
}

test("connector clients are listed with their client ID and callback, as text", async () => {
  await openPage({
    "GET /api/access": listed(
      [],
      "standard",
      [],
      [
        connector(),
        connector({
          client_id: `connector-${"f".repeat(32)}`,
          name: "<i>Other</i>",
          redirect_uris: ["https://assistant.example.test/cb"],
          last_used_ms: MADE_AT + DAY,
        }),
      ],
    ),
  });
  const rows = within(connectors()).getAllByRole("listitem");
  expect(rows).toHaveLength(2);
  expect(rows[0]).toHaveTextContent("Claude");
  expect(rows[0]).toHaveTextContent(CLIENT_ID);
  expect(rows[0]).toHaveTextContent(CLAUDE_CALLBACK);
  expect(rows[0]).toHaveTextContent("Never used");
  expect(rows[1]).toHaveTextContent("<i>Other</i>");
  expect(rows[1]?.querySelector("i")).toBeNull();
  expect(rows[1]).toHaveTextContent("https://assistant.example.test/cb");
  expect(rows[1]).toHaveTextContent(/Last used 2 Nov 09:00/);
  const writeText = vi.fn(() => Promise.resolve());
  Object.defineProperty(navigator, "clipboard", {
    value: { writeText },
    configurable: true,
  });
  fireEvent.click(
    within(rows[0] as HTMLElement).getByRole("button", {
      name: "Copy client ID",
    }),
  );
  await vi.waitFor(() => {
    expect(writeText).toHaveBeenCalledWith(CLIENT_ID);
  });
});

test("with no connector clients the panel says what one is for", async () => {
  await openPage({ "GET /api/access": listed([]) });
  expect(
    within(connectors()).getByText(/No connector clients yet/),
  ).toBeInTheDocument();
  expect(within(connectors()).getByText(/claude\.ai/)).toBeInTheDocument();
});

test("a connector client for Claude is made with the password, its callback fixed", async () => {
  const page = listed([]);
  // Read from the hub, which keeps the list of Claude's callbacks.
  page.body.callbacks = { claude: ["https://one.example.test/cb"] };
  const api = await openPage({
    "GET /api/access": page,
    "POST /api/access/clients": { body: { client: connector() } },
  });
  press("Add a connector");
  expect(screen.queryByLabelText("Callback")).toBeNull();
  expect(screen.getByLabelText("Signs in from")).toHaveAccessibleDescription(
    "Panoptes sends the browser back only to https://one.example.test/cb.",
  );
  fill("Name", "Claude");
  const password =
    within(connectors()).getByLabelText<HTMLInputElement>("Password");
  fireEvent.input(password, { target: { value: "the owner's password" } });
  press("Add connector");
  const rows = await within(connectors()).findAllByRole("listitem");
  expect(api.to("POST /api/access/clients")[0]?.body).toEqual({
    name: "Claude",
    callback: "claude",
    password: "the owner's password",
  });
  expect(password.value).toBe("");
  expect(rows).toHaveLength(1);
  expect(rows[0]).toHaveTextContent(CLIENT_ID);
  expect(
    within(connectors()).getByText(/Copy its client ID into/),
  ).toBeInTheDocument();
});

test("another client's connector takes the callback it documents", async () => {
  const api = await openPage({
    "GET /api/access": listed([]),
    "POST /api/access/clients": {
      body: {
        client: connector({
          name: "Other",
          redirect_uris: ["https://assistant.example.test/cb"],
        }),
      },
    },
  });
  press("Add a connector");
  fill("Name", "Other");
  fireEvent.change(screen.getByLabelText("Signs in from"), {
    target: { value: "other" },
  });
  fill("Callback", "https://assistant.example.test/cb");
  fireEvent.input(within(connectors()).getByLabelText("Password"), {
    target: { value: "the owner's password" },
  });
  press("Add connector");
  await within(connectors()).findAllByRole("listitem");
  expect(api.to("POST /api/access/clients")[0]?.body).toEqual({
    name: "Other",
    callback: "other",
    redirect_uri: "https://assistant.example.test/cb",
    password: "the owner's password",
  });
});

test("a session the proxy opened adds a connector with a code", async () => {
  const api = await openPage(
    {
      "GET /api/access": listed([]),
      "POST /api/access/clients": { body: { client: connector() } },
    },
    "proxy",
  );
  press("Add a connector");
  fill("Name", "Claude");
  fireEvent.input(within(connectors()).getByLabelText(FACTOR), {
    target: { value: "123456" },
  });
  press("Add connector");
  await within(connectors()).findAllByRole("listitem");
  expect(api.to("POST /api/access/clients")[0]?.body).toMatchObject({
    code: "123456",
  });
});

test("removing a connector client asks first, and Cancel keeps it", async () => {
  const path = `DELETE /api/access/clients/${CLIENT_ID}`;
  const api = await openPage({
    "GET /api/access": [listed([], "standard", [], [connector()]), listed([])],
    [path]: { status: 204 },
  });
  press("Remove Claude");
  expect(
    within(connectors()).getByText(/refused from its next call/),
  ).toBeInTheDocument();
  press("Cancel");
  expect(api.to(path)).toHaveLength(0);
  press("Remove Claude");
  press("Remove connector");
  const empty = await within(connectors()).findByText(
    /No connector clients yet/,
  );
  expect(api.to(path)).toHaveLength(1);
  await vi.waitFor(() => {
    expect(empty).toHaveFocus();
  });
});

test("the hint names each of Claude's callbacks", async () => {
  await openPage({ "GET /api/access": listed([]) });
  press("Add a connector");
  expect(screen.getByLabelText("Signs in from")).toHaveAccessibleDescription(
    `Panoptes sends the browser back only to ${CLAUDE_CALLBACK} or ${CLAUDE_COM_CALLBACK}.`,
  );
});

const REGISTERED_ID = `registered-${"0123456789abcdef".repeat(2)}`;

function registration() {
  return screen.getByRole("region", { name: "Registration" });
}

test("registration is off until turned on, and the panel says what turning it on risks", async () => {
  await openPage({ "GET /api/access": listed([]) });
  expect(
    within(registration()).getByText("Registration is off."),
  ).toBeInTheDocument();
  expect(
    within(registration()).getByText(
      /any program that can reach either port where OAuth is offered/,
    ),
  ).toBeInTheDocument();
  expect(
    within(registration()).queryByRole("list", { name: "Registered clients" }),
  ).toBeNull();
  expect(
    within(registration()).getByRole("button", {
      name: "Turn registration on",
    }),
  ).toBeInTheDocument();
});

test("turning registration on asks for the password first", async () => {
  const api = await openPage({
    "GET /api/access": listed([]),
    "POST /api/access/registration": { body: { registration: true } },
  });
  press("Turn registration on");
  press("Cancel");
  expect(api.to("POST /api/access/registration")).toHaveLength(0);
  press("Turn registration on");
  const password =
    within(registration()).getByLabelText<HTMLInputElement>("Password");
  fireEvent.input(password, { target: { value: "the owner's password" } });
  press("Turn on");
  await within(registration()).findByText("Registration is on.");
  expect(api.to("POST /api/access/registration")[0]?.body).toEqual({
    on: true,
    password: "the owner's password",
  });
  expect(password.value).toBe("");
  expect(
    within(registration()).getByRole("button", {
      name: "Turn registration off",
    }),
  ).toHaveFocus();
});

test("turning registration off on a proxy session takes a code", async () => {
  const api = await openPage(
    {
      "GET /api/access": listed([], "standard", [], [], true),
      "POST /api/access/registration": { body: { registration: false } },
    },
    "proxy",
  );
  press("Turn registration off");
  expect(
    within(registration()).getByText(/ends nothing you allowed/),
  ).toBeInTheDocument();
  fireEvent.input(within(registration()).getByLabelText(FACTOR), {
    target: { value: "123456" },
  });
  press("Turn off");
  await within(registration()).findByText("Registration is off.");
  expect(api.to("POST /api/access/registration")[0]?.body).toEqual({
    on: false,
    code: "123456",
  });
});

test("a refused password leaves registration as it was and says why", async () => {
  await openPage({
    "GET /api/access": listed([]),
    "POST /api/access/registration": {
      status: 403,
      body: { detail: "That password is not right." },
    },
  });
  press("Turn registration on");
  fireEvent.input(within(registration()).getByLabelText("Password"), {
    target: { value: "wrong" },
  });
  press("Turn on");
  await within(registration()).findByText("That password is not right.");
  expect(
    within(registration()).getByText("Registration is off."),
  ).toBeInTheDocument();
});

test("registered clients are listed with the name they chose as text, and removed after asking", async () => {
  const path = `DELETE /api/access/clients/${REGISTERED_ID}`;
  const client = connector({
    client_id: REGISTERED_ID,
    name: "<b>Claude</b>",
    redirect_uris: ["http://127.0.0.1:8123/callback"],
  });
  const api = await openPage({
    "GET /api/access": [
      listed([], "standard", [], [], true, [client]),
      listed([], "standard", [], [], true, []),
    ],
    [path]: { status: 204 },
  });
  const list = within(registration()).getByRole("list", {
    name: "Registered clients",
  });
  const rows = within(list).getAllByRole("listitem");
  expect(rows).toHaveLength(1);
  expect(rows[0]).toHaveTextContent("<b>Claude</b>");
  expect(rows[0]?.querySelector("b")).toBeNull();
  expect(rows[0]).toHaveTextContent(/named itself/);
  expect(rows[0]).toHaveTextContent(REGISTERED_ID);
  expect(rows[0]).toHaveTextContent("http://127.0.0.1:8123/callback");
  expect(
    within(rows[0] as HTMLElement).queryByRole("button", {
      name: "Copy client ID",
    }),
  ).toBeNull();
  press("Remove <b>Claude</b>");
  press("Cancel");
  expect(api.to(path)).toHaveLength(0);
  press("Remove <b>Claude</b>");
  press("Remove client");
  const empty = await within(registration()).findByText(
    "No client has registered itself.",
  );
  expect(api.to(path)).toHaveLength(1);
  await vi.waitFor(() => {
    expect(empty).toHaveFocus();
  });
});

test("draws the tokens this session last read while it reads again", async () => {
  keep("/api/access", listed([grant()]).body);
  await openPage({ "GET /api/access": { hang: true } });
  const panel = screen.getByRole("region", { name: "Tokens" });
  expect(within(panel).queryByText("Reading your tokens.")).toBeNull();
});
