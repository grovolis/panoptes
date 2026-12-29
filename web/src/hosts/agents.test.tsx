import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/preact";
import { expect, test, vi } from "vitest";

import { App } from "../app";
import css from "../style.css?raw";
import {
  deletedClassesIn,
  fill,
  focusMoves,
  press,
  signedInRoutes,
  pickerSources,
  stubApi,
} from "../test-helpers";

const TOKEN = "test-agent-token-not-real";
const SNIPPET = `services:\n  panoptes-agent:\n    image: ghcr.io/grovolis/panoptes:edge\n    environment:\n      PANOPTES_AGENT_TOKEN: "${TOKEN}"\n`;
const FINGERPRINT = `SHA256:${Array.from({ length: 32 }, (_, i) =>
  i.toString(16).padStart(2, "0").toUpperCase(),
).join(":")}`;
const NEW_FINGERPRINT = `SHA256:${Array.from({ length: 32 }, () => "AB").join(":")}`;
const ADDRESS = "192.0.2.10";
const CERT_CHANGED =
  "The agent's certificate has changed. Check the fingerprint again on the Hosts page.";
const NOT_TOLD =
  "The agent did not answer. Stop its container on the host, or it keeps the old token.";

type Routes = Parameters<typeof stubApi>[0];

function docker() {
  return {
    id: 1,
    kind: "docker_local",
    name: "nas",
    network: null,
    enabled: true,
    url: null,
    token_set: null,
    state: "healthy",
    error: null,
    learning_until_ms: 0,
    host: null,
  };
}

function waiting(overrides: Record<string, unknown> = {}) {
  return {
    id: 5,
    kind: "docker_agent",
    name: "media-box",
    network: null,
    enabled: false,
    url: null,
    token_set: null,
    state: "off",
    error: null,
    learning_until_ms: 0,
    host: {
      state: "waiting",
      address: null,
      port: 7267,
      fingerprint: null,
      docker_api: null,
    },
    ...overrides,
  };
}

function paired(
  overrides: Record<string, unknown> = {},
  host: Record<string, unknown> = {},
) {
  return {
    ...waiting(),
    enabled: true,
    state: "healthy",
    host: {
      state: "paired",
      address: ADDRESS,
      port: 7267,
      fingerprint: FINGERPRINT,
      docker_api: null,
      ...host,
    },
    ...overrides,
  };
}

async function openPage(sources: Routes[string], extra: Routes = {}) {
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/sources": sources,
      ...extra,
    }),
  );
  window.history.replaceState(null, "", "/hosts");
  render(<App />);
  await screen.findAllByRole("button", { name: "Add a host" });
  return fetched;
}

function listOf(sources: unknown[]) {
  return { body: { sources } };
}

function row(name: string): HTMLElement {
  const found = [
    ...document.querySelectorAll<HTMLElement>(".hs-matrix [data-row]"),
  ].find((item) => item.querySelector(".hs-name")?.textContent === name);
  if (found === undefined) throw new Error(`no host for ${name}`);
  return found;
}

function pane(): HTMLElement {
  const found = document.querySelector<HTMLElement>("aside.pane");
  if (found === null) throw new Error("no pane");
  return found;
}

// The host chosen in the matrix, in the pane beside it.
// The host's pane once its parts have landed, which are drawn together.
async function manage(name: string): Promise<HTMLElement> {
  fireEvent.click(within(row(name)).getByRole("link", { name }));
  await waitFor(() => {
    expect(pane().querySelector(".together[hidden]")).toBeNull();
  });
  return pane();
}

// A list's term and what it says, as the pane's facts are set.
function said(host: HTMLElement, term: string): string | null {
  const found = [...host.querySelectorAll("dt")].find(
    (dt) => dt.textContent === term,
  );
  return found?.nextElementSibling?.textContent ?? null;
}

function openAddHost() {
  const [toggle] = screen.getAllByRole("button", { name: "Add a host" });
  if (toggle === undefined) throw new Error("no Add a host button");
  fireEvent.click(toggle);
}

function holdsToken(): boolean {
  return document.body.textContent.includes(TOKEN);
}

