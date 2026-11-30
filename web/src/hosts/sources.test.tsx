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
  await screen.findByRole("heading", { level: 1, name: "Hosts" });
  await screen.findByRole("button", { name: "Add a Docker host" });
  return fetched;
}

function row(name: string): HTMLElement {
  const found = [...document.querySelectorAll<HTMLElement>(".host-item")].find(
    (item) => item.querySelector(".hrow .name a")?.textContent === name,
  );
  if (found === undefined) throw new Error(`no host row for ${name}`);
  return found;
}

// The row opened in place to its details and actions.
function manage(name: string): HTMLElement {
  const item = row(name);
  const toggle = item.querySelector<HTMLButtonElement>(".hrow .act button");
  if (toggle?.getAttribute("aria-expanded") === "false")
    fireEvent.click(toggle);
  return item;
}

function openAdd(name: "Add a Docker host" | "Add Home Assistant") {
  const toggle = screen
    .getAllByRole("button", { name })
    .find((b) => b.hasAttribute("aria-expanded"));
  if (toggle === undefined) throw new Error(`no ${name} button`);
  fireEvent.click(toggle);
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
  const local = manage("nas");
  expect(within(local).getByText("Docker, on the hub")).toBeInTheDocument();
  expect(within(local).getByText("Quiet")).toBeInTheDocument();
  const ha = manage("Home Assistant");
  expect(within(ha).getAllByText("Home Assistant")).toHaveLength(2);
  expect(within(ha).getByText("Unreachable")).toBeInTheDocument();
  expect(within(ha).getByText("Down.")).toBeInTheDocument();
  expect(within(ha).getByText(URL_)).toBeInTheDocument();
  expect(within(ha).getByText("Token").nextElementSibling).toHaveTextContent(
    "Set",
  );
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
  expect(names).toEqual(["Close nas", "Change network of nas", "Turn off nas"]);
  expect(
    within(local).getByText(/set by the hub's configuration/i),
  ).toBeInTheDocument();
  press("Turn off nas");
  expect(await within(local).findByText("Off")).toBeInTheDocument();
  expect(fetched.to("PATCH /api/sources/1")[0]?.body).toEqual({
    enabled: false,
  });
  expect(
    within(local).getByRole("button", { name: "Turn on nas" }),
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
    within(screen.getByRole("list", { name: "Office" })).getByText("Cabin"),
  ).toBeInTheDocument();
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
  expect(screen.queryByRole("form", { name: "Add Home Assistant" })).toBeNull();
  expect(
    screen.queryByRole("button", { name: "Add Home Assistant" }),
  ).toBeNull();
  expect(
    screen.getByRole("button", { name: "Add a Docker host" }),
  ).toBeVisible();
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
      "No token is stored. Type one under Replace token to read Home Assistant.",
    ),
  ).toBeInTheDocument();
  expect(within(ha).queryByText(/cannot be opened/)).toBeNull();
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
  press("Change name of Home Assistant");
  expect(within(ha).getByLabelText("Name")).toHaveValue("Home Assistant");
  fireEvent.input(within(ha).getByLabelText("Name"), {
    target: { value: "Cabin" },
  });
  fireEvent.click(within(ha).getByRole("button", { name: "Save name" }));
  expect(await screen.findByText("The name is saved.")).toBeVisible();
  expect(fetched.to("PATCH /api/sources/2")[0]?.body).toEqual({
    name: "Cabin",
  });
  expect(within(row("Cabin")).getByText(URL_)).toBeInTheDocument();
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
  const ha = manage("Home Assistant");
  press("Turn off Home Assistant");
  expect(await within(ha).findByText("Off")).toBeInTheDocument();
  press("Turn on Home Assistant");
  await waitFor(() => {
    expect(within(ha).getByText("Quiet")).toBeInTheDocument();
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
  press("Remove the source");
  await waitFor(() => {
    expect(
      screen.getByRole("button", { name: "Add Home Assistant" }),
    ).toBeInTheDocument();
  });
  expect(fetched.to("DELETE /api/sources/2")).toHaveLength(1);
  expect(screen.queryByText(URL_)).toBeNull();
  expect(screen.getByText("Home Assistant is removed.")).toBeVisible();
});

