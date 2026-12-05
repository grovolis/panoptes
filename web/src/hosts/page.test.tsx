import { fireEvent, render, screen, within } from "@testing-library/preact";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { App } from "../app";
import { hoursSince } from "../issues/hours";
import { KEYS } from "../issues/keys";
import css from "../style.css?raw";
import { deletedClassesIn, signedInRoutes, stubApi } from "../test-helpers";

// Thursday 3 December 2026 at 22:47.
const H = 3_600_000;
const NOW = new Date(2026, 11, 3, 22, 47).getTime();
const at = (day: number, hour: number, minute = 0) =>
  new Date(2026, day <= 3 ? 11 : 10, day, hour, minute).getTime();
const FIRST_READ = new Date(2026, 9, 14, 10, 10).getTime();

type Routes = Parameters<typeof stubApi>[0];

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  vi.setSystemTime(NOW);
});

afterEach(() => {
  vi.useRealTimers();
  window.localStorage.clear();
});

function source(
  id: number,
  name: string,
  overrides: Record<string, unknown> = {},
) {
  return {
    id,
    kind: "docker_agent",
    name,
    network: "Office",
    enabled: true,
    url: null,
    token_set: null,
    state: "healthy",
    error: null,
    learning_until_ms: 0,
    host: {
      state: "paired",
      address: "192.0.2.11",
      port: 7267,
      fingerprint: null,
      docker_api: null,
    },
    ...overrides,
  };
}

function stream(
  id: number,
  name: string,
  overrides: Record<string, unknown> = {},
) {
  return {
    id,
    name,
    key: `name:${name}`,
    state: "reading",
    events_per_hour: 10,
    last_event_ms: at(3, 22, 46),
    open_issues: 0,
    no_logs: null,
    error: null,
    pin: null,
    pin_origin: null,
    image: `${name}:1.0`,
    version: null,
    first_seen_ms: FIRST_READ,
    last_listed_ms: NOW,
    ...overrides,
  };
}

function view(
  id: number,
  name: string,
  streams: unknown[],
  overrides: Record<string, unknown> = {},
) {
  return {
    id,
    name,
    network: "Office",
    kind: "docker_agent",
    enabled: true,
    state: "healthy",
    error: null,
    events_per_hour: 2446,
    last_read_ms: NOW,
    open_issues: 0,
    learning_until_ms: 0,
    created_ms: new Date(2026, 9, 14, 10, 0).getTime(),
    versions: { docker: "27.3", kernel: "6.12.8" },
    streams,
    ...overrides,
  };
}

const DB_STREAMS = [
  stream(1, "postgres", {
    events_per_hour: 1480,
    open_issues: 12,
    image: "postgres:17.7",
  }),
  stream(2, "exporter", { events_per_hour: 40, first_seen_ms: at(30, 11, 20) }),
  stream(3, "wal-archiver", {
    state: "silent",
    events_per_hour: 0,
    open_issues: 1,
    last_event_ms: at(27, 21, 2),
  }),
  stream(4, "pgadmin", {
    state: "gone",
    events_per_hour: 0,
    last_event_ms: at(1, 16, 40),
  }),
  stream(5, "runner", { events_per_hour: 14 }),
];

function lanes(marks: Record<number, Record<number, string>> = {}) {
  const first = at(30, 23);
  return {
    body: {
      first_hour_ms: first,
      hours: 72,
      lanes: [1, 2].map((id) => ({
        source_id: id,
        events: [],
        marks: Array.from({ length: 72 }, (_, i) => marks[id]?.[i] ?? null),
        need: null,
        can_wait: id === 2 ? 3 : 0,
      })),
    },
  };
}

const ROUTINES = {
  body: {
    from_ms: at(27, 0),
    now_ms: NOW,
    routines: [
      {
        id: 7,
        name: "Vacuum",
        stream: { id: 8, name: "vacuum" },
        schedule: {
          period_minutes: 1440,
          weekdays: 127,
          phase_minute: 210,
          tolerance_minutes: 5,
        },
        usual_minutes: 1,
        long_minutes: 1,
        on_miss: "digest",
        runs: [27, 28, 29, 30, 1, 2, 3].map((d) => ({
          slot_ms: at(d, 3, 30),
          start_ms: at(d, 3, 30),
          end_ms: at(d, 3, 31),
          state: "ok",
        })),
        last_run: null,
        issue: null,
      },
    ],
    offered: [
      {
        suggestion_id: 4,
        name: "Backup",
        stream: { id: 2, name: "backup" },
        schedule: {
          period_minutes: 1440,
          weekdays: 127,
          phase_minute: 19 * 60 + 10,
          tolerance_minutes: 10,
        },
      },
    ],
  },
};