test("adds a host in two steps, in order, and pins the fingerprint it was shown", async () => {
  const fetched = await openPage(
    [listOf([docker()]), listOf([docker(), waiting()])],
    {
      "POST /api/sources/hosts": {
        status: 201,
        body: { id: 5, snippet: SNIPPET },
      },
      "POST /api/sources/hosts/5/fingerprint": {
        body: { fingerprint: FINGERPRINT },
      },
      "POST /api/sources/hosts/5/pin": { body: paired({ state: "not_read" }) },
    },
  );
  openAddHost();
  const form = screen.getByRole("form", { name: "Add host" });
  fill("Host name", "media-box");
  expect(within(form).getByLabelText("Port")).toHaveValue("7267");
  press("Add host");

  const snippet = await screen.findByLabelText("Compose snippet");
  expect(snippet.tagName).toBe("PRE");
  expect(snippet).toHaveTextContent(TOKEN);
  expect(fetched.to("POST /api/sources/hosts")[0]?.body).toEqual({
    name: "media-box",
    port: 7267,
  });
  // Saved as waiting for pairing, so it is listed while the form goes on.
  expect(
    await within(row("media-box")).findByText("Waiting for pairing"),
  ).toBeInTheDocument();

  press("Next");
  fill("Host address", ADDRESS);
  press("Read the fingerprint");
  expect(await screen.findByText(FINGERPRINT)).toBeInTheDocument();
  expect(fetched.to("POST /api/sources/hosts/5/fingerprint")[0]?.body).toEqual({
    address: ADDRESS,
  });
  expect(fetched.to("POST /api/sources/hosts/5/pin")).toHaveLength(0);

  expect(deletedClassesIn()).toEqual([]);
  const moves = focusMoves();
  press("It matches, add");
  const told = await screen.findByText("media-box is added.");
  // Once the form's pane is gone, and the new host's is in its place.
  expect(moves).toEqual([{ to: told, pane: "The chosen host" }]);
  expect(fetched.to("POST /api/sources/hosts/5/pin")[0]?.body).toEqual({
    fingerprint: FINGERPRINT,
  });
  const order = fetched.calls
    .map((c) => `${c.method} ${c.path}`)
    .filter((key) => key.includes("/hosts"));
  expect(order).toEqual([
    "POST /api/sources/hosts",
    "POST /api/sources/hosts/5/fingerprint",
    "POST /api/sources/hosts/5/pin",
  ]);
  // Added, so the form closes and the host is listed with where it is.
  expect(screen.queryByRole("form", { name: "Add host" })).toBeNull();
  // The host just added is the one shown.
  expect(window.location.pathname).toBe("/hosts/5");
  expect(row("media-box")).toHaveClass("hs-sel");
  expect(
    within(row("media-box")).getByText("Not read yet"),
  ).toBeInTheDocument();
  const added = pane();
  expect(added).toHaveAccessibleName("The chosen host");
  expect(said(added, "Address")).toBe(ADDRESS);
  expect(said(added, "Port")).toBe("7267");
  expect(
    within(row("media-box")).queryByText("Waiting for pairing"),
  ).toBeNull();
  expect(document.querySelector(".hs-found")).toBeNull();
});

test("the snippet leaves the page once the owner moves on", async () => {
  await openPage([listOf([docker()]), listOf([docker(), waiting()])], {
    "POST /api/sources/hosts": {
      status: 201,
      body: { id: 5, snippet: SNIPPET },
    },
  });
  openAddHost();
  fill("Host name", "media-box");
  press("Add host");
  await screen.findByLabelText("Compose snippet");
  expect(holdsToken()).toBe(true);
  press("Next");
  expect(screen.queryByLabelText("Compose snippet")).toBeNull();
  expect(holdsToken()).toBe(false);
  expect(screen.getByLabelText("Host address")).toBeInTheDocument();
});

test("cancelling at the snippet drops it and leaves the host waiting", async () => {
  await openPage([listOf([docker()]), listOf([docker(), waiting()])], {
    "POST /api/sources/hosts": {
      status: 201,
      body: { id: 5, snippet: SNIPPET },
    },
  });
  openAddHost();
  fill("Host name", "media-box");
  press("Add host");
  const form = screen.getByRole("form", { name: "Add host" });
  await within(form).findByLabelText("Compose snippet");
  fireEvent.click(within(form).getByRole("button", { name: "Cancel" }));
  expect(holdsToken()).toBe(false);
  expect(
    await screen.findByText(/media-box waits for pairing/),
  ).toBeInTheDocument();
  expect(
    within(row("media-box")).getByText("Waiting for pairing"),
  ).toBeVisible();
  expect(screen.queryByRole("form", { name: "Add host" })).toBeNull();
});

