import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/preact";
import { beforeEach, expect, onTestFinished, test, vi } from "vitest";

import { App } from "../app";
import {
  AFTERNOON,
  deletedClassesIn,
  selectsOutOfSystem,
  signedInRoutes,
  pickerSources,
  pinClock,
  stubApi,
  type Call,
  type Reply,
} from "../test-helpers";
import type { IssueRow } from "./issue";
import { groupOrder, type Sort, type SortKey, sortRows } from "./words";

const MIN = 60_000;
const H = 60 * MIN;

// The rows below are built from the clock as the file loads, and the tests
// read them against the clock as they run, with the hours and dates the page
// draws from it. One pinned afternoon for both, so that neither midnight nor
// a new year can fall between them; each test starts a second after the rows
// were built, as it would on a real clock.
pinClock();
beforeEach(() => {
  pinClock(AFTERNOON + 1000);
});

type Body = Record<string, unknown>;

const BUCKETS = { needs: 1, live: 1, wait: 5, stopped: 2, aside: 228 };

const TOTALS = {
  open: 237,
  hosts: 2,
  needs: 1,
  can_wait: 7,
  unread: 0,
  down: 0,
  suggested_ignores: 0,
  suggestions: 0,
  next_digest_ms: null,
  buckets: BUCKETS,
  types: {
    observation: 1,
    critical: 0,
    error: 1,
    warning: 6,
    info: 1,
    debug: 0,
    other: 0,
  },
};

function row(overrides: Body = {}): Body {
  return {
    id: 42,
    title: "job <n> failed",
    kind: "log",
    status: "open",
    hard_rule: false,
    level: 40,
    count: 5,
    first_seen_ms: Date.now() - 3 * H,
    last_seen_ms: Date.now() - 2 * H,
    source: { id: 1, name: "web-1" },
    stream: { id: 11, name: "worker" },
    muted_until_ms: null,
    muted: false,
    pin: null,
    severity: "digest",
    stream_pin: null,
    stream_pin_origin: null,
    flapping: false,
    during_learning: false,
    alert_sent_ms: null,
    summary: null,
    fold: null,
    topic: null,
    related: 0,
    bucket: "wait",
    last_day: Array.from({ length: 24 }, (_, i) => (i === 21 ? 2 : 0)),
    present: null,
    action: null,
    action_reason: null,
    ...overrides,
  };
}

const DISK = row({
  id: 1,
  kind: "observation",
  level: null,
  title: "Disk nearly full",
  bucket: "needs",
  source: { id: 2, name: "db-1" },
  stream: { id: 21, name: "postgres" },
  last_seen_ms: Date.now(),
  present: Array.from({ length: 24 }, (_, i) => i >= 20),
  alert_sent_ms: Date.now() - 7 * MIN,
});
const BILLING = row({
  id: 2,
  level: 30,
  topic: "Upstream timeouts to the billing API",
  bucket: "live",
  first_seen_ms: Date.now() - 9 * 24 * H,
  last_seen_ms: Date.now() - 2 * MIN,
  count: 900,
  action: "mute_week",
});
const WAIT = [3, 4, 5].map((id) =>
  row({ id, level: 30, topic: `Waiting ${String(id)}`, count: id }),
);
const WAIT_ALL = [
  ...WAIT,
  ...[103, 104].map((id) =>
    row({ id, level: 30, topic: `Waiting ${String(id)}`, count: id }),
  ),
];
const STOPPED = [6, 7].map((id) =>
  row({
    id,
    level: 30,
    topic: `Stopped ${String(id)}`,
    bucket: "stopped",
    last_seen_ms: Date.now() - 2 * 24 * H,
    last_day: Array.from({ length: 24 }, () => 0),
    action: "resolve",
  }),
);
const ASIDE = row({ id: 9, topic: "Set aside nine", bucket: "aside" });

function page(issues: Body[], extra: Body = {}): Reply {
  return {
    body: {
      issues,
      next: null,
      folds: [],
      cursor: null,
      totals: TOTALS,
      now_ms: Date.now(),
      ...extra,
    },
  };
}

function query(call: Call): Record<string, string> {
  return Object.fromEntries(
    new URL(call.path, "http://hub").searchParams.entries(),
  );
}

// The hub's groups as the scene has them: the wait group answers as many as
// asked for, with a cursor while more are left.
function hub(call: Call): Reply {
  const q = query(call);
  switch (q.bucket) {
    case "needs":
      return page([DISK]);
    case "live":
      return page([BILLING]);
    case "wait": {
      const limit = Number(q.limit);
      const from = q.after === "c3" ? 3 : 0;
      const shown = WAIT_ALL.slice(from, from + limit);
      return page(shown, {
        cursor:
          from + limit < WAIT_ALL.length ? `c${String(from + limit)}` : null,
      });
    }
    case "stopped":
      return page(STOPPED);
    case "aside":
      return page([ASIDE]);
    default:
      return page([DISK, BILLING, ...WAIT]);
  }
}

const TABLE_ROWS = [DISK, BILLING, ...WAIT_ALL, ...STOPPED];

// The hub's table over `rows`: sorted, grouped and paged in the table's order,
// which the hub keeps to.
function tableOf(rows: Body[] = TABLE_ROWS): (call: Call) => Reply {
  return (call) => {
    const q = query(call);
    const sort: Sort = {
      key: (q.sort ?? "state") as SortKey,
      dir: q.dir === "desc" ? -1 : 1,
    };
    const group = q.group ?? "none";
    const keyOf = (r: IssueRow) =>
      group === "todo" ? (r.bucket ?? "resolved") : r.source.name;
    let sorted = sortRows(rows as unknown as IssueRow[], sort);
    if (group !== "none") {
      sorted = [...sorted].sort((a, b) =>
        group === "todo"
          ? groupOrder(a.bucket) - groupOrder(b.bucket)
          : a.source.name.localeCompare(b.source.name),
      );
    }
    const groups =
      group === "none"
        ? []
        : [...new Set(sorted.map(keyOf))].map((key) => ({
            key,
            count: sorted.filter((r) => keyOf(r) === key).length,
          }));
    const offset = Number(q.offset ?? "0");
    const limit = Number(q.limit ?? "50");
    return {
      body: {
        issues: sorted.slice(offset, offset + limit),
        total: sorted.length,
        offset,
        groups,
        now_ms: Date.now(),
      },
    };
  };
}

// Sixty made-up issues that can wait, more than a page of the table holds.
const MANY = Array.from({ length: 60 }, (_, i) =>
  row({ id: 200 + i, level: 30, topic: `Many ${String(i)}`, count: i + 1 }),
);

function tableReads(fetched: { calls: Call[] }): Record<string, string>[] {
  return fetched.calls
    .filter((c) => c.method === "GET" && c.path.startsWith("/api/issues/table"))
    .map(query);
}

function detail(issue: Body, extra: Body = {}): Reply {
  return {
    body: {
      ...issue,
      samples: [
        {
          at_ms: Date.now() - 10 * MIN,
          slot: "first",
          text: "<b>raw</b> line",
        },
      ],
      hours: [],
      baseline_per_hour: null,
      events: [],
      changes: [],
      first_logged_ms: null,
      last_logged_ms: null,
      assessment: {
        summary: "The data volume is at 94 %.",
        cause: "The backup writes a second copy.",
        next_step: null,
        by: "model",
        model: null,
        note: null,
        at_ms: null,
        model_severity: null,
        base: null,
        action: null,
        action_reason: null,
      },
      source_learning_until_ms: 0,
      agent_details: null,
      related_issues: [],
      ...extra,
    },
  };
}

function open(
  path = "/issues",
  more: Parameters<typeof stubApi>[0] = {},
  issues: (call: Call) => Reply = hub,
) {
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/sources/streams": pickerSources(),
      "GET /api/issues": issues,
      "GET /api/issues/table": tableOf(),
      ...more,
    }),
  );
  window.history.replaceState(null, "", path);
  render(<App />);
  return fetched;
}

function issueReads(fetched: { calls: Call[] }): Record<string, string>[] {
  return fetched.calls
    .filter((c) => c.method === "GET" && c.path.startsWith("/api/issues?"))
    .map(query);
}

function posts(fetched: { calls: Call[] }): string[] {
  return fetched.calls
    .filter((c) => c.method === "POST" || c.method === "DELETE")
    .map((c) => `${c.method} ${c.path}`);
}

function rowButton(name: string): HTMLElement {
  const found = [
    ...document.querySelectorAll<HTMLElement>(".il-unit > button"),
  ].filter((b) => b.textContent.includes(name));
  expect(found, name).toHaveLength(1);
  return found[0] as HTMLElement;
}

async function listed(): Promise<void> {
  await screen.findByRole("heading", { level: 2, name: "Needs you" });
}

