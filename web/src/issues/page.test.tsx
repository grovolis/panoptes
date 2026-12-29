import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/preact";
import { beforeEach, expect, test, vi } from "vitest";

import { App } from "../app";
import {
  AFTERNOON,
  deletedClassesIn,
  held,
  pickerSources,
  pinClock,
  ruleFor,
  signedInRoutes,
  stubApi,
  type Call,
  type Reply,
  perIssue,
} from "../test-helpers";
import { readAhead } from "../kept";
import { KEYS } from "./keys";
import { readIssuesAhead } from "./page";

const MIN = 60_000;
const H = 60 * MIN;

// The rows below are built from the clock as the file loads, and the tests
// read them against the clock as they run. One pinned afternoon for both, so
// that neither midnight nor a new year can fall between them.
pinClock();
beforeEach(() => {
  pinClock(AFTERNOON + 1000);
});

type Body = Record<string, unknown>;

const TOTALS = {
  open: 237,
  hosts: 2,
  needs: 1,
  can_wait: 7,
  unread: 0,
  down: 0,
  ignore_suggestions: 0,
  suggestions: 0,
  next_digest_ms: new Date(2026, 11, 4, 8, 0).getTime(),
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
    baseline: false,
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
    baseline_per_hour: null,
    story: null,
    ...overrides,
  };
}

function problem(lead: Body, extra: Body = {}): Body {
  return {
    lead,
    ids: [lead.id],
    members: 1,
    patterns: [
      { id: lead.id, title: lead.title, count: lead.count, level: lead.level },
    ],
    count: lead.count,
    last_day: lead.last_day,
    baseline_per_hour: lead.baseline_per_hour,
    first_seen_ms: lead.first_seen_ms,
    last_seen_ms: lead.last_seen_ms,
    ...extra,
  };
}

const DISK = row({
  id: 1,
  kind: "observation",
  level: null,
  status: "new",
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
  last_day: Array.from({ length: 24 }, () => 6),
  baseline_per_hour: 5,
  action: "mute_week",
  action_reason: "It has gone on for days at the same rate.",
});
// One problem of three patterns: the lead and two more on the same host.
const JOBS = row({
  id: 3,
  level: 40,
  topic: "Failed jobs",
  title: "job <n> failed",
  count: 40,
});
const JOBS_2 = row({
  id: 31,
  topic: "Failed jobs",
  title: "retry <n> gave up",
});
const JOBS_3 = row({
  id: 32,
  topic: "Failed jobs",
  title: "queue <str> is stuck",
  kind: "observation",
  level: null,
  stream: null,
});
const STOPPED = [6, 7].map((id) =>
  row({
    id,
    level: 30,
    topic: `Stopped ${String(id)}`,
    bucket: "stopped",
    last_seen_ms: Date.now() - 2 * 24 * H,
    last_day: Array.from({ length: 24 }, () => 0),
  }),
);
const NOISE = row({
  id: 9,
  topic: "Set aside nine",
  bucket: "aside",
  severity: "ignore",
  action: "ignore_pattern",
});
const NOISE_2 = row({
  id: 10,
  topic: "Set aside ten",
  bucket: "aside",
  muted: true,
});
const DONE = row({ id: 11, topic: "Done", status: "resolved", bucket: null });

// The topic group of the jobs' row, whole: its three open issues and one the
// owner resolved this time.
const JOBS_LOST = row({
  id: 33,
  topic: "Failed jobs",
  title: "worker <n> lost",
  status: "resolved",
  bucket: null,
});
function member(issue: Body, resolved: number | null = null): Body {
  return {
    ...issue,
    resolved_ms: resolved,
    resolved_by: resolved === null ? null : "owner",
  };
}
function jobsGroup(left: Body[] = [JOBS, JOBS_2, JOBS_3]): Reply {
  const resolved = [JOBS, JOBS_2, JOBS_3]
    .filter((issue) => !left.includes(issue))
    .map((issue) =>
      member({ ...issue, status: "resolved", bucket: null }, Date.now() - MIN),
    );
  return {
    body: {
      source: { id: 1, name: "web-1" },
      topic: "Failed jobs",
      began_ms: Date.now() - 3 * H,
      open: left.length,
      resolved: resolved.length + 1,
      members: [
        ...left.map((issue) => member(issue)),
        ...resolved,
        member(JOBS_LOST, Date.now() - H),
      ],
    },
  };
}

const BY_TAB: Record<string, Body[]> = {
  needs: [problem(DISK)],
  ongoing: [
    problem(BILLING),
    problem(JOBS, {
      ids: [3, 31, 32],
      members: 3,
      patterns: [
        { id: 3, title: "job <n> failed", count: 40, level: 40 },
        { id: 31, title: "retry <n> gave up", count: 5, level: 40 },
        { id: 32, title: "queue <str> is stuck", count: 5, level: null },
      ],
      count: 50,
      resolved: 1,
    }),
  ],
  quiet: STOPPED.map((lead) => problem(lead)),
  aside: [problem(NOISE), problem(NOISE_2)],
  resolved: [problem(DONE)],
};

function query(call: Call): Record<string, string> {
  return Object.fromEntries(
    new URL(call.path, "http://hub").searchParams.entries(),
  );
}

// The hub's problems, a tab at a time, paged as asked.
function problemsOf(
  byTab: Record<string, Body[]> = BY_TAB,
): (call: Call) => Reply {
  return (call) => {
    const q = query(call);
    const tab = q.tab ?? "needs";
    const all = byTab[tab] ?? [];
    const offset = Number(q.offset ?? "0");
    const limit = Number(q.limit ?? "50");
    return {
      body: {
        problems: all.slice(offset, offset + limit),
        total: all.length,
        offset,
        tab,
        tabs: Object.fromEntries(
          ["needs", "ongoing", "quiet", "aside", "resolved"].map((name) => [
            name,
            (byTab[name] ?? []).length,
          ]),
        ),
        now_ms: Date.now(),
      },
    };
  };
}

function issuesPage(issues: Body[], totals: Body | null = TOTALS): Reply {
  return {
    body: {
      issues,
      next: null,
      folds: [],
      cursor: null,
      totals,
      now_ms: Date.now(),
    },
  };
}

// The issues' own read: the totals beside the problems, a group read whole
// for an action over it, and a problem's members by host and topic.
function issuesOf(totals: Body = TOTALS): (call: Call) => Reply {
  return (call) => {
    const q = query(call);
    if (q.topic === "Failed jobs") return issuesPage([JOBS_3, JOBS_2, JOBS]);
    if (q.totals === "0" && q.bucket === "stopped") return issuesPage(STOPPED);
    if (q.totals === "0" && q.bucket === "aside") {
      return issuesPage([NOISE, NOISE_2]);
    }
    return issuesPage([], totals);
  };
}

function detail(issue: Body, extra: Body = {}): Reply {
  return {
    body: {
      ...issue,
      samples: [],
      hours: [],
      baseline_per_hour: null,
      events: [],
      changes: [],
      first_logged_ms: null,
      last_logged_ms: null,
      assessment: null,
      source_first_read_ms: null,
      agent_details: null,
      related_issues: [],
      ...extra,
    },
  };
}

function open(path = "/issues", more: Parameters<typeof stubApi>[0] = {}) {
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/sources/streams": pickerSources(),
      "GET /api/issues/problems": problemsOf(),
      "GET /api/issues": issuesOf(),
      "GET /api/issues/trouble": { body: { issues: [] } },
      "GET /api/issues/hours": {
        body: { first_hour_ms: 0, hours: 720, issues: [] },
      },
      // A group's conversation, which its pane is drawn with.
      "GET /api/topics/conversation": {
        body: {
          thread: null,
          earlier: [],
          limits: { questions: 12, question_chars: 2000, calls_per_hour: 30 },
        },
      },
      ...more,
    }),
  );
  window.history.replaceState(null, "", path);
  render(<App />);
  return fetched;
}

function problemReads(fetched: { calls: Call[] }): Record<string, string>[] {
  return fetched.calls
    .filter(
      (c) => c.method === "GET" && c.path.startsWith("/api/issues/problems"),
    )
    .map(query);
}

// A request on many is told as the action on each issue it named, in its
// order, so that a test says what was acted on; `bulks` says how it was sent.
function posts(fetched: { calls: Call[] }): string[] {
  return fetched.calls
    .filter((c) => c.method === "POST" || c.method === "DELETE")
    .flatMap((c) => perIssue(c));
}

async function listed(name = "Disk nearly full"): Promise<HTMLElement> {
  return screen.findByRole("link", { name });
}

function rowOf(name: string): HTMLElement {
  const found = screen.getByRole("link", { name }).closest("tr");
  expect(found, name).not.toBeNull();
  return found as HTMLElement;
}

function names(): string[] {
  return [...document.querySelectorAll("tbody [data-row]")].map(
    (link) => link.textContent,
  );
}

function tabsNav(): HTMLElement {
  return screen.getByRole("navigation", { name: "What to do" });
}

function key(name: string, init: KeyboardEventInit = {}, target?: Element) {
  return fireEvent.keyDown(target ?? document.body, { key: name, ...init });
}

function toast(): HTMLElement {
  return document.querySelector(".toaster") as HTMLElement;
}

// What was done has been read back, and the page takes the next action.
async function idle(): Promise<void> {
  await waitFor(() => {
    expect(document.querySelector(".issues")).not.toHaveAttribute("aria-busy");
  });
}

test("the frame's count is the hub's count of things, read again when the list's own count changes", async () => {
  let byTab = BY_TAB;
  const things = (n: number) => ({
    body: {
      needs: n,
      things: n,
      suggestions: 0,
      last_run_ms: null,
      next_run_ms: null,
      interval_seconds: 300,
    },
  });
  const fetched = open("/issues", {
    "GET /api/attention": [things(1), things(0)],
    "GET /api/issues/problems": (call) => problemsOf(byTab)(call),
  });
  await listed();
  await waitFor(() => {
    expect(document.querySelector(".pillnav .n.hot")).toHaveTextContent("1");
  });
  expect(fetched.to("GET /api/attention")).toHaveLength(1);
  // The same count read again asks nothing of the frame.
  fireEvent.click(within(tabsNav()).getByRole("link", { name: /Ongoing/ }));
  await listed("Failed jobs");
  expect(fetched.to("GET /api/attention")).toHaveLength(1);
  byTab = { ...BY_TAB, needs: [] };
  fireEvent.click(within(tabsNav()).getByRole("link", { name: /Gone quiet/ }));
  await waitFor(() => {
    expect(fetched.to("GET /api/attention")).toHaveLength(2);
  });
  await waitFor(() => {
    expect(document.querySelector(".pillnav .n.hot")).toBeNull();
  });
});

test("opened again, the rows are the last ones at once, and a read that fails says so beside them", async () => {
  open();
  await listed();
  cleanup();

  open("/issues", {
    "GET /api/issues/problems": { status: 500, body: { detail: "Busy." } },
  });
  await listed();
  expect(names()).toEqual(["Disk nearly full"]);
  expect(screen.queryByText("Reading the issues.")).toBeNull();
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Busy.");
  });
  expect(names()).toEqual(["Disk nearly full"]);
  expect(screen.queryByText("The issues could not be read.")).toBeNull();
});

test("the tabs say what to do, each with its count, and the first holds what needs the owner", async () => {
  open();
  await listed();
  expect(
    within(tabsNav())
      .getAllByRole("link")
      .map((tab) => tab.textContent),
  ).toEqual([
    "Needs you1",
    "Ongoing2",
    "Gone quiet2",
    "Set aside2",
    "Resolved1",
  ]);
  expect(
    within(tabsNav()).getByRole("link", { name: /Needs you/ }),
  ).toHaveAttribute("aria-current", "page");
  expect(
    screen.getByText(
      "You were alerted about these, or they are new or worse and nobody has looked.",
    ),
  ).toBeInTheDocument();
  expect(names()).toEqual(["Disk nearly full"]);
  expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Issues");
  expect(document.title).toBe("Issues · Panoptes");
});

