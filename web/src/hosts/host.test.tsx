import { render, screen, within } from "@testing-library/preact";
import { expect, test } from "vitest";

import { App } from "../app";
import { signedInRoutes, stubApi } from "../test-helpers";

const MIN = 60_000;

function stream(overrides: Record<string, unknown> = {}) {
  return {
    id: 11,
    name: "postgres",
    key: "postgres",
    state: "reading",
    events_per_hour: 1204,
    last_event_ms: Date.now() - 2_000,
    open_issues: 0,
    no_logs: null,
    error: null,
    ...overrides,
  };
}

function dashboard(sources: unknown[]) {
  return { body: { sources } };
}

const DB = {
  id: 3,
  name: "db-1",
  network: "Office",
  kind: "docker_agent",
  enabled: true,
  state: "attention",
  error: null,
  events_per_hour: 2311,
  last_read_ms: Date.now() - 2 * MIN,
  open_issues: 2,
  learning_until_ms: 0,
  streams: [
    stream({ state: "attention", open_issues: 2 }),
    stream({
      id: 12,
      name: "exporter",
      key: "exporter",
      state: "unread",
      events_per_hour: 0,
      last_event_ms: Date.now() - 22 * MIN,
      error: "The agent answered too slowly.",
    }),
    stream({
      id: 13,
      name: "relay",
      key: "relay",
      state: "no_logs",
      events_per_hour: 0,
      last_event_ms: null,
      no_logs: "logs unavailable: the none log driver cannot be read back",
    }),
    stream({ id: 14, name: "pgadmin", key: "pgadmin", state: "ignored" }),
    stream({ id: 15, name: "migrate", key: "migrate", state: "gone" }),
    stream({ id: 16, name: "cron", key: "cron", state: "silent" }),
  ],
};

function openHost(path: string, sources: unknown[] = [DB]) {
  window.history.replaceState(null, "", path);
  const fetched = stubApi(
    signedInRoutes({ "GET /api/dashboard": dashboard(sources) }),
  );
  render(<App />);
  return fetched;
}

test("a host shows its name, state and every stream with what it shows", async () => {
  openHost("/hosts/3");
  expect(
    await screen.findByRole("heading", { level: 1, name: "db-1" }),
  ).toBeInTheDocument();
  expect(document.title).toBe("db-1 · Panoptes");
  const main = screen.getByRole("main");
  expect(within(main).getByRole("link", { name: "Hosts" })).toHaveAttribute(
    "href",
    "/hosts",
  );
  expect(within(main).getByText("Office")).toBeInTheDocument();
  const head = screen.getByRole("heading", { level: 1 }).parentElement;
  expect(within(head as HTMLElement).getByText("Attention")).toHaveClass(
    "state",
    "new",
  );

  const streams = screen.getByRole("region", { name: "Streams" });
  const row = (name: string) =>
    within(streams).getByRole("link", { name: new RegExp(`^${name}`) });
  for (const [name, id, word, mark] of [
    ["postgres", 11, "Attention", "new"],
    ["exporter", 12, "Not read", "new"],
    ["relay", 13, "No logs", "quiet"],
    ["pgadmin", 14, "Ignored", "quiet"],
    ["migrate", 15, "Gone", "quiet"],
    ["cron", 16, "Silent", "quiet"],
  ] as const) {
    const link = row(name);
    expect(link).toHaveAttribute("href", `/logs?stream=${String(id)}`);
    expect(within(link).getByText(word)).toHaveClass("state", mark);
  }
  expect(within(row("postgres")).getByText("1,204")).toBeInTheDocument();
  expect(within(row("postgres")).getByText("2 s ago")).toBeInTheDocument();
  expect(within(row("exporter")).getByText("22 min ago")).toBeInTheDocument();
  expect(
    within(row("exporter")).getByText("The agent answered too slowly."),
  ).toHaveClass("problem");
  expect(within(row("relay")).getByText("Never")).toBeInTheDocument();
  expect(within(row("relay")).getByText(/none log driver/)).toBeInTheDocument();
});

test("a host with an error says why, and a host with no streams says so", async () => {
  openHost("/hosts/3", [
    {
      ...DB,
      state: "unreachable",
      error: "Cannot connect to the agent.",
      streams: [],
    },
  ]);
  await screen.findByRole("heading", { level: 1, name: "db-1" });
  expect(screen.getByText("Unreachable")).toHaveClass("state", "down");
  expect(screen.getByText("Cannot connect to the agent.")).toBeInTheDocument();
  expect(screen.getByText("No streams yet.")).toBeInTheDocument();
});

test("the crumbs end at Hosts while the host is read and when the read fails", async () => {
  for (const reply of [
    { hang: true },
    { status: 500, body: { detail: "Busy." } },
  ]) {
    window.history.replaceState(null, "", "/hosts/3");
    stubApi(signedInRoutes({ "GET /api/dashboard": reply }));
    const { unmount } = render(<App />);
    const crumbs = await screen.findByRole("navigation", {
      name: "Breadcrumb",
    });
    if (reply.status === 500) await screen.findByRole("alert");
    expect(crumbs.textContent).toBe("Hosts");
    unmount();
  }
});

test("an unknown host says so and links to the hosts", async () => {
  openHost("/hosts/99");
  expect(
    await screen.findByRole("heading", { level: 1, name: "No such host" }),
  ).toBeInTheDocument();
  expect(
    within(screen.getByRole("main")).getByRole("link", { name: "Hosts" }),
  ).toHaveAttribute("href", "/hosts");
});

test("a host's name from the API is text", async () => {
  const hostile = "<img src=x onerror=alert(1)>";
  openHost("/hosts/3", [{ ...DB, name: hostile, network: hostile }]);
  expect(
    await screen.findByRole("heading", { level: 1, name: hostile }),
  ).toBeInTheDocument();
  expect(document.querySelector("img")).toBeNull();
});