test("a removal the hub refuses leaves the source and shows why", async () => {
  await openPage([home()], {
    "DELETE /api/sources/2": {
      status: 409,
      body: { detail: "It cannot be removed." },
    },
  });
  manage("Home Assistant");
  press("Remove Home Assistant");
  press("Remove the source");
  expect(await screen.findByText("It cannot be removed.")).toBeVisible();
  expect(within(row("Home Assistant")).getByText(URL_)).toBeInTheDocument();
});

test("text from the API is rendered as text", async () => {
  await openPage([
    docker({ name: "<img src=x onerror=alert(1)>", error: "<b>refused</b>" }),
    home({ name: "<script>alert(1)</script>" }),
  ]);
  manage("<img src=x onerror=alert(1)>");
  expect(screen.getByText("<img src=x onerror=alert(1)>")).toBeInTheDocument();
  expect(screen.getByText("<b>refused</b>")).toBeInTheDocument();
  expect(screen.getByText("<script>alert(1)</script>")).toBeInTheDocument();
  expect(document.querySelector("img")).toBeNull();
  expect(document.querySelector(".hosts-page b")).toBeNull();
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
  const names = [...document.querySelectorAll(".hrow .name a")].map(
    (a) => a.textContent,
  );
  expect(names).toEqual(["Home Assistant", "media-box", "nas"]);
  expect(
    within(row("media-box")).getByText("Docker, through an agent"),
  ).toBeInTheDocument();
  // No network on any host, so no heading over them.
  expect(screen.queryAllByRole("heading", { level: 2 })).toHaveLength(0);
  expect(screen.queryByRole("form", { name: "Add host" })).toBeNull();
  openAdd("Add a Docker host");
  expect(screen.getByRole("form", { name: "Add host" })).toBeInTheDocument();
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

test("lists the hosts by network with their lanes and words", async () => {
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
      "GET /api/dashboard": {
        body: { sources: [{ id: 1, last_read_ms: now - 60_000 }] },
      },
    },
  );
  const headings = screen
    .getAllByRole("heading", { level: 2 })
    .map((h) => h.textContent);
  expect(headings).toEqual(["Office", "Warehouse", "No network"]);
  const names = (network: string) =>
    within(screen.getByRole("list", { name: network }))
      .getAllByRole("link")
      .map((a) => a.textContent);
  expect(names("Office")).toEqual(["web-1", "ha-frontdesk"]);
  expect(names("Warehouse")).toEqual(["backup-1"]);
  expect(names("No network")).toEqual(["db-1"]);
  expect(screen.getByText("4 hosts on 2 networks.")).toBeInTheDocument();

  const web = row("web-1");
  expect(within(web).getByRole("link", { name: "web-1" })).toHaveAttribute(
    "href",
    "/hosts/1",
  );
  expect(web.querySelectorAll(".cells i")).toHaveLength(72);
  expect(within(web).getByText("Worse, pg")).toHaveClass("state", "worse");
  expect(within(row("backup-1")).getByText("Unreachable")).toHaveClass(
    "state",
    "down",
  );
  // Opened in place, with when it was last read.
  const toggle = within(web).getByRole("button", { name: "Manage web-1" });
  expect(toggle).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(toggle);
  expect(
    within(web).getByRole("button", { name: "Close web-1" }),
  ).toHaveAttribute("aria-expanded", "true");
  expect(within(web).getByText("Network").nextElementSibling).toHaveTextContent(
    "Office",
  );
  await waitFor(() => {
    expect(
      within(web).getByText("Last read").nextElementSibling,
    ).toHaveTextContent("1 min ago");
  });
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
    within(screen.getByRole("list", { name: "No network" })).getByText("nas"),
  ).toBeInTheDocument();
  manage("nas");
  press("Change network of nas");
  fill("Network", "Office");
  press("Save network");
  expect(
    await screen.findByText("The network of nas is saved."),
  ).toBeInTheDocument();
  expect(fetched.to("PATCH /api/sources/1")[0]?.body).toEqual({
    network: "Office",
  });
  expect(
    within(screen.getByRole("list", { name: "Office" })).getByText("nas"),
  ).toBeInTheDocument();
  expect(screen.queryByRole("list", { name: "No network" })).toBeNull();

  manage("nas");
  press("Change network of nas");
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
      await screen.findByRole("list", { name: "No network" }),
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
  press("Change network of nas");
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
  press("Change network of nas");
  expect(offered()).toEqual(["Office", "Warehouse"]);
  press("Cancel");
  openAdd("Add a Docker host");
  expect(offered()).toEqual(["Office", "Warehouse"]);
});