test("closing the pane at the snippet says that the host waits, as Cancel does", async () => {
  await openPage([listOf([docker()]), listOf([docker(), waiting()])], {
    "POST /api/sources/hosts": {
      status: 201,
      body: { id: 5, snippet: SNIPPET },
    },
  });
  openAddHost();
  fill("Host name", "media-box");
  press("Add host");
  await screen.findByLabelText("Compose snippet");
  const moves = focusMoves();
  fireEvent.keyDown(document.body, { key: "Escape" });
  expect(holdsToken()).toBe(false);
  const said = await screen.findByText(
    "media-box waits for pairing. Continue pairing from its pane when its agent runs.",
  );
  // The line takes the focus once the pane that covers it on a phone is gone.
  expect(moves).toEqual([{ to: said, pane: null }]);
  expect(said).toHaveFocus();
  expect(screen.queryByRole("form", { name: "Add host" })).toBeNull();
  // Before anything is saved, closing says nothing.
  openAddHost();
  fireEvent.click(within(pane()).getByRole("button", { name: /^Close/ }));
  expect(screen.queryByRole("form", { name: "Add host" })).toBeNull();
  expect(screen.getAllByText(/waits for pairing/)).toHaveLength(1);
});

test("Copy puts the snippet on the clipboard", async () => {
  await openPage([listOf([docker()]), listOf([docker(), waiting()])], {
    "POST /api/sources/hosts": {
      status: 201,
      body: { id: 5, snippet: SNIPPET },
    },
  });
  openAddHost();
  fill("Host name", "media-box");
  press("Add host");
  await screen.findByLabelText("Compose snippet");
  const write = vi.fn().mockResolvedValue(undefined);
  vi.stubGlobal("navigator", { clipboard: { writeText: write } });
  press("Copy the snippet");
  expect(write).toHaveBeenCalledWith(SNIPPET);
  expect(await screen.findByText("Copied")).toBeInTheDocument();
});

test("a refused name or port is shown under its field", async () => {
  const fetched = await openPage(listOf([docker()]), {
    "POST /api/sources/hosts": {
      status: 422,
      body: {
        detail: "Some fields were refused.",
        fields: { port: "Must be a whole number from 1 to 65535." },
      },
    },
  });
  openAddHost();
  fill("Host name", "media-box");
  fill("Port", "70000");
  press("Add host");
  expect(
    await screen.findByText("Must be a whole number from 1 to 65535."),
  ).toBeInTheDocument();
  expect(fetched.to("POST /api/sources/hosts")[0]?.body).toEqual({
    name: "media-box",
    port: 70000,
  });
  expect(screen.queryByLabelText("Compose snippet")).toBeNull();
});

test("the snippet box scrolls inside itself and never widens the page", async () => {
  await openPage([listOf([docker()]), listOf([docker(), waiting()])], {
    "POST /api/sources/hosts": {
      status: 201,
      body: { id: 5, snippet: SNIPPET + `# ${"x".repeat(400)}\n` },
    },
  });
  openAddHost();
  fill("Host name", "media-box");
  press("Add host");
  const snippet = await screen.findByLabelText("Compose snippet");
  expect(snippet).toHaveClass("hs-snippet");
  // Focusable, so that a keyboard can scroll it.
  expect(snippet).toHaveAttribute("tabindex", "0");
  const rule = /\n\.hs-snippet \{([^}]*)\}/.exec(css)?.[1] ?? "";
  expect(rule).toContain("overflow-x: auto;");
  expect(rule).toContain("max-width: 100%;");
  expect(rule).toContain("min-width: 0;");
  expect(rule).toContain("white-space: pre;");
});

