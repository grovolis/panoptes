import {
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/preact";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { App } from "../app";
import { KEYS } from "../issues/keys";
import { forgetKept } from "../kept";
import css from "../style.css?raw";
import {
  deletedClassesIn,
  focusMoves,
  selectsOutOfSystem,
  signedInRoutes,
  stubApi,
} from "../test-helpers";

// Thursday 3 December 2026 at 22:47.
const H = 3_600_000;
const NOW = new Date(2026, 11, 3, 22, 47).getTime();
const HOUR = NOW - (NOW % H);
// The hub's hours over the 30 days, the current one last.
const HOURS = 721;
const FIRST_HOUR = HOUR - (HOURS - 1) * H;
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
    first_read_ms: new Date(2026, 9, 14, 10, 0).getTime(),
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
    gone: false,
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
    first_read_ms: new Date(2026, 9, 14, 10, 0).getTime(),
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
    gone: true,
    events_per_hour: 0,
    open_issues: 1,
    last_event_ms: at(1, 16, 40),
    last_listed_ms: at(1, 16, 45),
  }),
  stream(5, "runner", { events_per_hour: 14 }),
  // Gone three weeks ago, on 12 November: no longer anything of the host's.
  stream(6, "old-importer", {
    state: "gone",
    gone: true,
    events_per_hour: 0,
    last_event_ms: at(12, 7, 58),
    last_listed_ms: at(12, 8),
  }),
];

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
        at_ms: at(1, 16, 45),
        kind: "gone",
        first: false,
        stream: { id: 4, name: "pgadmin" },
        image: "pgadmin:1.0",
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

function troubleIssue(id: number, overrides: Record<string, unknown> = {}) {
  return {
    id,
    title: `issue ${String(id)}`,
    topic: null,
    kind: "log",
    level: 40,
    status: "open",
    bucket: "live",
    flapping: false,
    source: { id: 1, name: "db-1" },
    stream: { id: 1, name: "postgres" },
    seen: [],
    counts: [],
    baseline_per_hour: null,
    needs_from_ms: null,
    ...overrides,
  };
}

const TROUBLE = {
  body: {
    first_hour_ms: FIRST_HOUR,
    hours: HOURS,
    issues: [
      troubleIssue(41, {
        topic: "Database refuses connections",
        bucket: "needs",
        seen: [HOURS - 3, HOURS - 2, HOURS - 1],
        counts: [4, 9, 12],
        needs_from_ms: HOUR + 5 * 60_000,
      }),
      troubleIssue(42, {
        title: "upstream timed out",
        bucket: "wait",
        source: { id: 2, name: "web-1" },
        stream: { id: 11, name: "app" },
        seen: [HOURS - 6],
        counts: [3],
        baseline_per_hour: 3,
      }),
    ],
    more: 0,
    maintenance: [],
    services: 7,
  },
};

const UPDATES = {
  body: {
    since_ms: at(27, 0),
    now_ms: NOW,
    more: false,
    changes: [
      {
        kind: "service_updated",
        at_ms: at(3, 20, 14),
        source: { id: 1, name: "db-1" },
        stream: { id: 5, name: "runner" },
        issue_id: null,
        title: null,
        topic: null,
        bucket: null,
        reason: null,
        image: "runner:2",
        from: "1",
        to: "2",
        since_ms: null,
      },
      {
        kind: "issue_new",
        at_ms: at(3, 20, 30),
        source: { id: 1, name: "db-1" },
        stream: { id: 1, name: "postgres" },
        issue_id: 41,
        title: "issue 41",
        topic: null,
        bucket: "needs",
        reason: "new",
        image: null,
        from: null,
        to: null,
        since_ms: null,
      },
    ],
  },
};

function hoursOf(streams: Record<number, (i: number) => number>, n = 24) {
  return {
    body: {
      first_hour_ms: HOUR - (n - 1) * H,
      hours: n,
      streams: Object.entries(streams).map(([id, lines]) => ({
        id: Number(id),
        events: Array.from({ length: n }, (_, i) => lines(i)),
      })),
    },
  };
}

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
            view(1, "db-1", DB_STREAMS, { open_issues: 13 }),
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
      "GET /api/issues/trouble": TROUBLE,
      "GET /api/sources/lanes": {
        body: {
          first_hour_ms: HOUR,
          hours: 1,
          lanes: [1, 2, 3].map((id) => ({
            source_id: id,
            events: [0],
            marks: [null],
            need: null,
            can_wait: id === 2 ? 3 : 0,
          })),
        },
      },
      "GET /api/changes": UPDATES,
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

function matrix(): HTMLElement {
  const found = document.querySelector<HTMLElement>(".hs-matrix");
  if (found === null) throw new Error("no matrix");
  return found;
}

function row(name: string): HTMLElement {
  const found = [...matrix().querySelectorAll<HTMLElement>("[data-row]")].find(
    (of) => of.querySelector(".hs-name")?.textContent === name,
  );
  if (found === undefined) throw new Error(`no row ${name}`);
  return found;
}

function names(): string[] {
  return [...matrix().querySelectorAll("[data-row] .hs-name")].map(
    (a) => a.textContent,
  );
}

function pane(): HTMLElement {
  const found = document.querySelector<HTMLElement>("aside.pane");
  if (found === null) throw new Error("no pane");
  return found;
}

function strip(of: HTMLElement): HTMLElement {
  const found = of.querySelector<HTMLElement>(".cellstrip");
  if (found === null) throw new Error("no strip");
  return found;
}

async function settled() {
  await vi.waitFor(() => {
    expect(names()).toContain("postgres");
  });
}

function foldOf(name: string): HTMLElement {
  return screen.getByRole("button", {
    name: new RegExp(`^(Open|Fold) ${name}$`),
  });
}

async function openHost(name: string) {
  fireEvent.click(await screen.findByRole("button", { name: `Open ${name}` }));
}

test("a host that needs the owner starts open and the rest start folded", async () => {
  await openAt("/hosts");
  await settled();
  expect(screen.getByRole("button", { name: "Fold db-1" })).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  expect(screen.getByRole("button", { name: "Open web-1" })).toHaveAttribute(
    "aria-expanded",
    "false",
  );
  expect(screen.queryByRole("row", { name: /worker/ })).toBeNull();
});

test("an open host's services are a table with its columns named", async () => {
  await openAt("/hosts");
  await settled();
  const table = screen.getByRole("table", { name: "Services of db-1" });
  expect(
    within(table)
      .getAllByRole("columnheader")
      .map((th) => th.textContent),
  ).toEqual(["Service", "State", "Lines an hour", "Open", "Last 24 hours"]);
  fireEvent.click(screen.getByRole("button", { name: "7 days" }));
  expect(within(table).getAllByRole("columnheader").at(-1)).toHaveTextContent(
    "Last 7 days",
  );
});

test("the host of the chosen service is open", async () => {
  await openAt("/hosts/2/services/12");
  expect(await screen.findByRole("row", { name: /worker/ })).toHaveClass(
    "hs-sel",
  );
  // Closed, the pane leaves its host as it was, with the row to go back to.
  fireEvent.click(within(pane()).getByRole("button", { name: "Close" }));
  expect(foldOf("web-1")).toHaveAttribute("aria-expanded", "true");
  expect(
    within(row("worker")).getByRole("link", { name: "worker" }),
  ).toHaveFocus();
});

test("a host with no services says so", async () => {
  await openAt("/hosts");
  await settled();
  await openHost("files-1");
  expect(
    screen.getByText("Nothing is logging on files-1 yet."),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("table", { name: "Services of files-1" }),
  ).toBeNull();
});

test("a fold is kept for the visit, whatever is chosen or read since", async () => {
  await openAt("/hosts");
  await settled();
  fireEvent.click(foldOf("db-1"));
  expect(names()).not.toContain("postgres");
  // Its own line opens its pane, and leaves the fold as the owner put it.
  fireEvent.click(row("db-1"));
  expect(window.location.pathname).toBe("/hosts/1");
  expect(foldOf("db-1")).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(within(pane()).getByRole("button", { name: "Close" }));
  fireEvent.focus(window);
  await openHost("web-1");
  expect(names()).toEqual(["db-1", "web-1", "app", "worker", "files-1"]);
  // Not beyond it: opened anew, the hosts are as they start.
  cleanup();
  await openAt("/hosts");
  await settled();
  expect(foldOf("web-1")).toHaveAttribute("aria-expanded", "false");
});

test("a service opened from elsewhere on the page unfolds its host", async () => {
  await openAt("/hosts?period=30d");
  await settled();
  fireEvent.click(foldOf("db-1"));
  const lead = await screen.findByRole("region", { name: "Where it hurts" });
  fireEvent.click(within(lead).getByRole("link", { name: "postgres on db-1" }));
  await vi.waitFor(() => {
    expect(row("postgres")).toHaveClass("hs-sel");
  });
  // It is still the owner's to fold, and closing the pane then goes to the
  // host's own line, since the service's is out of sight.
  fireEvent.click(foldOf("db-1"));
  expect(names()).not.toContain("postgres");
  fireEvent.click(within(pane()).getByRole("button", { name: "Close" }));
  expect(within(row("db-1")).getByRole("link", { name: "db-1" })).toHaveFocus();
});

test("narrowed to what changed, a host shows what did, and says so when nothing has", async () => {
  await openAt("/hosts");
  await settled();
  fireEvent.click(screen.getByRole("button", { name: "Changed or silent 4" }));
  // A folded host would hide what the owner has just asked for.
  expect(names()).toEqual([
    "db-1",
    "wal-archiver",
    "exporter",
    "runner",
    "web-1",
    "app",
    "files-1",
  ]);
  fireEvent.click(screen.getByRole("button", { name: "All 6" }));
  expect(foldOf("web-1")).toHaveAttribute("aria-expanded", "false");
});

