import { render, screen, within } from "@testing-library/preact";
import { expect, test } from "vitest";

import { App } from "../app";
import css from "../style.css?raw";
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
    pin: null,
    pin_origin: null,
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
    signedInRoutes({
      "GET /api/dashboard": dashboard(sources),
      [ISSUES]: { body: { issues: [], next: null } },
    }),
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

test("a stream says what it is pinned to and whether a suggestion set it", async () => {
  const hostile = "<img src=x onerror=alert(1)>";
  openHost("/hosts/3", [
    {
      ...DB,
      streams: [
        stream({ id: 21, name: "owned", pin: "ignore", pin_origin: "owner" }),
        stream({
          id: 22,
          name: "suggested",
          pin: "digest",
          pin_origin: "suggestion",
        }),
        stream({ id: 23, name: "plain" }),
        stream({ id: 24, name: hostile, pin: "alert", pin_origin: "owner" }),
      ],
    },
  ]);
  const rows = await screen.findAllByRole("listitem");
  const rowOf = (name: string) =>
    rows.find((r) => r.textContent.includes(name));
  expect(rowOf("owned")).toHaveTextContent("Pinned to Noise");
  expect(rowOf("owned")).not.toHaveTextContent("by a suggestion");
  expect(rowOf("suggested")).toHaveTextContent(
    "Pinned to Digest only by a suggestion",
  );
  expect(rowOf("plain")).not.toHaveTextContent("Pinned");
  expect(document.querySelector("img")).toBeNull();
});

test("a host's name from the API is text", async () => {
  const hostile = "<img src=x onerror=alert(1)>";
  openHost("/hosts/3", [{ ...DB, name: hostile, network: hostile }]);
  expect(
    await screen.findByRole("heading", { level: 1, name: hostile }),
  ).toBeInTheDocument();
  expect(document.querySelector("img")).toBeNull();
});

const H = 3_600_000;
const ISSUES = "GET /api/issues?source_id=3&status=open&limit=20";

function issue(overrides: Record<string, unknown> = {}) {
  return {
    id: 41,
    title: "Replication is falling further behind",
    kind: "log",
    status: "worse",
    hard_rule: false,
    level: 40,
    count: 89,
    first_seen_ms: Date.now() - 3 * H,
    last_seen_ms: Date.now() - 2 * MIN,
    source: { id: 3, name: "db-1" },
    stream: { id: 11, name: "postgres" },
    muted_until_ms: null,
    muted: false,
    pin: null,
    severity: "alert",
    stream_pin: null,
    stream_pin_origin: null,
    flapping: false,
    during_learning: false,
    alert_sent_ms: null,
    summary: "The standby is behind and the gap has grown for an hour.",
    fold: null,
    topic: null,
    related: 0,
    ...overrides,
  };
}

function openWith(routes: Parameters<typeof stubApi>[0]) {
  window.history.replaceState(null, "", "/hosts/3");
  const fetched = stubApi(
    signedInRoutes({ "GET /api/dashboard": dashboard([DB]), ...routes }),
  );
  render(<App />);
  return fetched;
}

test("a host shows its lane with the ticks and what the cells say", async () => {
  const now = Date.now();
  openWith({
    "GET /api/sources/lanes": {
      body: {
        first_hour_ms: Math.floor(now / H) * H - 71 * H,
        hours: 72,
        lanes: [
          {
            source_id: 3,
            events: Array.from({ length: 72 }, (_, i) => i),
            marks: Array.from({ length: 72 }, (_, i) =>
              i >= 69 ? "now" : null,
            ),
            need: { reason: "worse", title: "Replication", stream: "postgres" },
            can_wait: 0,
          },
        ],
      },
    },
    [ISSUES]: { body: { issues: [], next: null } },
  });
  const lane = await screen.findByRole("img", {
    name: "db-1 over the last three days: Worse, postgres",
  });
  const cells = lane.querySelectorAll(".cells i");
  expect(cells).toHaveLength(72);
  expect([...cells].slice(-3).every((c) => c.classList.contains("now"))).toBe(
    true,
  );
  const ticks = document.querySelector(".host-lane .ticks");
  expect(ticks?.lastElementChild).toHaveTextContent("now");
  expect(screen.getByText(/Each cell is an hour/)).toBeInTheDocument();
  expect(
    within(screen.getByRole("main")).getByRole("link", {
      name: "Manage this host",
    }),
  ).toHaveAttribute("href", "/hosts");
});