test("a waiting host shows its snippet again, fetched afresh, and hides it", async () => {
  const fetched = await openPage(listOf([docker(), waiting()]), {
    "GET /api/sources/hosts/5/snippet": { body: { snippet: SNIPPET } },
  });
  const host = await manage("media-box");
  // Nothing is wrong with a host that waits, so it is quiet.
  const word = within(row("media-box")).getByText("Waiting for pairing");
  expect(word).toHaveClass("state", "s-quiet");
  expect(
    within(host).getByText(/Waiting for pairing, on port 7267\./),
  ).toBeInTheDocument();
  expect(
    within(host).getByText("Nothing is read until the host is paired."),
  ).toBeInTheDocument();
  expect(holdsToken()).toBe(false);
  fireEvent.click(
    within(host).getByRole("button", {
      name: "Show the snippet again for media-box",
    }),
  );
  expect(
    await within(host).findByLabelText("Compose snippet"),
  ).toHaveTextContent(TOKEN);
  fireEvent.click(
    within(host).getByRole("button", { name: "Hide the snippet" }),
  );
  expect(holdsToken()).toBe(false);
  fireEvent.click(
    within(host).getByRole("button", {
      name: "Show the snippet again for media-box",
    }),
  );
  await within(host).findByLabelText("Compose snippet");
  expect(fetched.to("GET /api/sources/hosts/5/snippet")).toHaveLength(2);
});

test("a snippet that answers after its row was closed is dropped", async () => {
  await openPage(listOf([docker(), waiting()]));
  const answered = globalThis.fetch;
  const late: ((response: Response) => void)[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn((input: string, init?: RequestInit) =>
      input === "/api/sources/hosts/5/snippet"
        ? new Promise<Response>((resolve) => late.push(resolve))
        : answered(input, init),
    ),
  );
  function answer(which: number) {
    late[which]?.(
      new Response(JSON.stringify({ snippet: SNIPPET }), {
        headers: { "Content-Type": "application/json" },
      }),
    );
  }
  const host = await manage("media-box");
  const show = () =>
    within(host).getByRole("button", {
      name: "Show the snippet again for media-box",
    });

  // Opened and closed again before the first answer, then opened once more.
  fireEvent.click(show());
  fireEvent.click(show());
  fireEvent.click(show());
  await waitFor(() => {
    expect(late).toHaveLength(2);
  });
  answer(0);
  await new Promise((settle) => setTimeout(settle, 0));
  expect(holdsToken()).toBe(false);
  answer(1);
  expect(
    await within(host).findByLabelText("Compose snippet"),
  ).toHaveTextContent(TOKEN);

  // Another action taken before the answer: it never shows, then or later.
  fireEvent.click(
    within(host).getByRole("button", { name: "Hide the snippet" }),
  );
  fireEvent.click(show());
  fireEvent.click(
    within(host).getByRole("button", { name: "Continue pairing media-box" }),
  );
  answer(2);
  await new Promise((settle) => setTimeout(settle, 0));
  expect(holdsToken()).toBe(false);
  fireEvent.click(show());
  await waitFor(() => {
    expect(late).toHaveLength(4);
  });
  await new Promise((settle) => setTimeout(settle, 0));
  expect(holdsToken()).toBe(false);
  answer(3);
  await within(host).findByLabelText("Compose snippet");
});

test("a waiting host is paired with Continue", async () => {
  const fetched = await openPage(listOf([docker(), waiting()]), {
    "POST /api/sources/hosts/5/fingerprint": {
      body: { fingerprint: FINGERPRINT },
    },
    "POST /api/sources/hosts/5/pin": { body: paired() },
  });
  const host = await manage("media-box");
  fireEvent.click(
    within(host).getByRole("button", { name: "Continue pairing media-box" }),
  );
  fill("Host address", ADDRESS);
  fireEvent.click(
    within(host).getByRole("button", { name: "Read the fingerprint" }),
  );
  expect(await within(host).findByText(FINGERPRINT)).toBeInTheDocument();
  fireEvent.click(
    within(host).getByRole("button", { name: "It matches, add" }),
  );
  expect(
    await within(row("media-box")).findByText("Quiet"),
  ).toBeInTheDocument();
  expect(fetched.to("POST /api/sources/hosts/5/pin")[0]?.body).toEqual({
    fingerprint: FINGERPRINT,
  });
});