test("a host none of whose services changed says so when narrowed to those", async () => {
  await openAt("/hosts", {
    "GET /api/dashboard": {
      body: {
        sources: [
          view(1, "db-1", [stream(1, "postgres")]),
          view(2, "web-1", [
            stream(11, "app", { first_seen_ms: at(2, 9) }),
            stream(12, "worker"),
          ]),
        ],
      },
    },
  });
  await settled();
  fireEvent.click(screen.getByRole("button", { name: "Changed or silent 1" }));
  expect(
    screen.getByText("Nothing changed or went silent on db-1."),
  ).toBeInTheDocument();
});

test("a host's services are not said to be none before they are read", async () => {
  await openAt("/hosts", { "GET /api/dashboard": { hang: true } });
  await vi.waitFor(() => {
    expect(within(row("db-1")).getByText("Needs you")).toBeInTheDocument();
  });
  expect(screen.queryByText(/^Nothing is logging/)).toBeNull();
  expect(screen.queryByRole("button", { name: /^(Open|Fold) / })).toBeNull();
});

test("a state is a chip where it says something, and plain words where a service just logs", async () => {
  await openAt("/hosts");
  await settled();
  await openHost("web-1");
  const chipOf = (name: string, words: string) =>
    within(row(name)).getByText(words).closest(".chip");
  expect(chipOf("postgres", "Needs you")).toHaveClass("amber");
  expect(chipOf("exporter", "New since Monday")).toHaveClass("green");
  expect(chipOf("runner", "Updated today")).toHaveClass("green");
  const silent = chipOf("wal-archiver", "Silent for 6 days");
  expect(silent).not.toHaveClass("amber");
  expect(silent?.querySelector(".s-quiet > .mark")).not.toBeNull();
  expect(chipOf("worker", "Logging")).toBeNull();
  expect(chipOf("web-1", "Quiet, 3 can wait")).toBeInTheDocument();
});

test("opened again, the hosts are drawn from the last answer while they are read afresh", async () => {
  await openAt("/hosts");
  await settled();
  cleanup();

  const hang = { hang: true };
  await openAt("/hosts", {
    "GET /api/sources": hang,
    "GET /api/dashboard": hang,
    "GET /api/sources/reach": hang,
    "GET /api/issues/trouble": hang,
    "GET /api/sources/lanes": hang,
    "GET /api/changes": hang,
  });
  expect(names()).toContain("postgres");
  expect(screen.queryByText("Loading the hosts.")).toBeNull();
});

test("while the hosts are first read, their rows are held and a screen reader is told", async () => {
  stubApi(signedInRoutes({ "GET /api/sources": { hang: true } }));
  window.history.replaceState(null, "", "/hosts");
  render(<App />);
  const reading = await screen.findByText("Loading the hosts.");
  expect(reading).toHaveClass("sr");
  expect(reading.closest(".held")?.querySelectorAll(".held-shape").length).toBe(
    6,
  );
});

test("the heading says every host is read, and under it how the week has drifted", async () => {
  await openAt("/hosts");
  expect(
    await screen.findByRole("heading", {
      level: 1,
      name: "Every host is being read.",
    }),
  ).toBeInTheDocument();
  const sum = document.querySelector(".hs-lede");
  await vi.waitFor(() => {
    expect(sum).toHaveTextContent(
      "3 hosts and 6 services on 2 networks. 2 services are new this week, 1 is silent and 1 is gone; web-1 was out of reach for 40 minutes on Tuesday.",
    );
  });
  expect(
    [...(sum?.querySelectorAll("b") ?? [])].map((b) => b.textContent),
  ).toEqual(["2 services are new", "1 is silent", "1 is gone"]);
  expect(document.title).toContain("Hosts");
  expect(deletedClassesIn()).toEqual([]);
});

test("the heading names a host that is out of reach, or not being read", async () => {
  await openAt("/hosts", {
    "GET /api/sources": {
      body: {
        sources: [
          source(1, "db-1", { state: "unreachable", error: "No route." }),
          source(2, "web-1"),
        ],
      },
    },
  });
  expect(
    await screen.findByRole("heading", {
      level: 1,
      name: "db-1 is out of reach.",
    }),
  ).toBeInTheDocument();
  await openHost("db-1");
  expect(
    within(row("db-1")).getByText("Out of reach").closest(".chip"),
  ).toHaveClass("red");
  // What a host out of reach runs is not read, whatever it was doing.
  expect(within(row("postgres")).getByText("Not read")).toBeInTheDocument();
  expect(row("postgres").querySelector(".hs-num")).toHaveTextContent("");
});

test("each network has its hosts and each host its services, with their states and figures", async () => {
  await openAt("/hosts");
  await settled();
  await openHost("web-1");
  expect(
    within(matrix())
      .getAllByRole("heading", { level: 2 })
      .map((h) => h.textContent),
  ).toEqual(["Office", "Warehouse"]);
  expect(
    within(screen.getByRole("region", { name: "Office" }))
      .getAllByRole("heading", { level: 3 })
      .map((h) => h.textContent),
  ).toEqual(["db-1", "web-1"]);
  // A host that needs the owner leads its network.
  expect(names().filter((n) => n.includes("-1"))).toEqual([
    "db-1",
    "web-1",
    "files-1",
  ]);
  const db = row("db-1");
  // The services counted are those that are there.
  expect(within(db).getByText("4 services")).toBeInTheDocument();
  expect(db).toHaveTextContent("2,446 lines an hour");
  expect(
    within(db).getByRole("link", { name: "13 open issues on db-1" }),
  ).toHaveAttribute("href", "/issues?source=1");
  expect(within(row("files-1")).getByText("0 services")).toBeInTheDocument();

  // What needs the owner first, then what changed or went silent.
  expect(names().slice(1, names().indexOf("web-1"))).toEqual([
    "postgres",
    "wal-archiver",
    "exporter",
    "runner",
  ]);
  const states = names()
    .slice(1, 5)
    .map((name) => {
      return row(name).querySelectorAll("td")[1]?.textContent;
    });
  expect(states).toEqual([
    "Needs you",
    "Silent for 6 days",
    "New since Monday",
    "Updated today",
  ]);
  const postgres = row("postgres");
  expect(postgres).toHaveTextContent("postgres:17.7");
  expect(postgres.querySelector(".hs-num")).toHaveTextContent("1,480");
  expect(
    within(postgres).getByRole("link", {
      name: "12 open issues of postgres",
    }),
  ).toHaveAttribute("href", "/issues?stream=1");
  expect(
    within(row("postgres")).getByRole("link", { name: "postgres" }),
  ).toHaveAttribute("href", "/hosts/1/services/1");
});

test("a gone service is no row: those of the week fold into one line under their host", async () => {
  await openAt("/hosts");
  await settled();
  expect(names()).not.toContain("pgadmin");
  expect(names()).not.toContain("old-importer");
  const lines = () =>
    [...matrix().querySelectorAll<HTMLElement>("tr.hs-went")].map(
      (tr) => tr.textContent,
    );
  // One line, under the host that lost a service this week.
  expect(lines()).toEqual(["1 gone this week"]);
  const fold = screen.getByRole("button", { name: "1 gone this week" });
  expect(fold).toHaveAttribute("aria-expanded", "false");
  expect(fold.closest("tr")?.previousElementSibling).toBe(row("runner"));
  fireEvent.click(fold);
  expect(fold).toHaveAttribute("aria-expanded", "true");
  const gone = row("pgadmin");
  expect(gone).toHaveClass("hs-svc", "hs-gone");
  expect(gone.previousElementSibling).toBe(fold.closest("tr"));
  expect(gone).toHaveTextContent("pgadmin:1.0");
  expect(within(gone).getByText("Gone since Tuesday")).toHaveClass("s-aside");
  // Its issues stay until they resolve, so they can still be reached.
  expect(
    within(gone).getByRole("link", { name: "1 open issue of pgadmin" }),
  ).toHaveAttribute("href", "/issues?stream=4");
  expect(gone.querySelector(".cellstrip")).toBeNull();
  expect(within(gone).getByRole("link", { name: "pgadmin" })).toHaveAttribute(
    "href",
    "/hosts/1/services/4",
  );
  // What went before the week is not shown at all.
  expect(matrix()).not.toHaveTextContent("old-importer");
  fireEvent.click(fold);
  expect(names()).not.toContain("pgadmin");
  // The line folds away with its host's services.
  fireEvent.click(foldOf("db-1"));
  expect(lines()).toEqual([]);
  expect(deletedClassesIn()).toEqual([]);
});

test("a host left with only what went this week still unfolds to it", async () => {
  await openAt("/hosts", {
    "GET /api/dashboard": {
      body: {
        sources: [
          view(1, "db-1", [
            stream(4, "pgadmin", {
              state: "gone",
              gone: true,
              last_listed_ms: at(2, 9),
            }),
            stream(7, "seed-job", {
              state: "gone",
              gone: true,
              last_listed_ms: at(3, 9),
            }),
            // One the owner chose not to watch is no news when it goes.
            stream(8, "muted-job", {
              state: "ignored",
              gone: true,
              last_listed_ms: at(3, 10),
            }),
          ]),
        ],
      },
    },
  });
  await vi.waitFor(() => {
    expect(foldOf("db-1")).toHaveAttribute("aria-expanded", "true");
  });
  const fold = screen.getByRole("button", { name: "2 gone this week" });
  expect(row("db-1")).toHaveTextContent("0 services");
  expect(document.querySelector(".hs-lede")).toHaveTextContent(
    "3 hosts and 0 services on 2 networks. 2 services are gone; web-1 was",
  );
  // No service is there to choose between.
  expect(screen.queryByRole("group", { name: "Which services" })).toBeNull();
  fireEvent.click(fold);
  // The latest to go first.
  expect(names()).toEqual(["db-1", "seed-job", "pgadmin", "web-1", "files-1"]);
  expect(within(row("seed-job")).getByText("Gone since today")).toBeVisible();
});

