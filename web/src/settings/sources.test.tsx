import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/preact";
import { expect, test } from "vitest";

import { App } from "../app";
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
  window.history.replaceState(null, "", "/settings/sources");
  render(<App />);
  await screen.findByRole("heading", { level: 1, name: "Sources" });
  await screen.findByRole("heading", { level: 2, name: "Home Assistant" });
  return fetched;
}

function row(name: string): HTMLElement {
  const list = screen.getByRole("list", { name: "Sources" });
  const found = within(list)
    .getAllByRole("listitem")
    .find((item) => within(item).queryAllByText(name).length > 0);
  if (found === undefined) throw new Error(`no source row for ${name}`);
  return found;
}

function passed() {
  return { body: { outcome: "passed", part: null, sentence: null } };
}

test("lists both sources with their states and never a token", async () => {
  await openPage([docker(), home({ state: "unreachable", error: "Down." })]);
  const local = row("nas");
  expect(within(local).getByText("Docker")).toBeInTheDocument();
  expect(within(local).getByText("Healthy")).toBeInTheDocument();
  const ha = row("Home Assistant");
  expect(within(ha).getAllByText("Home Assistant")).toHaveLength(2);
  expect(within(ha).getByText("Unreachable")).toBeInTheDocument();
  expect(within(ha).getByText("Down.")).toBeInTheDocument();
  expect(within(ha).getByText(URL_)).toBeInTheDocument();
  expect(within(ha).getByText("Token set")).toBeInTheDocument();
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
  const local = row("nas");
  const names = within(local)
    .getAllByRole("button")
    .map((b) => b.getAttribute("aria-label"));
  expect(names).toEqual(["Turn off nas"]);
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
  press("Add Home Assistant");
  expect(await screen.findByText("Home Assistant is added.")).toBeVisible();
  expect(fetched.to("POST /api/sources/home-assistant")[0]?.body).toEqual({
    url: URL_,
    token: TOKEN,
  });
  expect(within(row("Home Assistant")).getByText(URL_)).toBeInTheDocument();
  // Added, so the form gives way to the source.
  expect(screen.queryByRole("form", { name: "Add Home Assistant" })).toBeNull();
  expect(document.body.innerHTML).not.toContain(TOKEN);
  expect(fetched.to("GET /api/sources")).toHaveLength(1);
});

test("a name typed for the new source goes with it", async () => {
  const fetched = await openPage([], {
    "POST /api/sources/home-assistant": {
      status: 201,
      body: home({ name: "Cabin" }),
    },
  });
  fill("Name", "  Cabin ");
  fill("Address", URL_);
  fireEvent.input(screen.getByLabelText("Access token"), {
    target: { value: TOKEN },
  });
  press("Add Home Assistant");
  await screen.findByText("Cabin is added.");
  expect(fetched.to("POST /api/sources/home-assistant")[0]?.body).toEqual({
    name: "Cabin",
    url: URL_,
    token: TOKEN,
  });
});

test("a passing test's result goes when the address or the token is edited", async () => {
  await openPage([], {
    "POST /api/sources/home-assistant/test": passed(),
  });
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
  fill("Address", URL_);
  const token = screen.getByLabelText("Access token");
  fireEvent.input(token, { target: { value: TOKEN } });
  press("Add Home Assistant");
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
  fill("Address", "ftp://x");
  fireEvent.input(screen.getByLabelText("Access token"), {
    target: { value: TOKEN },
  });
  press("Add Home Assistant");
  expect(
    await screen.findByText("Must be an http or https address."),
  ).toBeInTheDocument();
});

test("offers to add Home Assistant only while there is none", async () => {
  await openPage([docker(), home()]);
  expect(screen.queryByRole("form", { name: "Add Home Assistant" })).toBeNull();
  expect(screen.getByText(/Home Assistant is already added/)).toBeVisible();
});

test("replaces the token without ever showing it", async () => {
  const fetched = await openPage([home()], {
    "PUT /api/sources/2/token": { body: { token_set: true } },
  });
  const ha = row("Home Assistant");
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
  const ha = row("Home Assistant");
  expect(within(ha).getByText("Old failure.")).toBeInTheDocument();
  press("Replace token of Home Assistant");
  fireEvent.input(within(ha).getByLabelText("New access token"), {
    target: { value: OTHER_TOKEN },
  });
  fireEvent.click(within(ha).getByRole("button", { name: "Replace token" }));
  expect(await screen.findByText("The token is replaced.")).toBeVisible();
  await waitFor(() => {
    expect(
      within(row("Home Assistant")).getByText("Healthy"),
    ).toBeInTheDocument();
  });
  expect(screen.queryByText("Old failure.")).toBeNull();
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
  const ha = row("Home Assistant");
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
  const ha = row("Home Assistant");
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
  const ha = row("Home Assistant");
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
  press("Change name of Home Assistant");
  const ha = row("Home Assistant");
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
  const ha = row("Home Assistant");
  press("Turn off Home Assistant");
  expect(await within(ha).findByText("Off")).toBeInTheDocument();
  press("Turn on Home Assistant");
  await waitFor(() => {
    expect(within(ha).getByText("Healthy")).toBeInTheDocument();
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
  press("Remove Home Assistant");
  expect(fetched.to("DELETE /api/sources/2")).toHaveLength(0);
  expect(
    screen.getByText(/every issue found in them are deleted/),
  ).toBeVisible();
  press("Remove the source");
  await waitFor(() => {
    expect(
      screen.getByRole("form", { name: "Add Home Assistant" }),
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
  expect(screen.getByText("<img src=x onerror=alert(1)>")).toBeInTheDocument();
  expect(screen.getByText("<b>refused</b>")).toBeInTheDocument();
  expect(screen.getByText("<script>alert(1)</script>")).toBeInTheDocument();
  expect(document.querySelector("img")).toBeNull();
  expect(
    screen
      .getByRole("list", { name: "Sources" })
      .querySelector("b:not(.channel-name)"),
  ).toBeNull();
});

test("says so when the sources cannot be read", async () => {
  stubApi(
    signedInRoutes({
      "GET /api/sources": { status: 500, body: { detail: "The hub failed." } },
    }),
  );
  window.history.replaceState(null, "", "/settings/sources");
  render(<App />);
  expect(await screen.findByText("The hub failed.")).toBeVisible();
});

test("the settings index links to the page", async () => {
  stubApi(signedInRoutes({}));
  window.history.replaceState(null, "", "/settings");
  render(<App />);
  const pages = await screen.findByRole("navigation", {
    name: "Settings pages",
  });
  expect(within(pages).getByRole("link", { name: "Sources" })).toHaveAttribute(
    "href",
    "/settings/sources",
  );
});

test("lists a Docker host with the other sources and offers to add one beside Home Assistant", async () => {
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
  const names = within(screen.getByRole("list", { name: "Sources" }))
    .getAllByRole("listitem")
    .map((item) => item.querySelector(".channel-name")?.textContent);
  expect(names).toEqual(["nas", "Home Assistant", "media-box"]);
  expect(within(row("media-box")).getByText("Docker")).toBeInTheDocument();
  const headings = screen
    .getAllByRole("heading", { level: 2 })
    .map((h) => h.textContent);
  expect(headings).toEqual(["Sources", "Home Assistant", "Docker hosts"]);
  expect(screen.getByRole("form", { name: "Add host" })).toBeInTheDocument();
});