test("a host lists its open issues and links to all of them", async () => {
  const fetched = openWith({
    [ISSUES]: {
      body: {
        issues: [
          issue(),
          issue({
            id: 42,
            title: "Slow queries above two seconds",
            status: "open",
            severity: "digest",
            count: 6,
            stream: null,
            summary: null,
          }),
        ],
        next: null,
      },
    },
  });
  const section = await screen.findByRole("region", { name: "Open issues" });
  const first = await within(section).findByRole("link", {
    name: /Replication is falling further behind/,
  });
  expect(fetched.to(ISSUES)).toHaveLength(1);
  expect(fetched.calls.some((c) => c.path === ISSUES.slice(4))).toBe(true);
  expect(first).toHaveAttribute("href", "/issues/41");
  expect(within(first).getByText("Worse")).toHaveClass("state", "worse");
  expect(within(first).getByText("postgres")).toBeInTheDocument();
  expect(within(first).getByText("89")).toBeInTheDocument();
  expect(within(first).getByText("2 min ago")).toBeInTheDocument();
  const second = within(section).getByRole("link", { name: /Slow queries/ });
  expect(within(second).getByText("Digest")).toHaveClass("state", "quiet");
  expect(within(second).getByText("the whole host")).toBeInTheDocument();
  expect(
    within(section).getByRole("link", { name: "All issues on this host" }),
  ).toHaveAttribute("href", "/issues?source=3&status=all");
});

test("the host page's rows are styled under its own class", async () => {
  openWith({ [ISSUES]: { body: { issues: [issue()], next: null } } });
  const first = await screen.findByRole("link", {
    name: /Replication is falling further behind/,
  });
  expect(first.closest(".host-page")).not.toBeNull();
  const plain = css.replace(/\/\*[\s\S]*?\*\//g, "");
  // Every rule for these rows is under the page's class.
  for (const found of plain.matchAll(/([^{}]*)\.tr\.hiss[^{]*\{/g)) {
    expect(
      found[1]
        ?.trim()
        .split(/[\s,]+/)
        .at(-1),
    ).toBe(".host-page");
  }
  // The wrapper adds no box of its own, so the page's gaps stay as they were.
  expect(plain).toMatch(/\n\.host-page \{\s*display: contents;\s*\}/);
});

test("a host with nothing open says so", async () => {
  openWith({ [ISSUES]: { body: { issues: [], next: null } } });
  const section = await screen.findByRole("region", { name: "Open issues" });
  expect(
    await within(section).findByText("Nothing is open on this host."),
  ).toBeInTheDocument();
  expect(
    within(section).getByRole("link", { name: "All issues on this host" }),
  ).toBeInTheDocument();
});

test("a host whose issues or lane cannot be read still shows its streams", async () => {
  openWith({
    "GET /api/sources/lanes": { status: 500, body: { detail: "Busy." } },
    [ISSUES]: { status: 500, body: { detail: "The hub failed." } },
  });
  const section = await screen.findByRole("region", { name: "Open issues" });
  expect(await within(section).findByText("The hub failed.")).toBeVisible();
  expect(
    await screen.findByText("The host's activity could not be read."),
  ).toBeInTheDocument();
  expect(screen.getByRole("region", { name: "Streams" })).toBeInTheDocument();
});

test("an open issue's title shows its varying parts as chips", async () => {
  openWith({
    [ISSUES]: {
      body: {
        issues: [issue({ title: "Connection from <ip> refused <n> times" })],
        next: null,
      },
    },
  });
  const section = await screen.findByRole("region", { name: "Open issues" });
  const link = await within(section).findByRole("link", {
    name: /Connection from ip refused n times/,
  });
  const chips = Array.from(link.querySelectorAll(".t .tok"));
  expect(chips.map((c) => c.textContent)).toEqual(["ip", "n"]);
  expect(link).not.toHaveTextContent("<ip>");
});