const CHANGES = {
  body: {
    changes: [
      {
        at_ms: at(3, 2, 14),
        kind: "created",
        first: false,
        stream: { id: 5, name: "runner" },
        image: "runner:2",
        from: null,
        to: null,
      },
      {
        at_ms: at(30, 11, 20),
        kind: "created",
        first: true,
        stream: { id: 2, name: "exporter" },
        image: "exporter:0.15",
        from: null,
        to: null,
      },
    ],
  },
};

async function openAt(path: string, routes: Routes = {}) {
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/sources": {
        body: {
          sources: [
            source(1, "db-1"),
            source(2, "web-1"),
            source(3, "files-1", {
              network: "Warehouse",
              kind: "docker_local",
              host: null,
            }),
          ],
        },
      },
      "GET /api/dashboard": {
        body: {
          sources: [
            view(1, "db-1", DB_STREAMS),
            view(
              2,
              "web-1",
              [
                stream(11, "app", { first_seen_ms: at(2, 9) }),
                stream(12, "worker"),
              ],
              {
                events_per_hour: 904,
              },
            ),
            view(3, "files-1", [], {
              kind: "docker_local",
              network: "Warehouse",
              events_per_hour: 0,
            }),
          ],
        },
      },
      "GET /api/sources/lanes": lanes(),
      "GET /api/sources/reach": {
        body: {
          from_ms: at(27, 0),
          now_ms: NOW,
          hosts: [
            { source_id: 1, outages: [], maintenance: [] },
            {
              source_id: 2,
              outages: [{ start_ms: at(1, 9, 20), end_ms: at(1, 10) }],
              maintenance: [{ start_ms: at(2, 2), end_ms: at(2, 2, 20) }],
            },
            { source_id: 3, outages: [], maintenance: [] },
          ],
        },
      },
      "GET /api/sources/1/changes": CHANGES,
      "GET /api/sources/1/routines": ROUTINES,
      "GET /api/sources/2/routines": {
        body: { from_ms: at(27, 0), now_ms: NOW, routines: [], offered: [] },
      },
      "GET /api/sources/3/routines": { status: 500, body: { detail: "Busy." } },
      "GET /api/sources/2/changes": { body: { changes: [] } },
      "GET /api/sources/3/changes": { status: 500, body: { detail: "Busy." } },
      ...routes,
    }),
  );
  window.history.replaceState(null, "", path);
  render(<App />);
  await screen.findAllByRole("button", { name: "Add a host" });
  return fetched;
}

function host(): HTMLElement {
  const found = document.querySelector<HTMLElement>(".hp-host");
  if (found === null) throw new Error("no host shown");
  return found;
}

function rosterButton(name: string): HTMLElement {
  const found = [...document.querySelectorAll<HTMLElement>(".hp-h")].find(
    (b) => b.querySelector("b")?.textContent === name,
  );
  if (found === undefined) throw new Error(`no host ${name}`);
  return found;
}

function serviceNames(): string[] {
  return [...host().querySelectorAll(".hp-svc span")].map((s) => s.textContent);
}

test("the title says every host is read, and the sentence what is new, silent or gone", async () => {
  await openAt("/hosts");
  expect(
    await screen.findByRole("heading", {
      level: 1,
      name: "Every host is being read.",
    }),
  ).toBeInTheDocument();
  const sum = document.querySelector(".hp-sum");
  await vi.waitFor(() => {
    expect(sum).toHaveTextContent(
      "3 hosts and 7 services on 2 networks. 2 services are new this week, 1 is silent and 1 is gone; web-1 was out of reach for 40 minutes on Tuesday.",
    );
  });
  expect(
    [...(sum?.querySelectorAll("b") ?? [])].map((b) => b.textContent),
  ).toEqual(["2 services are new", "1 is silent", "1 is gone"]);
  expect(document.title).toContain("Hosts");
  expect(deletedClassesIn()).toEqual([]);
});