test("a row's strip shades its trouble, in amber where it needed the owner, and a cell says what was in it", async () => {
  await openAt("/hosts");
  await settled();
  const cells = await vi.waitFor(() => {
    const found = [...strip(row("postgres")).children];
    expect(found[23]).toHaveClass("a3");
    return found;
  });
  expect(cells).toHaveLength(24);
  expect(cells[21]).toHaveClass("v3");
  expect(cells[22]).toHaveClass("v3");
  expect(cells[20]?.className).toBe("");
  expect(cells[23]).toHaveAttribute("href", "/issues?stream=1");
  expect(cells[23]).toHaveAttribute(
    "data-tip",
    "22:00. Database refuses connections",
  );
  expect(strip(row("postgres"))).toHaveAccessibleName(
    "postgres: Trouble in 3 of the last 24 hours, needs you.",
  );
  // The host's own strip is the highest of its services', with their updates.
  const host = [...strip(row("db-1")).children];
  expect(host[23]).toHaveClass("a3");
  expect(host[23]).toHaveAttribute("href", "/issues?source=1");
  expect(host[21]).toHaveClass("chg");
  expect(host[21]).toHaveAttribute(
    "data-tip",
    "20:00. runner updated 1 to 2. Database refuses connections",
  );
  expect(strip(row("runner")).children[21]).toHaveClass("chg");
  // At its usual rate, a known problem stays faint.
  await openHost("web-1");
  expect(strip(row("app")).children[18]).toHaveClass("v1");
  expect(strip(row("worker"))).toHaveAccessibleName(
    "worker: No trouble in the last 24 hours.",
  );
});

