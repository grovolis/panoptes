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
  fill,
  press,
  signedInRoutes,
  streamsDashboard,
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
  "The agent's certificate has changed. Check the fingerprint again on Settings → Sources.";
const NOT_TOLD =
  "The agent did not answer. Stop its container on the host, or it keeps the old token.";

type Routes = Parameters<typeof stubApi>[0];

function docker() {
  return {
    id: 1,
    kind: "docker_local",
    name: "nas",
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
  window.history.replaceState(null, "", "/settings/sources");
  render(<App />);
  await screen.findByRole("heading", { level: 2, name: "Docker hosts" });
  return fetched;
}

function listOf(sources: unknown[]) {
  return { body: { sources } };
}

function row(name: string): HTMLElement {
  const list = screen.getByRole("list", { name: "Sources" });
  const found = within(list)
    .getAllByRole("listitem")
    .find((item) => within(item).queryAllByText(name).length > 0);
  if (found === undefined) throw new Error(`no source row for ${name}`);
  return found;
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

  press("It matches, add");
  expect(await screen.findByText("media-box is added.")).toBeInTheDocument();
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
  const added = row("media-box");
  expect(within(added).getByText("Not read yet")).toBeInTheDocument();
  expect(within(added).getByText(`${ADDRESS}:7267`)).toBeInTheDocument();
  expect(within(added).queryByText("Waiting for pairing")).toBeNull();
  expect(screen.queryByText(FINGERPRINT, { selector: ".pair *" })).toBeNull();
  expect(screen.getByLabelText("Host name")).toHaveValue("");
});

test("the snippet leaves the page once the owner moves on", async () => {
  await openPage([listOf([docker()]), listOf([docker(), waiting()])], {
    "POST /api/sources/hosts": {
      status: 201,
      body: { id: 5, snippet: SNIPPET },
    },
  });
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
  expect(screen.getByLabelText("Host name")).toHaveValue("");
});

test("Copy puts the snippet on the clipboard", async () => {
  await openPage([listOf([docker()]), listOf([docker(), waiting()])], {
    "POST /api/sources/hosts": {
      status: 201,
      body: { id: 5, snippet: SNIPPET },
    },
  });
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
  fill("Host name", "media-box");
  press("Add host");
  const snippet = await screen.findByLabelText("Compose snippet");
  expect(snippet).toHaveClass("snippet");
  // Focusable, so that a keyboard can scroll it.
  expect(snippet).toHaveAttribute("tabindex", "0");
  const rule = /\n\.snippet \{([^}]*)\}/.exec(css)?.[1] ?? "";
  expect(rule).toContain("overflow-x: auto;");
  expect(rule).toContain("max-width: 100%;");
  expect(rule).toContain("min-width: 0;");
  expect(rule).toContain("white-space: pre;");
});

test("a waiting host shows its snippet again, fetched afresh, and hides it", async () => {
  const fetched = await openPage(listOf([docker(), waiting()]), {
    "GET /api/sources/hosts/5/snippet": { body: { snippet: SNIPPET } },
  });
  const host = row("media-box");
  expect(within(host).getByText("Waiting for pairing")).toHaveClass(
    "badge",
    "att",
  );
  expect(within(host).getByText("Port 7267")).toBeInTheDocument();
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
  const host = row("media-box");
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
    within(host).getByRole("button", { name: "Continue media-box" }),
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
  const host = row("media-box");
  fireEvent.click(
    within(host).getByRole("button", { name: "Continue media-box" }),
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
    await within(row("media-box")).findByText("Healthy"),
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
  const host = row("media-box");
  fireEvent.click(
    within(host).getByRole("button", { name: "Continue media-box" }),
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
  const host = row("media-box");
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
  const host = row("media-box");
  expect(within(host).getByText("Docker")).toBeInTheDocument();
  expect(within(host).getByText("Healthy")).toBeInTheDocument();
  expect(within(host).getByText(`${ADDRESS}:7267`)).toBeInTheDocument();
  expect(within(host).getByText(FINGERPRINT)).toBeInTheDocument();
  expect(within(host).getByText("Docker API 1.47")).toBeInTheDocument();
  const names = within(host)
    .getAllByRole("button")
    .map((b) => b.getAttribute("aria-label"));
  expect(names).toEqual([
    "Check the fingerprint again for media-box",
    "Turn off media-box",
    "Revoke media-box",
  ]);
});

test("Docker's API version is left out when the hub does not know it", async () => {
  await openPage(listOf([docker(), paired()]));
  expect(within(row("media-box")).queryByText(/Docker API/)).toBeNull();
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
  const host = row("media-box");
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
    expect(within(row("media-box")).queryByText(CERT_CHANGED)).toBeNull();
  });
  expect(
    within(row("media-box")).getByText(NEW_FINGERPRINT),
  ).toBeInTheDocument();
  expect(fetched.to("POST /api/sources/hosts/5/fingerprint")[0]?.body).toEqual({
    address: ADDRESS,
  });
  expect(fetched.to("POST /api/sources/hosts/5/pin")[0]?.body).toEqual({
    fingerprint: NEW_FINGERPRINT,
  });
});

test("the re-check is offered quietly while the certificate is the pinned one", async () => {
  await openPage(listOf([docker(), paired()]));
  expect(
    within(row("media-box")).getByRole("button", {
      name: "Check the fingerprint again for media-box",
    }),
  ).not.toHaveClass("primary");
});

test("revoking warns that the streams and issues go, and is never a plain removal", async () => {
  const fetched = await openPage(listOf([docker(), paired()]), {
    "POST /api/sources/hosts/5/revoke": { body: { agent_told: true } },
  });
  const host = row("media-box");
  fireEvent.click(
    within(host).getByRole("button", { name: "Revoke media-box" }),
  );
  expect(
    within(host).getByText(/its streams and every issue found in them/i),
  ).toBeInTheDocument();
  press("Revoke the host");
  expect(await screen.findByText("media-box is revoked.")).toBeInTheDocument();
  expect(screen.queryByText(NOT_TOLD)).toBeNull();
  expect(fetched.to("POST /api/sources/hosts/5/revoke")).toHaveLength(1);
  expect(fetched.to("DELETE /api/sources/5")).toHaveLength(0);
  expect(
    within(screen.getByRole("list", { name: "Sources" })).queryByText(
      "media-box",
    ),
  ).toBeNull();
});

test("a revoke the agent did not hear tells the owner to stop its container", async () => {
  await openPage(listOf([docker(), paired()]), {
    "POST /api/sources/hosts/5/revoke": { body: { agent_told: false } },
  });
  fireEvent.click(
    within(row("media-box")).getByRole("button", { name: "Revoke media-box" }),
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
    within(row("media-box")).getByRole("button", { name: "Revoke media-box" }),
  );
  press("Revoke the host");
  expect(await screen.findByText("No such host.")).toBeInTheDocument();
  expect(row("media-box")).toBeInTheDocument();
});

test("a host's name and the hub's sentences are rendered as text", async () => {
  const hostile = '<img src=x onerror="alert(1)">';
  await openPage(listOf([docker(), paired({ name: hostile, error: hostile })]));
  expect(screen.getAllByText(hostile).length).toBeGreaterThan(0);
  expect(document.querySelector("img")).toBeNull();
});

test("the logs picker names a host as docker · media-box", async () => {
  stubApi(
    signedInRoutes({
      "GET /api/dashboard": streamsDashboard([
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
  const option = await screen.findByRole("option", { name: "web" });
  expect(option.closest("optgroup")).toHaveAttribute(
    "label",
    "docker · media-box",
  );
});
