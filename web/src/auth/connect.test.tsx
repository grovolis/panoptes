import { fireEvent, render, screen } from "@testing-library/preact";
import { afterEach, expect, test, vi } from "vitest";

import { App } from "../app";
import css from "../style.css?raw";
import {
  authState,
  deletedClassesIn,
  fill,
  healthy,
  press,
  stubApi,
} from "../test-helpers";
import { away } from "./connect";

const CLIENT_ID = "https://claude.ai/oauth/claude-code-client-metadata";
const CALLBACK = "http://127.0.0.1:3118/callback";
const BACK = `${CALLBACK}?code=pnc_${"a".repeat(43)}&state=s&iss=https%3A%2F%2Fpanoptes.example.test`;
const FACTOR = "Code from your authenticator or a recovery code";

function asked(overrides: Record<string, unknown> = {}) {
  return {
    body: {
      id: "request-one",
      client: { name: "Claude Code", client_id: CLIENT_ID, kind: "document" },
      redirect_uri: CALLBACK,
      resource: "https://panoptes.example.test/mcp",
      scopes: ["act", "logs", "read"],
      privacy: "strict",
      expires_ms: 1_800_000_600_000,
      ...overrides,
    },
  };
}

afterEach(() => {
  vi.restoreAllMocks();
});

async function openPage(
  routes: Parameters<typeof stubApi>[0],
  via: "password" | "proxy" = "password",
) {
  const api = stubApi({
    "GET /api/health": { status: 404, body: { detail: "Not Found" } },
    "GET /api/auth/state": authState({
      signed_in: true,
      csrf: "token-session",
      via,
    }),
    ...routes,
  });
  window.history.replaceState(null, "", "/connect");
  render(<App />);
  await screen.findByRole("heading", {
    level: 1,
    name: "Connect an assistant",
  });
  return api;
}

test("the client's name is shown as its own words, beside its id, kind and callback", async () => {
  const api = await openPage({
    "GET /api/oauth/consent": asked({
      client: {
        name: "<b>Claude Code</b>",
        client_id: CLIENT_ID,
        kind: "document",
      },
    }),
  });
  const lead = await screen.findByText(/asks to reach this hub/);
  expect(lead).toHaveTextContent("<b>Claude Code</b>");
  expect(lead.querySelector("b")).toBeNull();
  expect(lead).toHaveTextContent("chose that name itself");
  // Each is one long word, set in the mono face and let wrap.
  expect(screen.getByText(CLIENT_ID)).toHaveClass("gate-word");
  expect(screen.getByText(CALLBACK)).toHaveClass("gate-word");
  expect(deletedClassesIn()).toEqual([]);
  expect(screen.getByText(/published details/)).toBeInTheDocument();
  // Only the page's own reads: no sidebar, no dashboard.
  expect(api.to("GET /api/attention")).toHaveLength(0);
});

test("logs and act start unticked, and only what was asked for is offered", async () => {
  await openPage({ "GET /api/oauth/consent": asked() });
  await screen.findByText(/asks to reach this hub/);
  const read = screen.getByRole("checkbox", { name: /Read/ });
  expect(read).toBeChecked();
  expect(read).toBeDisabled();
  expect(screen.getByRole("checkbox", { name: /Logs/ })).not.toBeChecked();
  expect(screen.getByRole("checkbox", { name: /Act/ })).not.toBeChecked();
  expect(screen.getByLabelText("Privacy")).toHaveValue("strict");
});

test("what Act allows names the page where a proposal is decided", async () => {
  await openPage({ "GET /api/oauth/consent": asked() });
  await screen.findByText(/asks to reach this hub/);
  expect(
    screen.getByRole("checkbox", { name: /Act/ }),
  ).toHaveAccessibleDescription(
    "Notes and acknowledgements in an issue's history, a pass asked for now, proposals you decide in Tuning and, with Logs, an assessment previewed at the model's cost. None of these can keep an alert from being sent.",
  );
});

const IOS = "https://grovolis.github.io/panoptes/clients/ios.json";