function groupTitles(): string[] {
  return [...document.querySelectorAll(".il-group-head h2")].map(
    (h) => h.textContent,
  );
}

test("the verdict, the counts and the groups by what to do, each with its line", async () => {
  open();
  expect(
    await screen.findByRole("heading", {
      level: 1,
      name: "One thing needs you.",
    }),
  ).toBeInTheDocument();
  expect(document.querySelector(".il-pulse")).not.toBeNull();
  expect(document.querySelector(".il-counts")?.textContent).toBe(
    "1 needs you, 1 still happening, 5 can wait, 2 stopped, 228 set aside.",
  );
  await listed();
  expect(groupTitles()).toEqual([
    "Needs you",
    "Still happening",
    "Can wait",
    "Stopped",
  ]);
  expect(screen.getByText(/You were alerted about these/)).toBeInTheDocument();
  expect(document.title).toBe("(1) Issues · Panoptes");
});

test("each group is read on its own, and what can wait shows its latest three", async () => {
  const fetched = open();
  await listed();
  const reads = issueReads(fetched);
  // The totals are the same for every group, so only the first read asks
  // for them.
  expect(reads.map((q) => [q.bucket, q.limit, q.status, q.totals])).toEqual([
    ["needs", "50", "open", undefined],
    ["live", "50", "open", "0"],
    ["wait", "3", "open", "0"],
    ["stopped", "50", "open", "0"],
  ]);
  const wait = document.querySelector('[data-group="wait"]') as HTMLElement;
  expect(wait.querySelectorAll(".il-unit")).toHaveLength(3);
  expect(
    within(wait).getByText("2 more can wait, each on its own."),
  ).toBeInTheDocument();
  fireEvent.click(within(wait).getByRole("button", { name: "Show them" }));
  await waitFor(() => {
    expect(wait.querySelectorAll(".il-unit")).toHaveLength(5);
  });
  expect(issueReads(fetched).at(-1)).toMatchObject({
    bucket: "wait",
    after: "c3",
    totals: "0",
  });
});

test("a row is its name, its type and place, its hours on the axis and its tail", async () => {
  open();
  await listed();
  const disk = rowButton("Disk nearly full");
  expect(disk).toHaveAttribute("aria-expanded", "false");
  expect(disk.textContent).toContain("Observation");
  expect(disk.textContent).toContain("db-1, postgres");
  expect(disk.querySelector(".il-span.need")).not.toBeNull();
  expect(disk.querySelector(".il-pin")).not.toBeNull();
  expect(within(disk).getByText("Needs you")).toHaveClass("need");
  // Gone on for nine days and still going: dashed, and how often.
  const billing = rowButton("Upstream timeouts");
  expect(billing.querySelector(".il-span.rec")).not.toBeNull();
  expect(billing.textContent).toContain("About 4 an hour");
  // Nothing in the 24 hours: said in words where its bars would be.
  expect(rowButton("Stopped 6").textContent).toContain("Earlier this week");
  // The axis ends at the hub's clock.
  expect(document.querySelector(".il-now")?.textContent).toMatch(/^\d\d:\d\d$/);
});

test("a row opens in place with its assessment, its figures and its lines, kept in the address", async () => {
  open("/issues", { "GET /api/issues/1": detail(DISK) });
  await listed();
  fireEvent.click(rowButton("Disk nearly full"));
  expect(rowButton("Disk nearly full")).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  expect(window.location.search).toBe("?open=1");
  expect(
    await screen.findByText(
      "The data volume is at 94 %. The backup writes a second copy.",
    ),
  ).toBeInTheDocument();
  expect(
    screen.getByText(/Observation on db-1, postgres\. Since/),
  ).toBeInTheDocument();
  // Log text is shown as text.
  expect(screen.getByText(/<b>raw<\/b> line/)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Open the issue" })).toHaveAttribute(
    "href",
    "/issues/1",
  );
  expect(
    screen.getByRole("link", { name: "See these lines in Logs" }),
  ).toHaveAttribute("href", "/logs?stream=21");
  fireEvent.keyDown(document.body, { key: "Escape" });
  await waitFor(() => {
    expect(window.location.search).toBe("");
  });
  expect(rowButton("Disk nearly full")).toHaveAttribute(
    "aria-expanded",
    "false",
  );
});

test("an address naming a row opens it", async () => {
  open("/issues?open=1", { "GET /api/issues/1": detail(DISK) });
  await listed();
  expect(rowButton("Disk nearly full")).toHaveAttribute(
    "aria-expanded",
    "true",
  );
});

test("resolving from an opened row asks the hub, reads the groups again and offers Undo and a reason", async () => {
  const fetched = open("/issues?open=1", {
    "GET /api/issues/1": detail(DISK),
    "POST /api/issues/1/resolve": { body: { ...DISK, status: "resolved" } },
    "POST /api/issues/1/reopen": { body: DISK },
  });
  await listed();
  const before = issueReads(fetched).length;
  fireEvent.click(
    await screen.findByRole("button", { name: /^Resolve( E)?$/ }),
  );
  expect(await screen.findByText("Resolved 1.")).toBeInTheDocument();
  expect(posts(fetched)).toEqual(["POST /api/issues/1/resolve"]);
  await waitFor(() => {
    expect(issueReads(fetched).length).toBeGreaterThan(before);
  });
  // The row it was is no longer open.
  expect(window.location.search).toBe("");
  expect(screen.getByRole("button", { name: /reason/i })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Undo" }));
  expect(await screen.findByText("Undone.")).toBeInTheDocument();
  expect(posts(fetched)).toEqual([
    "POST /api/issues/1/resolve",
    "POST /api/issues/1/reopen",
  ]);
});

test("mute from a row is for a day, and the model's suggestion is its first button", async () => {
  const fetched = open("/issues?open=2", {
    "GET /api/issues/2": detail(BILLING),
    "POST /api/issues/2/mute": { body: { ...BILLING, muted: true } },
  });
  await listed();
  fireEvent.click(
    await screen.findByRole("button", { name: /^Mute for a week/ }),
  );
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/2/mute")).toHaveLength(1);
  });
  expect(fetched.to("POST /api/issues/2/mute")[0]?.body).toEqual({
    for_minutes: 10080,
  });
  await screen.findByText("Muted 1 for a week.");
  // What is muted leaves the group, and the row it was is closed.
  await waitFor(() => {
    expect(window.location.search).toBe("");
  });
  fireEvent.click(rowButton("Upstream timeouts"));
  fireEvent.click(await screen.findByRole("button", { name: /^Mute( M)?$/ }));
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/2/mute")).toHaveLength(2);
  });
  expect(fetched.to("POST /api/issues/2/mute")[1]?.body).toEqual({
    for_minutes: 1440,
  });
});

test("the keys move between rows, resolve the one focused, undo it and go to the search", async () => {
  const fetched = open("/issues", {
    "POST /api/issues/1/resolve": { body: { ...DISK, status: "resolved" } },
    "POST /api/issues/1/reopen": { body: DISK },
  });
  await listed();
  fireEvent.keyDown(document.body, { key: "j" });
  expect(document.activeElement).toBe(rowButton("Disk nearly full"));
  fireEvent.keyDown(document.activeElement as Element, { key: "j" });
  expect(document.activeElement).toBe(rowButton("Upstream timeouts"));
  fireEvent.keyDown(document.activeElement as Element, { key: "k" });
  fireEvent.keyDown(document.activeElement as Element, { key: "e" });
  await screen.findByText("Resolved 1.");
  fireEvent.keyDown(document.body, { key: "z" });
  await screen.findByText("Undone.");
  expect(posts(fetched)).toEqual([
    "POST /api/issues/1/resolve",
    "POST /api/issues/1/reopen",
  ]);
  fireEvent.keyDown(document.body, { key: "/" });
  expect(document.activeElement).toBe(
    screen.getByRole("searchbox", { name: "Search issues" }),
  );
  // A letter typed in the search is text, not a key.
  fireEvent.keyDown(document.activeElement as Element, { key: "e" });
  expect(posts(fetched)).toHaveLength(2);
});

test("a key acts on the focused row before the open one", async () => {
  const fetched = open("/issues?open=2", {
    "GET /api/issues/2": detail(BILLING),
    "POST /api/issues/1/resolve": { body: { ...DISK, status: "resolved" } },
    "POST /api/issues/1/mute": { body: { ...DISK, muted: true } },
  });
  await listed();
  await screen.findByRole("button", { name: /^Mute for a week/ });
  rowButton("Disk nearly full").focus();
  fireEvent.keyDown(document.activeElement as Element, { key: "e" });
  await screen.findByText("Resolved 1.");
  expect(posts(fetched)).toEqual(["POST /api/issues/1/resolve"]);
});