test("says once when the hosts' activity cannot be read, and still lists them", async () => {
  await openPage([docker(), home()], {
    "GET /api/sources/lanes": { status: 500, body: { detail: "Busy." } },
  });
  expect(
    await screen.findByText("The hosts' activity could not be read."),
  ).toHaveClass("muted");
  expect(
    screen.getAllByText("The hosts' activity could not be read."),
  ).toHaveLength(1);
  expect(row("nas")).toBeInTheDocument();
  expect(row("Home Assistant")).toBeInTheDocument();
});

test("a row's boxes with nothing to show add no gap and keep their live regions", async () => {
  const plain = css.replace(/\/\*[\s\S]*?\*\//g, "");
  // An empty live region is not :empty's kind of empty box, so the rule
  // looks for a child with something in it.
  expect(plain).toMatch(
    /\.hosts-page \.hrow-boxes:not\(:has\(> :not\(:empty\)\)\) \{\s*position: absolute;\s*\}/,
  );
  expect(plain).not.toMatch(/\.hrow-boxes:empty/);
  await openPage([docker(), home()]);
  const boxes = manage("Home Assistant").querySelector(".hrow-boxes");
  expect(boxes?.querySelectorAll('[role="status"]').length).toBeGreaterThan(0);
  expect(
    [...(boxes?.children ?? [])].every((child) => child.textContent === ""),
  ).toBe(true);
});

test("a long name ends in an ellipsis and a long network wraps", async () => {
  // Every block whose selector list ends with this selector.
  const rule = (selector: string) => {
    const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    return [...css.matchAll(new RegExp(`\\n${escaped} \\{([^}]*)\\}`, "g"))]
      .map((m) => m[1] ?? "")
      .join("");
  };
  // A 60-character name is cut to one line, and a network breaks, rather
  // than widening the row.
  expect(rule(".hosts-page .hrow .name a")).toContain(
    "text-overflow: ellipsis;",
  );
  expect(rule(".hosts-page .hrow .name")).toContain("min-width: 0;");
  expect(rule(".net h2,\n.net h3")).toContain("overflow-wrap: anywhere;");
  expect(rule(".hosts-page .hrow .say .state")).toContain(
    "overflow-wrap: anywhere;",
  );
  // A very long address or fingerprint in the details too.
  expect(rule(".hosts-page .hrow-open dd")).toContain(
    "overflow-wrap: anywhere;",
  );
  // Every column that holds text can shrink.
  expect(rule(".hosts-page .hrow")).toContain(
    "grid-template-columns: 200px minmax(0, 1fr) 190px 96px;",
  );
  const phone = css.slice(css.lastIndexOf("@media (max-width: 719px)"));
  expect(phone).toContain("grid-template-columns: minmax(0, 1fr) auto;");
  expect(phone).toContain("grid-template-columns: minmax(0, 1fr);");
  await openPage([docker({ name: "n".repeat(60), network: "w".repeat(60) })]);
  expect(screen.getByRole("heading", { level: 2 })).toHaveTextContent(
    "w".repeat(60),
  );
});

test("a long host name keeps to one line and carries its whole self as a title", async () => {
  const name = "production-database-replica-in-the-far-cupboard-01";
  await openPage([docker({ name })]);
  const link = row(name).querySelector(".hrow .name a");
  expect(link).toHaveAttribute("title", name);
  const plain = css.replace(/\s+/g, " ");
  const rule =
    /\.hosts-page \.hrow \.name a \{([^}]*)\}/.exec(plain)?.[1] ?? "";
  expect(rule).toMatch(/overflow: hidden;/);
  expect(rule).toMatch(/text-overflow: ellipsis;/);
  expect(rule).toMatch(/white-space: nowrap;/);
  expect(rule).not.toMatch(/overflow-wrap: anywhere/);
});