test("a row is the problem's name and place, its state, since when, its rate, its day and what is suggested", async () => {
  open("/issues?tab=ongoing");
  await listed("Upstream timeouts to the billing API");
  const billing = rowOf("Upstream timeouts to the billing API");
  expect(billing).toHaveTextContent("worker on web-1");
  expect(billing).toHaveTextContent("Ongoing");
  expect(billing).toHaveTextContent("For 9 dayslast now");
  expect(billing).toHaveTextContent("6 an hourusually 5");
  expect(
    within(billing).getByRole("img", {
      name: "Last 24 hours: seen 144 times in 24 of them",
    }),
  ).toBeInTheDocument();
  expect(billing.querySelectorAll(".cellstrip > i")).toHaveLength(24);
  expect(
    within(billing).getByRole("button", { name: "Mute for a week" }),
  ).toHaveAttribute("title", "It has gone on for days at the same rate.");
  // Several patterns of one host under one name are one row.
  expect(rowOf("Failed jobs")).toHaveTextContent(
    "worker on web-1, 3 patterns, 1 resolved",
  );
  expect(
    screen.getByText(
      "Seen today and carrying on. The digest at 08:00 covers them.",
    ),
  ).toBeInTheDocument();
});

// A choice behind the Filters button, which is pressed first.
function choice(name: string): HTMLElement {
  if (screen.queryByRole("group", { name: "Filters" }) === null) {
    fireEvent.click(screen.getByRole("button", { name: /^Filters/ }));
  }
  return screen.getByRole("combobox", { name });
}

function heads(): string[] {
  return screen
    .getAllByRole("columnheader")
    .map((head) => head.textContent.trim());
}

test("the last column holds what can be done to a row, and is left out where no row has anything", async () => {
  open("/issues?tab=ongoing");
  await listed("Failed jobs");
  expect(heads()).toEqual([
    "",
    "Issue",
    "State",
    "Since",
    "Rate",
    "Last 24 hours",
    "Actions",
  ]);
  fireEvent.click(within(tabsNav()).getByRole("link", { name: /Needs you/ }));
  await listed("Disk nearly full");
  expect(heads()).toEqual([
    "",
    "Issue",
    "State",
    "Since",
    "Rate",
    "Last 24 hours",
  ]);
  expect(rowOf("Disk nearly full").querySelectorAll("td")).toHaveLength(6);
});

test("a row of several patterns copies one report of them all for the owner's agent", async () => {
  const writeText = vi.fn(() => Promise.resolve());
  vi.stubGlobal("navigator", { clipboard: { writeText } });
  const fetched = open("/issues?tab=ongoing", {
    "POST /api/issues/agent-details": {
      body: { text: "the report", members: 3, included: 3, unread: 0 },
    },
  });
  await listed("Failed jobs");
  // A row of one issue has its own pane to copy from.
  expect(
    within(rowOf("Upstream timeouts to the billing API")).queryByRole(
      "button",
      { name: /Copy for your agent/ },
    ),
  ).toBeNull();
  fireEvent.click(
    within(rowOf("Failed jobs")).getByRole("button", {
      name: "Copy for your agent: Failed jobs, 3 patterns",
    }),
  );
  await waitFor(() => {
    expect(toast()).toHaveTextContent(
      "Copied the details of all 3 issues for your agent.",
    );
  });
  expect(writeText).toHaveBeenCalledWith("the report");
  const asked = fetched.calls.filter(
    (call) => call.path === "/api/issues/agent-details",
  );
  expect(asked.map((call) => call.body)).toEqual([{ ids: [3, 31, 32] }]);
  // The copy opens no pane.
  expect(window.location.pathname).toBe("/issues");
});

test("a group's copy says what it could not read, and that nothing was copied when it read none", async () => {
  const writeText = vi.fn(() => Promise.resolve());
  vi.stubGlobal("navigator", { clipboard: { writeText } });
  open("/issues?tab=ongoing", {
    "POST /api/issues/agent-details": [
      { body: { text: "part", members: 3, included: 2, unread: 1 } },
      { body: { text: null, members: 3, included: 0, unread: 3 } },
    ],
  });
  await listed("Failed jobs");
  const copy = () => {
    fireEvent.click(
      within(rowOf("Failed jobs")).getByRole("button", {
        name: /Copy for your agent/,
      }),
    );
  };
  copy();
  await waitFor(() => {
    expect(toast()).toHaveTextContent(
      "Copied the details of 2 of 3 issues for your agent. 1 could not be read.",
    );
  });
  copy();
  await waitFor(() => {
    expect(toast()).toHaveTextContent(
      "None of these issues could be read, so nothing was copied.",
    );
  });
  expect(writeText).toHaveBeenCalledTimes(1);
});

test("a group's copy without a clipboard says so", async () => {
  vi.stubGlobal("navigator", {
    clipboard: { writeText: () => Promise.reject(new Error("denied")) },
  });
  open("/issues?tab=ongoing", {
    "POST /api/issues/agent-details": {
      body: { text: "the report", members: 3, included: 3, unread: 0 },
    },
  });
  await listed("Failed jobs");
  fireEvent.click(
    within(rowOf("Failed jobs")).getByRole("button", {
      name: /Copy for your agent/,
    }),
  );
  await waitFor(() => {
    expect(toast()).toHaveTextContent(
      "The details could not be copied: this browser gave the page no clipboard.",
    );
  });
});

test("with nothing that needs the owner, the page opens on the first tab that holds anything", async () => {
  const fetched = open("/issues", {
    "GET /api/issues/problems": problemsOf({ ...BY_TAB, needs: [] }),
  });
  await listed("Upstream timeouts to the billing API");
  expect(problemReads(fetched).map((q) => q.tab)).toEqual(["needs", "ongoing"]);
  expect(
    within(tabsNav()).getByRole("link", { name: /Ongoing/ }),
  ).toHaveAttribute("aria-current", "page");
  // The address is left as it was, so that the choice is made again each visit.
  expect(window.location.search).toBe("");
});

test("a quiet day says that nothing needs the owner", async () => {
  open("/issues?tab=needs", {
    "GET /api/issues/problems": problemsOf({ ...BY_TAB, needs: [] }),
  });
  expect(await screen.findByText("Nothing needs you.")).toBeInTheDocument();
  expect(
    screen.getByText(
      "New and worsening problems land here, and you are alerted about the serious ones.",
    ),
  ).toBeInTheDocument();
  expect(screen.queryByRole("table")).toBeNull();
});

test("a tab is its own address and is read from the hub, with the rows it holds", async () => {
  const fetched = open();
  await listed();
  fireEvent.click(within(tabsNav()).getByRole("link", { name: /Gone quiet/ }));
  await listed("Stopped 6");
  expect(window.location.pathname + window.location.search).toBe(
    "/issues?tab=quiet",
  );
  expect(names()).toEqual(["Stopped 6", "Stopped 7"]);
  expect(problemReads(fetched).at(-1)).toMatchObject({
    tab: "quiet",
    sort: "state",
    dir: "asc",
    offset: "0",
    limit: "50",
  });
  expect(rowOf("Stopped 6")).toHaveTextContent("Gone quiet");
  expect(rowOf("Stopped 6")).toHaveTextContent("None in 24 h");
  expect(
    screen.getByText(
      "Nothing seen for twelve hours or more. Any that come back will say so.",
    ),
  ).toBeInTheDocument();
});

test("what is set aside says why, and what is resolved says so", async () => {
  open("/issues?tab=aside");
  await listed("Set aside nine");
  expect(rowOf("Set aside nine")).toHaveTextContent("Judged harmless");
  expect(rowOf("Set aside ten")).toHaveTextContent("Muted");
  fireEvent.click(within(tabsNav()).getByRole("link", { name: /Resolved/ }));
  await listed("Done");
  expect(rowOf("Done")).toHaveTextContent("Resolved");
  expect(
    screen.getByText(
      "Resolved by you or by Panoptes. One that is seen again comes back.",
    ),
  ).toBeInTheDocument();
});

test("the search and the filters are kept in the address and sent to the hub", async () => {
  const fetched = open("/issues?tab=ongoing");
  await listed("Failed jobs");
  fireEvent.input(screen.getByRole("searchbox", { name: "Search issues" }), {
    target: { value: " jobs " },
  });
  await waitFor(() => {
    expect(window.location.search).toBe("?tab=ongoing&q=jobs");
  });
  fireEvent.change(choice("Type"), {
    target: { value: "error" },
  });
  fireEvent.change(choice("Host"), {
    target: { value: "1" },
  });
  fireEvent.change(choice("Severity"), {
    target: { value: "digest" },
  });
  await waitFor(() => {
    expect(problemReads(fetched).at(-1)).toMatchObject({
      tab: "ongoing",
      q: "jobs",
      type: "error",
      source_id: "1",
      severity: "digest",
    });
  });
  expect(window.location.search).toBe(
    "?tab=ongoing&source=1&q=jobs&type=error&severity=digest",
  );
  // The totals beside the rows are read under the same filters.
  const totals = fetched.calls
    .filter((c) => c.path.startsWith("/api/issues?"))
    .map(query)
    .at(-1);
  expect(totals).toMatchObject({
    bucket: "needs",
    limit: "1",
    q: "jobs",
    type: "error",
    source_id: "1",
    severity: "digest",
  });
  expect(
    screen
      .getAllByRole("option")
      .filter((o) => o.closest("select")?.getAttribute("aria-label") === "Type")
      .map((o) => o.textContent),
  ).toEqual(["Type: all", "Observation", "Error", "Warning", "Info"]);
});

test("a column's head sorts by it and again the other way, and the choice beside the search sorts by any order of the hub's", async () => {
  const fetched = open("/issues?tab=ongoing");
  await listed("Failed jobs");
  const head = () => screen.getByRole("columnheader", { name: /^Since/ });
  fireEvent.click(within(head()).getByRole("button"));
  await waitFor(() => {
    expect(problemReads(fetched).at(-1)).toMatchObject({
      sort: "began",
      dir: "desc",
    });
  });
  expect(window.location.search).toBe("?tab=ongoing&sort=began");
  expect(head()).toHaveAttribute("aria-sort", "descending");
  fireEvent.click(within(head()).getByRole("button"));
  await waitFor(() => {
    expect(problemReads(fetched).at(-1)).toMatchObject({
      sort: "began",
      dir: "asc",
    });
  });
  expect(head()).toHaveAttribute("aria-sort", "ascending");
  fireEvent.change(choice("Sort by"), {
    target: { value: "host" },
  });
  await waitFor(() => {
    expect(problemReads(fetched).at(-1)).toMatchObject({
      sort: "host",
      dir: "asc",
    });
  });
  expect(window.location.search).toBe("?tab=ongoing&sort=host");
});

const MANY = Array.from({ length: 120 }, (_, i) =>
  problem(row({ id: 200 + i, topic: `Many ${String(i)}`, bucket: "live" })),
);

test("the table shows fifty rows a page, with Previous and Next, kept in the address", async () => {
  const fetched = open("/issues?tab=ongoing", {
    "GET /api/issues/problems": problemsOf({ ...BY_TAB, ongoing: MANY }),
  });
  await listed("Many 0");
  expect(names()).toHaveLength(50);
  expect(screen.getByText("Rows 1 to 50 of 120.")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Previous rows" })).toHaveAttribute(
    "aria-disabled",
    "true",
  );
  fireEvent.click(screen.getByRole("button", { name: "Next rows" }));
  await listed("Many 50");
  expect(window.location.search).toBe("?tab=ongoing&page=2");
  expect(problemReads(fetched).at(-1)).toMatchObject({ offset: "50" });
  expect(screen.getByText("Rows 51 to 100 of 120.")).toBeInTheDocument();
  // Another order is another table, read from its first page.
  fireEvent.change(choice("Sort by"), {
    target: { value: "seen" },
  });
  await waitFor(() => {
    expect(window.location.search).toBe("?tab=ongoing&sort=seen");
  });
});