test("a key with no row focused acts on the open one", async () => {
  const fetched = open("/issues?open=2", {
    "GET /api/issues/2": detail(BILLING),
    "POST /api/issues/2/mute": { body: { ...BILLING, muted: true } },
  });
  await listed();
  await screen.findByRole("button", { name: /^Mute for a week/ });
  (document.activeElement as HTMLElement | null)?.blur();
  fireEvent.keyDown(document.body, { key: "m" });
  await waitFor(() => {
    expect(posts(fetched)).toEqual(["POST /api/issues/2/mute"]);
  });
});

test("the shortcuts can be turned off, and then no letter acts", async () => {
  const fetched = open();
  await listed();
  fireEvent.click(
    screen.getByRole("button", { name: "Turn the shortcuts off" }),
  );
  rowButton("Disk nearly full").focus();
  fireEvent.keyDown(document.activeElement as Element, { key: "e" });
  fireEvent.keyDown(document.body, { key: "j" });
  expect(posts(fetched)).toEqual([]);
  fireEvent.click(
    screen.getByRole("button", { name: "Turn the shortcuts on" }),
  );
  window.localStorage.clear();
});

test("the search and the types are kept in the address and sent to the hub", async () => {
  const fetched = open();
  await listed();
  fireEvent.input(screen.getByRole("searchbox", { name: "Search issues" }), {
    target: { value: "disk" },
  });
  await waitFor(() => {
    expect(window.location.search).toBe("?q=disk");
  });
  await waitFor(() => {
    expect(issueReads(fetched).at(-1)?.q).toBe("disk");
  });
  const chips = screen.getByRole("group", { name: "Type" });
  expect(
    within(chips)
      .getAllByRole("button")
      .map((b) => b.textContent),
  ).toEqual(["Every type", "Observation", "Error", "Warning", "Info"]);
  fireEvent.click(within(chips).getByRole("button", { name: "Error" }));
  await waitFor(() => {
    expect(issueReads(fetched).at(-1)?.type).toBe("error");
  });
  expect(within(chips).getByRole("button", { name: "Error" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
});

test("an old address by kind reads as its type, and by state as grouped by what to do", async () => {
  const fetched = open("/issues?kind=observation&group=state&view=table");
  await screen.findByRole("table");
  expect(issueReads(fetched)[0]?.type).toBe("observation");
  expect(
    screen.getByRole<HTMLSelectElement>("combobox", {
      name: "Group the table",
    }).value,
  ).toBe("todo");
});

test("every view can be chosen, and the list's period only on the list", async () => {
  open();
  await listed();
  const views = screen.getByRole("group", { name: "View" });
  expect(
    within(views).getByRole("button", { name: "Stories" }),
  ).toHaveAttribute("aria-pressed", "true");
  const period = screen.getByRole("group", { name: "Period" });
  expect(
    within(period).getByRole("button", { name: "7 days" }),
  ).not.toBeDisabled();
  fireEvent.click(within(views).getByRole("button", { name: "Table" }));
  expect(await screen.findByRole("table")).toBeInTheDocument();
  expect(window.location.search).toBe("?view=table");
  expect(screen.queryByRole("group", { name: "Period" })).toBeNull();
  fireEvent.click(
    within(views).getByRole("button", { name: "Where it hurts" }),
  );
  expect(window.location.search).toBe("?view=where");
  expect(
    screen.getByRole("combobox", { name: "Order the services" }),
  ).toBeInTheDocument();
  expect(screen.queryByRole("group", { name: "Period" })).toBeNull();
});

// Midnight `back` days before today's, where the page is.
function midnight(back: number): number {
  const at = new Date();
  return new Date(
    at.getFullYear(),
    at.getMonth(),
    at.getDate() - back,
  ).getTime();
}

// How many hours before the current one the hour starting at `ms` began.
// How many hours before the current one the hub's hour that begins at `ms`,
// or the first after it, starts. In a zone half an hour off UTC's hours a
// local hour is not one of the hub's, and the hour that holds it began in the
// half hour before, which a day's count gives to the day it began in.
function backTo(ms: number): number {
  const now = Date.now();
  return Math.floor((now - (now % H) - ms) / H);
}

function hoursSince(days: number): number {
  const now = Date.now();
  return Math.round((now - (now % H) - midnight(days - 1)) / H) + 1;
}

// The hub's hours for the ids asked: each issue seen in the hour that began
// `back` hours before the current one, for each `back` given.
function hoursOf(seen: Record<number, number[]>): (call: Call) => Reply {
  return (call) => {
    const q = query(call);
    const hours = Number(q.hours);
    const now = Date.now();
    return {
      body: {
        first_hour_ms: now - (now % H) - (hours - 1) * H,
        hours,
        issues: (q.ids ?? "")
          .split(",")
          .map(Number)
          .filter((id) => id in seen)
          .map((id) => ({
            id,
            seen: (seen[id] ?? []).map((back) => hours - 1 - back),
          })),
      },
    };
  };
}

test("over 7 days the list reads its rows' hours once and draws them on a week from midnight", async () => {
  pinClock();
  const week = hoursSince(7);
  const fetched = open("/issues?range=168", {
    "GET /api/issues/hours": hoursOf({ 6: [100, 99], 1: [0] }),
  });
  await listed();
  const hourReads = () =>
    fetched.calls.filter((c) => c.path.startsWith("/api/issues/hours"));
  await waitFor(() => {
    expect(hourReads()).toHaveLength(1);
  });
  const reads = hourReads();
  const q = query(reads[0] as Call);
  expect(q.hours).toBe(String(week));
  expect(q.ids?.split(",").map(Number)).toEqual(
    expect.arrayContaining([1, 2, 3, 6, 7]),
  );
  // A tick for each midnight after the first, named by the day it begins.
  await waitFor(() => {
    expect(document.querySelectorAll(".il-tick")).toHaveLength(6);
  });
  // A stopped row seen days ago has its bar over the week, where its day had
  // none.
  await waitFor(() => {
    expect(rowButton("Stopped 6").querySelector(".il-span")).not.toBeNull();
  });
  expect(rowButton("Stopped 7").querySelector(".il-span")).toBeNull();
  expect(rowButton("Stopped 7").textContent).toContain("Earlier");
  const period = screen.getByRole("group", { name: "Period" });
  fireEvent.click(within(period).getByRole("button", { name: "24 hours" }));
  expect(window.location.search).toBe("");
  await waitFor(() => {
    expect(
      [...document.querySelectorAll(".il-tick")].map((t) => t.textContent),
    ).toContain("12:00");
  });
});

test("the table holds every open issue outside Set aside, sorted by what to do", async () => {
  const fetched = open("/issues?view=table");
  const table = await screen.findByRole("table");
  // One page sorted by the hub, beside the totals; no groups and no stories.
  expect(tableReads(fetched)).toEqual([
    {
      status: "open",
      sort: "state",
      dir: "asc",
      group: "none",
      offset: "0",
      limit: "50",
    },
  ]);
  expect(issueReads(fetched).map((q) => q.limit)).toEqual(["1"]);
  expect(fetched.calls.some((c) => c.path === "/api/stories")).toBe(false);
  const names = within(table)
    .getAllByRole("row")
    .slice(1)
    .map((r) => r.querySelector(".it-issue")?.textContent ?? "");
  expect(names[0]).toBe("ObservationDisk nearly full");
  expect(names[1]).toContain("Upstream timeouts");
  expect(names).toHaveLength(9);
  expect(
    screen.getByText("Rows 1 to 9 of 9. 228 more are set aside."),
  ).toBeInTheDocument();
  expect(
    within(table).getByRole("columnheader", { name: /State/ }),
  ).toHaveAttribute("aria-sort", "ascending");
  expect(
    within(table).getByRole("columnheader", { name: "Last 7 days" }),
  ).toBeInTheDocument();
});

test("the table's last column draws each row's last seven days, a bar a day, from one read", async () => {
  const fetched = open("/issues?view=table", {
    "GET /api/issues/hours": hoursOf({
      // The current hour, and three hours in the morning two days ago.
      3: [0, ...[10, 11, 12].map((h) => backTo(midnight(2) + h * H))],
      2: Array.from({ length: hoursSince(7) }, (_, i) => i),
    }),
  });
  const table = await screen.findByRole("table");
  const waiting = await within(table).findByRole("img", {
    name: "Seen on 2 days of the last 7",
  });
  const bars = [...waiting.querySelectorAll<HTMLElement>("i")];
  expect(bars).toHaveLength(7);
  expect(bars.map((b) => b.style.height)).toEqual([
    "2px",
    "2px",
    "2px",
    "2px",
    "18px",
    "2px",
    "6px",
  ]);
  expect(bars[6]?.className).toBe("on t-warning");
  // A steady issue is drawn at full height on every day it was seen.
  const billing = within(table).getByRole("img", {
    name: "Seen on 7 days of the last 7",
  });
  expect(
    [...billing.querySelectorAll<HTMLElement>("i")].every(
      (b) => b.style.height === "18px",
    ),
  ).toBe(true);
  expect(
    within(table).getAllByRole("img", { name: "Not seen in the last 7 days" })
      .length,
  ).toBeGreaterThan(0);
  const reads = fetched.calls.filter((c) =>
    c.path.startsWith("/api/issues/hours"),
  );
  expect(reads).toHaveLength(1);
  expect(query(reads[0] as Call).hours).toBe(String(hoursSince(7)));
});

test("a column head sorts by it, and again the other way", async () => {
  open("/issues?view=table");
  const table = await screen.findByRole("table");
  const seen = within(table).getByRole("button", { name: /^Seen/ });
  fireEvent.click(seen);
  const counts = () =>
    within(table)
      .getAllByRole("row")
      .slice(1)
      .map((r) => r.querySelector(".it-num")?.textContent);
  await waitFor(() => {
    expect(counts()[0]).toBe("900");
  });
  expect(
    within(table).getByRole("columnheader", { name: /Seen/ }),
  ).toHaveAttribute("aria-sort", "descending");
  fireEvent.click(seen);
  await waitFor(() => {
    expect(counts()[0]).toBe("3");
  });
});

test("the table shows fifty rows a page, with Previous and Next, kept in the address", async () => {
  const fetched = open("/issues?view=table", {
    "GET /api/issues/table": tableOf(MANY),
  });
  const table = await screen.findByRole("table");
  const rows = () => within(table).getAllByRole("row").slice(1);
  expect(rows()).toHaveLength(50);
  expect(screen.getByText(/^Rows 1 to 50 of 60\./)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Previous" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "Next" }));
  await screen.findByText(/^Rows 51 to 60 of 60\./);
  expect(window.location.search).toBe("?view=table&page=2");
  expect(rows()).toHaveLength(10);
  expect(tableReads(fetched).at(-1)).toMatchObject({ offset: "50" });
  expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
  // A new sort starts again at the first page.
  fireEvent.click(within(table).getByRole("button", { name: /^Seen/ }));
  await screen.findByText(/^Rows 1 to 50 of 60\./);
  expect(window.location.search).toBe("?view=table");
  expect(tableReads(fetched).at(-1)).toMatchObject({
    sort: "seen",
    dir: "desc",
    offset: "0",
  });
});

test("a page past the last steps back to the last", async () => {
  open("/issues?view=table&page=9", { "GET /api/issues/table": tableOf(MANY) });
  await screen.findByText(/^Rows 51 to 60 of 60\./);
  expect(window.location.search).toBe("?view=table&page=2");
});

test("every row that matches can be selected, and an action reads them all", async () => {
  const resolves = Object.fromEntries(
    MANY.map((r) => [
      `POST /api/issues/${String(r.id)}/resolve`,
      { body: { ...r, status: "resolved" } },
    ]),
  );
  const fetched = open("/issues?view=table", {
    "GET /api/issues/table": tableOf(MANY),
    ...resolves,
  });
  const table = await screen.findByRole("table");
  fireEvent.click(
    within(table).getByRole("checkbox", { name: "Select every row" }),
  );
  const bar = screen.getByRole("group", { name: "Selected issues" });
  expect(within(bar).getByText("50 selected")).toBeInTheDocument();
  fireEvent.click(
    within(bar).getByRole("button", { name: "Select all 60 that match" }),
  );
  expect(
    within(bar).getByText("All 60 that match are selected"),
  ).toBeInTheDocument();
  const before = tableReads(fetched).length;
  fireEvent.click(within(bar).getByRole("button", { name: /^Resolve/ }));
  await screen.findByText("Resolved 60.");
  expect(tableReads(fetched)[before]).toMatchObject({
    offset: "0",
    limit: "200",
  });
  expect(posts(fetched)).toHaveLength(60);
});

test("grouped by host, each host heads its rows with its count", async () => {
  open("/issues?view=table&group=host");
  const table = await screen.findByRole("table");
  const heads = [...table.querySelectorAll(".it-grp th")].map(
    (th) => th.textContent,
  );
  // Counted by the hub over every page.
  expect(heads).toEqual(["db-1 1", "web-1 8"]);
});

test("ticked rows are resolved together from the bar, in the order shown, and can be put back", async () => {
  const fetched = open("/issues?view=table", {
    "POST /api/issues/1/resolve": { body: { ...DISK, status: "resolved" } },
    "POST /api/issues/2/resolve": { body: { ...BILLING, status: "resolved" } },
    "POST /api/issues/1/reopen": { body: DISK },
    "POST /api/issues/2/reopen": { body: BILLING },
  });
  await screen.findByRole("table");
  fireEvent.click(
    screen.getByRole("checkbox", {
      name: "Select Upstream timeouts to the billing API",
    }),
  );
  fireEvent.click(
    screen.getByRole("checkbox", { name: "Select Disk nearly full" }),
  );
  const bar = screen.getByRole("group", { name: "Selected issues" });
  expect(within(bar).getByText("2 selected")).toBeInTheDocument();
  fireEvent.click(within(bar).getByRole("button", { name: /^Resolve/ }));
  await screen.findByText("Resolved 2.");
  expect(posts(fetched)).toEqual([
    "POST /api/issues/1/resolve",
    "POST /api/issues/2/resolve",
  ]);
  await waitFor(() => {
    expect(screen.queryByRole("group", { name: "Selected issues" })).toBeNull();
  });
  fireEvent.click(screen.getByRole("button", { name: "Undo" }));
  await screen.findByText("Undone.");
  expect(posts(fetched).slice(2)).toEqual([
    "POST /api/issues/1/reopen",
    "POST /api/issues/2/reopen",
  ]);
});

test("the head's box ticks every row, and X ticks the row focused", async () => {
  open("/issues?view=table");
  const table = await screen.findByRole("table");
  fireEvent.click(
    within(table).getByRole("checkbox", { name: "Select every row" }),
  );
  expect(screen.getByText("9 selected")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Clear" }));
  expect(screen.queryByText(/selected$/)).toBeNull();
  fireEvent.keyDown(document.body, { key: "j" });
  const first = document.activeElement as HTMLElement;
  expect(first).toHaveAttribute("aria-expanded", "false");
  fireEvent.keyDown(first, { key: "x" });
  expect(screen.getByText("1 selected")).toBeInTheDocument();
  // From the row's own box too.
  const box = within(first.closest("tr") as HTMLElement).getByRole("checkbox");
  box.focus();
  fireEvent.keyDown(box, { key: "x" });
  expect(screen.queryByText(/selected$/)).toBeNull();
});

test("ignoring ticked rows asks first, says which it skips, and sends nothing until confirmed", async () => {
  const observation = { ...DISK };
  const fetched = open("/issues?view=table", {
    "POST /api/issues/2/ignore": {
      body: { ...BILLING, status: "resolved", rule_id: 5 },
    },
  });
  await screen.findByRole("table");
  fireEvent.click(
    screen.getByRole("checkbox", {
      name: `Select ${String(observation.title)}`,
    }),
  );
  fireEvent.click(
    screen.getByRole("checkbox", {
      name: "Select Upstream timeouts to the billing API",
    }),
  );
  fireEvent.click(screen.getByRole("button", { name: "Add an ignore rule" }));
  const ask = screen.getByRole("group", { name: "Ignore 1 pattern?" });
  expect(ask.textContent).toContain(
    "1 selected is not a log pattern and will be skipped.",
  );
  expect(posts(fetched)).toEqual([]);
  fireEvent.click(
    within(ask).getByRole("button", { name: "Ignore the pattern" }),
  );
  await screen.findByText(/Ignored 1 pattern\. 1 skipped\./);
  expect(posts(fetched)).toEqual(["POST /api/issues/2/ignore"]);
});

test("a row of the table opens the chosen issue in a panel at the right, kept in the address", async () => {
  open("/issues?view=table", { "GET /api/issues/1": detail(DISK) });
  const table = await screen.findByRole("table");
  const disk = within(table)
    .getByText("Disk nearly full")
    .closest("tr") as HTMLElement;
  const name = within(disk).getByRole("button", {
    name: /^\w+ Disk nearly full$/,
  });
  expect(name).toHaveAttribute("aria-expanded", "false");
  expect(name).not.toHaveAttribute("aria-controls");
  // A pointer may choose the row anywhere.
  fireEvent.click(disk);
  const panel = await screen.findByRole("complementary", {
    name: "The selected issue",
  });
  expect(window.location.search).toBe("?view=table&row=1");
  expect(within(panel).getByText("Needs you")).toHaveClass("need");
  expect(
    await within(panel).findByText(/The data volume is at 94 %/),
  ).toBeInTheDocument();
  expect(disk).toHaveAttribute("aria-current", "true");
  expect(name).toHaveAttribute("aria-expanded", "true");
  expect(name).toHaveAttribute("aria-controls", panel.id);
  expect(panel.id).not.toBe("");
  fireEvent.keyDown(document.body, { key: "Escape" });
  await waitFor(() => {
    expect(
      screen.queryByRole("complementary", { name: "The selected issue" }),
    ).toBeNull();
  });
  expect(document.activeElement).toBe(name);
});

test("a row's name is the button that opens its panel, and Close shuts it", async () => {
  open("/issues?view=table", { "GET /api/issues/2": detail(BILLING) });
  const table = await screen.findByRole("table");
  const billing = within(table).getByRole("button", {
    name: /^Warning Upstream timeouts/,
  });
  // The keys move between the rows' buttons; a button opens on Enter.
  fireEvent.keyDown(document.body, { key: "j" });
  fireEvent.keyDown(document.activeElement as Element, { key: "j" });
  expect(document.activeElement).toBe(billing);
  fireEvent.click(billing);
  const panel = await screen.findByRole("complementary", {
    name: "The selected issue",
  });
  fireEvent.click(within(panel).getByRole("button", { name: /^Close/ }));
  await waitFor(() => {
    expect(
      screen.queryByRole("complementary", { name: "The selected issue" }),
    ).toBeNull();
  });
});

test("resolve all reads the whole stopped group, asks first and resolves each", async () => {
  const fetched = open("/issues", {
    "POST /api/issues/6/resolve": {
      body: { ...STOPPED[0], status: "resolved" },
    },
    "POST /api/issues/7/resolve": {
      body: { ...STOPPED[1], status: "resolved" },
    },
  });
  await listed();
  fireEvent.click(screen.getByRole("button", { name: "Resolve all 2" }));
  const ask = await screen.findByRole("group", {
    name: "Resolve all 2 stopped issues?",
  });
  expect(issueReads(fetched).at(-1)).toMatchObject({
    bucket: "stopped",
    limit: "200",
  });
  expect(posts(fetched)).toEqual([]);
  fireEvent.click(within(ask).getByRole("button", { name: "Resolve all 2" }));
  await screen.findByText("Resolved 2.");
  expect(posts(fetched)).toEqual([
    "POST /api/issues/6/resolve",
    "POST /api/issues/7/resolve",
  ]);
});

test("cancelling resolve all sends nothing", async () => {
  const fetched = open();
  await listed();
  fireEvent.click(screen.getByRole("button", { name: "Resolve all 2" }));
  const ask = await screen.findByRole("group", {
    name: "Resolve all 2 stopped issues?",
  });
  fireEvent.click(within(ask).getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("group", { name: /stopped issues\?/ })).toBeNull();
  expect(posts(fetched)).toEqual([]);
});

test("set aside is a sentence that adds the suggested ignore rules and shows them when asked", async () => {
  const fetched = open("/issues", {}, (call) => {
    const q = query(call);
    if (q.bucket === "aside" && q.suggested === "1") return page([ASIDE]);
    const reply = hub(call);
    return {
      body: {
        ...(reply.body as Body),
        totals: { ...TOTALS, suggested_ignores: 1 },
      },
    };
  });
  await listed();
  expect(
    screen.getByText(
      /Judged harmless, muted, or on a host you turned off\. Panoptes suggests an ignore rule for 1 of them\./,
    ),
  ).toBeInTheDocument();
  const sentence = screen
    .getByText(/228 set aside\./)
    .closest(".il-aside") as HTMLElement;
  fireEvent.click(within(sentence).getByRole("button", { name: "Show them" }));
  expect(
    await screen.findByRole("heading", { level: 2, name: "Set aside" }),
  ).toBeInTheDocument();
  expect(rowButton("Set aside nine")).toBeInTheDocument();
  fireEvent.click(
    screen.getByRole("button", { name: "Add 1 suggested ignore rules" }),
  );
  const ask = await screen.findByRole("group", { name: "Add 1 ignore rule?" });
  expect(issueReads(fetched).at(-1)).toMatchObject({
    bucket: "aside",
    suggested: "1",
  });
  fireEvent.click(within(ask).getByRole("button", { name: "Cancel" }));
  expect(posts(fetched)).toEqual([]);
});

test("suggestions waiting lead to their review, under the list's filters, only while there are any", async () => {
  open("/issues?q=billing&type=warning", {}, (call) => {
    const reply = hub(call);
    return {
      body: {
        ...(reply.body as Body),
        totals: { ...TOTALS, suggestions: 3 },
      },
    };
  });
  await listed();
  const line = await screen.findByText("3 suggestions are waiting.");
  const link = within(line.closest("p") as HTMLElement).getByRole("link", {
    name: "Review them one at a time",
  });
  expect(link).toHaveAttribute("href", "/issues/review?q=billing&type=warning");
  fireEvent.click(screen.getByRole("button", { name: "Table" }));
  expect(screen.getByText("3 suggestions are waiting.")).toBeInTheDocument();
});

test("one suggestion is told in the singular", async () => {
  open("/issues", {}, (call) => {
    const reply = hub(call);
    return {
      body: {
        ...(reply.body as Body),
        totals: { ...TOTALS, suggestions: 1 },
      },
    };
  });
  expect(
    await screen.findByText("1 suggestion is waiting."),
  ).toBeInTheDocument();
});

test("no suggestion waiting draws no way to the review", async () => {
  open();
  await listed();
  expect(screen.queryByText(/suggestions? (is|are) waiting/)).toBeNull();
  expect(
    screen.queryByRole("link", { name: "Review them one at a time" }),
  ).toBeNull();
});

test("the day's maintenance is told under Explained by a change, and opens with the way to its issues", async () => {
  const at = Date.now() - 10 * H;
  open("/issues", {
    "GET /api/maintenance": {
      body: {
        windows: [
          {
            id: 3,
            start_ms: at - 4 * MIN,
            end_ms: at + 14 * MIN,
            holds_until_ms: at + 14 * MIN,
            settled: true,
            events: [
              {
                kind: "updated",
                words: "Home Assistant Core updated",
                source_id: 3,
                host: "Home Assistant",
                at_ms: at,
              },
            ],
            more_events: 0,
            began: 123,
            stopped: 123,
            still: 0,
            words: "Home Assistant Core updated",
          },
        ],
      },
    },
  });
  await listed();
  expect(groupTitles()).toContain("Explained by a change");
  const window = rowButton("Home Assistant Core updated");
  expect(window.textContent).toContain(
    "Home Assistant. 123 issues began and stopped",
  );
  expect(window.querySelector(".il-mnt")).not.toBeNull();
  fireEvent.click(window);
  expect(window.textContent).toBeTruthy();
  expect(
    screen.getByRole("link", { name: "Show the 123 issues" }),
  ).toHaveAttribute("href", "/issues?maintenance=3&group=none");
});

test("resolved issues are one list, headed by the page's name, with the way back to every open issue", async () => {
  const done = row({
    id: 50,
    topic: "Old trouble",
    status: "resolved",
    bucket: null,
  });
  const fetched = open(
    "/issues?status=resolved",
    { "GET /api/issues/50": detail(done) },
    () => page([done]),
  );
  expect(
    await screen.findByRole("heading", { level: 1, name: "Issues" }),
  ).toBeInTheDocument();
  await waitFor(() => {
    expect(rowButton("Old trouble")).toBeInTheDocument();
  });
  expect(issueReads(fetched)[0]).toMatchObject({
    status: "resolved",
    limit: "50",
  });
  expect(issueReads(fetched)[0]?.bucket).toBeUndefined();
  expect(screen.getByText(/Showing resolved issues/)).toBeInTheDocument();
  expect(
    screen.getByRole("link", { name: "Show every open issue" }),
  ).toHaveAttribute("href", "/issues");
  fireEvent.click(rowButton("Old trouble"));
  expect(
    await screen.findByRole("button", { name: "Reopen" }),
  ).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /^Resolve/ })).toBeNull();
});

test("a host's issues from its page name the host in the line over the list", async () => {
  open("/issues?source=1&status=all", {}, () => page([]));
  expect(await screen.findByText(/Showing issues on nas/)).toBeInTheDocument();
});

test("with nothing open the list says so, and narrowed it offers to clear the filters", async () => {
  const empty = {
    ...TOTALS,
    buckets: { needs: 0, live: 0, wait: 0, stopped: 0, aside: 0 },
  };
  open("/issues?q=nothing", {}, () => page([], { totals: empty }));
  expect(await screen.findByText(/No open issues match\./)).toBeInTheDocument();
  expect(
    screen.getByRole("link", { name: "Clear the filters" }),
  ).toHaveAttribute("href", "/issues");
  expect(
    screen.getByRole("heading", { level: 1, name: "Nothing needs you." }),
  ).toBeInTheDocument();
  expect(document.querySelector(".il-pulse")).toBeNull();
});

test("a list the hub refuses says why and can be read again", async () => {
  let turn = 0;
  open("/issues", {}, (call) => {
    turn += 1;
    return turn <= 4
      ? { status: 500, body: { detail: "The hub is busy." } }
      : hub(call);
  });
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The hub is busy.",
  );
  fireEvent.click(screen.getByRole("button", { name: "Read again" }));
  await listed();
});

test("text from logs and the model is shown as text", async () => {
  const hostile = row({
    id: 60,
    topic: "<img src=x onerror=alert(1)>",
    bucket: "live",
  });
  open("/issues", {}, (call) =>
    query(call).bucket === "live" ? page([hostile]) : hub(call),
  );
  await listed();
  expect(rowButton("<img src=x onerror=alert(1)>")).toBeInTheDocument();
  expect(document.querySelector(".issue-list img")).toBeNull();
});

test("the page uses no deleted class and its select is the system's", async () => {
  open("/issues?view=table");
  await screen.findByRole("table");
  expect(deletedClassesIn()).toEqual([]);
  expect(selectsOutOfSystem()).toEqual([]);
  fireEvent.click(screen.getByRole("button", { name: "Stories" }));
  await listed();
  expect(deletedClassesIn()).toEqual([]);
});

test("A takes the model's suggestion; one to ignore asks first, and Esc takes the question back", async () => {
  const bt = row({
    id: 8,
    level: 30,
    topic: "Bluetooth proxy failures",
    bucket: "live",
    action: "ignore_pattern",
    stream: { id: 31, name: "bluetooth proxy" },
  });
  const fetched = open(
    "/issues",
    { "GET /api/issues/8": detail(bt) },
    (call) => (query(call).bucket === "live" ? page([bt]) : hub(call)),
  );
  await listed();
  rowButton("Bluetooth proxy failures").focus();
  fireEvent.keyDown(document.activeElement as Element, { key: "a" });
  const ask = await screen.findByRole("group", {
    name: "Ignore this pattern?",
  });
  expect(window.location.search).toBe("?open=8");
  expect(ask.textContent).toContain("on bluetooth proxy");
  fireEvent.keyDown(document.activeElement as Element, { key: "Escape" });
  await waitFor(() => {
    expect(
      screen.queryByRole("group", { name: "Ignore this pattern?" }),
    ).toBeNull();
  });
  fireEvent.keyDown(document.body, { key: "i" });
  expect(
    await screen.findByRole("group", { name: "Ignore this pattern?" }),
  ).toBeInTheDocument();
  expect(posts(fetched)).toEqual([]);
});

test("a key with a modifier is the browser's", async () => {
  const fetched = open();
  await listed();
  rowButton("Disk nearly full").focus();
  fireEvent.keyDown(document.activeElement as Element, {
    key: "e",
    metaKey: true,
  });
  fireEvent.keyDown(document.activeElement as Element, {
    key: "e",
    ctrlKey: true,
  });
  expect(posts(fetched)).toEqual([]);
});

test("turned off in an earlier visit, no key acts and the line offers to turn them on", async () => {
  window.localStorage.setItem("panoptes.keys", "off");
  onTestFinished(() => {
    window.localStorage.clear();
  });
  const fetched = open();
  await listed();
  expect(
    screen.getByRole("button", { name: "Turn the shortcuts on" }),
  ).toBeInTheDocument();
  expect(document.querySelector(".il-keys kbd")).toBeNull();
  // The buttons say no key either.
  rowButton("Disk nearly full").focus();
  fireEvent.keyDown(document.activeElement as Element, { key: "e" });
  expect(posts(fetched)).toEqual([]);
});

test("on a touch screen there is no line of keys and no key acts", async () => {
  pinClock();
  vi.stubGlobal("matchMedia", (q: string) => ({
    matches: q === "(pointer: coarse)",
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  }));
  const fetched = open();
  await listed();
  expect(document.querySelector(".il-keys")).toBeNull();
  rowButton("Disk nearly full").focus();
  fireEvent.keyDown(document.activeElement as Element, { key: "e" });
  expect(posts(fetched)).toEqual([]);
});

// Where it hurts as the hub answers it: each issue's hours as offsets from
// the first of the month's hours.
function trouble(): (call: Call) => Reply {
  const hours = hoursSince(30);
  const now = Date.now();
  const first = now - (now % H) - (hours - 1) * H;
  const at = (back: number) => hours - 1 - back;
  const onDays = (days: [number, number][]) =>
    days.flatMap(([back, n]) =>
      Array.from({ length: n }, (_, h) => at(backTo(midnight(back) + h * H))),
    );
  const issue = (overrides: Body): Body => ({
    title: "a pattern",
    topic: null,
    kind: "log",
    level: 30,
    status: "open",
    bucket: "wait",
    flapping: false,
    source: { id: 2, name: "db-1" },
    stream: { id: 21, name: "postgres" },
    seen: [],
    ...overrides,
  });
  return () => ({
    body: {
      first_hour_ms: first,
      hours,
      more: 0,
      services: 20,
      issues: [
        issue({
          id: 1,
          kind: "observation",
          level: null,
          title: "Disk nearly full",
          bucket: "needs",
          seen: [at(0)],
        }),
        issue({
          id: 5,
          topic: "Queries slower than 2 seconds",
          // Longer each day it came back, on five of the last seven.
          seen: onDays([
            [6, 1],
            [4, 2],
            [3, 3],
            [2, 4],
            [1, 6],
          ]),
        }),
        issue({
          id: 8,
          topic: "Bluetooth proxy transaction failures",
          bucket: "live",
          source: { id: 3, name: "Home Assistant" },
          stream: { id: 31, name: "bluetooth proxy" },
          seen: Array.from({ length: hours }, (_, i) => i),
        }),
        issue({
          id: 9,
          topic: "Out of memory, container restarted",
          level: 40,
          status: "resolved",
          bucket: null,
          source: { id: 1, name: "web-1" },
          stream: { id: 11, name: "app" },
          seen: onDays([[12, 2]]),
        }),
      ],
      maintenance: [
        {
          id: 4,
          words: "runner-2 recreated on build-1",
          source: { id: 4, name: "build-1" },
          stream: { id: 41, name: "runner-2" },
          issues: 24,
          seen: [at(0)],
        },
      ],
    },
  });
}

function hurtRows(): string[] {
  return [...document.querySelectorAll(".wh-grid .wh-row .wh-lab")].map(
    (b) => b.textContent,
  );
}

test("where it hurts reads only the totals, and the groups once another view is chosen", async () => {
  pinClock();
  const fetched = open("/issues?view=where", {
    "GET /api/issues/trouble": trouble(),
  });
  const ledger = await screen.findByRole("region", { name: "Where it hurts" });
  await within(ledger).findByText("postgres on db-1 is the one to watch.");
  expect(issueReads(fetched).map((q) => [q.limit, q.totals])).toEqual([
    ["1", undefined],
  ]);
  expect(fetched.calls.some((c) => c.path === "/api/stories")).toBe(false);
  const views = screen.getByRole("group", { name: "View" });
  fireEvent.click(within(views).getByRole("button", { name: "Stories" }));
  await listed();
  expect(groupTitles()).toEqual([
    "Needs you",
    "Still happening",
    "Can wait",
    "Stopped",
  ]);
  expect(fetched.calls.some((c) => c.path === "/api/stories")).toBe(true);
});

test("where it hurts is read without waiting for the list", async () => {
  pinClock();
  open("/issues?view=where", { "GET /api/issues/trouble": trouble() }, () => ({
    hang: true,
  }));
  const ledger = await screen.findByRole("region", { name: "Where it hurts" });
  expect(
    await within(ledger).findByText("postgres on db-1 is the one to watch."),
  ).toBeInTheDocument();
});

test("where it hurts names the service to watch and draws a service a row and a day a cell", async () => {
  pinClock();
  const fetched = open("/issues?view=where", {
    "GET /api/issues/trouble": trouble(),
  });
  const ledger = await screen.findByRole("region", { name: "Where it hurts" });
  await within(ledger).findByText("postgres on db-1 is the one to watch.");
  expect(ledger.querySelector(".wh-lead p")?.textContent).toBe(
    "postgres on db-1 is the one to watch. It had trouble on 6 of the last 7 days.",
  );
  expect(
    fetched.calls.find((c) => c.path.startsWith("/api/issues/trouble"))?.path,
  ).toBe(`/api/issues/trouble?hours=${String(hoursSince(30))}`);
  expect(hurtRows()).toEqual([
    "postgresdb-1",
    "bluetooth proxyHome Assistant",
    "appweb-1",
    "runner-2build-1",
  ]);
  const tails = [...document.querySelectorAll(".wh-grid .wh-tail")].map(
    (t) => t.textContent,
  );
  expect(tails).toEqual([
    "Needs youTrouble on 6 of 30 days",
    "Every day this monthTrouble on 30 of 30 days",
    "Quiet this weekTrouble on 1 of 30 days",
    "Explained each timeNo trouble of its own",
  ]);
  expect(
    screen.getByText("16 other services had no trouble in the last 30 days."),
  ).toBeInTheDocument();
  // Each day with something to tell is a button that says it in words.
  const today = within(ledger).getByRole("button", {
    name: /^postgres on db-1, .*: 1 hour of trouble, observation at worst, needs you$/,
  });
  expect(today.className).toContain("need");
  const steady = within(ledger).getAllByRole("button", {
    name: /^bluetooth proxy on Home Assistant, .*: on and off all day, warning at worst$/,
  });
  // Every earlier day was all day; today is not over, so it says since when.
  expect(steady).toHaveLength(29);
  expect(
    within(ledger).getByRole("button", {
      name: /^bluetooth proxy on Home Assistant, .*: on and off since midnight, warning at worst$/,
    }),
  ).toBeInTheDocument();
  expect(steady[0]?.className).toContain("l2");
  expect(
    within(ledger).getByRole("button", {
      name: /^runner-2 on build-1, .*: maintenance only$/,
    }).className,
  ).toContain("mnt");
});

test("just after midnight, an issue seen in today's one hour is on and off since midnight, not all day", async () => {
  pinClock(new Date(2026, 11, 3, 0, 10).getTime());
  open("/issues?view=where", { "GET /api/issues/trouble": trouble() });
  const ledger = await screen.findByRole("region", { name: "Where it hurts" });
  const today = await within(ledger).findByRole("button", {
    name: /^postgres on db-1, .*: on and off since midnight, observation at worst, needs you$/,
  });
  fireEvent.click(today);
  const day = screen.getByRole("complementary", { name: "postgres on db-1" });
  expect(
    within(day).getByText(/On and off since midnight/),
  ).toBeInTheDocument();
  expect(within(day).queryByText(/all day/)).toBeNull();
});

test("a day of where it hurts opens what happened then, and closes with Escape", async () => {
  pinClock();
  open("/issues?view=where", { "GET /api/issues/trouble": trouble() });
  const ledger = await screen.findByRole("region", { name: "Where it hurts" });
  const cell = await within(ledger).findByRole("button", {
    name: /^postgres on db-1, .*needs you$/,
  });
  fireEvent.click(cell);
  expect(cell).toHaveAttribute("aria-pressed", "true");
  const day = screen.getByRole("complementary", { name: "postgres on db-1" });
  expect(within(day).getByText("Disk nearly full")).toBeInTheDocument();
  expect(within(day).getByText(/About 1 hour/)).toBeInTheDocument();
  expect(within(day).getByRole("link", { name: "Open it" })).toHaveAttribute(
    "href",
    "/issues/1",
  );
  fireEvent.keyDown(document, { key: "Escape" });
  expect(
    screen.queryByRole("complementary", { name: "postgres on db-1" }),
  ).toBeNull();
  fireEvent.click(
    within(ledger).getByRole("button", { name: /^runner-2 on build-1/ }),
  );
  const window = screen.getByRole("complementary", {
    name: "runner-2 on build-1",
  });
  expect(
    within(window).getByText("runner-2 recreated on build-1"),
  ).toBeInTheDocument();
  expect(
    within(window).getByRole("link", { name: "Show its issues" }),
  ).toHaveAttribute("href", "/issues?maintenance=4&group=none");
  fireEvent.click(
    within(window).getByRole("button", {
      name: "See this service in the table",
    }),
  );
  expect(window.isConnected).toBe(false);
  expect(new URLSearchParams(location.search).get("view")).toBe("table");
  expect(new URLSearchParams(location.search).get("q")).toBe("runner-2");
});

test("where it hurts is one stop in the tab order, crossed with the arrow keys", async () => {
  pinClock();
  open("/issues?view=where", { "GET /api/issues/trouble": trouble() });
  const ledger = await screen.findByRole("region", { name: "Where it hurts" });
  await within(ledger).findByText("postgres on db-1 is the one to watch.");
  const cells = [
    ...ledger.querySelectorAll<HTMLButtonElement>("button.wh-cell"),
  ];
  expect(cells.filter((c) => c.tabIndex === 0)).toHaveLength(1);
  const first = cells.find((c) => c.tabIndex === 0) as HTMLButtonElement;
  first.focus();
  fireEvent.keyDown(first, { key: "ArrowRight" });
  const next = document.activeElement as HTMLElement;
  expect(next).not.toBe(first);
  expect(next.getAttribute("aria-label")).toMatch(/^postgres on db-1/);
  fireEvent.keyDown(next, { key: "ArrowDown" });
  expect(document.activeElement?.getAttribute("aria-label")).toMatch(
    /^bluetooth proxy on Home Assistant/,
  );
  expect(cells.filter((c) => c.tabIndex === 0)).toHaveLength(1);
});

test("where it hurts follows the type and the search, and groups by host when asked", async () => {
  pinClock();
  open("/issues?view=where", { "GET /api/issues/trouble": trouble() });
  await screen.findByText("postgres on db-1 is the one to watch.");
  fireEvent.change(
    screen.getByRole("combobox", { name: "Order the services" }),
    { target: { value: "host" } },
  );
  expect(
    [...document.querySelectorAll(".wh-grp")].map((g) => g.textContent),
  ).toEqual(["build-1", "db-1", "Home Assistant", "web-1"]);
  const chips = screen.getByRole("group", { name: "Type" });
  fireEvent.click(within(chips).getByRole("button", { name: "Error" }));
  await waitFor(() => {
    expect(hurtRows()).toEqual(["app"]);
  });
  expect(document.querySelector(".wh-lead p")?.textContent).toBe(
    "app on web-1 is the one to watch. It had trouble on 1 of the last 30 days, and none this week.",
  );
});

test("where it hurts counts only services among those with trouble, and says nothing of none left", async () => {
  const hours = hoursSince(30);
  const body = (services: number): Body => ({
    first_hour_ms: Date.now() - (Date.now() % H) - (hours - 1) * H,
    hours,
    more: 0,
    maintenance: [],
    services,
    issues: [
      {
        id: 1,
        title: "a pattern",
        topic: null,
        kind: "log",
        level: 40,
        status: "resolved",
        bucket: null,
        flapping: false,
        source: { id: 2, name: "db-1" },
        stream: { id: 21, name: "postgres" },
        seen: [hours - 30],
      },
      {
        id: 2,
        title: "The host cannot be reached",
        topic: null,
        kind: "observation",
        level: null,
        status: "resolved",
        bucket: null,
        flapping: false,
        source: { id: 4, name: "build-1" },
        stream: null,
        seen: [hours - 80],
      },
    ],
  });
  open("/issues?view=where", { "GET /api/issues/trouble": { body: body(2) } });
  expect(
    await screen.findByText(
      "1 other service had no trouble in the last 30 days.",
    ),
  ).toBeInTheDocument();
  cleanup();
  open("/issues?view=where", { "GET /api/issues/trouble": { body: body(1) } });
  const ledger = await screen.findByRole("region", { name: "Where it hurts" });
  await waitFor(() => {
    expect(hurtRows()).toHaveLength(2);
  });
  expect(within(ledger).queryByText(/had no trouble/)).toBeNull();
});

test("where it hurts with no trouble in the month says nothing stands out", async () => {
  open("/issues?view=where", {
    "GET /api/issues/trouble": {
      body: {
        first_hour_ms: 0,
        hours: hoursSince(30),
        issues: [],
        maintenance: [],
        more: 0,
        services: 3,
      },
    },
  });
  expect(await screen.findByText("No service stands out.")).toBeInTheDocument();
  expect(
    screen.getByText("3 other services had no trouble in the last 30 days."),
  ).toBeInTheDocument();
});

// --- stories ------------------------------------------------------------------

const BACKUP = row({
  id: 31,
  topic: "Backup running far longer than usual",
  bucket: "live",
  source: { id: 2, name: "db-1" },
  stream: { id: 22, name: "backup" },
  last_seen_ms: Date.now() - 9 * MIN,
  story: {
    id: 5,
    shown: 3,
    title: "Tonight's backup is filling the disk on db-1",
  },
});
const LAG = row({
  id: 32,
  topic: "Replication lag over 30 seconds",
  bucket: "wait",
  source: { id: 2, name: "db-1" },
  stream: { id: 23, name: "replica" },
  story: {
    id: 5,
    shown: 3,
    title: "Tonight's backup is filling the disk on db-1",
  },
});
const DISK_TOLD = {
  ...DISK,
  story: {
    id: 5,
    shown: 3,
    title: "Tonight's backup is filling the disk on db-1",
  },
};

function member(issue: Body, joined: string, onset: number): Body {
  return {
    issue_id: issue.id,
    title: issue.topic ?? issue.title,
    joined_by: joined,
    onset_ms: onset,
    bucket: issue.bucket,
    shown: true,
    issue,
  };
}

// At the start of a minute, so that the two that began 10 s apart began in the
// same minute whenever the test runs.
const BEGAN = Math.floor((Date.now() - 3 * H) / MIN) * MIN;

const STORY = {
  id: 5,
  title: "Tonight's backup is filling the disk on db-1",
  hub_title: "3 issues began together on db-1",
  cause:
    "The backup is writing a second full copy, which is what is filling the disk.",
  began_ms: BEGAN,
  group: "needs",
  hosts: ["db-1"],
  rule: {
    together: 2,
    within_ms: 10_000,
    began_ms: BEGAN,
    hosts: ["db-1"],
    named: null,
    late: [{ issue_id: 32, title: "replication lag", after_ms: 55 * MIN }],
  },
  resolved_ms: null,
  members: [
    member(DISK_TOLD, "together", BEGAN),
    member(BACKUP, "together", BEGAN + 10_000),
    member(LAG, "late", BEGAN + 55 * MIN),
  ],
};

// The hub with the story: its members still in their own groups' pages,
// which the list leaves out of them.
function storyHub(call: Call): Reply {
  const q = query(call);
  if (q.bucket === "needs") return page([DISK_TOLD]);
  if (q.bucket === "live") return page([BACKUP, BILLING]);
  if (q.bucket === "wait")
    return page([LAG, ...WAIT_ALL].slice(0, Number(q.limit)));
  return hub(call);
}

test("Stories is the default view, and a story is one row of its most urgent member's group", async () => {
  const fetched = open(
    "/issues",
    { "GET /api/stories": { body: { stories: [STORY] } } },
    storyHub,
  );
  await listed();
  expect(screen.getByRole("button", { name: "Stories" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  expect(screen.queryByRole("button", { name: "List" })).toBeNull();
  const story = rowButton("Tonight's backup is filling the disk on db-1");
  expect(story.closest('[data-group="needs"]')).not.toBeNull();
  expect(story.textContent).toContain("3 issues");
  expect(story.textContent).toContain("On db-1, began together");
  expect(within(story).getByText("Needs you")).toHaveClass("need");
  expect(story.querySelectorAll(".il-span")).toHaveLength(3);
  // Its members leave their own groups, which still show as many of the rest.
  expect(
    document
      .querySelector('[data-group="needs"]')
      ?.querySelectorAll(".il-unit"),
  ).toHaveLength(1);
  const live = document.querySelector('[data-group="live"]') as HTMLElement;
  expect(live.textContent).not.toContain("Backup running");
  const wait = document.querySelector('[data-group="wait"]') as HTMLElement;
  // The three it shows, less the member told in the story, as the counts say.
  expect(wait.querySelectorAll(".il-unit")).toHaveLength(2);
  expect(wait.textContent).not.toContain("Replication lag");
  expect(issueReads(fetched).find((q) => q.bucket === "wait")?.limit).toBe("3");
  expect(document.querySelector(".il-counts")?.textContent).toBe(
    "1 needs you, 0 still happening, 4 can wait, 2 stopped, 228 set aside.",
  );
});

test("under a search, a group's count leaves out only the story members the search found", async () => {
  // The hub's totals are of what the search found: the five waiting, not the
  // story's replication lag, which the search does not match.
  const narrowed = { ...TOTALS, buckets: { ...BUCKETS, wait: 5 } };
  open(
    "/issues?q=Waiting",
    { "GET /api/stories": { body: { stories: [STORY] } } },
    (call) => {
      const q = query(call);
      if (q.bucket === "wait")
        return page(WAIT_ALL.slice(0, Number(q.limit)), {
          cursor: "c3",
          totals: narrowed,
        });
      return page([], { totals: narrowed });
    },
  );
  await listed();
  const wait = document.querySelector('[data-group="wait"]') as HTMLElement;
  expect(wait.querySelectorAll(".il-unit")).toHaveLength(3);
  expect(
    within(wait).getByText("2 more can wait, each on its own."),
  ).toBeInTheDocument();
});

test("a story opens to why, its members on the axis, the chosen one and Resolve all with one Undo", async () => {
  const fetched = open(
    "/issues?story=5",
    {
      "GET /api/stories": { body: { stories: [STORY] } },
      "GET /api/issues/1": detail(DISK_TOLD),
      "GET /api/issues/31": detail(BACKUP),
      "POST /api/issues/1/resolve": {
        body: { ...DISK_TOLD, status: "resolved" },
      },
      "POST /api/issues/31/resolve": {
        body: { ...BACKUP, status: "resolved" },
      },
      "POST /api/issues/32/resolve": { body: { ...LAG, status: "resolved" } },
      "POST /api/issues/1/reopen": { body: DISK_TOLD },
      "POST /api/issues/31/reopen": { body: BACKUP },
      "POST /api/issues/32/reopen": { body: LAG },
    },
    storyHub,
  );
  await listed();
  const why = await screen.findByText(/These two began in the same minute/);
  expect(why.textContent).toContain(
    "Replication lag over 30 seconds began 55 minutes later, while both were still going. The backup is writing a second full copy",
  );
  const members = [...document.querySelectorAll(".il-member")];
  expect(members.map((m) => m.getAttribute("aria-pressed"))).toEqual([
    "true",
    "false",
    "false",
  ]);
  fireEvent.click(members[1] as HTMLElement);
  expect(
    await screen.findByRole("heading", {
      level: 3,
      name: "Backup running far longer than usual",
    }),
  ).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /^Resolve all 3/ }));
  expect(await screen.findByText("Resolved 3.")).toBeInTheDocument();
  expect(posts(fetched)).toEqual([
    "POST /api/issues/1/resolve",
    "POST /api/issues/31/resolve",
    "POST /api/issues/32/resolve",
  ]);
  fireEvent.click(screen.getByRole("button", { name: "Undo" }));
  await screen.findByText("Undone.");
  expect(posts(fetched).slice(3).sort()).toEqual([
    "POST /api/issues/1/reopen",
    "POST /api/issues/31/reopen",
    "POST /api/issues/32/reopen",
  ]);
});

test("the search finds a story by its title or a member's", async () => {
  open(
    "/issues?q=filling",
    { "GET /api/stories": { body: { stories: [STORY] } } },
    storyHub,
  );
  await listed();
  expect(rowButton("Tonight's backup")).toBeInTheDocument();
  cleanup();
  open(
    "/issues?q=nothing-like-it",
    { "GET /api/stories": { body: { stories: [STORY] } } },
    storyHub,
  );
  await screen.findByRole("heading", { level: 1 });
  await waitFor(() => {
    expect(document.querySelector(".il-unit")).toBeNull();
  });
});

test("a story that cannot be read leaves the list one issue to a row", async () => {
  open("/issues", {
    "GET /api/stories": { status: 500, body: { detail: "No." } },
  });
  await listed();
  expect(rowButton("Disk nearly full")).toBeInTheDocument();
});

test("in the table a member says Story of n, which opens the story, and its panel names it", async () => {
  open(
    "/issues?view=table&row=31",
    {
      "GET /api/stories": { body: { stories: [STORY] } },
      "GET /api/issues/31": detail(BACKUP),
      "GET /api/issues/table": tableOf([
        DISK_TOLD,
        BACKUP,
        BILLING,
        LAG,
        ...WAIT_ALL,
        ...STOPPED,
      ]),
    },
    storyHub,
  );
  const part = await screen.findByText(/One of 3 issues that began together/);
  expect(part.textContent).toBe(
    "One of 3 issues that began together: Tonight's backup is filling the disk on db-1. Read the story",
  );
  expect(
    within(part).getByRole("link", { name: "Read the story" }),
  ).toHaveAttribute("href", "/issues?story=5");
  const marks = screen.getAllByText("Story of 3");
  expect(marks).toHaveLength(3);
  expect(
    screen.getAllByRole("button", { name: /, one of a story of 3$/ }),
  ).toHaveLength(3);
  fireEvent.click(marks[0] as HTMLElement);
  expect(
    await screen.findByText(/These two began in the same minute/),
  ).toBeInTheDocument();
  expect(window.location.search).toBe("?story=5");
});