test("an agent that cannot be read, or a pin that is refused, shows the hub's sentence", async () => {
  const unreachable =
    "The agent on this host does not answer; check that its container is running and that its port is reachable from the hub.";
  const notHeld =
    "This is not the fingerprint the hub read for this host in the last 10 minutes. Check the fingerprint again.";
  const fetched = await openPage(listOf([docker(), waiting()]), {
    "POST /api/sources/hosts/5/fingerprint": [
      { status: 422, body: { detail: unreachable } },
      { body: { fingerprint: FINGERPRINT } },
    ],
    "POST /api/sources/hosts/5/pin": { status: 409, body: { detail: notHeld } },
  });
  const host = await manage("media-box");
  fireEvent.click(
    within(host).getByRole("button", { name: "Continue pairing media-box" }),
  );
  fill("Host address", ADDRESS);
  fireEvent.click(
    within(host).getByRole("button", { name: "Read the fingerprint" }),
  );
  expect(await within(host).findByText(unreachable)).toBeInTheDocument();
  fireEvent.click(
    within(host).getByRole("button", { name: "Read the fingerprint" }),
  );
  await within(host).findByText(FINGERPRINT);
  fireEvent.click(
    within(host).getByRole("button", { name: "It matches, add" }),
  );
  expect(await within(host).findByText(notHeld)).toBeInTheDocument();
  expect(
    within(row("media-box")).getByText("Waiting for pairing"),
  ).toBeVisible();
  expect(fetched.to("POST /api/sources/hosts/5/fingerprint")).toHaveLength(2);
});

test("a waiting host is removed after asking", async () => {
  const fetched = await openPage(listOf([docker(), waiting()]), {
    "DELETE /api/sources/5": { status: 204 },
  });
  const host = await manage("media-box");
  fireEvent.click(
    within(host).getByRole("button", { name: "Remove media-box" }),
  );
  expect(within(host).getByText(/Its token is deleted/)).toBeInTheDocument();
  press("Remove the host");
  expect(await screen.findByText("media-box is removed.")).toBeInTheDocument();
  expect(fetched.to("DELETE /api/sources/5")).toHaveLength(1);
  expect(screen.queryByText("Waiting for pairing")).toBeNull();
});

test("a paired host shows where it is and who it is, and never offers its snippet", async () => {
  await openPage(listOf([docker(), paired({}, { docker_api: "1.47" })]));
  const host = await manage("media-box");
  expect(
    within(host).getByText("Docker, through an agent."),
  ).toBeInTheDocument();
  expect(within(row("media-box")).getByText("Quiet")).toBeInTheDocument();
  expect(said(host, "Address")).toBe(ADDRESS);
  expect(said(host, "Port")).toBe("7267");
  expect(said(host, "Fingerprint")).toBe(FINGERPRINT);
  expect(said(host, "Docker API")).toBe("1.47");
  expect(
    within(host).getByText("The agent can only relay logs and health."),
  ).toBeInTheDocument();
  // Besides the pane's own Close.
  const names = within(host)
    .getAllByRole("button")
    .map((b) => b.getAttribute("aria-label"))
    .filter((label) => label !== null && label !== "Close");
  expect(names).toEqual([
    "Move media-box to another network",
    "Stop watching media-box",
    "Check the fingerprint again for media-box",
    "Revoke media-box",
  ]);
});

test("Docker's API version is left out when the hub does not know it", async () => {
  await openPage(listOf([docker(), paired()]));
  const host = await manage("media-box");
  expect(said(host, "Docker API")).toBeNull();
  expect(said(host, "Address")).toBe(ADDRESS);
});