test("a page past the last steps back to the last", async () => {
  open("/issues?tab=ongoing&page=9", {
    "GET /api/issues/problems": problemsOf({ ...BY_TAB, ongoing: MANY }),
  });
  await listed("Many 100");
  expect(window.location.search).toBe("?tab=ongoing&page=3");
  expect(screen.getByText("Rows 101 to 120 of 120.")).toBeInTheDocument();
});

const TONIGHT = {
  id: 5,
  shown: 2,
  title: "The disk filled and the backup failed",
};
const BACKUP = row({
  id: 4,
  status: "new",
  bucket: "needs",
  topic: "The nightly backup failed",
  source: { id: 2, name: "db-1" },
  stream: { id: 22, name: "backup" },
  story: TONIGHT,
});
const ALONE = row({
  id: 8,
  status: "worse",
  bucket: "needs",
  topic: "Worker jobs are retried",
});
const STORY = {
  id: 5,
  title: "The disk filled and the backup failed",
  hub_title: "2 issues began together on db-1",
  cause: "The backup writes a second copy to the data volume.",
  began_ms: Date.now() - 40 * MIN,
  group: "needs",
  hosts: ["db-1"],
  rule: {
    together: 2,
    together_ids: [1, 4],
    within_ms: 3 * MIN,
    began_ms: new Date(2026, 11, 3, 14, 50).getTime(),
    hosts: ["db-1"],
    named: null,
    late: [],
  },
  resolved_ms: null,
  members: [],
};

test("issues that began together sit under one line with the story's words", async () => {
  const told = { ...DISK, story: TONIGHT };
  open("/issues", {
    "GET /api/issues/problems": problemsOf({
      ...BY_TAB,
      needs: [problem(told), problem(ALONE), problem(BACKUP)],
    }),
    "GET /api/stories": { body: { stories: [STORY] } },
  });
  await listed();
  const rows = [...document.querySelectorAll("tbody tr")];
  expect(rows.map((tr) => tr.className)).toEqual([
    "iss-story",
    "iss-pick",
    "iss-pick child",
    "iss-pick",
  ]);
  expect(rows[0]).toHaveTextContent(
    "Began together. The disk filled and the backup failed. These two began within 3 minutes of each other today at 14:50, on db-1. The backup writes a second copy to the data volume.",
  );
  // The story's rows are brought together, after the first of them.
  expect(names()).toEqual([
    "Disk nearly full",
    "The nightly backup failed",
    "Worker jobs are retried",
  ]);
  expect(rowOf("Worker jobs are retried")).toHaveTextContent("Worse");
  expect(rowOf("Disk nearly full")).toHaveTextContent("New");
});

test("without the stories the rows still say they began together, and under another order each keeps its place", async () => {
  const told = { ...DISK, story: TONIGHT };
  open("/issues", {
    "GET /api/issues/problems": problemsOf({
      ...BY_TAB,
      needs: [problem(told), problem(ALONE), problem(BACKUP)],
    }),
    "GET /api/stories": { status: 500, body: { detail: "No stories." } },
  });
  await listed();
  expect(document.querySelector(".iss-story")).toHaveTextContent(
    /^Began together\. The disk filled and the backup failed\.$/,
  );
  fireEvent.click(
    within(screen.getByRole("columnheader", { name: /^Issue/ })).getByRole(
      "button",
    ),
  );
  await waitFor(() => {
    expect(document.querySelector(".iss-story")).toBeNull();
  });
  expect(names()).toEqual([
    "Disk nearly full",
    "Worker jobs are retried",
    "The nightly backup failed",
  ]);
});

test("the hours an issue has needed the owner are amber, and the rest keep the ramp", async () => {
  const worse = row({
    id: 8,
    status: "worse",
    bucket: "needs",
    topic: "Worker jobs are retried",
    last_day: Array.from({ length: 24 }, () => 4),
    baseline_per_hour: 4,
  });
  const now = Date.now();
  const hour = now - (now % H);
  open("/issues", {
    "GET /api/issues/problems": problemsOf({
      ...BY_TAB,
      needs: [problem(worse)],
    }),
    "GET /api/issues/trouble": {
      body: { issues: [{ id: 8, needs_from_ms: hour - H }] },
    },
  });
  await listed("Worker jobs are retried");
  await waitFor(() => {
    const cells = [
      ...rowOf("Worker jobs are retried").querySelectorAll(".cellstrip > i"),
    ].map((cell) => cell.className);
    expect(cells.slice(0, 22)).toEqual(Array.from({ length: 22 }, () => "v1"));
    expect(cells.slice(22)).toEqual(["a1", "a1"]);
  });
});

test("ticked rows are resolved together, every pattern of each, and can be put back and told what fixed them", async () => {
  const fetched = open("/issues?tab=ongoing", {
    "POST /api/issues/2/resolve": { body: { ...BILLING, status: "resolved" } },
    "POST /api/issues/3/resolve": { body: { ...JOBS, status: "resolved" } },
    "POST /api/issues/31/resolve": { body: { ...JOBS_2, status: "resolved" } },
    "POST /api/issues/32/resolve": { body: { ...JOBS_3, status: "resolved" } },
    "POST /api/issues/2/reopen": { body: BILLING },
    "POST /api/issues/3/reopen": { body: JOBS },
    "POST /api/issues/31/reopen": { body: JOBS_2 },
    "POST /api/issues/32/reopen": { body: JOBS_3 },
    "PUT /api/issues/2/fix": { body: {} },
    "PUT /api/issues/3/fix": { body: {} },
    "PUT /api/issues/31/fix": { body: {} },
    "PUT /api/issues/32/fix": { body: {} },
  });
  await listed("Failed jobs");
  fireEvent.click(
    screen.getByRole("checkbox", {
      name: "Select Upstream timeouts to the billing API",
    }),
  );
  fireEvent.click(screen.getByRole("checkbox", { name: "Select Failed jobs" }));
  const bar = screen.getByRole("group", { name: "Selected issues" });
  expect(bar).toHaveTextContent("2 selected");
  fireEvent.click(within(bar).getByRole("button", { name: /^Resolve/ }));
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Resolved 4.");
  });
  // The problem's own order, its lead first.
  expect(posts(fetched)).toEqual([
    "POST /api/issues/2/resolve",
    "POST /api/issues/3/resolve",
    "POST /api/issues/31/resolve",
    "POST /api/issues/32/resolve",
  ]);
  const members = fetched.calls
    .filter((c) => c.path.startsWith("/api/issues?"))
    .map(query)
    .find((q) => q.topic !== undefined);
  expect(members).toMatchObject({
    status: "all",
    source_id: "1",
    topic: "Failed jobs",
  });
  await waitFor(() => {
    expect(screen.queryByRole("group", { name: "Selected issues" })).toBeNull();
  });
  fireEvent.click(
    within(toast()).getByRole("button", { name: "What fixed it?" }),
  );
  fireEvent.input(
    within(toast()).getByRole("textbox", { name: "What fixed it" }),
    {
      target: { value: "Fixed upstream" },
    },
  );
  fireEvent.click(within(toast()).getByRole("button", { name: "Keep note" }));
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Note kept.");
  });
  expect(fetched.to("PUT /api/issues/32/fix")[0]?.body).toEqual({
    text: "Fixed upstream",
  });
  key("z");
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Undone.");
  });
  // The toast says it at once, and the requests follow.
  await waitFor(() => {
    expect(posts(fetched)).toHaveLength(8);
  });
  expect(fetched.calls.filter((c) => c.method === "PUT")).toHaveLength(4);
  expect(posts(fetched).slice(-4)).toEqual([
    "POST /api/issues/2/reopen",
    "POST /api/issues/3/reopen",
    "POST /api/issues/31/reopen",
    "POST /api/issues/32/reopen",
  ]);
});

test("ticked resolved rows are offered only a reopen, by its button or its key", async () => {
  const fetched = open("/issues?tab=resolved", {
    "POST /api/issues/11/reopen": { body: { ...DONE, status: "open" } },
  });
  await listed("Done");
  fireEvent.click(screen.getByRole("checkbox", { name: "Select Done" }));
  const bar = screen.getByRole("group", { name: "Selected issues" });
  expect(within(bar).queryByRole("button", { name: /^Resolve/ })).toBeNull();
  expect(within(bar).queryByRole("button", { name: /^Mute/ })).toBeNull();
  expect(within(bar).queryByRole("button", { name: /ignore rule/ })).toBeNull();
  expect(screen.getByText("reopen")).toBeInTheDocument();
  fireEvent.click(within(bar).getByRole("button", { name: /^Reopen/ }));
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Reopened.");
  });
  expect(posts(fetched)).toEqual(["POST /api/issues/11/reopen"]);
});

test("E reopens the ticked rows of the resolved tab", async () => {
  const fetched = open("/issues?tab=resolved", {
    "POST /api/issues/11/reopen": { body: { ...DONE, status: "open" } },
  });
  await listed("Done");
  fireEvent.click(screen.getByRole("checkbox", { name: "Select Done" }));
  key("e");
  await waitFor(() => {
    expect(posts(fetched)).toEqual(["POST /api/issues/11/reopen"]);
  });
});

test("the head's box ticks every row, and every row that matches can be selected and acted on", async () => {
  const fetched = open("/issues?tab=ongoing", {
    "GET /api/issues/problems": problemsOf({ ...BY_TAB, ongoing: MANY }),
    "POST /api/issues/200/mute": { body: row({ id: 200, muted: true }) },
  });
  await listed("Many 0");
  fireEvent.click(screen.getByRole("checkbox", { name: "Select every row" }));
  const bar = screen.getByRole("group", { name: "Selected issues" });
  expect(bar).toHaveTextContent("50 selected");
  fireEvent.click(
    within(bar).getByRole("button", { name: "Select all 120 that match" }),
  );
  expect(bar).toHaveTextContent("All 120 that match are selected");
  const before = problemReads(fetched).length;
  fireEvent.click(within(bar).getByRole("button", { name: /^Mute for a day/ }));
  await waitFor(() => {
    expect(posts(fetched)).toHaveLength(120);
  });
  expect(problemReads(fetched)[before]).toMatchObject({
    offset: "0",
    limit: "200",
  });
  // One request for the whole selection.
  const [sent, ...more] = fetched.to("POST /api/issues/actions");
  expect(more).toEqual([]);
  expect(sent?.body).toMatchObject({ action: "mute", for_minutes: 1440 });
  // The rows left at once, and those the hub refused come back.
  fireEvent.click(
    await screen.findByRole("checkbox", { name: "Select every row" }),
  );
});

test("beside a pane where the bar would wrap, its rarer actions wait behind More, and their keys still act", async () => {
  vi.stubGlobal(
    "matchMedia",
    vi.fn((asked: string) => ({
      matches: asked === "(max-width: 1410px)",
      media: asked,
      addEventListener: () => {},
      removeEventListener: () => {},
    })),
  );
  open("/issues/3?tab=ongoing", {
    "GET /api/issues/3": detail(JOBS),
    "GET /api/issues/3/group": { status: 404, body: { detail: "Alone." } },
  });
  await listed("Failed jobs");
  fireEvent.click(screen.getByRole("checkbox", { name: "Select Failed jobs" }));
  const bar = screen.getByRole("group", { name: "Selected issues" });
  // Each button's words, without the key it is pressed by.
  const names = () =>
    within(bar)
      .getAllByRole("button")
      .map((b) => b.childNodes[0]?.textContent);
  expect(names()).toEqual(["Resolve", "More", "Clear"]);
  const more = within(bar).getByRole("button", { name: "More" });
  expect(more).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(more);
  expect(more).toHaveAttribute("aria-expanded", "true");
  expect(
    within(bar).getByRole("button", { name: /^Mute for a day/ }),
  ).toBeInTheDocument();
  expect(
    within(bar).getByRole("button", { name: /^Add an ignore rule/ }),
  ).toBeInTheDocument();
});