test("the roster notes what is new, silent or gone on each host, and an outage that is over", async () => {
  await openAt("/hosts");
  await vi.waitFor(() => {
    expect(rosterButton("db-1").querySelector(".hp-notes")).toHaveTextContent(
      "1 new1 silent1 gone",
    );
  });
  expect(
    within(rosterButton("db-1")).getByText(
      "Docker, through an agent, 5 services",
    ),
  ).toBeInTheDocument();
  const web = rosterButton("web-1");
  expect(within(web).getByText("1 new")).toHaveClass("hp-note", "new");
  expect(within(web).getByText("out of reach on Tuesday")).toBeInTheDocument();
  expect(within(web).getByText("Quiet, 3 can wait")).toHaveClass("hp-state");
  expect(rosterButton("files-1").querySelector(".hp-notes")).toBeNull();
  expect(rosterButton("db-1")).toHaveAttribute("aria-pressed", "true");
});

test("the chosen host shows its figures, its reach and its services", async () => {
  await openAt("/hosts");
  await vi.waitFor(() => {
    expect(serviceNames()).toHaveLength(5);
  });
  const shown = host();
  expect(
    within(shown).getByRole("heading", { level: 2, name: "db-1" }),
  ).toBeInTheDocument();
  expect(
    within(shown).getByText(
      "Docker, through an agent on the Office network. Docker 27.3, kernel 6.12.8.",
    ),
  ).toBeInTheDocument();
  const facts = [...shown.querySelectorAll(".hp-facts > div")].map(
    (d) => d.textContent,
  );
  expect(facts).toEqual([
    "22:47Last read",
    "2,446Lines an hour",
    "5, 1 silentServices",
    "14 OctoberWatched since",
  ]);
  expect(
    within(shown).getByRole("img", {
      name: "db-1: In reach all week.",
    }),
  ).toBeInTheDocument();
  expect(shown.querySelector(".hp-tail")).toHaveTextContent(
    "In reach all week",
  );
  expect(
    [...shown.querySelectorAll(".hp-day")].map((d) => d.textContent),
  ).toEqual(["Fri", "Sat", "Sun", "Mon", "Tue", "Wed", "Thu"]);
  // What changed or went silent first, then by open issues and lines.
  await vi.waitFor(() => {
    expect(serviceNames()).toEqual([
      "wal-archiver",
      "exporter",
      "runner",
      "pgadmin",
      "postgres",
    ]);
  });
  const states = [...shown.querySelectorAll(".hp-st")].map((s) => [
    s.textContent,
    s.className,
  ]);
  expect(states).toEqual([
    ["Silent for 6 days", "hp-st silent"],
    ["New since Monday", "hp-st new"],
    ["Recreated today", "hp-st new"],
    ["Gone", "hp-st gone"],
    ["Logging", "hp-st log"],
  ]);
  const postgres = within(shown).getByRole("link", { name: "postgres" });
  expect(postgres).toHaveAttribute("href", "/logs?stream=1");
  expect(postgres.closest("td")).toHaveTextContent("postgrespostgres:17.7");
  expect(
    within(shown).getByRole("link", { name: "12 open issues of postgres" }),
  ).toHaveAttribute("href", "/issues?view=table&stream=1");
  expect(shown.querySelector("tr.hp-gone")).toHaveTextContent("pgadmin");
  const times = [...shown.querySelectorAll(".hp-last time")].map(
    (t) => t.textContent,
  );
  expect(times).toEqual(["Fri 21:02", "22:46", "22:46", "Tue 16:40", "22:46"]);
  // The last line's text ships later.
  expect(
    within(shown)
      .getAllByRole("columnheader")
      .map((c) => c.textContent),
  ).toEqual([
    "Service",
    "State",
    "Lines an hour",
    "Open issues",
    "Last 7 days",
    "Last line",
  ]);
});

test("each service's last seven days are a bar a day, from one read of the host's hours", async () => {
  // From Friday's midnight to the current hour, 22:00 today: 6 * 24 + 23,
  // and one more where the hub's hours begin half an hour before midnight.
  const hours = hoursSince(NOW, 7);
  const first = NOW - (NOW % H) - (hours - 1) * H;
  const events = (byDay: number[]) =>
    Array.from({ length: hours }, (_, i) =>
      i % 24 === 12 ? (byDay[Math.floor(i / 24)] ?? 0) : 0,
    );
  const fetched = await openAt("/hosts", {
    "GET /api/sources/1/hours": {
      body: {
        first_hour_ms: first,
        hours,
        streams: [
          { id: 1, events: events([5, 6, 5, 6, 7, 7, 9]) },
          { id: 5, events: events([0, 0, 0, 0, 0, 0, 0]) },
        ],
      },
    },
  });
  const postgres = await screen.findByRole("img", {
    name: "45 lines on 7 days of the last 7",
  });
  expect(
    [...postgres.querySelectorAll<HTMLElement>("i")].map((i) => i.style.height),
  ).toEqual(["10px", "12px", "10px", "12px", "14px", "14px", "18px"]);
  const quiet = screen.getAllByRole("img", {
    name: "No lines in the last 7 days",
  });
  expect(quiet.length).toBeGreaterThan(0);
  expect(quiet[0]?.querySelector("i")?.className).toBe("z");
  expect(
    fetched.calls
      .filter((c) => c.path.startsWith("/api/sources/1/hours"))
      .map((c) => c.path),
  ).toEqual([`/api/sources/1/hours?hours=${String(hours)}`]);
});

