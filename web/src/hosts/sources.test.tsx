import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/preact";
import { expect, test } from "vitest";

import { App } from "../app";
import css from "../style.css?raw";
import { fill, press, signedInRoutes, stubApi } from "../test-helpers";

const TOKEN = "test-ha-token-not-real";
const OTHER_TOKEN = "test-ha-token-other-not-real";
const URL_ = "http://ha.example.org:8123";

type Routes = Parameters<typeof stubApi>[0];

function docker(overrides: Record<string, unknown> = {}) {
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
    ...overrides,
  };
}

function home(overrides: Record<string, unknown> = {}) {
  return {
    id: 2,
    kind: "home_assistant",
    name: "Home Assistant",
    network: null,
    enabled: true,
    url: URL_,
    token_set: true,
    state: "healthy",
    error: null,
    learning_until_ms: 0,
    ...overrides,
  };
}

async function openPage(sources: unknown[], extra: Routes = {}) {
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/sources": { body: { sources } },
      ...extra,
    }),
  );
  window.history.replaceState(null, "", "/hosts");
  render(<App />);
  await screen.findAllByRole("button", { name: "Add a host" });
  return fetched;
}

function row(name: string): HTMLElement {
  const found = [...document.querySelectorAll<HTMLElement>(".hp-h")].find(
    (item) => item.querySelector("b")?.textContent === name,
  );
  if (found === undefined) throw new Error(`no host for ${name}`);
  return found;
}

// The host chosen in the roster, shown beside it.
function manage(name: string): HTMLElement {
  fireEvent.click(row(name));
  const host = document.querySelector<HTMLElement>(".hp-host");
  if (host === null) throw new Error(`no host shown for ${name}`);
  return host;
}

function openAdd(name: "Add a Docker host" | "Add Home Assistant") {
  const [toggle] = screen.getAllByRole("button", { name: "Add a host" });
  if (toggle === undefined) throw new Error("no Add a host button");
  fireEvent.click(toggle);
  if (name === "Add Home Assistant") press("Home Assistant");
}

function submitHome() {
  const form = screen.getByRole("form", { name: "Add Home Assistant" });
  fireEvent.click(
    within(form).getByRole("button", { name: "Add Home Assistant" }),
  );
}

function passed() {
  return { body: { outcome: "passed", part: null, sentence: null } };
}

test("lists both sources with their states and never a token", async () => {
  await openPage([docker(), home({ state: "unreachable", error: "Down." })]);
  expect(within(row("nas")).getByText("Quiet")).toHaveClass("hp-state");
  expect(within(row("Home Assistant")).getByText("Unreachable")).toHaveClass(
    "hp-state",
    "down",
  );
  const local = manage("nas");
  expect(within(local).getByText("Docker, on the hub.")).toBeInTheDocument();
  const ha = manage("Home Assistant");
  expect(within(ha).getByRole("heading", { level: 2 })).toHaveTextContent(
    "Home Assistant",
  );
  expect(within(ha).getByText("Down.")).toHaveClass("hp-err", "down");
  expect(within(ha).getByText(URL_)).toBeInTheDocument();
  expect(
    within(ha).getByText(/with a long-lived token, stored sealed/),
  ).toBeInTheDocument();
  for (const input of document.querySelectorAll("input")) {
    expect(input.value).not.toBe(TOKEN);
  }
});