test("beside a pane where the bar would wrap, selecting all that match is said in fewer words", async () => {
  vi.stubGlobal(
    "matchMedia",
    vi.fn((asked: string) => ({
      matches: asked === "(max-width: 1410px)",
      media: asked,
      addEventListener: () => {},
      removeEventListener: () => {},
    })),
  );
  open("/issues/200?tab=ongoing", {
    "GET /api/issues/problems": problemsOf({ ...BY_TAB, ongoing: MANY }),
    "GET /api/issues/200": detail(row({ id: 200 })),
    "GET /api/issues/200/group": { status: 404, body: { detail: "Alone." } },
  });
  await listed("Many 0");
  fireEvent.click(screen.getByRole("checkbox", { name: "Select every row" }));
  const bar = screen.getByRole("group", { name: "Selected issues" });
  // The words a reader hears stay whole; the bar shows the short ones.
  const all = within(bar).getByRole("button", {
    name: "Select all 120 that match",
  });
  expect(all.childNodes[0]?.textContent).toBe("All 120");
  fireEvent.click(all);
  expect(bar).toHaveTextContent("All 120 selected");
  expect(bar).not.toHaveTextContent("that match are selected");
});

test("Clear takes every tick off", async () => {
  open("/issues?tab=ongoing");
  await listed("Failed jobs");
  fireEvent.click(screen.getByRole("checkbox", { name: "Select Failed jobs" }));
  fireEvent.click(
    within(screen.getByRole("group", { name: "Selected issues" })).getByRole(
      "button",
      { name: "Clear" },
    ),
  );
  expect(screen.queryByRole("group", { name: "Selected issues" })).toBeNull();
  expect(
    screen.getByRole("checkbox", { name: "Select Failed jobs" }),
  ).not.toBeChecked();
});

test("an ignore rule for ticked rows asks first, says which it skips, and sends nothing until confirmed", async () => {
  const fetched = open("/issues?tab=ongoing", {
    "POST /api/issues/3/ignore": {
      body: { ...JOBS, status: "resolved", rule_id: 7 },
    },
    "POST /api/issues/31/ignore": {
      body: { ...JOBS_2, status: "resolved", rule_id: 8 },
    },
  });
  await listed("Failed jobs");
  fireEvent.click(screen.getByRole("checkbox", { name: "Select Failed jobs" }));
  fireEvent.click(screen.getByRole("button", { name: /^Add an ignore rule/ }));
  const ask = await screen.findByRole("group", { name: "Ignore 2 patterns?" });
  expect(ask).toHaveTextContent(
    "Panoptes stops raising each pattern on its service and resolves its issue. 1 selected is not a log pattern and will be skipped. Rules can be removed in Ignore rules, under Tuning.",
  );
  expect(posts(fetched)).toEqual([]);
  fireEvent.input(within(ask).getByLabelText("Reason (optional)"), {
    target: { value: "Known and harmless" },
  });
  fireEvent.click(
    within(ask).getByRole("button", { name: "Ignore the patterns" }),
  );
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Ignored 2 patterns. 1 skipped.");
  });
  expect(posts(fetched)).toEqual([
    "POST /api/issues/3/ignore",
    "POST /api/issues/31/ignore",
  ]);
  expect(fetched.to("POST /api/issues/actions")[0]?.body).toEqual({
    action: "ignore",
    ids: [3, 31],
    reason: "Known and harmless",
  });
});

test("Resolve all reads everything that has gone quiet, asks first and resolves each", async () => {
  const fetched = open("/issues?tab=quiet", {
    "POST /api/issues/6/resolve": {
      body: { ...STOPPED[0], status: "resolved" },
    },
    "POST /api/issues/7/resolve": {
      body: { ...STOPPED[1], status: "resolved" },
    },
  });
  await listed("Stopped 6");
  fireEvent.click(screen.getByRole("button", { name: "Resolve all 2" }));
  const ask = await screen.findByRole("group", {
    name: "Resolve all 2 that have gone quiet?",
  });
  expect(ask).toHaveTextContent(
    "Each is resolved, and comes back if it is seen again.",
  );
  expect(posts(fetched)).toEqual([]);
  const whole = fetched.calls
    .filter((c) => c.path.startsWith("/api/issues?"))
    .map(query)
    .find((q) => q.bucket === "stopped");
  expect(whole).toMatchObject({ status: "open", totals: "0", limit: "200" });
  fireEvent.click(within(ask).getByRole("button", { name: "Resolve all 2" }));
  await waitFor(() => {
    expect(posts(fetched)).toEqual([
      "POST /api/issues/6/resolve",
      "POST /api/issues/7/resolve",
    ]);
  });
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Resolved 2.");
  });
});

test("cancelling Resolve all sends nothing, and so does Escape", async () => {
  const fetched = open("/issues?tab=quiet");
  await listed("Stopped 6");
  fireEvent.click(screen.getByRole("button", { name: "Resolve all 2" }));
  const ask = await screen.findByRole("group", {
    name: "Resolve all 2 that have gone quiet?",
  });
  fireEvent.click(within(ask).getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("group", { name: /Resolve all/ })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Resolve all 2" }));
  await screen.findByRole("group", { name: /Resolve all/ });
  key("Escape");
  await waitFor(() => {
    expect(screen.queryByRole("group", { name: /Resolve all/ })).toBeNull();
  });
  expect(posts(fetched)).toEqual([]);
});

test("Set aside leads to the suggestions to ignore noise in Tuning, only while there are any", async () => {
  open("/issues?tab=aside", {
    "GET /api/issues": issuesOf({ ...TOTALS, ignore_suggestions: 2 }),
  });
  await listed("Set aside nine");
  expect(
    await screen.findByText(
      "Judged harmless, muted, or on a host you turned off. They never alert.",
    ),
  ).toBeInTheDocument();
  expect(
    screen.getByRole("link", { name: "2 ignore suggestions" }),
  ).toHaveAttribute("href", "/tuning");
  expect(screen.queryByRole("button", { name: /suggested ignore/ })).toBeNull();
});

test("Set aside says nothing of ignore suggestions when there are none", async () => {
  open("/issues?tab=aside", { "GET /api/issues": issuesOf(TOTALS) });
  await listed("Set aside nine");
  expect(screen.queryByRole("link", { name: /ignore suggestion/ })).toBeNull();
});

test("issues with a suggested action lead to their review under the list's filters, only while there are any", async () => {
  open("/issues?tab=ongoing&q=jobs&type=error", {
    "GET /api/issues": issuesOf({ ...TOTALS, suggestions: 3 }),
  });
  await listed("Failed jobs");
  expect(
    await screen.findByText("3 issues have a suggested action."),
  ).toBeInTheDocument();
  expect(
    screen.getByRole("link", { name: "Review them one at a time" }),
  ).toHaveAttribute("href", "/issues/review?q=jobs&type=error");
});

test("one issue with a suggested action is told in the singular", async () => {
  open("/issues", {
    "GET /api/issues": issuesOf({ ...TOTALS, suggestions: 1 }),
  });
  await listed();
  expect(
    await screen.findByText("1 issue has a suggested action."),
  ).toBeInTheDocument();
});

test("no issue with a suggested action draws no way to the review", async () => {
  open();
  await listed();
  expect(screen.queryByText(/suggested action\./)).toBeNull();
  expect(screen.queryByRole("link", { name: /Review them/ })).toBeNull();
});

test("the keys move between rows, select, resolve every pattern of the one focused, undo and go to the search", async () => {
  const fetched = open("/issues?tab=ongoing", {
    "POST /api/issues/2/resolve": { body: { ...BILLING, status: "resolved" } },
    "POST /api/issues/2/reopen": { body: BILLING },
    "POST /api/issues/3/mute": { body: { ...JOBS, muted: true } },
    "POST /api/issues/31/mute": { body: { ...JOBS_2, muted: true } },
    "POST /api/issues/32/mute": { body: { ...JOBS_3, muted: true } },
  });
  await listed("Failed jobs");
  key("j");
  expect(document.activeElement).toHaveTextContent(
    "Upstream timeouts to the billing API",
  );
  key("j");
  expect(document.activeElement).toHaveTextContent("Failed jobs");
  key("j");
  expect(document.activeElement).toHaveTextContent("Failed jobs");
  key("x");
  expect(
    screen.getByRole("checkbox", { name: "Select Failed jobs" }),
  ).toBeChecked();
  key("x");
  expect(
    screen.getByRole("checkbox", { name: "Select Failed jobs" }),
  ).not.toBeChecked();
  key("m");
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Muted 3 for a day.");
  });
  await idle();
  key("k");
  expect(document.activeElement).toHaveTextContent(
    "Upstream timeouts to the billing API",
  );
  key("e");
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Resolved.");
  });
  await idle();
  key("z");
  await waitFor(() => {
    expect(posts(fetched).at(-1)).toBe("POST /api/issues/2/reopen");
  });
  key("/");
  expect(document.activeElement).toBe(
    screen.getByRole("searchbox", { name: "Search issues" }),
  );
  // A letter typed into the search is the search's own.
  key("e", {}, document.activeElement ?? undefined);
  expect(posts(fetched).filter((p) => p.endsWith("/resolve"))).toHaveLength(1);
});

test("A takes the model's suggestion; one to ignore asks first, and Escape takes the question back", async () => {
  const fetched = open("/issues?tab=ongoing", {
    "GET /api/issues/problems": problemsOf({
      ...BY_TAB,
      ongoing: [
        problem(BILLING),
        problem(row({ id: 50, topic: "Chatter", action: "ignore_pattern" })),
      ],
    }),
    "POST /api/issues/2/mute": { body: { ...BILLING, muted: true } },
  });
  await listed("Chatter");
  key("j");
  key("a");
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Muted for a week.");
  });
  expect(fetched.to("POST /api/issues/2/mute")[0]?.body).toEqual({
    for_minutes: 10080,
  });
  await idle();
  screen.getByRole("link", { name: "Chatter" }).focus();
  key("a");
  const ask = await screen.findByRole("group", {
    name: "Ignore this pattern?",
  });
  expect(ask).toHaveTextContent(
    "Panoptes stops raising this pattern on worker and resolves its issue. The rule can be removed in Ignore rules, under Tuning.",
  );
  key("Escape");
  await waitFor(() => {
    expect(screen.queryByRole("group", { name: /Ignore/ })).toBeNull();
  });
  // The row's own suggestion is a button that does the same.
  fireEvent.click(
    within(rowOf("Chatter")).getByRole("button", {
      name: "Ignore this pattern",
    }),
  );
  expect(
    await screen.findByRole("group", { name: "Ignore this pattern?" }),
  ).toBeInTheDocument();
  key("i");
  expect(posts(fetched)).toEqual(["POST /api/issues/2/mute"]);
});