test("the services can be narrowed to those that changed or went silent, and sorted", async () => {
  await openAt("/hosts");
  await vi.waitFor(() => {
    expect(serviceNames()).toHaveLength(5);
  });
  const all = screen.getByRole("button", { name: "All 5" });
  const looked = await screen.findByRole("button", {
    name: "Changed or silent 4",
  });
  expect(all).toHaveAttribute("aria-pressed", "true");
  fireEvent.click(looked);
  expect(looked).toHaveAttribute("aria-pressed", "true");
  expect(serviceNames()).not.toContain("postgres");
  fireEvent.click(all);
  const byName = screen.getByRole("button", { name: "Service" });
  fireEvent.click(byName);
  expect(byName.closest("th")).toHaveAttribute("aria-sort", "ascending");
  expect(serviceNames()).toEqual([
    "exporter",
    "pgadmin",
    "postgres",
    "runner",
    "wal-archiver",
  ]);
  fireEvent.click(byName);
  expect(byName.closest("th")).toHaveAttribute("aria-sort", "descending");
  const byRate = screen.getByRole("button", { name: "Lines an hour" });
  fireEvent.click(byRate);
  expect(byRate.closest("th")).toHaveAttribute("aria-sort", "descending");
  expect(byName.closest("th")).not.toHaveAttribute("aria-sort");
  expect(serviceNames()[0]).toBe("postgres");
});

test("what changed on the host is listed, newest first, in words", async () => {
  await openAt("/hosts");
  const items = await vi.waitFor(() => {
    const found = [...host().querySelectorAll(".hp-changes li")];
    expect(found).toHaveLength(2);
    return found;
  });
  expect(items.map((li) => li.textContent)).toEqual([
    "Today 02:14runner was recreatedA new container in its place, from runner:2.",
    "Mon 11:20exporter appearedA new container, watched from its first line.",
  ]);
});