test("the local Docker host can be turned off but not removed, renamed or tested", async () => {
  const fetched = await openPage([docker()], {
    "PATCH /api/sources/1": (call) => ({
      body: docker({
        enabled: (call.body as { enabled: boolean }).enabled,
        state: "off",
      }),
    }),
  });
  const local = manage("nas");
  const names = within(local)
    .getAllByRole("button")
    .map((b) => b.getAttribute("aria-label"));
  expect(names).toEqual(["Move nas to another network", "Stop watching nas"]);
  expect(
    within(local).getByText(/set by the hub's configuration/i),
  ).toBeInTheDocument();
  press("Stop watching nas");
  expect(await within(row("nas")).findByText("Off")).toBeInTheDocument();
  expect(fetched.to("PATCH /api/sources/1")[0]?.body).toEqual({
    enabled: false,
  });
  expect(
    within(local).getByRole("button", { name: "Watch nas again" }),
  ).toBeInTheDocument();
});

test("adds Home Assistant after a passing test and empties the token", async () => {
  const added = home({ id: 3 });
  const fetched = await openPage([docker()], {
    "POST /api/sources/home-assistant/test": passed(),
    "POST /api/sources/home-assistant": { status: 201, body: added },
  });
  openAdd("Add Home Assistant");
  const form = screen.getByRole("form", { name: "Add Home Assistant" });
  fill("Address", URL_);
  const token = within(form).getByLabelText("Access token");
  expect(token).toHaveAttribute("type", "password");
  expect(token).toHaveAttribute("autocomplete", "off");
  fireEvent.input(token, { target: { value: TOKEN } });
  press("Test");
  expect(await screen.findByText(/The connection works/)).toBeInTheDocument();
  expect(fetched.to("POST /api/sources/home-assistant/test")[0]?.body).toEqual({
    url: URL_,
    token: TOKEN,
  });
  expect(fetched.to("POST /api/sources/home-assistant")).toHaveLength(0);
  submitHome();
  expect(await screen.findByText("Home Assistant is added.")).toBeVisible();
  expect(fetched.to("POST /api/sources/home-assistant")[0]?.body).toEqual({
    url: URL_,
    token: TOKEN,
  });
  expect(within(manage("Home Assistant")).getByText(URL_)).toBeInTheDocument();
  // Added, so the form gives way to the source.
  expect(screen.queryByRole("form", { name: "Add Home Assistant" })).toBeNull();
  expect(document.body.innerHTML).not.toContain(TOKEN);
  expect(fetched.to("GET /api/sources")).toHaveLength(1);
});

test("a name and a network typed for the new source go with it", async () => {
  const fetched = await openPage([], {
    "POST /api/sources/home-assistant": {
      status: 201,
      body: home({ name: "Cabin", network: "Office" }),
    },
  });
  openAdd("Add Home Assistant");
  fill("Name", "  Cabin ");
  fill("Address", URL_);
  fill("Network", " Office ");
  fireEvent.input(screen.getByLabelText("Access token"), {
    target: { value: TOKEN },
  });
  submitHome();
  await screen.findByText("Cabin is added.");
  expect(fetched.to("POST /api/sources/home-assistant")[0]?.body).toEqual({
    name: "Cabin",
    url: URL_,
    token: TOKEN,
    network: "Office",
  });
  expect(
    within(screen.getByRole("group", { name: "Office" })).getByText("Cabin"),
  ).toBeInTheDocument();
  // The new host is the one shown.
  expect(window.location.pathname).toBe("/hosts/2");
  expect(row("Cabin")).toHaveAttribute("aria-pressed", "true");
});

test("a passing test's result goes when the address or the token is edited", async () => {
  await openPage([], {
    "POST /api/sources/home-assistant/test": passed(),
  });
  openAdd("Add Home Assistant");
  fill("Address", URL_);
  const token = screen.getByLabelText("Access token");
  fireEvent.input(token, { target: { value: TOKEN } });
  press("Test");
  expect(await screen.findByText(/The connection works/)).toBeInTheDocument();
  fill("Address", "http://ha2.example.org:8123");
  expect(screen.queryByText(/The connection works/)).toBeNull();
  press("Test");
  expect(await screen.findByText(/The connection works/)).toBeInTheDocument();
  fireEvent.input(token, { target: { value: OTHER_TOKEN } });
  expect(screen.queryByText(/The connection works/)).toBeNull();
});

test("a failing test shows the hub's sentence and adds nothing", async () => {
  const fetched = await openPage([], {
    "POST /api/sources/home-assistant/test": {
      body: {
        outcome: "failed",
        part: "config",
        sentence: "Home Assistant refused the token.",
      },
    },
  });
  openAdd("Add Home Assistant");
  fill("Address", URL_);
  fireEvent.input(screen.getByLabelText("Access token"), {
    target: { value: TOKEN },
  });
  press("Test");
  expect(
    await screen.findByText(/Home Assistant refused the token\./),
  ).toBeInTheDocument();
  expect(fetched.to("POST /api/sources/home-assistant")).toHaveLength(0);
  expect(screen.queryByText(/The connection works/)).toBeNull();
});

test("a refused add shows its sentence, and the token is gone from the field", async () => {
  await openPage([], {
    "POST /api/sources/home-assistant": {
      status: 422,
      body: { detail: "The token was refused.", part: "config" },
    },
  });
  openAdd("Add Home Assistant");
  fill("Address", URL_);
  const token = screen.getByLabelText("Access token");
  fireEvent.input(token, { target: { value: TOKEN } });
  submitHome();
  expect(await screen.findByText("The token was refused.")).toBeVisible();
  expect(token).toHaveValue("");
  expect(screen.queryByText("Home Assistant is added.")).toBeNull();
});

test("a field the hub refuses is shown under it", async () => {
  await openPage([], {
    "POST /api/sources/home-assistant": {
      status: 422,
      body: {
        detail: "Some settings are not valid.",
        fields: { url: "Must be an http or https address." },
      },
    },
  });
  openAdd("Add Home Assistant");
  fill("Address", "ftp://x");
  fireEvent.input(screen.getByLabelText("Access token"), {
    target: { value: TOKEN },
  });
  submitHome();
  expect(
    await screen.findByText("Must be an http or https address."),
  ).toBeInTheDocument();
});

test("offers to add Home Assistant only while there is none", async () => {
  await openPage([docker(), home()]);
  openAdd("Add a Docker host");
  expect(screen.getByRole("form", { name: "Add host" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Home Assistant" })).toBeNull();
  expect(screen.queryByRole("form", { name: "Add Home Assistant" })).toBeNull();
});

test("replaces the token without ever showing it", async () => {
  const fetched = await openPage([home()], {
    "PUT /api/sources/2/token": { body: { token_set: true } },
  });
  const ha = manage("Home Assistant");
  press("Replace token of Home Assistant");
  const field = within(ha).getByLabelText("New access token");
  expect(field).toHaveAttribute("type", "password");
  expect(field).toHaveValue("");
  fireEvent.input(field, { target: { value: OTHER_TOKEN } });
  fireEvent.click(within(ha).getByRole("button", { name: "Replace token" }));
  expect(await screen.findByText("The token is replaced.")).toBeVisible();
  expect(fetched.to("PUT /api/sources/2/token")[0]?.body).toEqual({
    token: OTHER_TOKEN,
  });
  expect(within(ha).queryByLabelText("New access token")).toBeNull();
  expect(document.body.innerHTML).not.toContain(OTHER_TOKEN);
  for (const input of document.querySelectorAll("input")) {
    expect(input.value).not.toBe(OTHER_TOKEN);
  }
});

test("the row's state is read again after the token is replaced", async () => {
  await openPage([home({ state: "unreachable", error: "Old failure." })], {
    "GET /api/sources": [
      {
        body: {
          sources: [home({ state: "unreachable", error: "Old failure." })],
        },
      },
      { body: { sources: [home({ state: "healthy", error: null })] } },
    ],
    "PUT /api/sources/2/token": { body: { token_set: true } },
  });
  const ha = manage("Home Assistant");
  expect(within(ha).getByText("Old failure.")).toBeInTheDocument();
  press("Replace token of Home Assistant");
  fireEvent.input(within(ha).getByLabelText("New access token"), {
    target: { value: OTHER_TOKEN },
  });
  fireEvent.click(within(ha).getByRole("button", { name: "Replace token" }));
  expect(await screen.findByText("The token is replaced.")).toBeVisible();
  await waitFor(() => {
    expect(
      within(row("Home Assistant")).getByText("Quiet"),
    ).toBeInTheDocument();
  });
  expect(screen.queryByText("Old failure.")).toBeNull();
});

test("Home Assistant without a token says to type one", async () => {
  await openPage([home({ token_set: false, enabled: false })]);
  const ha = manage("Home Assistant");
  expect(
    within(ha).getByText(
      /Type one under Replace token to read Home Assistant\./,
    ),
  ).toBeInTheDocument();
  expect(within(ha).queryByText(/stored sealed/)).toBeNull();
});

test("a refused token stays out of the page and the box stays open", async () => {
  await openPage([home()], {
    "PUT /api/sources/2/token": {
      status: 422,
      body: {
        detail: "Some settings are not valid.",
        fields: { token: "Must be 1 to 1000 ASCII letters." },
      },
    },
  });
  const ha = manage("Home Assistant");
  press("Replace token of Home Assistant");
  const field = within(ha).getByLabelText("New access token");
  fireEvent.input(field, { target: { value: OTHER_TOKEN } });
  fireEvent.click(within(ha).getByRole("button", { name: "Replace token" }));
  expect(
    await screen.findByText("Must be 1 to 1000 ASCII letters."),
  ).toBeInTheDocument();
  expect(field).toHaveValue("");
  expect(document.body.innerHTML).not.toContain(OTHER_TOKEN);
});

test("replaces the address together with the token", async () => {
  const fetched = await openPage([home()], {
    "PATCH /api/sources/2": {
      body: home({ url: "https://ha2.example.org" }),
    },
  });
  const ha = manage("Home Assistant");
  press("Replace address of Home Assistant");
  fireEvent.input(within(ha).getByLabelText("New address"), {
    target: { value: "https://ha2.example.org" },
  });
  const token = within(ha).getByLabelText("Access token");
  fireEvent.input(token, { target: { value: TOKEN } });
  fireEvent.click(within(ha).getByRole("button", { name: "Replace address" }));
  expect(await screen.findByText("The address is replaced.")).toBeVisible();
  expect(fetched.to("PATCH /api/sources/2")[0]?.body).toEqual({
    url: "https://ha2.example.org",
    token: TOKEN,
  });
  expect(within(ha).getByText("https://ha2.example.org")).toBeInTheDocument();
  expect(token).toHaveValue("");
});

test("an address the hub could not connect to is refused with its sentence", async () => {
  await openPage([home()], {
    "PATCH /api/sources/2": {
      status: 422,
      body: { detail: "Panoptes could not reach it.", part: "config" },
    },
  });
  const ha = manage("Home Assistant");
  press("Replace address of Home Assistant");
  fireEvent.input(within(ha).getByLabelText("New address"), {
    target: { value: "https://ha2.example.org" },
  });
  fireEvent.input(within(ha).getByLabelText("Access token"), {
    target: { value: TOKEN },
  });
  fireEvent.click(within(ha).getByRole("button", { name: "Replace address" }));
  expect(await screen.findByText("Panoptes could not reach it.")).toBeVisible();
  // Still the stored address.
  expect(within(ha).getByText(URL_)).toBeInTheDocument();
});

test("changes the name", async () => {
  const fetched = await openPage([home()], {
    "PATCH /api/sources/2": { body: home({ name: "Cabin" }) },
  });
  const ha = manage("Home Assistant");
  press("Rename Home Assistant");
  expect(within(ha).getByLabelText("Name")).toHaveValue("Home Assistant");
  fireEvent.input(within(ha).getByLabelText("Name"), {
    target: { value: "Cabin" },
  });
  fireEvent.click(within(ha).getByRole("button", { name: "Save name" }));
  expect(await screen.findByText("The name is saved.")).toBeVisible();
  expect(fetched.to("PATCH /api/sources/2")[0]?.body).toEqual({
    name: "Cabin",
  });
  expect(row("Cabin")).toHaveAttribute("aria-pressed", "true");
  expect(within(ha).getByRole("heading", { level: 2 })).toHaveTextContent(
    "Cabin",
  );
});

test("tests the stored connection and says how it went", async () => {
  const fetched = await openPage([home()], {
    "POST /api/sources/2/test": [
      passed(),
      {
        body: {
          outcome: "failed",
          part: "logs",
          sentence: "The core log could not be read.",
        },
      },
    ],
  });
  manage("Home Assistant");
  press("Test Home Assistant");
  expect(await screen.findByText(/The connection works/)).toBeInTheDocument();
  expect(fetched.to("POST /api/sources/2/test")[0]?.body).toBeUndefined();
  press("Test Home Assistant");
  expect(
    await screen.findByText(/The core log could not be read\./),
  ).toBeInTheDocument();
  expect(screen.queryByText(/The connection works/)).toBeNull();
});

test("turns Home Assistant off and on", async () => {
  const fetched = await openPage([home()], {
    "PATCH /api/sources/2": (call) => ({
      body: home({
        enabled: (call.body as { enabled: boolean }).enabled,
        state: (call.body as { enabled: boolean }).enabled ? "healthy" : "off",
      }),
    }),
  });
  manage("Home Assistant");
  press("Stop watching Home Assistant");
  expect(
    await within(row("Home Assistant")).findByText("Off"),
  ).toBeInTheDocument();
  expect(
    screen.getByRole("heading", {
      level: 1,
      name: "Home Assistant is not being read.",
    }),
  ).toBeInTheDocument();
  press("Watch Home Assistant again");
  await waitFor(() => {
    expect(
      within(row("Home Assistant")).getByText("Quiet"),
    ).toBeInTheDocument();
  });
  expect(fetched.to("PATCH /api/sources/2").map((c) => c.body)).toEqual([
    { enabled: false },
    { enabled: true },
  ]);
});

test("removes Home Assistant after asking, and offers to add it again", async () => {
  const fetched = await openPage([docker(), home()], {
    "DELETE /api/sources/2": { status: 204 },
  });
  manage("Home Assistant");
  press("Remove Home Assistant");
  expect(fetched.to("DELETE /api/sources/2")).toHaveLength(0);
  expect(
    screen.getByText(/every issue found in them are deleted/),
  ).toBeVisible();
  press("Remove the host");
  expect(await screen.findByText("Home Assistant is removed.")).toBeVisible();
  expect(fetched.to("DELETE /api/sources/2")).toHaveLength(1);
  expect(screen.queryByText(URL_)).toBeNull();
  // The first host left is shown, and Home Assistant can be added again.
  expect(row("nas")).toHaveAttribute("aria-pressed", "true");
  openAdd("Add Home Assistant");
  expect(
    screen.getByRole("form", { name: "Add Home Assistant" }),
  ).toBeInTheDocument();
});

test("a removal the hub refuses leaves the source and shows why", async () => {
  await openPage([home()], {
    "DELETE /api/sources/2": {
      status: 409,
      body: { detail: "It cannot be removed." },
    },
  });
  const ha = manage("Home Assistant");
  press("Remove Home Assistant");
  press("Remove the host");
  expect(await screen.findByText("It cannot be removed.")).toBeVisible();
  expect(within(ha).getByText(URL_)).toBeInTheDocument();
  expect(row("Home Assistant")).toBeInTheDocument();
});

test("text from the API is rendered as text", async () => {
  await openPage([
    docker({ name: "<img src=x onerror=alert(1)>", error: "<b>refused</b>" }),
    home({ name: "<script>alert(1)</script>" }),
  ]);
  const host = manage("<img src=x onerror=alert(1)>");
  expect(within(host).getByRole("heading", { level: 2 })).toHaveTextContent(
    "<img src=x onerror=alert(1)>",
  );
  expect(screen.getByText("<b>refused</b>")).toBeInTheDocument();
  expect(row("<script>alert(1)</script>")).toBeInTheDocument();
  expect(document.querySelector("img")).toBeNull();
  expect(document.querySelector(".hp-host b")).toBeNull();
  expect(document.querySelector("script")).toBeNull();
});

test("says so when the sources cannot be read", async () => {
  stubApi(
    signedInRoutes({
      "GET /api/sources": { status: 500, body: { detail: "The hub failed." } },
    }),
  );
  window.history.replaceState(null, "", "/hosts");
  render(<App />);
  expect(await screen.findByText("The hub failed.")).toBeVisible();
});

test("lists a Docker host with the other hosts and offers to add one", async () => {
  await openPage([
    docker(),
    home(),
    {
      ...docker({
        id: 5,
        kind: "docker_agent",
        name: "media-box",
        enabled: false,
      }),
      state: "off",
      host: {
        state: "waiting",
        address: null,
        port: 7267,
        fingerprint: null,
        docker_api: null,
      },
    },
  ]);
  const names = [...document.querySelectorAll(".hp-h b")].map(
    (b) => b.textContent,
  );
  expect(names).toEqual(["Home Assistant", "media-box", "nas"]);
  expect(
    within(row("media-box")).getByText("Docker, through an agent"),
  ).toBeInTheDocument();
  expect(
    within(row("media-box")).getByText("Waiting for pairing"),
  ).toBeInTheDocument();
  // No network on any host, so no heading over them.
  expect(document.querySelectorAll(".hp-roster h2")).toHaveLength(0);
  // The first host is shown until another is chosen.
  expect(row("Home Assistant")).toHaveAttribute("aria-pressed", "true");
  expect(screen.queryByRole("form", { name: "Add host" })).toBeNull();
  openAdd("Add a Docker host");
  expect(screen.getByRole("form", { name: "Add host" })).toBeInTheDocument();
  expect(row("Home Assistant")).toHaveAttribute("aria-pressed", "false");
  press("Cancel");
  expect(screen.queryByRole("form", { name: "Add host" })).toBeNull();
});

const H = 3_600_000;

function lane(sourceId: number, overrides: Record<string, unknown> = {}) {
  return {
    source_id: sourceId,
    events: Array.from({ length: 72 }, (_, i) => i % 5),
    marks: Array.from({ length: 72 }, () => null),
    need: null,
    can_wait: 0,
    ...overrides,
  };
}

function agent(overrides: Record<string, unknown> = {}) {
  return {
    ...docker(),
    kind: "docker_agent",
    host: {
      state: "paired",
      address: "192.0.2.10",
      port: 7267,
      fingerprint: "SHA256:AB:CD",
      docker_api: null,
    },
    ...overrides,
  };
}

test("lists the hosts by network with their words", async () => {
  const now = Date.now();
  await openPage(
    [
      docker({ id: 1, name: "web-1", network: "Office" }),
      home({ id: 2, name: "ha-frontdesk", network: "Office" }),
      agent({
        id: 3,
        name: "backup-1",
        network: "Warehouse",
        state: "unreachable",
      }),
      agent({ id: 4, name: "db-1" }),
    ],
    {
      "GET /api/sources/lanes": {
        body: {
          first_hour_ms: Math.floor(now / H) * H - 71 * H,
          hours: 72,
          lanes: [
            lane(1, {
              need: { reason: "worse", title: "Replication", stream: "pg" },
            }),
            lane(2),
            lane(3),
            lane(4),
          ],
        },
      },
    },
  );
  const headings = [...document.querySelectorAll(".hp-roster h2")].map(
    (h) => h.textContent,
  );
  expect(headings).toEqual(["Office", "Warehouse", "No network"]);
  const names = (network: string) =>
    within(screen.getByRole("group", { name: network }))
      .getAllByRole("button")
      .map((b) => b.querySelector("b")?.textContent);
  await waitFor(() => {
    expect(names("Office")).toEqual(["web-1", "ha-frontdesk"]);
  });
  expect(names("Warehouse")).toEqual(["backup-1"]);
  expect(names("No network")).toEqual(["db-1"]);
  expect(screen.getByText("4 hosts on 2 networks.")).toBeInTheDocument();
  expect(
    screen.getByRole("heading", {
      level: 1,
      name: "backup-1 is out of reach.",
    }),
  ).toBeInTheDocument();
  expect(within(row("web-1")).getByText("Needs you")).toHaveClass(
    "hp-state",
    "need",
  );
  expect(within(row("backup-1")).getByText("Unreachable")).toHaveClass(
    "hp-state",
    "down",
  );
  fireEvent.click(row("ha-frontdesk"));
  expect(window.location.pathname).toBe("/hosts/2");
  expect(row("ha-frontdesk")).toHaveAttribute("aria-pressed", "true");
  expect(row("web-1")).toHaveAttribute("aria-pressed", "false");
  expect(
    screen.getByText("Home Assistant on the Office network."),
  ).toBeInTheDocument();
});

test("change network", async () => {
  const fetched = await openPage([docker(), home({ network: "Office" })], {
    "PATCH /api/sources/1": (call) => ({
      body: docker({
        network: (call.body as { network: string | null }).network,
      }),
    }),
  });
  expect(
    within(screen.getByRole("group", { name: "No network" })).getByText("nas"),
  ).toBeInTheDocument();
  manage("nas");
  press("Move nas to another network");
  fill("Network", "Office");
  press("Save network");
  expect(
    await screen.findByText("The network of nas is saved."),
  ).toBeInTheDocument();
  expect(fetched.to("PATCH /api/sources/1")[0]?.body).toEqual({
    network: "Office",
  });
  expect(
    within(screen.getByRole("group", { name: "Office" })).getByText("nas"),
  ).toBeInTheDocument();
  expect(screen.queryByRole("group", { name: "No network" })).toBeNull();

  manage("nas");
  press("Move nas to another network");
  expect(screen.getByLabelText("Network")).toHaveValue("Office");
  fill("Network", "  ");
  press("Save network");
  await waitFor(() => {
    expect(fetched.to("PATCH /api/sources/1")).toHaveLength(2);
  });
  expect(fetched.to("PATCH /api/sources/1")[1]?.body).toEqual({
    network: null,
  });
  expect(
    await within(
      await screen.findByRole("group", { name: "No network" }),
    ).findByText("nas"),
  ).toBeInTheDocument();
});

test("a refused network is shown under its field and the box stays open", async () => {
  await openPage([docker()], {
    "PATCH /api/sources/1": {
      status: 422,
      body: {
        detail: "Some settings are not valid.",
        fields: { network: "Must be at most 60 printable characters." },
      },
    },
  });
  manage("nas");
  press("Move nas to another network");
  fill("Network", "x".repeat(61));
  press("Save network");
  expect(
    await screen.findByText("Must be at most 60 printable characters."),
  ).toBeInTheDocument();
  expect(screen.getByLabelText("Network")).toBeInTheDocument();
});

test("known networks are offered", async () => {
  await openPage([
    docker({ network: "Warehouse" }),
    home({ network: "Office" }),
    agent({ id: 3, name: "web-2", network: "Office" }),
  ]);
  function offered(): (string | null)[] {
    const input = screen.getByLabelText("Network");
    const list = document.getElementById(input.getAttribute("list") ?? "");
    expect(list?.tagName).toBe("DATALIST");
    return [...(list?.querySelectorAll("option") ?? [])].map((o) =>
      o.getAttribute("value"),
    );
  }
  manage("nas");
  press("Move nas to another network");
  expect(offered()).toEqual(["Office", "Warehouse"]);
  press("Cancel");
  openAdd("Add a Docker host");
  expect(offered()).toEqual(["Office", "Warehouse"]);
});

test("the page stands without the hosts' figures or reach", async () => {
  await openPage([docker(), home()], {
    "GET /api/sources/lanes": { status: 500, body: { detail: "Busy." } },
    "GET /api/dashboard": { status: 500, body: { detail: "Busy." } },
  });
  expect(screen.getByText("2 hosts.")).toBeInTheDocument();
  const host = manage("nas");
  expect(row("Home Assistant")).toBeInTheDocument();
  expect(within(host).queryByText("Last read")).toBeNull();
  expect(within(host).queryByText(/In reach/)).toBeNull();
  expect(within(host).getByText("No services yet.")).toBeInTheDocument();
});

test("a host's boxes with nothing to show add no gap and keep their live regions", async () => {
  const plain = css.replace(/\/\*[\s\S]*?\*\//g, "");
  // An empty live region is not :empty's kind of empty box, so the rule
  // looks for a child with something in it.
  expect(plain).toMatch(
    /\.hp-boxes:not\(:has\(> :not\(:empty\)\)\) \{\s*position: absolute;/,
  );
  await openPage([docker(), home()]);
  const boxes = manage("Home Assistant").querySelectorAll(".hp-boxes");
  expect(boxes).toHaveLength(2);
  const regions = [...boxes].flatMap((b) => [
    ...b.querySelectorAll('[role="status"]'),
  ]);
  expect(regions.length).toBeGreaterThan(0);
  expect([...boxes].every((b) => b.textContent === "")).toBe(true);
});

test("a long name ends in an ellipsis and a long network wraps", async () => {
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
  expect(rule(".hp-h b")).toContain("text-overflow: ellipsis;");
  expect(rule(".hp-h b")).toContain("min-width: 0;");
  expect(rule(".hp-roster h2")).toContain("overflow-wrap: anywhere;");
  expect(rule(".hp-top h2")).toContain("overflow-wrap: anywhere;");
  expect(rule(".hp-conn p")).toContain("overflow-wrap: anywhere;");
  await openPage([docker({ name: "n".repeat(60), network: "w".repeat(60) })]);
  expect(document.querySelector(".hp-roster h2")).toHaveTextContent(
    "w".repeat(60),
  );
});

test("a long host name keeps to one line and carries its whole self as a title", async () => {
  const name = "production-database-replica-in-the-far-cupboard-01";
  await openPage([docker({ name })]);
  expect(row(name).querySelector("b")).toHaveAttribute("title", name);
  const plain = css.replace(/\s+/g, " ");
  const rule = /\.hp-h b \{([^}]*)\}/.exec(plain)?.[1] ?? "";
  expect(rule).toMatch(/overflow: hidden;/);
  expect(rule).toMatch(/white-space: nowrap;/);
});