test("one pattern among the ticked rows is asked about as one, and the rest are said to be skipped", async () => {
  const watch = row({
    id: 70,
    kind: "observation",
    level: null,
    stream: null,
    topic: "A container restarted",
    bucket: "live",
  });
  open("/issues?tab=ongoing", {
    "GET /api/issues/problems": problemsOf({
      ...BY_TAB,
      ongoing: [problem(BILLING), problem(watch)],
    }),
  });
  await listed("A container restarted");
  fireEvent.click(screen.getByRole("checkbox", { name: "Select every row" }));
  fireEvent.click(screen.getByRole("button", { name: /^Add an ignore rule/ }));
  expect(
    await screen.findByRole("group", { name: "Ignore this pattern?" }),
  ).toHaveTextContent(
    "Panoptes stops raising this pattern on worker and resolves its issue. 1 selected is not a log pattern and will be skipped. The rule can be removed in Ignore rules, under Tuning.",
  );
  // With no pattern among them there is nothing to ask, and the page says so.
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  fireEvent.click(
    screen.getByRole("checkbox", {
      name: "Select Upstream timeouts to the billing API",
    }),
  );
  fireEvent.click(screen.getByRole("button", { name: /^Add an ignore rule/ }));
  await waitFor(() => {
    expect(toast()).toHaveTextContent(
      "None of these is a log pattern, so there is no rule to add.",
    );
  });
  expect(screen.queryByRole("group", { name: /^Ignore/ })).toBeNull();
});

test("I asks to ignore the focused row's patterns", async () => {
  const fetched = open("/issues?tab=ongoing");
  await listed("Failed jobs");
  screen.getByRole("link", { name: "Failed jobs" }).focus();
  key("i");
  expect(
    await screen.findByRole("group", { name: "Ignore 2 patterns?" }),
  ).toBeInTheDocument();
  expect(posts(fetched)).toEqual([]);
});

test("a key with a modifier is the browser's, and none acts while a dialog is open", async () => {
  const fetched = open("/issues?tab=ongoing");
  await listed("Failed jobs");
  screen.getByRole("link", { name: "Failed jobs" }).focus();
  key("e", { metaKey: true });
  key("e", { ctrlKey: true });
  key("m", { altKey: true });
  const modal = document.createElement("div");
  modal.setAttribute("aria-modal", "true");
  document.body.appendChild(modal);
  key("e");
  modal.remove();
  await new Promise((r) => setTimeout(r, 20));
  expect(posts(fetched)).toEqual([]);
});

test("the shortcuts can be turned off, and then no letter acts", async () => {
  const fetched = open("/issues?tab=ongoing");
  await listed("Failed jobs");
  expect(document.querySelector(".iss-keys")).toHaveTextContent("resolve");
  fireEvent.click(
    screen.getByRole("button", { name: "Turn the shortcuts off" }),
  );
  expect(window.localStorage.getItem(KEYS)).toBe("off");
  expect(document.querySelector(".iss-keys")).not.toHaveTextContent("resolve");
  screen.getByRole("link", { name: "Failed jobs" }).focus();
  key("e");
  key("j");
  await new Promise((r) => setTimeout(r, 20));
  expect(posts(fetched)).toEqual([]);
  expect(document.activeElement).toHaveTextContent("Failed jobs");
  fireEvent.click(
    screen.getByRole("button", { name: "Turn the shortcuts on" }),
  );
  expect(window.localStorage.getItem(KEYS)).toBeNull();
});

test("on a touch screen there is no line of keys and no key acts", async () => {
  vi.stubGlobal(
    "matchMedia",
    vi.fn((asked: string) => ({
      matches: asked === "(pointer: coarse)",
      media: asked,
      addEventListener: () => {},
      removeEventListener: () => {},
    })),
  );
  const fetched = open("/issues?tab=ongoing");
  await listed("Failed jobs");
  expect(document.querySelector(".iss-keys")).toBeNull();
  expect(document.querySelector(".key")).toBeNull();
  screen.getByRole("link", { name: "Failed jobs" }).focus();
  key("e");
  await new Promise((r) => setTimeout(r, 20));
  expect(posts(fetched)).toEqual([]);
});

test("the page waits to read again while rows are ticked, and reads once they are not", async () => {
  const fetched = open("/issues?tab=ongoing");
  await listed("Failed jobs");
  const reads = () => problemReads(fetched).length;
  const first = reads();
  fireEvent.focus(window);
  await waitFor(() => {
    expect(reads()).toBe(first + 1);
  });
  fireEvent.click(screen.getByRole("checkbox", { name: "Select Failed jobs" }));
  fireEvent.focus(window);
  await new Promise((r) => setTimeout(r, 20));
  expect(reads()).toBe(first + 1);
  fireEvent.click(screen.getByRole("checkbox", { name: "Select Failed jobs" }));
  await waitFor(() => {
    expect(reads()).toBe(first + 2);
  });
});

test("the page waits to read again while a question is open", async () => {
  const fetched = open("/issues?tab=quiet");
  await listed("Stopped 6");
  fireEvent.click(screen.getByRole("button", { name: "Resolve all 2" }));
  await screen.findByRole("group", { name: /Resolve all/ });
  const before = problemReads(fetched).length;
  fireEvent.focus(window);
  await new Promise((r) => setTimeout(r, 20));
  expect(problemReads(fetched)).toHaveLength(before);
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  await waitFor(() => {
    expect(problemReads(fetched)).toHaveLength(before + 1);
  });
});

test("a read that fails after the first keeps the rows and says why", async () => {
  let fail = false;
  open("/issues?tab=ongoing", {
    "GET /api/issues/problems": (call) =>
      fail
        ? { status: 500, body: { detail: "The database is busy." } }
        : problemsOf()(call),
  });
  await listed("Failed jobs");
  fail = true;
  fireEvent.focus(window);
  await waitFor(() => {
    expect(toast()).toHaveTextContent("The database is busy.");
  });
  expect(names()).toContain("Failed jobs");
});

test("issues about one topic say so over the list, with the way back to every open issue", async () => {
  const fetched = open("/issues?topic=Failed%20jobs&tab=ongoing");
  await listed("Failed jobs");
  expect(problemReads(fetched)[0]).toMatchObject({ topic: "Failed jobs" });
  const line = screen.getByText(/^Showing issues/).closest("p") as HTMLElement;
  expect(line).toHaveTextContent(
    "Showing issues about “Failed jobs”. Show every open issue",
  );
  fireEvent.click(
    within(line).getByRole("link", { name: "Show every open issue" }),
  );
  await waitFor(() => {
    expect(window.location.pathname + window.location.search).toBe("/issues");
  });
  expect(screen.queryByText(/^Showing issues/)).toBeNull();
});

test("the issues of one window of maintenance say which, and those of a host or a service name it", async () => {
  const fetched = open(
    "/issues?maintenance=7&source=1&stream=12&severity=alert",
    {
      "GET /api/maintenance": {
        body: {
          windows: [
            {
              id: 7,
              start_ms: Date.now() - 5 * H,
              end_ms: Date.now() - 4 * H,
              holds_until_ms: Date.now() - 4 * H,
              settled: true,
              events: [],
              more_events: 0,
              began: 9,
              stopped: 9,
              still: 0,
              words: "the Docker upgrade on web-1",
            },
          ],
        },
      },
    },
  );
  await listed();
  expect(problemReads(fetched)[0]).toMatchObject({
    maintenance: "7",
    source_id: "1",
    stream_id: "12",
    severity: "alert",
  });
  await waitFor(() => {
    expect(screen.getByText(/^Showing issues/).closest("p")).toHaveTextContent(
      "Showing issues on nas on db on nas with alert severity after the Docker upgrade on web-1. Show every open issue",
    );
  });
  // The review reads the groups, which a window's list does not have.
  expect(screen.queryByRole("link", { name: /Review them/ })).toBeNull();
});

test("hosts out of reach and streams not read lead to Hosts", async () => {
  open("/issues", {
    "GET /api/sources/streams": pickerSources([
      {
        id: 1,
        name: "nas",
        kind: "docker_local",
        first_read_ms: null,
        streams: [],
      },
    ]),
    "GET /api/issues": issuesOf({ ...TOTALS, down: 1, unread: 2 }),
  });
  await listed();
  expect(screen.queryByText(/still learning/)).toBeNull();
  expect(
    await screen.findByRole("link", { name: "1 host cannot be reached" }),
  ).toHaveAttribute("href", "/hosts");
  expect(
    screen.getByRole("link", { name: "2 streams have not been read yet" }),
  ).toHaveAttribute("href", "/hosts");
});