test("a host is chosen by its address, and the keys move between hosts", async () => {
  await openAt("/hosts/2");
  await vi.waitFor(() => {
    expect(rosterButton("web-1")).toHaveAttribute("aria-pressed", "true");
  });
  const shown = host();
  expect(
    within(shown).getByRole("img", {
      name: "web-1: Out of reach for 40 minutes on Tuesday, with maintenance.",
    }),
  ).toBeInTheDocument();
  expect(
    await within(shown).findByText("Nothing changed in what it runs."),
  ).toBeInTheDocument();
  fireEvent.keyDown(document.body, { key: "j" });
  expect(window.location.pathname).toBe("/hosts/3");
  expect(rosterButton("files-1")).toHaveFocus();
  expect(
    await within(host()).findByText("What changed could not be read."),
  ).toBeInTheDocument();
  expect(within(host()).getByText("No services yet.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /^All/ })).toBeNull();
  fireEvent.keyDown(document.body, { key: "k" });
  fireEvent.keyDown(document.body, { key: "k" });
  fireEvent.keyDown(document.body, { key: "k" });
  expect(window.location.pathname).toBe("/hosts/1");
  // Not while typing, nor with a modifier.
  fireEvent.keyDown(document.body, { key: "j", ctrlKey: true });
  expect(window.location.pathname).toBe("/hosts/1");
});

test("the keys stay off when the owner turned them off, and an unknown host shows the first", async () => {
  window.localStorage.setItem(KEYS, "off");
  await openAt("/hosts/99");
  await vi.waitFor(() => {
    expect(rosterButton("db-1")).toHaveAttribute("aria-pressed", "true");
  });
  fireEvent.keyDown(document.body, { key: "j" });
  expect(window.location.pathname).toBe("/hosts/99");
});

test("a hub with no hosts says so and offers to add one", async () => {
  await openAt("/hosts", {
    "GET /api/sources": { body: { sources: [] } },
    "GET /api/dashboard": { body: { sources: [] } },
  });
  expect(
    await screen.findByRole("heading", { level: 1, name: "No hosts yet." }),
  ).toBeInTheDocument();
  expect(
    screen.getByText("No hosts yet. Add one to start watching its logs."),
  ).toBeInTheDocument();
  expect(screen.getAllByRole("button", { name: "Add a host" })).toHaveLength(2);
});

test("the page keeps to the window on a phone: the table scrolls inside its box", () => {
  const plain = css.replace(/\s+/g, " ");
  expect(plain).toMatch(/\.hp-tablewrap \{ overflow-x: auto; \}/);
  expect(plain).toMatch(
    /@media \(max-width: 1180px\) \{ \.hp-split \{ grid-template-columns: minmax\(0, 1fr\); \}/,
  );
});

test("the routines it has learned are listed with their dots, then those offered", async () => {
  await openAt("/hosts");
  const items = await vi.waitFor(() => {
    const found = [...host().querySelectorAll(".hp-routines li")];
    expect(found).toHaveLength(2);
    return found;
  });
  expect(items.map((li) => li.textContent)).toEqual([
    "Vacuum, every night at 03:30Ran 7 of the last 7 nights",
    "Backup, every evening at about 19:10Offered on the Learning page",
  ]);
  expect(
    within(host()).getByRole("img", { name: "Ran on 7 of the last 7 days" }),
  ).toBeInTheDocument();
});

test("a routine is renamed, told at once of a miss, and forgotten", async () => {
  const fetched = await openAt("/hosts", {
    "PATCH /api/routines/7": { status: 204 },
    "DELETE /api/routines/7": { status: 204 },
  });
  fireEvent.click(
    await within(host()).findByRole("button", {
      name: "Vacuum, every night at 03:30",
    }),
  );
  fireEvent.input(within(host()).getByLabelText("Name"), {
    target: { value: "Nightly vacuum" },
  });
  fireEvent.change(within(host()).getByLabelText("When a run does not come"), {
    target: { value: "alert" },
  });
  fireEvent.click(within(host()).getByRole("button", { name: "Save" }));
  await vi.waitFor(() => {
    expect(fetched.calls.find((c) => c.method === "PATCH")?.body).toEqual({
      name: "Nightly vacuum",
      on_miss: "alert",
    });
  });
  fireEvent.click(
    await within(host()).findByRole("button", {
      name: "Vacuum, every night at 03:30",
    }),
  );
  fireEvent.click(
    within(host()).getByRole("button", { name: "Forget this routine" }),
  );
  // It leaves the list at once, and is forgotten once its Undo has gone.
  await vi.waitFor(() => {
    expect(
      within(host()).queryByRole("button", {
        name: "Vacuum, every night at 03:30",
      }),
    ).toBeNull();
  });
  expect(await screen.findByText("Routine forgotten.")).toBeInTheDocument();
  expect(fetched.calls.some((c) => c.method === "DELETE")).toBe(false);
  await vi.advanceTimersByTimeAsync(10_000);
  await vi.waitFor(() => {
    expect(fetched.calls.some((c) => c.method === "DELETE")).toBe(true);
  });
});

test("forgetting a routine is undone from its toast, and nothing is deleted", async () => {
  const fetched = await openAt("/hosts", {
    "DELETE /api/routines/7": { status: 204 },
  });
  fireEvent.click(
    await within(host()).findByRole("button", {
      name: "Vacuum, every night at 03:30",
    }),
  );
  fireEvent.click(
    within(host()).getByRole("button", { name: "Forget this routine" }),
  );
  fireEvent.click(await screen.findByRole("button", { name: "Undo" }));
  expect(
    await within(host()).findByRole("button", {
      name: "Vacuum, every night at 03:30",
    }),
  ).toBeInTheDocument();
  await vi.advanceTimersByTimeAsync(11_000);
  expect(fetched.calls.some((c) => c.method === "DELETE")).toBe(false);
});

test("a host without routines says so, and one whose routines fail says that", async () => {
  await openAt("/hosts/2");
  expect(
    await within(host()).findByText(
      /^None yet\. A job that logs on a schedule/,
    ),
  ).toBeInTheDocument();
  fireEvent.keyDown(document.body, { key: "j" });
  expect(
    await within(host()).findByText("The routines could not be read."),
  ).toBeInTheDocument();
});