function askedByTheApp() {
  return asked({
    client: { name: "Panoptes for iOS", client_id: IOS, kind: "document" },
    redirect_uri: "io.github.grovolis.panoptes:/oauth",
    scopes: ["act", "logs", "owner", "read"],
  });
}

test("the owner's own app is offered Owner, unticked, with a warning, and no privacy level once ticked", async () => {
  await openPage({ "GET /api/oauth/consent": askedByTheApp() });
  await screen.findByText(/asks to reach this hub/);
  expect(screen.getByRole("note")).toHaveTextContent(
    "Tick Owner only if you started this sign-in from the Panoptes app on your phone, just now. Another program could call itself the Panoptes app.",
  );
  const owner = screen.getByRole("checkbox", { name: /Owner/ });
  expect(owner).not.toBeChecked();
  expect(owner).toHaveAccessibleDescription(
    "What you do in the web app: settle, mute and ignore issues, and decide what Tuning holds. Not settings, sources, notification channels or sign-in. The hub gives this only to the Panoptes app.",
  );
  expect(screen.getByLabelText("Privacy")).toBeInTheDocument();
  fireEvent.click(owner);
  // Strict keeps names from assistants; the owner's own app shows what the web app shows.
  expect(screen.queryByLabelText("Privacy")).toBeNull();
});

test("Allow sends Owner with what else was ticked", async () => {
  vi.spyOn(away, "go").mockImplementation(() => undefined);
  const api = await openPage({
    "GET /api/oauth/consent": askedByTheApp(),
    "POST /api/oauth/consent": { body: { redirect: BACK } },
  });
  await screen.findByText(/asks to reach this hub/);
  for (const name of [/Logs/, /Act/, /Owner/]) {
    fireEvent.click(screen.getByRole("checkbox", { name }));
  }
  fill("Password", "a synthetic passphrase for tests");
  press("Allow");
  await vi.waitFor(() => {
    expect(api.to("POST /api/oauth/consent")).toHaveLength(1);
  });
  const [sent] = api.to("POST /api/oauth/consent");
  expect(sent?.body).toMatchObject({ scopes: ["logs", "act", "owner"] });
});

test("a request for reading alone offers nothing more", async () => {
  await openPage({ "GET /api/oauth/consent": asked({ scopes: ["read"] }) });
  await screen.findByText(/asks to reach this hub/);
  expect(screen.queryByRole("checkbox", { name: /Logs/ })).toBeNull();
  expect(screen.queryByRole("checkbox", { name: /Act/ })).toBeNull();
  expect(screen.queryByRole("checkbox", { name: /Owner/ })).toBeNull();
});

test("Allow sends what was ticked with the password, then goes back to the client", async () => {
  const go = vi.spyOn(away, "go").mockImplementation(() => undefined);
  const api = await openPage({
    "GET /api/oauth/consent": asked(),
    "POST /api/oauth/consent": { body: { redirect: BACK } },
  });
  await screen.findByText(/asks to reach this hub/);
  fireEvent.click(screen.getByRole("checkbox", { name: /Logs/ }));
  fireEvent.change(screen.getByLabelText("Privacy"), {
    target: { value: "standard" },
  });
  fill("Password", "a synthetic passphrase for tests");
  press("Allow");
  await vi.waitFor(() => {
    expect(go).toHaveBeenCalledWith(BACK);
  });
  const [sent] = api.to("POST /api/oauth/consent");
  expect(sent?.body).toEqual({
    id: "request-one",
    allow: true,
    scopes: ["logs"],
    privacy: "standard",
    password: "a synthetic passphrase for tests",
  });
  expect(sent?.headers.get("X-CSRF-Token")).toBe("token-session");
  expect(screen.getByLabelText("Password")).toHaveValue("");
});

test("Deny needs no password and goes back with the refusal", async () => {
  const go = vi.spyOn(away, "go").mockImplementation(() => undefined);
  const refused = `${CALLBACK}?error=access_denied&iss=x`;
  const api = await openPage({
    "GET /api/oauth/consent": asked(),
    "POST /api/oauth/consent": { body: { redirect: refused } },
  });
  await screen.findByText(/asks to reach this hub/);
  press("Deny");
  await vi.waitFor(() => {
    expect(go).toHaveBeenCalledWith(refused);
  });
  expect(api.to("POST /api/oauth/consent")[0]?.body).toEqual({
    id: "request-one",
    allow: false,
  });
});