test("a tab with nothing says so, and narrowed it offers to clear the filters", async () => {
  open("/issues?tab=quiet", {
    "GET /api/issues/problems": problemsOf({ ...BY_TAB, quiet: [] }),
  });
  expect(await screen.findByText("Nothing here.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Resolve all/ })).toBeNull();
  fireEvent.input(screen.getByRole("searchbox", { name: "Search issues" }), {
    target: { value: "nothing like it" },
  });
  expect(await screen.findByText("No issues match.")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("link", { name: "Clear the filters" }));
  await waitFor(() => {
    expect(window.location.search).toBe("?tab=quiet");
  });
  expect(screen.getByRole("searchbox", { name: "Search issues" })).toHaveValue(
    "",
  );
});

test("a list the hub refuses says why and can be read again", async () => {
  let fail = true;
  open("/issues", {
    "GET /api/issues/problems": (call) =>
      fail
        ? { status: 500, body: { detail: "The database is busy." } }
        : problemsOf()(call),
  });
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("The database is busy.");
  fail = false;
  fireEvent.click(within(alert).getByRole("button", { name: "Try again" }));
  await listed();
});

test("while it is read the page says so, and without the totals the rows still show", async () => {
  open("/issues?tab=ongoing", {
    "GET /api/issues": { status: 500, body: { detail: "No totals." } },
  });
  // Said to a screen reader; the eye sees the table's rows held.
  const reading = await screen.findByText("Reading the issues.");
  expect(reading).toHaveAttribute("role", "status");
  expect(reading).toHaveClass("sr");
  expect(
    reading.closest(".held")?.querySelectorAll(".held-shape"),
  ).toHaveLength(8);
  await listed("Failed jobs");
  expect(
    screen.getByText("Seen today and carrying on. The digest covers them."),
  ).toBeInTheDocument();
});

test("text from logs and the model is shown as text", async () => {
  const hostile = row({
    id: 60,
    bucket: "live",
    title: "<img src=x onerror=alert(1)>",
    topic: "<b>bold</b> topic",
    action: "mute_day",
    action_reason: "<i>because</i>",
    source: { id: 1, name: "<u>host</u>" },
    stream: { id: 11, name: "<s>svc</s>" },
  });
  open("/issues?tab=ongoing", {
    "GET /api/issues/problems": problemsOf({
      ...BY_TAB,
      ongoing: [problem(hostile)],
    }),
  });
  await listed("<b>bold</b> topic");
  expect(rowOf("<b>bold</b> topic")).toHaveTextContent(
    "<s>svc</s> on <u>host</u>",
  );
  expect(
    within(rowOf("<b>bold</b> topic")).getByRole("button", {
      name: "Mute for a day",
    }),
  ).toHaveAttribute("title", "<i>because</i>");
  expect(document.querySelector(".issues :is(img, u, s, .iss-t b)")).toBeNull();
});

test("the page carries no class of the pages before it", async () => {
  open("/issues?tab=ongoing");
  await listed("Failed jobs");
  expect(deletedClassesIn(document)).toEqual([]);
  const old =
    /^(il|it|wh|lrow|lopen|lfold|review)-|^(menu|confirm|surface|muted|page-head)$/;
  const carried = [...document.querySelectorAll(".issues [class]")].flatMap(
    (el) => [...el.classList].filter((name) => old.test(name)),
  );
  expect(carried).toEqual([]);
});

test("an old address of the resolved issues, or by kind, shows what it showed", async () => {
  const fetched = open(
    "/issues?status=resolved&view=table&group=host&range=168",
  );
  await listed("Done");
  expect(problemReads(fetched)[0]).toMatchObject({ tab: "resolved" });
  expect(problemReads(fetched)[0]?.status).toBeUndefined();
});

test("an old address that opened a row opens its issue's pane, and one that opened a story its first issue's", async () => {
  open("/issues?view=table&row=2", {
    "GET /api/issues/2": detail(BILLING),
    "GET /api/issues/1": detail(DISK),
    "GET /api/stories/5": {
      body: {
        ...STORY,
        members: [
          { issue_id: 99, shown: false, issue: null },
          { issue_id: 1, shown: true, issue: DISK },
        ],
      },
    },
  });
  expect(
    await screen.findByRole("heading", {
      level: 2,
      name: "Upstream timeouts to the billing API",
    }),
  ).toBeInTheDocument();
  expect(window.location.pathname).toBe("/issues/2");
  fireEvent.click(screen.getByRole("button", { name: /^Close/ }));
  await waitFor(() => {
    expect(window.location.pathname).toBe("/issues");
  });
  window.history.replaceState(null, "", "/issues?story=5");
  window.dispatchEvent(new PopStateEvent("popstate"));
  expect(
    await screen.findByRole("heading", { level: 2, name: "Disk nearly full" }),
  ).toBeInTheDocument();
  expect(window.location.pathname).toBe("/issues/1");
});

test("a group's row draws its pane at once, and starts the group, its lead and its conversation together", async () => {
  let land: () => void = () => undefined;
  const after = new Promise<void>((resolve) => {
    land = resolve;
  });
  const fetched = open("/issues?tab=ongoing&q=jobs", {
    "GET /api/issues/3/group": { ...jobsGroup(), after },
    "GET /api/issues/3": detail(JOBS),
    "GET /api/topics/conversation": {
      body: {
        thread: null,
        earlier: [],
        limits: { questions: 12, question_chars: 2000, calls_per_hour: 30 },
      },
    },
  });
  await listed("Failed jobs");
  const before = fetched.calls.length;
  fireEvent.click(screen.getByRole("link", { name: "Failed jobs" }));
  // Named and stated from its row while the group is read.
  const heading = await screen.findByRole("heading", {
    level: 2,
    name: "Failed jobs",
  });
  const aside = heading.closest("aside") as HTMLElement;
  expect(aside.querySelector("header .state")).not.toBeNull();
  expect(aside.querySelectorAll(".iss-wait").length).toBeGreaterThan(0);
  expect(document.title).toBe("Failed jobs · Panoptes");
  const began = () =>
    fetched.calls
      .slice(before)
      .filter((c) => c.method === "GET")
      .map((c) => c.path.split("?")[0] ?? c.path)
      .filter((path) => path !== "/api/issues/problems");
  // The lead and the conversation did not wait for the group.
  await waitFor(() => {
    expect(began()).toEqual(
      expect.arrayContaining([
        "/api/issues/3/group",
        "/api/issues/3",
        "/api/topics/conversation",
      ]),
    );
  });
  land();
  await within(aside).findByRole("region", { name: "In this group" });
  expect(aside.querySelectorAll(".iss-wait")).toHaveLength(0);
  // Each was read once.
  expect(began()).toEqual(Array.from(new Set(began())));
});

test("a group's members wait for its lead's assessment, and are drawn with it", async () => {
  let land: () => void = () => undefined;
  const after = new Promise<void>((resolve) => {
    land = resolve;
  });
  open("/issues?tab=ongoing&q=jobs", {
    "GET /api/issues/3/group": jobsGroup(),
    "GET /api/issues/3": { ...detail(JOBS), after },
  });
  await listed("Failed jobs");
  fireEvent.click(screen.getByRole("link", { name: "Failed jobs" }));
  await screen.findByRole("heading", { level: 2, name: "Failed jobs" });
  const pane = () =>
    screen.getByRole("complementary", { name: "The chosen group" });
  // The group is read, but the lead's assessment drawn among its members is
  // not: nothing is drawn that it would push down.
  await waitFor(() => {
    expect(document.querySelector(".pane .iss-wait")).not.toBeNull();
  });
  expect(
    within(pane()).queryByRole("region", { name: "In this group" }),
  ).toBeNull();
  land();
  const members = await within(pane()).findByRole("region", {
    name: "In this group",
  });
  expect(pane().querySelectorAll(".iss-wait")).toHaveLength(0);
  // A pattern's count is of its lines, an observation's of its episodes.
  expect(members).toHaveTextContent("5 times, since");
  expect(members).toHaveTextContent("5 episodes, since");
});

test("a row of several opens its group's pane beside the list, whose issues each open in place, and Close goes back to the group and then to the list", async () => {
  const scrolled = vi.fn();
  Element.prototype.scrollIntoView = scrolled;
  const fetched = open("/issues?tab=ongoing&q=jobs", {
    "GET /api/issues/3/group": jobsGroup(),
    "GET /api/issues/31/group": jobsGroup(),
    "GET /api/issues/3": detail(JOBS),
    "GET /api/issues/31": detail(JOBS_2),
  });
  await listed("Failed jobs");
  // With nothing chosen there is no pane, and the list has the room.
  expect(screen.queryByRole("complementary")).toBeNull();
  expect(document.querySelector(".page.issues")).toHaveClass("alone");
  const told = document.querySelector(".issues .list p.sr[aria-live]");
  expect(told).toHaveTextContent("");
  const reads = problemReads(fetched).length;
  // The row's link names the group's pane, so that a new tab opens it too.
  expect(screen.getByRole("link", { name: "Failed jobs" })).toHaveAttribute(
    "href",
    "/issues/3?tab=ongoing&q=jobs&as=group",
  );
  fireEvent.click(screen.getByRole("link", { name: "Failed jobs" }));
  const pane = await screen.findByRole("heading", {
    level: 2,
    name: "Failed jobs",
  });
  const aside = pane.closest("aside") as HTMLElement;
  expect(document.querySelector(".page.issues")).not.toHaveClass("alone");
  // A screen reader hears that the pane opened, where the focus did not go.
  expect(told).toHaveTextContent(
    "The chosen issue is open beside the list. Escape closes it.",
  );
  // The list narrows, and the chosen row is kept in view.
  expect(scrolled.mock.contexts).toContain(rowOf("Failed jobs"));
  expect(window.location.pathname + window.location.search).toBe(
    "/issues/3?tab=ongoing&q=jobs&as=group",
  );
  // The list is not read again for the pane, and marks the row it is of.
  expect(problemReads(fetched)).toHaveLength(reads);
  expect(rowOf("Failed jobs")).toHaveClass("sel");
  // How much of the group is done, and each of its issues by its pattern,
  // once the group is read: the row's head is drawn before.
  await waitFor(() => {
    expect(aside).toHaveTextContent("1 of 4 resolved");
  });
  const members = await within(aside).findByRole("region", {
    name: "In this group",
  });
  expect(
    [...members.querySelectorAll(".grp-pat")].map((p) => p.textContent),
  ).toEqual([
    "job <n> failed",
    "retry <n> gave up",
    "queue <str> is stuck",
    "worker <n> lost",
  ]);
  expect(members).toHaveTextContent("Resolved");
  const depth = window.history.length;
  fireEvent.click(
    within(members)
      .getAllByRole("link")
      .find((a) =>
        a.textContent.startsWith("retry <n> gave up"),
      ) as HTMLElement,
  );
  await waitFor(() => {
    expect(window.location.pathname).toBe("/issues/31");
  });
  // The pane moved in place, so that Close is still one step back.
  expect(window.history.length).toBe(depth);
  expect(rowOf("Failed jobs")).toHaveClass("sel");
  // One issue of the group says so, and the way back counts what is left.
  const back = await screen.findByRole("link", {
    name: /Failed jobs 1 of 4 resolved/,
  });
  expect(back).toHaveAttribute(
    "href",
    "/issues/31?tab=ongoing&q=jobs&as=group",
  );
  expect(
    screen.getByRole("button", { name: /^Resolve this one/ }),
  ).toBeInTheDocument();
  // It shares the group's name, so it goes by its own pattern.
  expect(
    screen.getByRole("heading", { level: 2, name: "retry <n> gave up" }),
  ).toBeInTheDocument();
  // Escape goes back to the group first, then to the list.
  key("Escape");
  await waitFor(() => {
    expect(window.location.pathname + window.location.search).toBe(
      "/issues/3?tab=ongoing&q=jobs&as=group",
    );
  });
  await screen.findByRole("heading", { level: 2, name: "Failed jobs" });
  scrolled.mockClear();
  key("Escape");
  await waitFor(() => {
    expect(window.location.pathname + window.location.search).toBe(
      "/issues?tab=ongoing&q=jobs",
    );
  });
  expect(problemReads(fetched)).toHaveLength(reads);
  // The room goes back to the list, which keeps the row last open in view.
  expect(screen.queryByRole("complementary")).toBeNull();
  expect(document.querySelector(".page.issues")).toHaveClass("alone");
  expect(told).toHaveTextContent("");
  expect(scrolled.mock.contexts).toContain(rowOf("Failed jobs"));
  delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView;
});

test("a row of one issue opens that issue's own pane", async () => {
  open("/issues?tab=ongoing", { "GET /api/issues/2": detail(BILLING) });
  fireEvent.click(await listed("Upstream timeouts to the billing API"));
  await screen.findByRole("heading", {
    level: 2,
    name: "Upstream timeouts to the billing API",
  });
  expect(window.location.search).toBe("?tab=ongoing");
  expect(screen.getByRole("button", { name: /^Resolve/ })).toHaveTextContent(
    /^Resolve( E)?$/,
  );
});

test("C takes the focus to the pane's conversation", async () => {
  open("/issues?tab=ongoing", {
    "GET /api/issues/2": detail(BILLING),
    "GET /api/issues/2/conversation": {
      body: {
        thread: null,
        earlier: [],
        limits: { questions: 12, question_chars: 2000, calls_per_hour: 30 },
      },
    },
  });
  fireEvent.click(await listed("Upstream timeouts to the billing API"));
  const box = await screen.findByRole("textbox", { name: "Your question" });
  fireEvent.keyDown(document.body, { key: "c" });
  expect(box).toHaveFocus();
  // In the box the page's keys are words.
  fireEvent.keyDown(box, { key: "e" });
  expect(box).toHaveFocus();
});

test("the group's buttons and keys act on what is left of the group, and its issues' own buttons on each alone", async () => {
  const fetched = open("/issues/3?tab=ongoing&as=group", {
    "GET /api/issues/3/group": jobsGroup(),
    "GET /api/issues/3": detail(JOBS),
    "POST /api/issues/3/resolve": { body: { ...JOBS, status: "resolved" } },
    "POST /api/issues/31/resolve": { body: { ...JOBS_2, status: "resolved" } },
    "POST /api/issues/32/resolve": { body: { ...JOBS_3, status: "resolved" } },
  });
  await screen.findByRole("heading", { level: 2, name: "Failed jobs" });
  const all = await screen.findByRole("button", {
    name: /^Resolve the other 3/,
  });
  expect(
    screen.getByRole("button", { name: /^Mute all 3 for a day/ }),
  ).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "More actions" }));
  expect(
    screen.getByRole("button", { name: "Ignore these patterns…" }),
  ).toBeInTheDocument();
  // An issue's own Resolve takes that one alone.
  fireEvent.click(
    screen.getByRole("button", { name: "Resolve retry <n> gave up" }),
  );
  await waitFor(() => {
    expect(posts(fetched)).toEqual(["POST /api/issues/31/resolve"]);
  });
  await waitFor(() => {
    expect(document.querySelector(".page.issues")).not.toHaveAttribute(
      "aria-busy",
    );
  });
  // The header's takes every one still open, which is drawn at once without
  // the one just resolved.
  expect(all).toHaveTextContent(/^Resolve the other 2/);
  fireEvent.click(all);
  await waitFor(() => {
    expect(posts(fetched).slice(1).sort()).toEqual([
      "POST /api/issues/3/resolve",
      "POST /api/issues/32/resolve",
    ]);
  });
});