test("the period is kept in the query: 7 days are a cell for six hours, with outages and maintenance", async () => {
  await openAt("/hosts");
  await settled();
  expect(screen.getByRole("button", { name: "24 hours" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  fireEvent.click(screen.getByRole("button", { name: "7 days" }));
  expect(window.location.search).toBe("?period=7d");
  const cells = await vi.waitFor(() => {
    const found = [...strip(row("web-1")).children];
    expect(found).toHaveLength(28);
    return found;
  });
  expect(cells[17]).toHaveClass("down");
  expect(cells[17]).toHaveAttribute(
    "data-tip",
    "Tue 06:00 to 12:00. Out of reach for 40 minutes",
  );
  expect(cells[20]).toHaveClass("maint");
  // A row keeps the period in its address, and 24 hours is the plain one.
  expect(
    within(row("web-1")).getByRole("link", { name: "web-1" }),
  ).toHaveAttribute("href", "/hosts/2?period=7d");
  fireEvent.click(screen.getByRole("button", { name: "24 hours" }));
  expect(window.location.search).toBe("");
});

test("30 days name the one to watch, with how the others have gone, and show trouble only", async () => {
  await openAt("/hosts?period=30d&measure=volume");
  await settled();
  const lead = await screen.findByRole("region", { name: "Where it hurts" });
  expect(lead.querySelector(".hs-lead")).toHaveTextContent(
    "postgres on db-1 is the one to watch. It had trouble on 1 of the last 7 days.",
  );
  expect([...lead.querySelectorAll("li")].map((li) => li.textContent)).toEqual([
    "postgres on db-1Needs you",
    "app on web-1New this week",
  ]);
  expect(
    within(lead).getByRole("link", { name: "app on web-1" }),
  ).toHaveAttribute("href", "/hosts/2/services/11?period=30d&measure=volume");
  expect(lead).toHaveTextContent(
    "5 other services had no trouble in the last 30 days.",
  );
  expect(strip(row("postgres")).children).toHaveLength(30);
  expect(strip(row("postgres")).children[29]).toHaveClass("a3");
  // No lines are kept that far back, so the switch says so and stays off.
  expect(screen.getByRole("button", { name: "Volume" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Trouble" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  expect(
    screen.getByText(
      "Lines are kept by the hour for 7 days, so 30 days show trouble only.",
    ),
  ).toBeInTheDocument();
});

test("the trouble is asked no further back than the period shown", async () => {
  const fetched = await openAt("/hosts");
  await settled();
  const asked = () =>
    fetched.to("GET /api/issues/trouble").map((c) => c.path.split("=")[1]);
  expect(asked()).toEqual(["24"]);
  fireEvent.click(screen.getByRole("button", { name: "30 days" }));
  await vi.waitFor(() => {
    expect(asked()).toHaveLength(2);
  });
  // From the page's midnight 29 days back to the current hour.
  expect(Number(asked()[1])).toBeGreaterThan(29 * 24);
  expect(Number(asked()[1])).toBeLessThanOrEqual(HOURS);
});

test("the day's trouble says nothing of the 30 days while they are being read", async () => {
  const day = {
    body: {
      ...TROUBLE.body,
      first_hour_ms: HOUR - 23 * H,
      hours: 24,
      issues: [],
    },
  };
  await openAt("/hosts", {
    "GET /api/issues/trouble": (call) =>
      call.path.endsWith("=24") ? day : { hang: true },
  });
  fireEvent.click(screen.getByRole("button", { name: "30 days" }));
  expect(
    await screen.findByText("Reading the last 30 days."),
  ).toBeInTheDocument();
  expect(screen.queryByRole("region", { name: "Where it hurts" })).toBeNull();
});

test("a host the hub says needs the owner says so, whatever the trouble read holds", async () => {
  await openAt("/hosts", {
    "GET /api/issues/trouble": { body: { ...TROUBLE.body, issues: [] } },
    "GET /api/sources/lanes": {
      body: {
        first_hour_ms: HOUR,
        hours: 1,
        lanes: [
          {
            source_id: 2,
            events: [0],
            marks: [null],
            need: { reason: "new", title: "disk nearly full", stream: "app" },
            can_wait: 0,
          },
        ],
      },
    },
  });
  expect(
    (await within(row("web-1")).findByText("Needs you")).closest(".chip"),
  ).toHaveClass("amber");
  expect(foldOf("web-1")).toHaveAttribute("aria-expanded", "true");
  expect(within(row("db-1")).getByText("Quiet")).toHaveClass("s-quiet");
});

test("the lead is left out of the shorter periods, and says so when nothing had trouble", async () => {
  await openAt("/hosts", {
    "GET /api/issues/trouble": {
      body: { ...TROUBLE.body, issues: [], services: 7 },
    },
  });
  expect(screen.queryByRole("region", { name: "Where it hurts" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "30 days" }));
  const lead = await screen.findByRole("region", { name: "Where it hurts" });
  expect(lead).toHaveTextContent(
    "Nothing had trouble of its own in the last 30 days.",
  );
  expect(lead).toHaveTextContent(
    "7 other services had no trouble in the last 30 days.",
  );
});

test("volume shades the lines read, from one read of each host's hours", async () => {
  const fetched = await openAt("/hosts", {
    "GET /api/sources/1/hours": hoursOf({
      1: (i) => (i === 23 ? 1000 : 10),
      5: () => 0,
    }),
    "GET /api/sources/2/hours": hoursOf({ 11: () => 5, 12: () => 5 }),
    "GET /api/sources/3/hours": { status: 500, body: { detail: "Busy." } },
  });
  await settled();
  expect(fetched.calls.some((c) => c.path.includes("/hours"))).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "Volume" }));
  expect(window.location.search).toBe("?measure=volume");
  await vi.waitFor(() => {
    expect(strip(row("postgres"))).toHaveAccessibleName(
      "postgres: 1,230 lines read in the last 24 hours.",
    );
  });
  const cells = [...strip(row("postgres")).children];
  expect(cells[23]).toHaveClass("v5");
  expect(cells[22]).toHaveClass("v1");
  expect(cells[23]).toHaveAttribute("data-tip", "22:00. 1,000 lines");
  expect(cells[23]).not.toHaveAttribute("href");
  expect(strip(row("db-1"))).toHaveAccessibleName(
    "db-1: 1,230 lines read in the last 24 hours.",
  );
  expect(strip(row("runner"))).toHaveAccessibleName(
    "runner: No lines read in the last 24 hours.",
  );
  expect(strip(row("files-1"))).toHaveAccessibleName(
    "files-1: The lines read in the last 24 hours are not known.",
  );
  expect(
    fetched.calls
      .filter((c) => c.path.startsWith("/api/sources/1/hours"))
      .map((c) => c.path),
  ).toEqual(["/api/sources/1/hours?hours=24"]);
  // A week of them is asked from the page's midnight six days back.
  fireEvent.click(screen.getByRole("button", { name: "7 days" }));
  await vi.waitFor(() => {
    expect(
      fetched.calls.filter((c) => c.path.startsWith("/api/sources/1/hours")),
    ).toHaveLength(2);
  });
  expect(window.location.search).toBe("?measure=volume&period=7d");
});

test("the services are sorted within their host, and narrowed to those that changed or went silent", async () => {
  await openAt("/hosts");
  await settled();
  const own = () => names().slice(1, names().indexOf("web-1"));
  const all = screen.getByRole("button", { name: "All 6" });
  const looked = screen.getByRole("button", { name: "Changed or silent 4" });
  expect(all).toHaveAttribute("aria-pressed", "true");
  fireEvent.click(looked);
  expect(own()).toEqual(["wal-archiver", "exporter", "runner"]);
  expect(names()).not.toContain("worker");
  // What went this week is a change too, so its line stays.
  expect(
    screen.getByRole("button", { name: "1 gone this week" }),
  ).toBeInTheDocument();
  fireEvent.click(all);
  const byName = screen.getByRole("button", { name: "Service" });
  fireEvent.click(byName);
  expect(byName.closest("th")).toHaveAttribute("aria-sort", "ascending");
  expect(own()).toEqual(["exporter", "postgres", "runner", "wal-archiver"]);
  fireEvent.click(byName);
  expect(byName.closest("th")).toHaveAttribute("aria-sort", "descending");
  expect(own()[0]).toBe("wal-archiver");
  const byRate = screen.getByRole("button", { name: "Lines an hour" });
  fireEvent.click(byRate);
  expect(byRate.closest("th")).toHaveAttribute("aria-sort", "descending");
  expect(byName.closest("th")).not.toHaveAttribute("aria-sort");
  expect(own().slice(0, 2)).toEqual(["postgres", "exporter"]);
  fireEvent.click(screen.getByRole("button", { name: "Open" }));
  expect(own().slice(0, 2)).toEqual(["postgres", "wal-archiver"]);
  fireEvent.click(screen.getByRole("button", { name: "State" }));
  expect(own()[0]).toBe("postgres");
  // The hosts keep their order whatever the services' is.
  expect(names().filter((n) => n.includes("-1"))).toEqual([
    "db-1",
    "web-1",
    "files-1",
  ]);
});

test("a host's services fold away and open again", async () => {
  await openAt("/hosts");
  await settled();
  await openHost("web-1");
  fireEvent.click(foldOf("db-1"));
  expect(foldOf("db-1")).toHaveAccessibleName("Open db-1");
  expect(foldOf("db-1")).toHaveAttribute("aria-expanded", "false");
  expect(names()).not.toContain("postgres");
  expect(names()).toContain("worker");
  fireEvent.click(foldOf("db-1"));
  expect(names()).toContain("postgres");
});

test("J and K move through the rows, and a row opens its pane", async () => {
  const scrolled = vi.fn();
  Element.prototype.scrollIntoView = scrolled;
  await openAt("/hosts");
  await settled();
  // With nothing chosen there is no pane, and the list has the room.
  expect(document.querySelector("aside.pane")).toBeNull();
  expect(document.querySelector(".page.hs")).toHaveClass("alone");
  const told = document.querySelector(".hs .list p.sr[aria-live]");
  expect(told).toHaveTextContent("");
  fireEvent.keyDown(document.body, { key: "j" });
  expect(window.location.pathname).toBe("/hosts/1");
  expect(document.querySelector(".page.hs")).not.toHaveClass("alone");
  expect(told).toHaveTextContent(
    "The chosen host or service is open beside the list. Escape closes it.",
  );
  // The list narrows, and the chosen row is kept in view.
  expect(scrolled.mock.contexts).toContain(row("db-1"));
  expect(row("db-1")).toHaveClass("hs-sel");
  expect(within(row("db-1")).getByRole("link", { name: "db-1" })).toHaveFocus();
  expect(
    await within(pane()).findByRole("heading", { level: 2, name: "db-1" }),
  ).toBeInTheDocument();
  fireEvent.keyDown(document.body, { key: "j" });
  expect(window.location.pathname).toBe("/hosts/1/services/1");
  expect(row("postgres")).toHaveClass("hs-sel");
  expect(
    within(row("postgres")).getByRole("link", { name: "postgres" }),
  ).toHaveAttribute("aria-current", "true");
  fireEvent.keyDown(document.body, { key: "K" });
  fireEvent.keyDown(document.body, { key: "k" });
  expect(window.location.pathname).toBe("/hosts/1");
  // Not with a modifier, nor while typing.
  fireEvent.keyDown(document.body, { key: "j", ctrlKey: true });
  expect(window.location.pathname).toBe("/hosts/1");
  // A click on a row opens it too, and the pane closes with its button.
  await openHost("web-1");
  fireEvent.click(row("worker").querySelectorAll("td")[1] as HTMLElement);
  expect(window.location.pathname).toBe("/hosts/2/services/12");
  scrolled.mockClear();
  fireEvent.click(within(pane()).getByRole("button", { name: /^Close/ }));
  expect(window.location.pathname).toBe("/hosts");
  expect(document.querySelector("aside.pane")).toBeNull();
  expect(document.querySelector(".page.hs")).toHaveClass("alone");
  expect(told).toHaveTextContent("");
  // The keyboard is back on the row the pane was opened from, in view.
  expect(
    within(row("worker")).getByRole("link", { name: "worker" }),
  ).toHaveFocus();
  expect(scrolled.mock.contexts).toContain(row("worker"));
  delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView;
});

test.each(["/hosts", "/hosts?measure=volume"])(
  "the list at %s says what a row and a cell open",
  async (path) => {
    await openAt(path);
    await settled();
    expect(
      screen.getByText(
        "A row opens its host or service beside the list, and a cell the issues of its row.",
        { exact: false },
      ),
    ).toBeVisible();
  },
);

test("Enter on a row's name takes the keyboard into its pane, and Escape hands it back", async () => {
  await openAt("/hosts");
  await settled();
  const name = within(row("web-1")).getByRole("link", { name: "web-1" });
  name.focus();
  // As the browser sends Enter on a link: a click with no pointer behind it.
  fireEvent.click(name, { detail: 0 });
  await vi.waitFor(() => {
    expect(pane()).toHaveAccessibleName("The chosen host");
    expect(pane()).toHaveFocus();
  });
  // Behind a pane that covers the page nothing takes the focus, so it moves
  // with the draw that takes the pane away and not before.
  const moves = focusMoves();
  fireEvent.keyDown(pane(), { key: "Escape" });
  expect(window.location.pathname).toBe("/hosts");
  const back = within(row("web-1")).getByRole("link", { name: "web-1" });
  expect(moves).toEqual([{ to: back, pane: null }]);
  expect(back).toHaveFocus();
  // A pointer's click leaves the keyboard where it was.
  fireEvent.click(name, { detail: 1 });
  await vi.waitFor(() => {
    expect(pane()).toHaveAccessibleName("The chosen host");
  });
  expect(pane()).not.toHaveFocus();
});

test("the keys stay off when the owner turned them off, and an unknown host opens nothing", async () => {
  window.localStorage.setItem(KEYS, "off");
  await openAt("/hosts/99");
  await settled();
  expect(document.querySelector("aside.pane")).toBeNull();
  fireEvent.keyDown(document.body, { key: "j" });
  expect(window.location.pathname).toBe("/hosts/99");
});

test("a host's pane shows its state, where it is, its reach, its trouble and its facts", async () => {
  await openAt("/hosts/2?period=7d");
  const shown = await vi.waitFor(() => {
    const found = pane();
    expect(found).toHaveAccessibleName("The chosen host");
    return found;
  });
  expect(
    within(shown).getByRole("heading", { level: 2, name: "web-1" }),
  ).toBeInTheDocument();
  expect(
    await within(shown).findByText(
      "Docker, through an agent on the Office network. Docker 27.3, kernel 6.12.8.",
    ),
  ).toBeInTheDocument();
  expect(shown.querySelector(".pane-lead .chip")).toHaveTextContent(
    "Quiet, 3 can wait",
  );
  const reach = await within(shown).findByRole("img", {
    name: "web-1: Out of reach for 40 minutes on Tuesday, with maintenance.",
  });
  expect(reach.children).toHaveLength(28);
  expect(reach.children[17]).toHaveClass("down");
  expect(reach.children[20]).toHaveClass("maint");
  expect(reach.children[16]).toHaveClass("v3");
  expect(
    within(shown).getByText("Out of reach for 40 minutes on Tuesday."),
  ).toBeInTheDocument();
  // Its trouble is of the last 24 hours, whatever the matrix shows.
  const trouble = await within(shown).findByRole("group", {
    name: "Trouble in 1 of the last 24 hours.",
  });
  expect(trouble.children).toHaveLength(24);
  expect(trouble.children[18]).toHaveAttribute("href", "/issues?source=2");
  const facts = [...shown.querySelectorAll(".hs-kv")][0];
  expect(
    [...(facts?.querySelectorAll("dt") ?? [])].map((dt) => [
      dt.textContent,
      dt.nextElementSibling?.textContent,
    ]),
  ).toEqual([
    ["Last read", "22:47"],
    ["Lines an hour", "904"],
    ["Services", "2"],
    ["Watched since", "14 October"],
    ["First read", "14 October"],
  ]);
  expect(
    await within(shown).findByText("Nothing changed in what it runs."),
  ).toBeInTheDocument();
  expect(
    await within(shown).findByText(/^None yet\. A job that logs on a schedule/),
  ).toBeInTheDocument();
  expect(deletedClassesIn()).toEqual([]);
  // Escape closes it, and the period stays.
  fireEvent.keyDown(document.body, { key: "Escape" });
  expect(window.location.pathname + window.location.search).toBe(
    "/hosts?period=7d",
  );
});

test("a host out of reach says since when, and one not read yet that its first read is to come", async () => {
  await openAt("/hosts/1", {
    "GET /api/sources": {
      body: {
        sources: [
          source(1, "db-1", { state: "unreachable", error: "No route." }),
          source(2, "web-1", { first_read_ms: null }),
        ],
      },
    },
    "GET /api/sources/reach": {
      body: {
        from_ms: at(27, 0),
        now_ms: NOW,
        hosts: [
          {
            source_id: 1,
            outages: [{ start_ms: at(3, 21, 40), end_ms: null }],
            maintenance: [],
          },
          { source_id: 2, outages: [], maintenance: [] },
        ],
      },
    },
  });
  expect(
    (await within(pane()).findByText("Out of reach since 21:40")).closest(
      ".chip",
    ),
  ).toHaveClass("red");
  expect(within(pane()).getByText("No route.")).toHaveClass("hs-error", "down");
  expect(within(pane()).getByText("Out of reach now.")).toBeInTheDocument();
  fireEvent.click(within(row("web-1")).getByRole("link", { name: "web-1" }));
  await vi.waitFor(() => {
    expect(
      [...pane().querySelectorAll(".hs-kv dd")].map((dd) => dd.textContent),
    ).toContain("Still to come");
  });
});

test("what changed on the host is listed, newest first, in words", async () => {
  await openAt("/hosts/1");
  const items = await vi.waitFor(() => {
    const found = [...pane().querySelectorAll(".hs-hist li")];
    expect(found).toHaveLength(3);
    return found;
  });
  expect(items.map((li) => li.textContent)).toEqual([
    "Today 02:14runner was recreatedA new container in its place, from runner:2.",
    "Tue 16:45pgadmin is goneIts container, from pgadmin:1.0, is no longer on the host.",
    "Mon 11:20exporter appearedA new container, watched from its first line.",
  ]);
  // Its facts count the services that are there.
  const facts = [...pane().querySelectorAll(".hs-kv")][0];
  expect(
    [...(facts?.querySelectorAll("dt") ?? [])]
      .map((dt) => [dt.textContent, dt.nextElementSibling?.textContent])
      .find(([name]) => name === "Services"),
  ).toEqual(["Services", "4, 1 silent"]);
});

test("a host whose changes and routines cannot be read says so", async () => {
  await openAt("/hosts/3");
  expect(
    await within(pane()).findByText("What changed could not be read."),
  ).toBeInTheDocument();
  expect(
    await within(pane()).findByText("The routines could not be read."),
  ).toBeInTheDocument();
});

test("the routines it has learned are listed with their dots, then those offered", async () => {
  await openAt("/hosts/1");
  const items = await vi.waitFor(() => {
    const found = [...pane().querySelectorAll(".hs-routines li")];
    expect(found).toHaveLength(2);
    return found;
  });
  expect(items.map((li) => li.textContent)).toEqual([
    "Vacuum, every night at 03:30Ran 7 of the last 7 nights",
    "Backup, every evening at about 19:10Offered in Tuning, not yet accepted",
  ]);
  const dots = within(pane()).getByRole("img", {
    name: "Ran on 7 of the last 7 days",
  });
  expect([...dots.children].map((i) => i.className)).toEqual(
    Array.from({ length: 7 }, () => "ok"),
  );
  expect(within(pane()).getByText("Fri to Thu")).toBeInTheDocument();
});

test("a run that did not come is a ring in ink, and in amber only while it needs the owner", async () => {
  const [vacuum] = ROUTINES.body.routines;
  // It ran until Monday and has not run since.
  const stopped = (issue: { id: number; needs_you: boolean } | null) => ({
    body: {
      ...ROUTINES.body,
      routines: [
        {
          ...vacuum,
          runs: vacuum?.runs.map((run, k) =>
            k < 4
              ? run
              : { ...run, start_ms: null, end_ms: null, state: "missed" },
          ),
          issue,
        },
      ],
      offered: [],
    },
  });
  const drawn = () =>
    [
      ...within(pane()).getByRole("img", {
        name: "Ran on 4 of the last 7 days, missed Tuesday, Wednesday and Thursday",
      }).children,
    ].map((i) => i.className);
  await openAt("/hosts/1", {
    "GET /api/sources/1/routines": [
      stopped({ id: 9, needs_you: false }),
      stopped({ id: 9, needs_you: true }),
    ],
  });
  await vi.waitFor(() => {
    expect(drawn()).toEqual(["ok", "ok", "ok", "ok", "miss", "miss", "miss"]);
  });
  window.dispatchEvent(new Event("focus"));
  await vi.waitFor(() => {
    expect(drawn()).toEqual(["ok", "ok", "ok", "ok", "owed", "owed", "owed"]);
  });
  const plain = css.replace(/\/\*[\s\S]*?\*\//g, "").replace(/\s+/g, " ");
  expect(plain).toMatch(
    /\.hs-dots \.miss \{ border: 2px solid var\(--ink-3\); background: none; \}/,
  );
  expect(plain).toMatch(
    /\.hs-dots \.owed \{ border: 2px solid var\(--amber\); background: none; \}/,
  );
  // Red is for what is out of reach and for a hard rule: a miss is neither.
  expect(plain).not.toMatch(/\.hs-dots[^{]*\{[^}]*var\(--red\)/);
});

test("a routine is renamed, told at once of a miss, and forgotten", async () => {
  const fetched = await openAt("/hosts/1", {
    "PATCH /api/routines/7": { status: 204 },
    "DELETE /api/routines/7": { status: 204 },
  });
  fireEvent.click(
    await within(pane()).findByRole("button", {
      name: "Vacuum, every night at 03:30",
    }),
  );
  fireEvent.input(within(pane()).getByLabelText("Name"), {
    target: { value: "Nightly vacuum" },
  });
  fireEvent.change(within(pane()).getByLabelText("When a run does not come"), {
    target: { value: "alert" },
  });
  fireEvent.click(within(pane()).getByRole("button", { name: "Save" }));
  await vi.waitFor(() => {
    expect(fetched.calls.find((c) => c.method === "PATCH")?.body).toEqual({
      name: "Nightly vacuum",
      on_miss: "alert",
    });
  });
  fireEvent.click(
    await within(pane()).findByRole("button", {
      name: "Vacuum, every night at 03:30",
    }),
  );
  fireEvent.click(
    within(pane()).getByRole("button", { name: "Forget this routine" }),
  );
  // It leaves the list at once, and is forgotten once its Undo has gone.
  await vi.waitFor(() => {
    expect(
      within(pane()).queryByRole("button", {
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
  const fetched = await openAt("/hosts/1", {
    "DELETE /api/routines/7": { status: 204 },
  });
  fireEvent.click(
    await within(pane()).findByRole("button", {
      name: "Vacuum, every night at 03:30",
    }),
  );
  fireEvent.click(
    within(pane()).getByRole("button", { name: "Forget this routine" }),
  );
  fireEvent.click(await screen.findByRole("button", { name: "Undo" }));
  expect(
    await within(pane()).findByRole("button", {
      name: "Vacuum, every night at 03:30",
    }),
  ).toBeInTheDocument();
  await vi.advanceTimersByTimeAsync(11_000);
  expect(fetched.calls.some((c) => c.method === "DELETE")).toBe(false);
});

const TOLD: Routes = {
  "GET /api/issues/table": {
    body: {
      issues: [
        {
          id: 41,
          title: "issue 41",
          topic: "Database refuses connections",
          hard_rule: false,
          first_seen_ms: at(3, 20, 30),
          bucket: "needs",
        },
        {
          id: 40,
          title: "checkpoint took long",
          topic: null,
          hard_rule: false,
          first_seen_ms: at(30, 9, 5),
          bucket: "live",
        },
      ],
      total: 12,
      offset: 0,
      groups: [],
      now_ms: NOW,
    },
  },
  "GET /api/facts": {
    body: {
      facts: [
        {
          id: 1,
          scope: "stream",
          source_id: 1,
          stream_id: 1,
          text: "postgres is restarted every Sunday at 03:00.",
        },
        {
          id: 2,
          scope: "source",
          source_id: 1,
          stream_id: null,
          text: "db-1 is the primary.",
        },
        {
          id: 3,
          scope: "stream",
          source_id: 1,
          stream_id: 2,
          text: "Another's.",
        },
        {
          id: 4,
          scope: "hub",
          source_id: null,
          stream_id: null,
          text: "The hub's.",
        },
      ],
    },
  },
  "GET /api/ignore-rules": {
    body: {
      rules: [
        {
          id: 5,
          kind: "regex",
          value: "checkpoint complete",
          stream: { id: 1, name: "postgres" },
          note: null,
        },
        { id: 6, kind: "regex", value: "elsewhere", stream: null, note: null },
      ],
    },
  },
  "GET /api/quiet-hours": {
    body: {
      zone: "UTC",
      quiet_hours: [
        {
          id: 8,
          scope: "stream",
          source_id: 1,
          stream_id: 1,
          weekdays: 0b0011111,
          start_minute: 22 * 60,
          minutes: 8 * 60,
        },
      ],
    },
  },
  "GET /api/sources/1/hours": hoursOf({
    1: (i) => (i === 23 ? 1000 : 10),
    5: (i) => (i === 21 ? 40 : 0),
  }),
  "GET /api/sources/1/routines": {
    body: {
      ...ROUTINES.body,
      routines: ROUTINES.body.routines.map((r) => ({
        ...r,
        stream: { id: 1, name: "postgres" },
      })),
    },
  },
};

test("a service's pane shows its state, what runs, its lines, its trouble and its open issues", async () => {
  await openAt("/hosts/1/services/1", TOLD);
  const shown = await vi.waitFor(() => {
    const found = pane();
    expect(found).toHaveAccessibleName("The chosen service");
    return found;
  });
  expect(
    within(shown).getByRole("heading", { level: 2, name: "postgres" }),
  ).toBeInTheDocument();
  await vi.waitFor(() => {
    expect(shown.querySelector(".pane-lead .chip")).toHaveTextContent(
      "Needs you",
    );
  });
  const sub = shown.querySelector(".hs-sub");
  expect(sub).toHaveTextContent("On db-1, postgres:17.7");
  expect(within(shown).getByRole("link", { name: "db-1" })).toHaveAttribute(
    "href",
    "/hosts/1",
  );
  expect(
    within(shown).getByRole("link", { name: "Read its logs" }),
  ).toHaveAttribute("href", "/logs?stream=1");
  expect(
    within(shown)
      .getByRole("link", { name: "This service's history" })
      .getAttribute("href"),
  ).toMatch(/^\/timeline\?range=30d&host=\d+&service=1$/);
  const bars = await within(shown).findByRole("img", {
    name: "1,230 lines read in the last 24 hours",
  });
  expect(bars.querySelectorAll("rect")).toHaveLength(24);
  expect(
    within(shown).getByText("About 1,480 an hour. Last line at 22:46."),
  ).toBeInTheDocument();
  const trouble = within(shown).getByRole("group", {
    name: "Trouble in 3 of the last 24 hours, needs you.",
  });
  expect(trouble.children[23]).toHaveClass("a3");
  const issues = await vi.waitFor(() => {
    const found = [...shown.querySelectorAll(".hs-issues li")];
    expect(found).toHaveLength(2);
    return found;
  });
  expect(issues.map((li) => li.textContent)).toEqual([
    "Database refuses connectionsSince 20:30Needs you",
    "checkpoint took longSince 30 Nov 09:05Ongoing",
  ]);
  expect(
    within(shown).getByRole("link", { name: "Database refuses connections" }),
  ).toHaveAttribute("href", "/issues/41");
  expect(
    within(shown).getByRole("link", { name: "All 12 in Issues" }),
  ).toHaveAttribute("href", "/issues?stream=1");
  expect(deletedClassesIn()).toEqual([]);
  expect(selectsOutOfSystem()).toEqual([]);
});

test("a gone service's pane still opens by its address, and says since when it is gone", async () => {
  const fetched = await openAt("/hosts/1/services/4", TOLD);
  const shown = await vi.waitFor(() => {
    const found = pane();
    expect(found).toHaveAccessibleName("The chosen service");
    return found;
  });
  expect(
    within(shown).getByRole("heading", { level: 2, name: "pgadmin" }),
  ).toBeInTheDocument();
  expect(shown.querySelector(".pane-lead .chip")).toHaveTextContent(
    "Gone since Tuesday",
  );
  expect(shown.querySelector(".hs-sub")).toHaveTextContent(
    "On db-1, pgadmin:1.0",
  );
  expect(
    within(shown).getByText(
      "Its container is gone, and its logs can no longer be read. It was last listed Tue 16:45.",
    ),
  ).toBeInTheDocument();
  expect(
    within(shown).queryByRole("link", { name: "Read its logs" }),
  ).toBeNull();
  // Its issues stay until they resolve on their own.
  expect(
    await within(shown).findByRole("heading", { name: "Open issues" }),
  ).toBeInTheDocument();
  // Nothing is read hour by hour for it, and no severity is chosen for it.
  expect(
    within(shown).queryByRole("heading", { name: "Lines read, last 24 hours" }),
  ).toBeNull();
  expect(
    within(shown).queryByLabelText("Severity for everything on pgadmin"),
  ).toBeNull();
  expect(fetched.to("GET /api/sources/1/hours")).toHaveLength(0);
  // The week's line opens on it, with its row chosen.
  expect(
    screen.getByRole("button", { name: "1 gone this week" }),
  ).toHaveAttribute("aria-expanded", "true");
  expect(row("pgadmin")).toHaveClass("hs-sel");
  expect(deletedClassesIn()).toEqual([]);
});

test("a service gone before the week has a pane by its address, and no row", async () => {
  await openAt("/hosts/1/services/6", {
    "GET /api/issues/table": {
      body: { issues: [], total: 0, offset: 0, groups: [], now_ms: NOW },
    },
    "GET /api/ignore-rules": { body: { rules: [] } },
  });
  const shown = await vi.waitFor(() => {
    const found = pane();
    expect(found).toHaveAccessibleName("The chosen service");
    return found;
  });
  expect(shown.querySelector(".pane-lead .chip")).toHaveTextContent(
    "Gone since 12 Nov",
  );
  expect(
    within(shown).getByText(
      "Its container is gone, and its logs can no longer be read. It was last listed 12 Nov 08:00.",
    ),
  ).toBeInTheDocument();
  expect(names()).not.toContain("old-importer");
  expect(
    screen.getByRole("button", { name: "1 gone this week" }),
  ).toHaveAttribute("aria-expanded", "false");
  // A fact about it would never be sent, so none is offered.
  expect(
    await within(shown).findByText(
      "No facts, ignore rules or quiet hours name this service.",
    ),
  ).toBeInTheDocument();
  expect(within(shown).queryByRole("link", { name: "Add a fact" })).toBeNull();
});

test("a service's pane shows its routine and what Panoptes has been told about it", async () => {
  await openAt("/hosts/1/services/1", TOLD);
  const shown = pane();
  expect(
    await within(shown).findByText("Vacuum, every night at 03:30."),
  ).toBeInTheDocument();
  expect(
    within(shown).getByRole("link", { name: "Change what a missed run does" }),
  ).toHaveAttribute("href", "/hosts/1");
  const told = await vi.waitFor(() => {
    const found = [...shown.querySelectorAll(".hs-told li")];
    expect(found).toHaveLength(4);
    return found;
  });
  expect(
    told.map((li) => [
      li.querySelector("span")?.textContent,
      li.querySelector("a")?.textContent,
      li.querySelector("a")?.getAttribute("href"),
    ]),
  ).toEqual([
    ["postgres is restarted every Sunday at 03:00.", "Fact", "/tuning/facts"],
    ["db-1 is the primary. (all of db-1)", "Fact", "/tuning/facts"],
    [
      "Lines matching checkpoint complete are ignored",
      "Ignore rule",
      "/tuning/rules",
    ],
    [
      "Mondays, Tuesdays, Wednesdays, Thursdays and Fridays 22:00 to 06:00",
      "Quiet hours",
      "/tuning/quiet-hours",
    ],
  ]);
});

test("a service's pane counts its routine lines and names the busiest that were once an issue", async () => {
  await openAt("/hosts/1/services/1", {
    ...TOLD,
    "GET /api/streams/1/routine-lines": {
      body: {
        kinds: 7,
        lines: 6629,
        since_ms: at(27, 9),
        top: [
          {
            issue_id: 52,
            template: "GET /health <*> 200",
            count: 1200,
            last_seen_ms: at(3, 22, 46),
          },
          {
            issue_id: 53,
            // From the logs: never markup.
            template: "<b>synced</b> <n> entities",
            count: 80,
            last_seen_ms: at(2, 7, 5),
          },
        ],
      },
    },
  });
  const shown = pane();
  const section = (
    await within(shown).findByRole("heading", { name: "Routine activity" })
  ).closest("section");
  if (section === null) throw new Error("no section");
  expect(
    within(section).getByText(
      "7 kinds of routine line, 6,629 lines since 27 Nov.",
    ),
  ).toBeInTheDocument();
  const rows = [...section.querySelectorAll("li")];
  expect(
    rows.map((li) => [
      li.querySelector("a")?.textContent,
      li.querySelector("a")?.getAttribute("href"),
      li.querySelector("p")?.textContent,
      li.querySelector(".hs-many")?.textContent,
    ]),
  ).toEqual([
    ["GET /health * 200", "/issues/52", "Last seen 22:46", "1,200 lines"],
    [
      "<b>synced</b> n entities",
      "/issues/53",
      "Last seen 2 Dec 07:05",
      "80 lines",
    ],
  ]);
  expect(section.querySelector("b")).toBeNull();
  expect(rows[0]?.querySelector(".tok")).toHaveTextContent("*");
  // It asks nothing of the owner, so it carries no state.
  expect(section.querySelector(".state")).toBeNull();
  expect(
    within(section).getByText("And 5 more kinds, counted only."),
  ).toBeInTheDocument();
  expect(deletedClassesIn()).toEqual([]);
  cleanup();
  forgetKept();
});

test("routine lines with no text are counted only, none is no section, and a failed read says so", async () => {
  await openAt("/hosts/1/services/1", {
    ...TOLD,
    "GET /api/streams/1/routine-lines": {
      body: { kinds: 1, lines: 1, since_ms: at(3, 9), top: [] },
    },
  });
  let shown = pane();
  const heading = await within(shown).findByRole("heading", {
    name: "Routine activity",
  });
  const section = heading.closest("section");
  expect(section?.querySelector("p")).toHaveTextContent(
    "1 kind of routine line, 1 line since 3 Dec.",
  );
  expect(section?.querySelector("ul")).toBeNull();
  expect(section).toHaveTextContent(
    "Panoptes keeps the text of a line only once it became an issue.",
  );
  cleanup();
  forgetKept();

  await openAt("/hosts/1/services/1", {
    ...TOLD,
    "GET /api/streams/1/routine-lines": {
      body: { kinds: 0, lines: 0, since_ms: null, top: [] },
    },
  });
  shown = pane();
  await within(shown).findByText("Vacuum, every night at 03:30.");
  await settled();
  expect(within(shown).queryByText("Routine activity")).toBeNull();
  cleanup();
  forgetKept();

  await openAt("/hosts/1/services/1", {
    ...TOLD,
    "GET /api/streams/1/routine-lines": {
      status: 500,
      body: { detail: "Busy." },
    },
  });
  shown = pane();
  expect(
    await within(shown).findByText("Its routine lines could not be read."),
  ).toBeInTheDocument();
  cleanup();
  forgetKept();
});

test("a service nothing was said about says so, and one without a routine has no such section", async () => {
  await openAt("/hosts/2/services/12", {
    "GET /api/issues/table": {
      body: { issues: [], total: 0, offset: 0, groups: [], now_ms: NOW },
    },
    "GET /api/ignore-rules": { body: { rules: [] } },
  });
  const shown = pane();
  expect(
    await within(shown).findByText(
      /^No facts, ignore rules or quiet hours name this service\./,
    ),
  ).toBeInTheDocument();
  expect(
    within(shown).getByRole("link", { name: "Add a fact" }),
  ).toHaveAttribute("href", "/tuning/facts");
  expect(await within(shown).findByText("None.")).toBeInTheDocument();
  expect(within(shown).queryByText("Its routine")).toBeNull();
  expect(shown.querySelector(".pane-lead .hs-tag")).toHaveTextContent(
    "Logging",
  );
  expect(
    await within(shown).findByText("Its lines by the hour could not be read."),
  ).toBeInTheDocument();
});

test("an update is marked on the service's lines, with its time", async () => {
  await openAt("/hosts/1/services/5", TOLD);
  const bars = await within(pane()).findByRole("img", {
    name: "40 lines read in the last 24 hours. runner updated 1 to 2, 20:14",
  });
  expect(bars.querySelector(".mk-text")).toHaveTextContent(
    "runner updated 1 to 2, 20:14",
  );
  expect(pane().querySelector(".pane-lead .chip")).toHaveTextContent(
    "Updated today",
  );
});

test("the severity of everything on a service is chosen in its pane, with where the choice came from", async () => {
  const fetched = await openAt("/hosts/1/services/1", {
    ...TOLD,
    "GET /api/dashboard": {
      body: {
        sources: [
          view(1, "db-1", [
            stream(1, "postgres", { pin: "digest", pin_origin: "suggestion" }),
          ]),
        ],
      },
    },
    "POST /api/streams/1/pin": { body: { id: 1, pin: "alert" } },
  });
  // Drawn with the rest of the pane once its parts have landed.
  const select = await within(pane()).findByRole("combobox", {
    name: "Severity for everything on postgres",
  });
  expect(select).toHaveValue("digest");
  expect(
    within(pane()).getByText(/^Set from a suggestion you accepted\./),
  ).toBeInTheDocument();
  expect(
    within(select)
      .getAllByRole("option")
      .map((o) => o.textContent),
  ).toEqual(["As assessed", "Always alert", "Digest only", "Noise"]);
  fireEvent.change(select, { target: { value: "alert" } });
  await vi.waitFor(() => {
    expect(fetched.to("POST /api/streams/1/pin")[0]?.body).toEqual({
      pin: "alert",
    });
  });
  expect(
    await screen.findByText("Everything on postgres is now always alert."),
  ).toBeInTheDocument();
  expect(within(pane()).getByText(/^Set by you\./)).toBeInTheDocument();
  fireEvent.change(select, { target: { value: "" } });
  await vi.waitFor(() => {
    expect(fetched.to("POST /api/streams/1/pin")[1]?.body).toEqual({
      pin: null,
    });
  });
  expect(
    await within(pane()).findByText(/^Each issue is assessed on its own\./),
  ).toBeInTheDocument();
});

test("a refused severity keeps the one it had and shows why", async () => {
  const fetched = await openAt("/hosts/1/services/1", {
    ...TOLD,
    "POST /api/streams/1/pin": {
      status: 404,
      body: { detail: "No such stream." },
    },
    "POST /api/evidence": { hang: true },
  });
  const select = await within(pane()).findByLabelText(
    "Severity for everything on postgres",
  );
  fireEvent.change(select, { target: { value: "ignore" } });
  const question = within(pane()).getByRole("group", {
    name: "Pin everything on postgres to Noise?",
  });
  expect(fetched.to("POST /api/streams/1/pin")).toHaveLength(0);
  fireEvent.click(within(question).getByRole("button", { name: "Cancel" }));
  expect(select).toHaveValue("");
  fireEvent.change(select, { target: { value: "ignore" } });
  fireEvent.click(within(pane()).getByRole("button", { name: "Pin it" }));
  expect(fetched.to("POST /api/evidence")[0]?.body).toEqual({
    what: "pin",
    stream_id: 1,
  });
  expect(
    await within(pane()).findByText("No such stream."),
  ).toBeInTheDocument();
  expect(select).toHaveValue("");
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
  expect(document.querySelector(".hs-matrix")).toBeNull();
  const offers = screen.getAllByRole("button", { name: "Add a host" });
  expect(offers).toHaveLength(2);
  fireEvent.click(offers[1] as HTMLElement);
  expect(pane()).toHaveAccessibleName("Add a host");
});

test("hosts that cannot be read say so, and Try again reads them", async () => {
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/sources": [
        { status: 500, body: { detail: "The hub is busy." } },
        { body: { sources: [source(1, "db-1")] } },
      ],
    }),
  );
  window.history.replaceState(null, "", "/hosts");
  render(<App />);
  expect(await screen.findByText("The hub is busy.")).toBeInTheDocument();
  expect(
    screen.getByRole("heading", { level: 1, name: "Hosts" }),
  ).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(
    await screen.findByRole("heading", {
      level: 1,
      name: "Every host is being read.",
    }),
  ).toBeInTheDocument();
  expect(fetched.to("GET /api/sources")).toHaveLength(2);
});

test("the page stands without the services, the trouble or the reach, and says what it could not read", async () => {
  const fetched = await openAt("/hosts", {
    "GET /api/dashboard": [
      { status: 500, body: { detail: "Busy." } },
      { body: { sources: [view(1, "db-1", DB_STREAMS)] } },
    ],
    "GET /api/issues/trouble": { status: 500, body: { detail: "Busy." } },
    "GET /api/sources/reach": { status: 500, body: { detail: "Busy." } },
  });
  expect(
    await screen.findByText(
      "The services and their figures could not be read.",
    ),
  ).toBeInTheDocument();
  expect(
    await screen.findByText(
      "The trouble of the last 24 hours could not be read.",
    ),
  ).toBeInTheDocument();
  expect(document.querySelector(".hs-lede")).toHaveTextContent(
    "3 hosts on 2 networks.",
  );
  expect(names()).toEqual(["db-1", "web-1", "files-1"]);
  expect(row("db-1")).toHaveTextContent("Docker, through an agent");
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await openHost("db-1");
  expect(names()).toContain("postgres");
  expect(fetched.to("GET /api/dashboard")).toHaveLength(2);
  expect(
    screen.queryByText("The services and their figures could not be read."),
  ).toBeNull();
});

test("a page left open reads again when the window comes back", async () => {
  const fetched = await openAt("/hosts");
  await settled();
  const reads = () =>
    [
      "sources",
      "dashboard",
      "issues/trouble",
      "changes",
      "sources/reach",
      "sources/lanes",
    ].map((path) => fetched.to(`GET /api/${path}`).length);
  expect(reads()).toEqual([1, 1, 1, 1, 1, 1]);
  fireEvent.focus(window);
  await vi.waitFor(() => {
    expect(reads()).toEqual([2, 2, 2, 2, 2, 2]);
  });
  // What was shown stays while it is read again.
  expect(names()).toContain("postgres");
});

test("an open pane reads its own parts again with the page", async () => {
  const fetched = await openAt("/hosts/1");
  await vi.waitFor(() => {
    expect(pane().querySelectorAll(".hs-routines li")).toHaveLength(2);
  });
  const reads = () =>
    ["changes", "routines"].map(
      (part) => fetched.to(`GET /api/sources/1/${part}`).length,
    );
  expect(reads()).toEqual([1, 1]);
  fireEvent.focus(window);
  await vi.waitFor(() => {
    expect(reads()).toEqual([2, 2]);
  });
  expect(pane().querySelectorAll(".hs-routines li")).toHaveLength(2);
});

function phone() {
  vi.stubGlobal(
    "matchMedia",
    vi.fn((asked: string) => ({
      matches: asked === "(max-width: 820px)",
      media: asked,
      addEventListener: () => {},
      removeEventListener: () => {},
    })),
  );
}

// What a phone's row says under its name, in the order it is read.
function under(name: string): string | undefined {
  return row(name).querySelector(".hs-line")?.textContent ?? undefined;
}

test("on a phone a row is its name, a real state under it and its strip, read once and in order", async () => {
  phone();
  await openAt("/hosts");
  await settled();
  await openHost("web-1");
  const table = screen.getByRole("table", { name: "Services of db-1" });
  // The columns a phone leaves out go with their headings, and the two left
  // are still named for a screen reader.
  expect(
    within(table)
      .getAllByRole("columnheader")
      .map((c) => c.textContent),
  ).toEqual(["Service", "Last 24 hours"]);
  expect(table.querySelector("thead")).toHaveClass("hs-srhead");
  for (const tr of matrix().querySelectorAll("tbody tr")) {
    const spans = [...tr.children].reduce(
      (n, cell) => n + ((cell as HTMLTableCellElement).colSpan || 1),
      0,
    );
    expect(spans).toBe(2);
  }
  expect(matrix().querySelector(".hs-num, .hs-more, .hs-sort")).toBeNull();

  // The state sits under the name, in the same cell, and the strip after it.
  const postgres = row("postgres");
  const [first, last] = [...postgres.querySelectorAll("td")];
  expect(first?.querySelector(".hs-name")).toHaveTextContent("postgres");
  expect(
    within(first as HTMLElement)
      .getByText("Needs you")
      .closest(".chip"),
  ).toHaveClass("amber");
  expect(last).toHaveClass("hs-strip");
  expect(strip(postgres)).toHaveAccessibleName(
    "postgres: Trouble in 3 of the last 24 hours, needs you.",
  );
  // The count of open issues keeps its place and its link.
  const issues = within(postgres).getByRole("link", {
    name: "12 open issues of postgres",
  });
  expect(issues).toHaveAttribute("href", "/issues?stream=1");
  expect(issues).toHaveTextContent("12 open");
  expect(under("postgres")).toBe("Needs you12 open");
  expect(under("wal-archiver")).toBe("Silent for 6 days1 open");
  expect(under("exporter")).toBe("New since Monday");
  expect(under("runner")).toBe("Updated today");
  // A service that only logs says nothing, and keeps its strip.
  expect(under("worker")).toBeUndefined();
  expect(row("worker")).not.toHaveTextContent("Logging");
  expect(strip(row("worker"))).toBeInTheDocument();
  // Lines an hour are left to a wider window and the pane.
  expect(postgres).not.toHaveTextContent("1,480");
});

test("on a phone the strips are pictures, a row its one target, with the marks and words of each cell", async () => {
  phone();
  await openAt("/hosts");
  await settled();
  const cells = strip(row("postgres"));
  // A cell a few pixels wide is no target for a finger: the row opens the
  // pane, which has the period at length.
  expect(cells).toHaveAttribute("role", "img");
  expect(cells.querySelector("a")).toBeNull();
  const last = [...cells.children].at(-1);
  expect(last).toHaveClass("a3");
  expect(last).toHaveAttribute("data-tip");
  // An outage and a maintenance window still mark the host's strip.
  fireEvent.click(screen.getByRole("button", { name: "7 days" }));
  await vi.waitFor(() => {
    expect(strip(row("web-1")).querySelector(".down")).not.toBeNull();
  });
  expect(strip(row("web-1")).querySelector(".maint")).not.toBeNull();
});

test("on a phone the networks, the folds and the week's gone still work, and a row still opens", async () => {
  phone();
  await openAt("/hosts");
  await settled();
  expect(screen.getByRole("region", { name: "Office" })).toBeInTheDocument();
  const went = screen.getByRole("button", { name: "1 gone this week" });
  expect(went.closest("td")?.colSpan).toBe(2);
  fireEvent.click(went);
  const gone = row("pgadmin");
  expect(under("pgadmin")).toBe("Gone since Tuesday1 open");
  expect(gone.querySelector(".cellstrip")).toBeNull();
  expect(gone.querySelectorAll("td")).toHaveLength(2);
  fireEvent.click(foldOf("db-1"));
  expect(names()).not.toContain("postgres");
  fireEvent.click(foldOf("db-1"));
  fireEvent.click(row("exporter"));
  await vi.waitFor(() => {
    expect(window.location.pathname).toBe("/hosts/1/services/2");
  });
});

test("on a phone the services are sorted from a list, since the headings that sort them are gone", async () => {
  phone();
  await openAt("/hosts");
  await settled();
  const own = () => names().slice(1, names().indexOf("web-1"));
  const sort = screen.getByRole("combobox", { name: "Sort the services" });
  expect(sort).toHaveValue("look");
  expect(
    [...sort.querySelectorAll("option")].map((o) => o.textContent),
  ).toEqual([
    "What needs you first",
    "Name, A to Z",
    "Name, Z to A",
    "Most open issues",
    "Most lines an hour",
  ]);
  fireEvent.change(sort, { target: { value: "name" } });
  expect(own()).toEqual(["exporter", "postgres", "runner", "wal-archiver"]);
  fireEvent.change(sort, { target: { value: "name-down" } });
  expect(own()[0]).toBe("wal-archiver");
  fireEvent.change(sort, { target: { value: "issues" } });
  expect(own().slice(0, 2)).toEqual(["postgres", "wal-archiver"]);
  fireEvent.change(sort, { target: { value: "rate" } });
  expect(own().slice(0, 2)).toEqual(["postgres", "exporter"]);
});

test("in a wider window the services are sorted by their headings, with no list for it", async () => {
  await openAt("/hosts");
  await settled();
  expect(
    screen.queryByRole("combobox", { name: "Sort the services" }),
  ).toBeNull();
  expect(matrix().querySelector("thead")).not.toHaveClass("hs-srhead");
});

test("the page keeps to the window: a phone's row keeps a strip of 120 px, and the pane's lists wrap", () => {
  const plain = css.replace(/\s+/g, " ");
  // The strip's column, with the cell's padding either side of it.
  expect(plain).toMatch(/\.hs-table\.hs-phone \.hs-strip \{ width: 136px; \}/);
  // A phone's headings are there for a screen reader alone.
  expect(plain).toMatch(
    /\.hs-table \.hs-srhead th \{ height: 0; padding: 0; border: 0; \}/,
  );
  // The columns are of fixed widths, so a long name ends in an ellipsis.
  expect(plain).toMatch(/\.hs-table \{[^}]*table-layout: fixed;/);
  // With nothing chosen the list has the page's whole width.
  expect(plain).toMatch(
    /\.page\.split\.hs\.alone \{ grid-template-columns: minmax\(0, 1fr\); \}/,
  );
  expect(plain).toMatch(/\.hs-name \{[^}]*text-overflow: ellipsis;/);
  expect(plain).toMatch(
    /@media \(pointer: coarse\) \{ \.hs-sort, \.hs-wentfold, \.hs-routine \{ min-height: 44px; \}/,
  );
  // A title that is a template stays one run of text.
  expect(plain).toMatch(
    /\.hs-issues a, \.hs-usual a \{ display: inline-block;/,
  );
  // A host's fold and its count reach as far as a finger needs.
  expect(plain).toMatch(/\.hs-host > \.round \{ width: 44px; height: 44px; \}/);
  expect(plain).toMatch(/\.hs-count \{ padding: 8px 0; margin: -8px 0; \}/);
  expect(plain).toMatch(
    /\.hs-open \{ display: inline-block; padding: 13px 0; margin: -13px 0; \}/,
  );
});

test("a row's state is cut to one line, the whole of it in its title, so that a narrowed list keeps its rows' height", async () => {
  await openAt("/hosts");
  await settled();
  for (const name of ["postgres", "wal-archiver"]) {
    const cell = row(name).querySelectorAll("td")[1] as HTMLElement;
    expect(cell, name).toHaveClass("hs-cut");
    expect(cell, name).toHaveAttribute("title", cell.textContent);
  }
});

test("the lines an hour are one column the narrowed list can give up, and every row spans the same columns", async () => {
  await openAt("/hosts");
  await settled();
  const rate = within(matrix()).getByRole("columnheader", {
    name: "Lines an hour",
  });
  expect(rate).toHaveClass("hs-col-rate");
  for (const tr of matrix().querySelectorAll("tbody tr")) {
    const cells = [...tr.children] as HTMLTableCellElement[];
    const span = cells.reduce((sum, cell) => sum + cell.colSpan, 0);
    expect(span, tr.textContent).toBe(5);
    // The column's own cell, alone, so that it drops without the others.
    const of = cells.filter((cell) => cell.classList.contains("hs-c-rate"));
    expect(of, tr.textContent).toHaveLength(1);
    expect(of[0]?.colSpan, tr.textContent).toBe(1);
  }
});

test("a service's severity is drawn chosen at once, before the hub answers", async () => {
  let release: () => void = () => undefined;
  const after = new Promise<void>((resolve) => {
    release = resolve;
  });
  await openAt("/hosts/1/services/1", {
    ...TOLD,
    "POST /api/streams/1/pin": { body: { id: 1, pin: "alert" }, after },
  });
  const select = await within(pane()).findByLabelText(
    "Severity for everything on postgres",
  );
  fireEvent.change(select, { target: { value: "alert" } });
  await vi.waitFor(() => {
    expect(within(pane()).getByText(/^Set by you\./)).toBeInTheDocument();
  });
  expect(select).toHaveValue("alert");
  expect(
    screen.getByText("Everything on postgres is now always alert."),
  ).toBeInTheDocument();
  release();
});

test("a host's parts wait for the week's changes, and are drawn together once they land", async () => {
  let land: () => void = () => undefined;
  const after = new Promise<void>((resolve) => {
    land = resolve;
  });
  await openAt("/hosts/1", {
    "GET /api/sources/1/changes": { ...CHANGES, after },
  });
  await screen.findByRole("heading", { level: 2, name: "db-1" });
  // What changed is listed above its routines and how it is read: drawn
  // before it, they would be pushed down as it lands.
  expect(
    within(pane()).queryByRole("heading", {
      name: "What changed here this week",
    }),
  ).toBeNull();
  expect(pane().querySelector(".pane-wait")).not.toBeNull();
  land();
  expect(
    await within(pane()).findByRole("heading", {
      name: "What changed here this week",
    }),
  ).toBeInTheDocument();
  expect(pane().querySelector(".pane-wait")).toBeNull();
});