test("a changed certificate makes the re-check prominent, and the new fingerprint is pinned", async () => {
  const fetched = await openPage(
    listOf([docker(), paired({ state: "unreachable", error: CERT_CHANGED })]),
    {
      "POST /api/sources/hosts/5/fingerprint": {
        body: { fingerprint: NEW_FINGERPRINT },
      },
      "POST /api/sources/hosts/5/pin": {
        body: paired({}, { fingerprint: NEW_FINGERPRINT }),
      },
    },
  );
  const host = await manage("media-box");
  expect(within(host).getByText(CERT_CHANGED)).toBeInTheDocument();
  const again = within(host).getByRole("button", {
    name: "Check the fingerprint again for media-box",
  });
  expect(again).toHaveClass("primary");
  fireEvent.click(again);
  expect(within(host).getByLabelText("Host address")).toHaveValue(ADDRESS);
  fireEvent.click(
    within(host).getByRole("button", { name: "Read the fingerprint" }),
  );
  expect(await within(host).findByText(NEW_FINGERPRINT)).toBeInTheDocument();
  fireEvent.click(
    within(host).getByRole("button", { name: "It matches, pin it" }),
  );
  await waitFor(() => {
    expect(within(host).queryByText(CERT_CHANGED)).toBeNull();
  });
  expect(said(host, "Fingerprint")).toBe(NEW_FINGERPRINT);
  expect(fetched.to("POST /api/sources/hosts/5/fingerprint")[0]?.body).toEqual({
    address: ADDRESS,
  });
  expect(fetched.to("POST /api/sources/hosts/5/pin")[0]?.body).toEqual({
    fingerprint: NEW_FINGERPRINT,
  });
});

test("moving a paired host to another address asks for the password and a code", async () => {
  const fetched = await openPage(listOf([docker(), paired()]), {
    "POST /api/sources/hosts/5/fingerprint": {
      body: { fingerprint: NEW_FINGERPRINT },
    },
    "POST /api/sources/hosts/5/pin": {
      body: paired({}, { fingerprint: NEW_FINGERPRINT }),
    },
  });
  const host = await manage("media-box");
  fireEvent.click(
    within(host).getByRole("button", {
      name: "Check the fingerprint again for media-box",
    }),
  );
  fill("Host address", "192.0.2.20");
  fireEvent.click(
    within(host).getByRole("button", { name: "Read the fingerprint" }),
  );
  expect(await within(host).findByText(NEW_FINGERPRINT)).toBeInTheDocument();
  expect(
    within(host).getByText(
      `This host is paired at ${ADDRESS}. Moving it sends its token to the agent at 192.0.2.20, so confirm that it is you.`,
    ),
  ).toBeInTheDocument();
  fireEvent.input(await within(host).findByLabelText("Password"), {
    target: { value: "not-a-real-password" },
  });
  fireEvent.input(
    within(host).getByLabelText(
      "Code from your authenticator or a recovery code",
    ),
    { target: { value: "123456" } },
  );
  fireEvent.click(
    within(host).getByRole("button", { name: "It matches, pin it" }),
  );
  await waitFor(() => {
    expect(fetched.to("POST /api/sources/hosts/5/pin")).toHaveLength(1);
  });
  expect(fetched.to("POST /api/sources/hosts/5/pin")[0]?.body).toEqual({
    fingerprint: NEW_FINGERPRINT,
    password: "not-a-real-password",
    code: "123456",
  });
  expect(document.body.innerHTML).not.toContain("not-a-real-password");
});

test("the re-check is offered quietly while the certificate is the pinned one", async () => {
  await openPage(listOf([docker(), paired()]));
  expect(
    within(await manage("media-box")).getByRole("button", {
      name: "Check the fingerprint again for media-box",
    }),
  ).not.toHaveClass("primary");
});

test("revoking warns that the streams and issues go, and is never a plain removal", async () => {
  const fetched = await openPage(listOf([docker(), paired()]), {
    "POST /api/sources/hosts/5/revoke": { body: { agent_told: true } },
  });
  const host = await manage("media-box");
  fireEvent.click(
    within(host).getByRole("button", { name: "Revoke media-box" }),
  );
  expect(
    within(host).getByText(/its streams and every issue found in them/i),
  ).toBeInTheDocument();
  const moves = focusMoves();
  press("Revoke the host");
  const said = await screen.findByText("media-box is revoked.");
  // The line takes the focus once the pane that covers it on a phone is gone.
  expect(moves).toEqual([{ to: said, pane: null }]);
  expect(screen.queryByText(NOT_TOLD)).toBeNull();
  expect(fetched.to("POST /api/sources/hosts/5/revoke")).toHaveLength(1);
  expect(fetched.to("DELETE /api/sources/5")).toHaveLength(0);
  expect(() => row("media-box")).toThrow();
  expect(window.location.pathname).toBe("/hosts");
});