test("a group whose rarer actions would be none has no More", async () => {
  const held = [JOBS, JOBS_2].map((issue) => ({
    ...issue,
    kind: "observation",
    stream: null,
    muted: true,
  }));
  open("/issues/3?tab=aside&as=group", {
    "GET /api/issues/3/group": {
      body: {
        source: { id: 1, name: "web-1" },
        topic: "Failed jobs",
        began_ms: Date.now() - 3 * H,
        open: 2,
        resolved: 0,
        members: held.map((issue) => member(issue)),
      },
    },
    "GET /api/issues/3": detail(held[0] as Body),
  });
  expect(
    await screen.findByRole("button", { name: "Unmute all" }),
  ).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "More actions" })).toBeNull();
});

test("E over a group's pane resolves what is left of the group, as its button says", async () => {
  const fetched = open("/issues/3?tab=ongoing&as=group", {
    "GET /api/issues/3/group": jobsGroup([JOBS, JOBS_3]),
    "GET /api/issues/3": detail(JOBS),
    "POST /api/issues/3/resolve": { body: { ...JOBS, status: "resolved" } },
    "POST /api/issues/32/resolve": { body: { ...JOBS_3, status: "resolved" } },
  });
  await screen.findByRole("button", { name: /^Resolve the other 2/ });
  key("e");
  await waitFor(() => {
    expect(posts(fetched).sort()).toEqual([
      "POST /api/issues/3/resolve",
      "POST /api/issues/32/resolve",
    ]);
  });
});

test("a group wholly resolved says so, and offers the next row", async () => {
  open("/issues/3?tab=ongoing&as=group", {
    "GET /api/issues/3/group": jobsGroup([]),
    "GET /api/issues/3": detail(JOBS),
    "GET /api/issues/2": detail(BILLING),
  });
  await screen.findByText("All 4 resolved.");
  expect(screen.queryByRole("button", { name: /^Resolve the/ })).toBeNull();
  expect(document.querySelector(".pane")).toHaveTextContent("4 of 4 resolved");
});

test("a group read as one issue alone opens that issue's own pane", async () => {
  open("/issues/2?tab=ongoing&as=group", {
    "GET /api/issues/2/group": {
      status: 404,
      body: { detail: "This issue is not one of a group." },
    },
    "GET /api/issues/2": detail(BILLING),
  });
  await screen.findByRole("heading", {
    level: 2,
    name: "Upstream timeouts to the billing API",
  });
  await waitFor(() => {
    expect(window.location.search).toBe("?tab=ongoing");
  });
});

test("with the pane open, J and K take it from row to row", async () => {
  open("/issues?tab=ongoing", {
    "GET /api/issues/2": detail(BILLING),
    "GET /api/issues/3": detail(JOBS),
    "GET /api/issues/3/group": jobsGroup(),
  });
  await listed("Failed jobs");
  fireEvent.click(
    screen.getByRole("link", { name: "Upstream timeouts to the billing API" }),
  );
  await screen.findByRole("heading", {
    level: 2,
    name: "Upstream timeouts to the billing API",
  });
  const depth = window.history.length;
  key("j");
  await screen.findByRole("heading", { level: 2, name: "Failed jobs" });
  expect(window.location.pathname + window.location.search).toBe(
    "/issues/3?tab=ongoing&as=group",
  );
  // The pane moved in place: Close still goes back to the list in one step.
  expect(window.history.length).toBe(depth);
});

test("a link to an issue alone opens the list on that issue's tab", async () => {
  const fetched = open("/issues/6", {
    "GET /api/issues/6": detail(STOPPED[0] as Body),
  });
  await screen.findByRole("heading", { level: 2, name: "Stopped 6" });
  await listed("Stopped 7");
  expect(problemReads(fetched).map((q) => q.tab)).toEqual(["quiet"]);
  expect(
    within(tabsNav()).getByRole("link", { name: /Gone quiet/ }),
  ).toHaveAttribute("aria-current", "page");
  expect(rowOf("Stopped 6")).toHaveClass("sel");
});

function phone() {
  vi.stubGlobal(
    "matchMedia",
    vi.fn((asked: string) => ({
      matches:
        asked === "(max-width: 820px)" || asked === "(max-width: 1180px)",
      media: asked,
      addEventListener: () => {},
      removeEventListener: () => {},
    })),
  );
}

test("on a phone a row is its name, where, and its day, and the state only where the tab's rows differ", async () => {
  phone();
  open("/issues?tab=ongoing");
  await listed("Upstream timeouts to the billing API");
  expect(heads()).toEqual(["", "Issue", "Last 24 hours"]);
  const billing = rowOf("Upstream timeouts to the billing API");
  // Each of a row's cells is read once, in order: the box, the name, the day.
  const cells = billing.querySelectorAll("td");
  expect(cells).toHaveLength(3);
  expect(cells[1]).toHaveTextContent(
    /^Upstream timeouts to the billing APIworker on web-1$/,
  );
  expect(
    within(cells[2] as HTMLElement).getByRole("img", {
      name: "Last 24 hours: seen 144 times in 24 of them",
    }),
  ).toBeInTheDocument();
  // Every row of the tab is Ongoing, which the tab says.
  expect(billing).not.toHaveTextContent("Ongoing");
  expect(within(billing).queryByRole("button")).toBeNull();
  expect(
    within(billing).getByRole("checkbox", {
      name: "Select Upstream timeouts to the billing API",
    }),
  ).toBeInTheDocument();
});

test("on a phone the state sits under the name where the tab's rows can differ", async () => {
  phone();
  open("/issues?tab=aside");
  await listed("Set aside nine");
  expect(heads()).toEqual(["", "Issue", "Last 24 hours"]);
  const nine = rowOf("Set aside nine").querySelectorAll("td");
  expect(nine).toHaveLength(3);
  expect(nine[1]).toHaveTextContent(
    /^Set aside nineworker on web-1Judged harmless$/,
  );
  expect(rowOf("Set aside ten")).toHaveTextContent("Muted");
  fireEvent.click(within(tabsNav()).getByRole("link", { name: /Needs you/ }));
  await listed("Disk nearly full");
  expect(rowOf("Disk nearly full").querySelectorAll("td")[1]).toHaveTextContent(
    /^Disk nearly fullpostgres on db-1New$/,
  );
});

test.each([
  ["laid over the list", "(max-width: 1180px)"],
  ["over the whole screen", "(max-width: 820px)"],
])(
  "a pane %s takes the focus, and gives it back to its row",
  async (_, narrowest) => {
    vi.stubGlobal(
      "matchMedia",
      vi.fn((asked: string) => ({
        matches: asked === "(max-width: 1180px)" || asked === narrowest,
        media: asked,
        addEventListener: () => {},
        removeEventListener: () => {},
      })),
    );
    open("/issues?tab=ongoing", {
      "GET /api/issues/2": detail(BILLING),
    });
    const name = "Upstream timeouts to the billing API";
    await listed(name);
    const link = () =>
      within(rowOf(name)).getByRole("link", { name: new RegExp(name) });
    link().focus();
    fireEvent.click(link());
    await screen.findByRole("heading", { level: 2, name });
    expect(document.querySelector(".pane")).toHaveFocus();
    fireEvent.keyDown(document.body, { key: "Escape" });
    await waitFor(() => {
      expect(document.querySelector(".pane")).toBeNull();
    });
    await waitFor(() => {
      expect(link()).toHaveFocus();
    });
  },
);

test("on a phone an issue's address is its pane alone, and Close goes to the list, read then", async () => {
  phone();
  const fetched = open("/issues/2?tab=ongoing", {
    "GET /api/issues/2": detail(BILLING),
  });
  await screen.findByRole("heading", {
    level: 2,
    name: "Upstream timeouts to the billing API",
  });
  await new Promise((r) => setTimeout(r, 20));
  expect(problemReads(fetched)).toEqual([]);
  expect(screen.queryByRole("table")).toBeNull();
  expect(screen.queryByRole("heading", { level: 1 })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: /^Close/ }));
  await listed("Failed jobs");
  expect(window.location.pathname + window.location.search).toBe(
    "/issues?tab=ongoing",
  );
  expect(problemReads(fetched).map((q) => q.tab)).toEqual(["ongoing"]);
});

test("on a phone a row opens the pane over the list, and the list is there again when it closes", async () => {
  phone();
  const fetched = open("/issues?tab=ongoing", {
    "GET /api/issues/3": detail(JOBS),
    "GET /api/issues/3/group": jobsGroup(),
  });
  await listed("Failed jobs");
  const reads = problemReads(fetched).length;
  fireEvent.click(screen.getByRole("link", { name: "Failed jobs" }));
  await screen.findByRole("heading", { level: 2, name: "Failed jobs" });
  expect(screen.queryByRole("table")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: /^Close/ }));
  await listed("Failed jobs");
  expect(problemReads(fetched)).toHaveLength(reads);
});

test("a list read ahead is drawn at once when the page opens", async () => {
  readAhead(true);
  stubApi(
    signedInRoutes({
      "GET /api/issues/problems": problemsOf(),
      "GET /api/issues": issuesOf(),
      "GET /api/issues/trouble": { body: { issues: [] } },
    }),
  );
  await readIssuesAhead(new URLSearchParams());
  // The page's own reads never answer, so the rows it draws were read ahead.
  open("/issues", {
    "GET /api/issues/problems": { hang: true },
    "GET /api/issues": { hang: true },
    "GET /api/issues/trouble": { hang: true },
    "GET /api/stories": { hang: true },
  });
  expect(await listed()).toBeInTheDocument();
});

test("the filters are one button that counts those set and opens every choice", async () => {
  const fetched = open("/issues?tab=ongoing&severity=digest");
  await listed("Failed jobs");
  expect(
    screen.getByRole("searchbox", { name: "Search issues" }),
  ).toBeVisible();
  expect(screen.queryByRole("combobox", { name: "Host" })).toBeNull();
  const button = screen.getByRole("button", { name: "Filters, 1 set" });
  expect(button).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(button);
  expect(button).toHaveAttribute("aria-expanded", "true");
  const panel = screen.getByRole("group", { name: "Filters" });
  expect(button).toHaveAttribute("aria-controls", panel.id);
  expect(within(panel).getByRole("combobox", { name: "Severity" })).toHaveValue(
    "digest",
  );
  expect(
    within(panel)
      .getAllByRole("combobox")
      .map((select) => select.getAttribute("aria-label")),
  ).toEqual(["Host", "Type", "Severity", "Sort by"]);
  fireEvent.change(within(panel).getByRole("combobox", { name: "Host" }), {
    target: { value: "1" },
  });
  await waitFor(() => {
    expect(problemReads(fetched).at(-1)).toMatchObject({ source_id: "1" });
  });
  expect(
    await screen.findByRole("button", { name: "Filters, 2 set" }),
  ).toBeInTheDocument();
});

test("Escape closes the filters and gives the focus back to their button, and goes no further", async () => {
  open("/issues/2?tab=ongoing", { "GET /api/issues/2": detail(BILLING) });
  await screen.findByRole("heading", {
    level: 2,
    name: "Upstream timeouts to the billing API",
  });
  const button = screen.getByRole("button", { name: "Filters" });
  fireEvent.click(button);
  const host = screen.getByRole("combobox", { name: "Host" });
  host.focus();
  key("Escape", {}, host);
  expect(screen.queryByRole("group", { name: "Filters" })).toBeNull();
  expect(button).toHaveFocus();
  expect(button).toHaveAttribute("aria-expanded", "false");
  // The pane is still open.
  expect(
    screen.getByRole("heading", {
      level: 2,
      name: "Upstream timeouts to the billing API",
    }),
  ).toBeInTheDocument();
});

test("a press outside the filters closes them", async () => {
  open("/issues?tab=ongoing");
  await listed("Failed jobs");
  fireEvent.click(screen.getByRole("button", { name: "Filters" }));
  expect(screen.getByRole("group", { name: "Filters" })).toBeInTheDocument();
  fireEvent.pointerDown(document.body);
  expect(screen.queryByRole("group", { name: "Filters" })).toBeNull();
});