test("a refused password is said, and the request stays to answer again", async () => {
  const go = vi.spyOn(away, "go").mockImplementation(() => undefined);
  await openPage({
    "GET /api/oauth/consent": asked(),
    "POST /api/oauth/consent": {
      status: 403,
      body: { detail: "The password is not right." },
    },
  });
  await screen.findByText(/asks to reach this hub/);
  fill("Password", "a wrong password, long enough");
  press("Allow");
  expect(await screen.findByText("The password is not right.")).toBeVisible();
  expect(go).not.toHaveBeenCalled();
  expect(screen.getByRole("button", { name: "Allow" })).toBeEnabled();
});

test("on a session the proxy opened, a code stands in for the password", async () => {
  await openPage({ "GET /api/oauth/consent": asked() }, "proxy");
  await screen.findByText(/asks to reach this hub/);
  expect(screen.getByLabelText(FACTOR)).toBeInTheDocument();
  expect(screen.queryByLabelText("Password")).toBeNull();
});

test("with no request waiting, the page says to start again from the assistant", async () => {
  await openPage({
    "GET /api/oauth/consent": { status: 404, body: { detail: "No request." } },
  });
  expect(
    await screen.findByText(/Start again from the assistant/),
  ).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Allow" })).toBeNull();
});

test("signed out, the page asks the owner to sign in first", async () => {
  stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": authState({ signed_in: false }),
  });
  window.history.replaceState(null, "", "/connect");
  render(<App />);
  expect(
    await screen.findByRole("heading", { level: 1, name: "Sign in" }),
  ).toBeInTheDocument();
});

test("the facts fall into one column on a phone", () => {
  expect(css).toMatch(
    /@media \(max-width: 479px\) \{\s*\.gate-facts \{\s*grid-template-columns: minmax\(0, 1fr\);/,
  );
});

test("the page stands alone in the wide column, with the mark's disc in ink", async () => {
  await openPage({ "GET /api/oauth/consent": asked() });
  const main = screen.getByRole("main");
  expect(main).toHaveClass("gate");
  expect(main.firstElementChild).toHaveClass("gate-col", "wide");
  expect(main.querySelector("svg.gate-mark")).not.toHaveClass("needs");
  expect(screen.queryByRole("navigation")).toBeNull();
  expect(screen.queryByRole("banner")).toBeNull();
});

test("says that the request is being read until it is", async () => {
  stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": authState({ signed_in: true, via: "password" }),
    "GET /api/oauth/consent": { hang: true },
  });
  window.history.replaceState(null, "", "/connect");
  render(<App />);
  expect(await screen.findByText("Reading the request.")).toHaveAttribute(
    "role",
    "status",
  );
});

test("an answer to a request replaced meanwhile is refused, and the page says to reload", async () => {
  const go = vi.spyOn(away, "go").mockImplementation(() => undefined);
  await openPage({
    "GET /api/oauth/consent": asked(),
    "POST /api/oauth/consent": {
      status: 409,
      body: { detail: "Another request to connect has reached this browser." },
    },
  });
  await screen.findByText(/asks to reach this hub/);
  press("Deny");
  expect(
    await screen.findByText(
      "Another request to connect has reached this browser.",
    ),
  ).toBeVisible();
  expect(go).not.toHaveBeenCalled();
});

const WARNING =
  "Anyone who can reach this hub could have registered this. Allow it only if you started this sign-in yourself, just now.";

test("a client that registered itself comes with a warning, and no other kind does", async () => {
  await openPage({
    "GET /api/oauth/consent": asked({
      client: {
        name: "Claude",
        client_id: `registered-${"0".repeat(32)}`,
        kind: "registered",
      },
    }),
  });
  expect(screen.getByRole("note")).toHaveTextContent(WARNING);
});

test("a client known by its document or made as a connector has no such warning", async () => {
  await openPage({ "GET /api/oauth/consent": asked() });
  expect(screen.queryByText(WARNING)).toBeNull();
});