test("a revoke the agent did not hear tells the owner to stop its container", async () => {
  await openPage(listOf([docker(), paired()]), {
    "POST /api/sources/hosts/5/revoke": { body: { agent_told: false } },
  });
  fireEvent.click(
    within(await manage("media-box")).getByRole("button", {
      name: "Revoke media-box",
    }),
  );
  press("Revoke the host");
  expect(await screen.findByText(/media-box is revoked\./)).toHaveTextContent(
    `media-box is revoked. ${NOT_TOLD}`,
  );
});

test("a refused revoke keeps the host and shows why", async () => {
  await openPage(listOf([docker(), paired()]), {
    "POST /api/sources/hosts/5/revoke": {
      status: 404,
      body: { detail: "No such host." },
    },
  });
  fireEvent.click(
    within(await manage("media-box")).getByRole("button", {
      name: "Revoke media-box",
    }),
  );
  press("Revoke the host");
  expect(await screen.findByText("No such host.")).toBeInTheDocument();
  expect(row("media-box")).toBeInTheDocument();
});

test("a host's name and the hub's sentences are rendered as text", async () => {
  const hostile = '<img src=x onerror="alert(1)">';
  await openPage(listOf([docker(), paired({ name: hostile, error: hostile })]));
  await manage(hostile);
  expect(screen.getAllByText(hostile).length).toBeGreaterThan(0);
  expect(document.querySelector("img")).toBeNull();
});

test("the logs list names an agent's host by its own name", async () => {
  stubApi(
    signedInRoutes({
      "GET /api/sources/streams": pickerSources([
        {
          id: 5,
          name: "media-box",
          kind: "docker_agent",
          enabled: true,
          state: "healthy",
          error: null,
          events_per_hour: 0,
          last_read_ms: null,
          open_issues: 0,
          learning_until_ms: 0,
          streams: [
            {
              id: 51,
              name: "web",
              key: "web",
              state: "reading",
              events_per_hour: 0,
              last_event_ms: null,
              open_issues: 0,
              no_logs: null,
            },
          ],
        },
      ]),
    }),
  );
  window.history.replaceState(null, "", "/logs");
  render(<App />);
  const services = await screen.findByRole("list", { name: "media-box" });
  expect(services).toHaveTextContent(/^web/);
});

test("add host with a network", async () => {
  const fetched = await openPage(
    [
      listOf([{ ...docker(), network: "Office" }]),
      listOf([{ ...docker(), network: "Office" }, waiting()]),
    ],
    {
      "POST /api/sources/hosts": {
        status: 201,
        body: { id: 5, snippet: SNIPPET },
      },
    },
  );
  openAddHost();
  const form = screen.getByRole("form", { name: "Add host" });
  fill("Host name", "media-box");
  const network = within(form).getByLabelText("Network");
  const offered = document.getElementById(network.getAttribute("list") ?? "");
  expect(
    [...(offered?.querySelectorAll("option") ?? [])].map((o) => o.value),
  ).toEqual(["Office"]);
  fill("Network", " Warehouse ");
  press("Add host");
  await screen.findByLabelText("Compose snippet");
  expect(fetched.to("POST /api/sources/hosts")[0]?.body).toEqual({
    name: "media-box",
    port: 7267,
    network: "Warehouse",
  });
});

test("choosing another host drops the snippet and the pairing", async () => {
  await openPage(listOf([docker(), waiting()]), {
    "GET /api/sources/hosts/5/snippet": { body: { snippet: SNIPPET } },
  });
  const host = await manage("media-box");
  const toggle = within(host).getByRole("button", {
    name: "Continue pairing media-box",
  });
  expect(toggle).toHaveClass("primary");
  expect(toggle).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(toggle);
  expect(within(host).getByLabelText("Host address")).toBeInTheDocument();
  fireEvent.click(
    within(host).getByRole("button", {
      name: "Show the snippet again for media-box",
    }),
  );
  await within(host).findByLabelText("Compose snippet");
  expect(holdsToken()).toBe(true);
  await manage("nas");
  expect(holdsToken()).toBe(false);
  const again = await manage("media-box");
  expect(within(again).queryByLabelText("Host address")).toBeNull();
  expect(
    within(again).getByRole("button", { name: "Continue pairing media-box" }),
  ).toHaveAttribute("aria-expanded", "false");
});