test("a row's name and where it is are cut to one line, the whole of each in its title", async () => {
  open("/issues?tab=ongoing");
  const link = await listed("Upstream timeouts to the billing API");
  expect(link).toHaveClass("iss-t", "iss-cut");
  expect(link).toHaveAttribute("title", "Upstream timeouts to the billing API");
  const where = link.nextElementSibling as HTMLElement;
  expect(where).toHaveClass("iss-w", "iss-cut");
  expect(where.getAttribute("title")).toBe(where.textContent);
  expect(link.closest("td")).toHaveClass("iss-name");
});

test("the line under the tabs is cut to one line, the whole of it in its title", async () => {
  open("/issues?tab=ongoing");
  await listed("Failed jobs");
  const note = document.querySelector(".iss-bar > p") as HTMLElement;
  expect(note).toHaveClass("iss-cut");
  expect(note.getAttribute("title")).toBe(note.textContent);
});

test("what the list is narrowed to is one line, cut before the way back to every issue", async () => {
  open("/issues?tab=ongoing&severity=digest");
  await listed("Failed jobs");
  const narrowed = document.querySelector(".iss-narrow") as HTMLElement;
  const words = narrowed.querySelector(".iss-cut") as HTMLElement;
  expect(words.textContent).toBe("Showing issues with digest severity.");
  expect(words).toHaveAttribute(
    "title",
    "Showing issues with digest severity.",
  );
  expect(
    within(narrowed).getByRole("link", { name: "Show every open issue" }),
  ).toBeInTheDocument();
});

const BILLING_NAME = "Upstream timeouts to the billing API";

test("a resolve takes the row out at once, before the hub answers, and the hub's answer keeps it out", async () => {
  let byTab = BY_TAB;
  const resolve = held({
    body: { ...BILLING, status: "resolved", bucket: null },
  });
  const fetched = open("/issues?tab=ongoing", {
    "GET /api/issues/problems": (call: Call) => problemsOf(byTab)(call),
    "POST /api/issues/2/resolve": resolve.reply,
  });
  await listed(BILLING_NAME);
  key("j");
  key("e");
  await waitFor(() => {
    expect(screen.queryByRole("link", { name: BILLING_NAME })).toBeNull();
  });
  expect(toast()).toHaveTextContent("Resolved.");
  expect(posts(fetched)).toEqual(["POST /api/issues/2/resolve"]);
  expect(
    within(tabsNav()).getByRole("link", { name: /Ongoing/ }),
  ).toHaveTextContent("1");
  byTab = { ...BY_TAB, ongoing: (BY_TAB.ongoing ?? []).slice(1) };
  const reads = problemReads(fetched).length;
  resolve.release();
  await waitFor(() => {
    expect(problemReads(fetched).length).toBeGreaterThan(reads);
  });
  await new Promise((r) => setTimeout(r, 20));
  expect(screen.queryByRole("link", { name: BILLING_NAME })).toBeNull();
  expect(screen.getByRole("link", { name: "Failed jobs" })).toBeInTheDocument();
});

test("a refusal puts the row back where it was and says the hub's sentence", async () => {
  const refused = held({
    status: 409,
    body: { detail: "The issue changed while you looked." },
  });
  open("/issues?tab=ongoing", { "POST /api/issues/2/resolve": refused.reply });
  await listed(BILLING_NAME);
  key("j");
  key("e");
  await waitFor(() => {
    expect(screen.queryByRole("link", { name: BILLING_NAME })).toBeNull();
  });
  refused.release();
  await waitFor(() => {
    expect(toast()).toHaveTextContent(
      "1 failed: The issue changed while you looked.",
    );
  });
  expect(names()[0]).toBe(BILLING_NAME);
});

test("a read that lands while an action is out does not bring its row back", async () => {
  const resolve = held({
    body: { ...BILLING, status: "resolved", bucket: null },
  });
  const fetched = open("/issues?tab=ongoing", {
    "POST /api/issues/2/resolve": resolve.reply,
  });
  await listed(BILLING_NAME);
  key("j");
  key("e");
  await waitFor(() => {
    expect(screen.queryByRole("link", { name: BILLING_NAME })).toBeNull();
  });
  const reads = problemReads(fetched).length;
  // The hub has not yet acted, so this read still holds the row.
  fireEvent.focus(window);
  await waitFor(() => {
    expect(problemReads(fetched).length).toBe(reads + 1);
  });
  await new Promise((r) => setTimeout(r, 20));
  expect(screen.queryByRole("link", { name: BILLING_NAME })).toBeNull();
  resolve.release();
});

test("a second action while the first is out applies at once, and is sent after it", async () => {
  const first = held({
    body: { ...BILLING, status: "resolved", bucket: null },
  });
  const fetched = open("/issues?tab=ongoing", {
    "POST /api/issues/2/resolve": first.reply,
    "POST /api/issues/3/resolve": {
      body: { ...JOBS, status: "resolved", bucket: null },
    },
    "POST /api/issues/31/resolve": {
      body: { ...JOBS_2, status: "resolved", bucket: null },
    },
    "POST /api/issues/32/resolve": {
      body: { ...JOBS_3, status: "resolved", bucket: null },
    },
  });
  await listed(BILLING_NAME);
  key("j");
  key("e");
  await waitFor(() => {
    expect(screen.queryByRole("link", { name: BILLING_NAME })).toBeNull();
  });
  screen.getByRole("link", { name: "Failed jobs" }).focus();
  key("e");
  await waitFor(() => {
    expect(screen.queryByRole("link", { name: "Failed jobs" })).toBeNull();
  });
  expect(posts(fetched)).toEqual(["POST /api/issues/2/resolve"]);
  first.release();
  await waitFor(() => {
    expect(posts(fetched)).toEqual([
      "POST /api/issues/2/resolve",
      "POST /api/issues/3/resolve",
      "POST /api/issues/31/resolve",
      "POST /api/issues/32/resolve",
    ]);
  });
});

test("an undo puts the row back at once, before the hub answers it", async () => {
  let byTab = BY_TAB;
  const reopen = held({ body: BILLING });
  const fetched = open("/issues?tab=ongoing", {
    "GET /api/issues/problems": (call: Call) => problemsOf(byTab)(call),
    "POST /api/issues/2/resolve": () => {
      byTab = { ...BY_TAB, ongoing: (BY_TAB.ongoing ?? []).slice(1) };
      return { body: { ...BILLING, status: "resolved", bucket: null } };
    },
    "POST /api/issues/2/reopen": reopen.reply,
  });
  await listed(BILLING_NAME);
  key("j");
  key("e");
  await waitFor(() => {
    expect(posts(fetched)).toEqual(["POST /api/issues/2/resolve"]);
  });
  await new Promise((r) => setTimeout(r, 20));
  expect(screen.queryByRole("link", { name: BILLING_NAME })).toBeNull();
  key("z");
  await waitFor(() => {
    expect(
      screen.getByRole("link", { name: BILLING_NAME }),
    ).toBeInTheDocument();
  });
  byTab = BY_TAB;
  reopen.release();
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Undone.");
  });
  expect(screen.getByRole("link", { name: BILLING_NAME })).toBeInTheDocument();
});

test("the pane's head shows what its button did at once, before the hub answers", async () => {
  const resolve = held({
    body: { ...BILLING, status: "resolved", bucket: null },
  });
  open("/issues/2?tab=ongoing", {
    "GET /api/issues/2": detail(BILLING),
    "POST /api/issues/2/resolve": resolve.reply,
  });
  const pane = await screen.findByRole("complementary", {
    name: "The chosen issue",
  });
  fireEvent.click(
    await within(pane).findByRole("button", { name: /^Resolve/ }),
  );
  await waitFor(() => {
    expect(
      within(pane).getByRole("button", { name: "Reopen" }),
    ).toBeInTheDocument();
  });
  expect(screen.queryByRole("link", { name: BILLING_NAME })).toBeNull();
  resolve.release();
});

test("the tabs are a set of choices, each still its own address", async () => {
  open("/issues?tab=ongoing");
  await listed("Failed jobs");
  const ongoing = within(tabsNav()).getByRole("link", { name: /^Ongoing/ });
  expect(ongoing).toHaveAttribute("aria-current", "page");
  expect(
    within(tabsNav()).getByRole("link", { name: /^Needs you/ }),
  ).toHaveAttribute("href", "/issues?tab=needs");
});

test("a row is chosen for a bulk action through its emblem, which then shows a tick", async () => {
  open("/issues?tab=ongoing");
  await listed("Failed jobs");
  const jobs = rowOf("Failed jobs");
  const emblem = jobs.querySelector("label.emblem") as HTMLElement;
  expect(emblem).toHaveClass("small");
  expect(emblem.querySelector(".state .mark")).not.toBeNull();
  fireEvent.click(emblem);
  expect(within(jobs).getByRole("checkbox")).toBeChecked();
  // The row was ticked, not opened.
  expect(screen.queryByRole("complementary")).toBeNull();
  // Out of sight, the box still takes the focus.
  expect(ruleFor(".iss-emblem > input")).toMatch(/opacity: 0;/);
  expect(ruleFor(".iss-emblem:has(> input:checked)")).toMatch(
    /background: var\(--ink\);/,
  );
});

test("the list is a panel that holds the table and its paging, and the chosen row has a ring", async () => {
  open("/issues/2?tab=ongoing", { "GET /api/issues/2": detail(BILLING) });
  await listed("Upstream timeouts to the billing API");
  const panel = screen.getByRole("table").closest(".panel") as HTMLElement;
  expect(panel.querySelector(".iss-paging")).not.toBeNull();
  expect(panel.querySelector(".iss-keys")).toBeNull();
  expect(rowOf("Upstream timeouts to the billing API")).toHaveClass("sel");
  expect(ruleFor(".issues tr.sel td")).toMatch(
    /border-color: var\(--line-2\);/,
  );
  expect(ruleFor(".issues tr.sel td")).toMatch(/background: var\(--select\);/);
});

test("since when is a chip, in words that fit a time and a number of days", async () => {
  open("/issues?tab=ongoing");
  await listed("Failed jobs");
  expect(
    rowOf("Upstream timeouts to the billing API").querySelector(
      ".iss-since .chip",
    ),
  ).toHaveTextContent(/^For 9 days$/);
  expect(
    rowOf("Failed jobs").querySelector(".iss-since .chip"),
  ).toHaveTextContent(/^Since \d\d:\d\d$/);
});

test("the head of the column sorted by shows which way as a drawing, never as a letter", async () => {
  open("/issues?tab=ongoing");
  await listed("Failed jobs");
  const head = () => screen.getByRole("columnheader", { name: "Issue" });
  expect(head().querySelector("svg")).toBeNull();
  fireEvent.click(within(head()).getByRole("button"));
  await waitFor(() => {
    expect(head()).toHaveAttribute("aria-sort", "ascending");
  });
  expect(head().querySelector("svg")).not.toBeNull();
  expect(head().textContent).toBe("Issue");
});

test("the search and the filters stand over the list and its pane, so that opening one moves neither", async () => {
  open("/issues/2?tab=ongoing", { "GET /api/issues/2": detail(BILLING) });
  await listed("Upstream timeouts to the billing API");
  const head = document.querySelector(".issues > .iss-head") as HTMLElement;
  expect(
    within(head).getByRole("searchbox", { name: "Search issues" }),
  ).toBeInTheDocument();
  expect(head).toContainElement(tabsNav());
  const filters = within(head).getByRole("button", { name: "Filters" });
  expect(filters.querySelector("svg")).not.toBeNull();
  expect(ruleFor(".issues > .iss-head")).toMatch(/grid-column: 1 \/ -1;/);
});
