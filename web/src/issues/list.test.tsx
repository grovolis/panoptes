import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/preact";
import { options, type VNode } from "preact";
import { expect, onTestFinished, test, vi } from "vitest";

import { App } from "../app";
import { hostWords } from "../dashboard/hosts";
import css from "../style.css?raw";
import {
  press,
  selectsOutOfSystem,
  signedInRoutes,
  streamsDashboard,
  stubApi,
  type Call,
  type Reply,
} from "../test-helpers";
import { LOOK_WAIT_MS } from "./head";
import { DONE_SHOWN_MS } from "./list";
import { ListActions, type ListActionsValue } from "./list-actions";

const MIN = 60_000;

type Body = Record<string, unknown>;

const TOTALS = {
  open: 9,
  hosts: 5,
  needs: 3,
  can_wait: 6,
  types: {
    observation: 1,
    critical: 0,
    error: 1,
    warning: 1,
    info: 0,
    debug: 0,
    other: 0,
  },
};

// A request that changes an issue; the page's own look on arrival is not one.
function isAction(call: Call): boolean {
  return call.method === "POST" && call.path !== "/api/issues/looked";
}

function posted(fetched: { calls: Call[] }): Call[] {
  return fetched.calls.filter(isAction);
}

// The type chips, a group named for a screen reader.
function chipsGroup(): HTMLElement {
  return screen.getByRole("group", { name: "Type" });
}

// Presses the type chip whose name begins so.
function chooseType(name: string) {
  fireEvent.click(
    within(chipsGroup()).getByRole("button", {
      name: new RegExp(`^${name}`),
    }),
  );
}

function row(overrides: Body = {}): Body {
  return {
    id: 42,
    title: "Device not responding",
    kind: "log",
    status: "new",
    hard_rule: false,
    level: 40,
    count: 5,
    first_seen_ms: Date.now() - 60 * MIN,
    last_seen_ms: Date.now() - 3 * MIN,
    source: { id: 1, name: "nas" },
    stream: { id: 11, name: "app" },
    muted_until_ms: null,
    muted: false,
    pin: null,
    severity: null,
    stream_pin: null,
    stream_pin_origin: null,
    flapping: false,
    during_learning: false,
    alert_sent_ms: null,
    summary: null,
    fold: null,
    topic: null,
    related: 0,
    ...overrides,
  };
}

function page(issues: Body[], extra: Body = {}): Reply {
  return {
    body: { issues, next: null, folds: [], totals: TOTALS, ...extra },
  };
}

function source(overrides: Body): Body {
  return {
    id: 1,
    name: "nas",
    network: null,
    kind: "docker_local",
    enabled: true,
    state: "healthy",
    error: null,
    events_per_hour: 0,
    last_read_ms: null,
    open_issues: 0,
    learning_until_ms: 0,
    streams: [],
    ...overrides,
  };
}

function query(call: Call): Record<string, string> {
  return Object.fromEntries(
    new URL(call.path, "http://hub").searchParams.entries(),
  );
}

function open(
  issues: (call: Call) => Reply,
  // Ungrouped, one read answers the whole list; the groups by what to do
  // read each group and have their own tests.
  path = "/issues?group=none",
  dashboard: Reply = streamsDashboard(),
  more: Parameters<typeof stubApi>[0] = {},
) {
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/dashboard": dashboard,
      "GET /api/issues": issues,
      ...more,
    }),
  );
  window.history.replaceState(null, "", path);
  render(<App />);
  return fetched;
}

function optionsOf(select: HTMLElement): string[] {
  return Array.from((select as HTMLSelectElement).options).map(
    (o) => o.textContent,
  );
}

// A row's two lines, the toggle that opens it in place, found by its words.
function rowWords(name: string): Promise<HTMLElement> {
  const pattern = new RegExp(name);
  return waitFor(() => {
    const found = [
      ...document.querySelectorAll<HTMLElement>(".lrow-words"),
    ].filter((words) => pattern.test(words.textContent));
    const [only] = found;
    if (found.length !== 1 || only === undefined) {
      throw new Error(`${String(found.length)} rows read ${name}`);
    }
    return only;
  });
}

// The row whose words read so, once it is drawn.
function rowOf(name: string): HTMLElement {
  const pattern = new RegExp(name);
  const found = [...document.querySelectorAll<HTMLElement>(".lrow-words")]
    .filter((words) => pattern.test(words.textContent))
    .map((words) => words.closest("li.lrow") as HTMLElement);
  expect(found, name).toHaveLength(1);
  return found[0] as HTMLElement;
}

// What a row opened in place reads: its issue's detail.
function detailOf(overrides: Body = {}): Reply {
  return {
    body: {
      ...row(overrides),
      samples: [],
      hours: [],
      baseline_per_hour: null,
      events: [],
      changes: [],
      first_logged_ms: null,
      last_logged_ms: null,
      assessment: null,
      source_learning_until_ms: 0,
      related_issues: [],
    },
  };
}

// Opens a row in place and follows the way to its issue's page.
async function openIssue(name: string): Promise<void> {
  fireEvent.click(await rowWords(name));
  fireEvent.click(
    await within(rowOf(name)).findByRole("link", { name: "Open the issue" }),
  );
}

// A fold's two lines, found by its key.
function foldWords(key: string): Promise<HTMLElement> {
  return waitFor(() => {
    const words = document.querySelector<HTMLElement>(
      `li[data-fold="${key}"] > .lrow-main > .lrow-words`,
    );
    if (words === null) throw new Error(`no fold ${key}`);
    return words;
  });
}

// The list's own rows, not those inside a fold.
function rows(): HTMLElement[] {
  return Array.from(
    document.querySelectorAll<HTMLElement>("ul.rows > li"),
  ).filter((li) => li.parentElement?.closest("li") === null);
}

test("issue filters build the query and Show more uses the cursor", async () => {
  const fetched = open((call) => {
    const q = query(call);
    if (q.before_id === "40") {
      return page([row({ id: 39, title: "Older" })]);
    }
    return page([row(), row({ id: 40, title: "Disk almost full" })], {
      next: 40,
    });
  });
  expect(
    await screen.findByRole("heading", { level: 1, name: "Issues" }),
  ).toBeInTheDocument();
  await rowWords("Device not responding");
  expect(rowOf("Device not responding")).toHaveAttribute("data-issue", "42");
  expect(query(fetched.to("GET /api/issues")[0] as Call)).toEqual({
    status: "open",
    limit: "50",
  });
  // Two-line rows carry no column heads.
  expect(document.querySelector(".tr.h")).toBeNull();

  await screen.findByRole("option", { name: "docker · nas" });
  fireEvent.change(screen.getByLabelText("Status"), {
    target: { value: "all" },
  });
  fireEvent.change(screen.getByLabelText("Host"), {
    target: { value: "1" },
  });
  chooseType("Observations");
  expect(window.location.search).toBe(
    "?status=all&source=1&type=observation&group=none",
  );
  await rowWords("Disk almost full");
  const calls = fetched.to("GET /api/issues");
  expect(query(calls[calls.length - 1] as Call)).toEqual({
    status: "all",
    source_id: "1",
    type: "observation",
    limit: "50",
  });

  press("Show more");
  expect(await rowWords("Older")).toBeVisible();
  const last = fetched.to("GET /api/issues").at(-1) as Call;
  expect(query(last)).toMatchObject({ before_id: "40", status: "all" });
  // The earlier rows stay, and there is nothing more to load.
  expect(await rowWords("Disk almost full")).toBeVisible();
  expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
  expect(screen.getByRole("status")).toHaveTextContent("1 more issue shown.");
});

test("test_the_sentence_of_totals", async () => {
  open(() => page([row()]));
  expect(
    await screen.findByText("9 open on 5 hosts. 3 need you and 6 can wait."),
  ).toBeInTheDocument();
});

test("the sentence of totals is right for one of each", async () => {
  open(() =>
    page([row()], { totals: { open: 1, hosts: 1, needs: 1, can_wait: 0 } }),
  );
  expect(
    await screen.findByText("1 open on 1 host. 1 needs you and 0 can wait."),
  ).toBeInTheDocument();
});

test("test_grouped_by_host_under_networks", async () => {
  const sources = [
    source({
      id: 1,
      name: "db-1",
      network: "Office",
      state: "attention",
      open_issues: 2,
    }),
    source({ id: 2, name: "web-1", network: "Office", open_issues: 1 }),
    source({
      id: 3,
      name: "backup-1",
      network: "Warehouse",
      state: "unreachable",
      kind: "docker_agent",
      open_issues: 1,
    }),
    source({
      id: 4,
      name: "ha-frontdesk",
      kind: "home_assistant",
      open_issues: 4,
    }),
  ];
  open(
    () =>
      page([
        row({
          id: 9,
          title: "Lobby sensor missing",
          source: { id: 4, name: "ha-frontdesk" },
          stream: null,
          kind: "observation",
          level: null,
        }),
        row({
          id: 8,
          title: "Slow queries",
          source: { id: 1, name: "db-1" },
          stream: { id: 11, name: "postgres" },
        }),
        row({
          id: 7,
          title: "Agent silent",
          source: { id: 3, name: "backup-1" },
          stream: null,
          kind: "observation",
          level: null,
          hard_rule: true,
        }),
        row({
          id: 6,
          title: "Replication behind",
          source: { id: 1, name: "db-1" },
          stream: { id: 11, name: "postgres" },
          status: "worse",
        }),
        row({
          id: 5,
          title: "Certificate renews soon",
          source: { id: 2, name: "web-1" },
          stream: { id: 12, name: "caddy" },
          status: "open",
          severity: "digest",
        }),
      ]),
    "/issues?group=host",
    streamsDashboard(sources),
  );
  await rowWords("Slow queries");
  const networks = screen
    .getAllByRole("heading", { level: 2 })
    .map((h) => h.textContent);
  // Each network holds its hosts, those in trouble first; no network is last.
  expect(networks).toEqual(["Office", "Warehouse", "No network"]);
  const hosts = screen
    .getAllByRole("heading", { level: 3 })
    .map((h) => h.textContent);
  expect(hosts).toEqual(["db-1", "web-1", "backup-1", "ha-frontdesk"]);
  const db = screen.getByRole("heading", { level: 3, name: "db-1" });
  expect(within(db).getByRole("link")).toHaveAttribute("href", "/hosts/1");
  const group = db.closest("section") as HTMLElement;
  // Each host is a card of its own.
  expect(group).toHaveClass("surface");
  expect(within(group).getByText("Docker")).toBeInTheDocument();
  expect(within(group).getByText("Attention · 2 open")).toHaveClass(
    "state",
    "new",
  );
  // The rows keep the list's order under their host, and say only the stream.
  expect(
    [...group.querySelectorAll(".lrow-headline")].map((h) => h.textContent),
  ).toEqual(["Slow queries", "Replication behind"]);
  expect(group.querySelector(".lrow-where")).toHaveTextContent(/^postgres$/);
  const backup = screen
    .getByRole("heading", { level: 3, name: "backup-1" })
    .closest("section") as HTMLElement;
  expect(within(backup).getByText("Unreachable · 1 open")).toHaveClass(
    "state",
    "down",
  );
  expect(backup.querySelector(".lrow-where")).toHaveTextContent(
    /^The whole host$/,
  );
  expect(backup.querySelector(".lrow-state")).toHaveTextContent("Serious");
  const ha = screen
    .getByRole("heading", { level: 3, name: "ha-frontdesk" })
    .closest("section") as HTMLElement;
  expect(ha.querySelector(".lrow-where")).toHaveTextContent(
    "The whole instance",
  );
});

test("a host's heading reads as the overview and the Hosts page read it", async () => {
  const db = source({
    id: 1,
    name: "db-1",
    state: "attention",
    open_issues: 1,
  });
  const lane = {
    source_id: 1,
    events: [0],
    marks: [null],
    need: { reason: "hard_rule", title: "Restarting in a loop", stream: "app" },
    can_wait: 0,
  };
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/dashboard": streamsDashboard([db]),
      "GET /api/issues": page([
        row({ source: { id: 1, name: "db-1" }, hard_rule: true }),
      ]),
      "GET /api/sources/lanes": {
        body: { first_hour_ms: 0, hours: 1, lanes: [lane] },
      },
    }),
  );
  window.history.replaceState(null, "", "/issues?group=host");
  render(<App />);
  const [mark, word] = hostWords({ state: "attention" }, lane);
  expect([mark, word]).toEqual(["down", "Serious, app"]);
  const group = (
    await screen.findByRole("heading", { level: 2, name: "db-1" })
  ).closest("section") as HTMLElement;
  expect(await within(group).findByText(`${word} · 1 open`)).toHaveClass(
    "state",
    mark,
  );
  // The tile's dot says the same, in colour: red for a hard rule.
  expect(group.querySelector(".ig-head .tile")).toHaveClass("down");
  expect(group.querySelector(".ig-head .tile")).toHaveTextContent("D1");
  // One read of the lanes serves the words and the mini lane.
  expect(fetched.to("GET /api/sources/lanes")).toHaveLength(1);
  expect(fetched.to("GET /api/sources/lanes")[0]?.path).toBe(
    "/api/sources/lanes?hours=24",
  );
});

test("hosts without a network are headed by host alone", async () => {
  open(() => page([row()]), "/issues?group=host");
  await rowWords("Device not responding");
  expect(
    screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent),
  ).toEqual(["nas"]);
  expect(screen.queryByText("No network")).toBeNull();
});

// Answers each group's read with its own rows, and an ungrouped read with
// all of them, the counts by group being those rows'.
function byBucket(
  cards: Partial<Record<string, Body[]>>,
  extra: Body = {},
): (call: Call) => Reply {
  const buckets: Record<string, number> = {
    needs: 0,
    live: 0,
    wait: 0,
    stopped: 0,
    aside: 0,
  };
  for (const [name, rows] of Object.entries(cards)) {
    buckets[name] = rows?.length ?? 0;
  }
  return (call) => {
    const bucket = query(call).bucket;
    // Each row carries the group it is in, as the hub's rows do.
    const placed = Object.entries(cards).map(([name, rows]) =>
      (rows ?? []).map((r) => ({ bucket: name, ...r })),
    );
    const rows =
      bucket === undefined
        ? placed.flat()
        : (placed[Object.keys(cards).indexOf(bucket)] ?? []);
    const suggested = (cards.aside ?? []).filter(
      (r) => r.action === "ignore_pattern",
    ).length;
    return page(rows, {
      cursor: null,
      totals: {
        ...TOTALS,
        unread: 0,
        buckets,
        next_digest_ms: null,
        suggested_ignores: suggested,
      },
      ...extra,
    });
  };
}

test("the list is grouped by what to do unless another grouping is chosen", async () => {
  const fetched = open(
    byBucket({
      needs: [row({ id: 6, title: "Loop", hard_rule: true })],
      live: [
        row({ id: 9, title: "Quiet one", status: "open", severity: "digest" }),
      ],
      stopped: [
        row({ id: 5, title: "Old one", status: "open", severity: "digest" }),
      ],
    }),
    "/issues",
  );
  await rowWords("Quiet one");
  const group = screen.getByLabelText("Group by");
  expect(group).toHaveValue("todo");
  expect(window.location.search).toBe("");
  expect(optionsOf(group)).toEqual(["by what to do", "by host", "not at all"]);
  expect(
    screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent),
  ).toEqual(["Needs you", "Still happening", "Stopped"]);
  // Without a host heading, a row names its host beside its stream.
  expect(document.querySelector(".lrow-where")).toHaveTextContent("nasapp");

  fireEvent.change(group, { target: { value: "none" } });
  expect(window.location.search).toBe("?group=none");
  await rowWords("Quiet one");
  expect(screen.queryAllByRole("heading", { level: 2 })).toHaveLength(0);

  fireEvent.change(group, { target: { value: "host" } });
  expect(window.location.search).toBe("?group=host");
  expect(
    screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent),
  ).toEqual(["nas"]);
  // By host and ungrouped share one read; by what to do reads each group.
  const reads = fetched.to("GET /api/issues").map((c) => query(c).bucket);
  expect(reads).toEqual(["needs", "live", "wait", "stopped", undefined]);
});

test("a grouping in the address opens the list on it", async () => {
  open(() => page([row()]), "/issues?type=error&group=none");
  await rowWords("Device not responding");
  expect(screen.queryAllByRole("heading", { level: 2 })).toHaveLength(0);
  expect(screen.getByLabelText("Group by")).toHaveValue("none");
  // Ungrouped, the rows still sit in one card.
  expect(document.querySelectorAll(".surface.igroup")).toHaveLength(1);
});

test("an old address by state, or a grouping the page does not know, is by what to do", async () => {
  for (const path of ["/issues?group=state", "/issues?group=sideways"]) {
    open(byBucket({ live: [row({ status: "open" })] }), path);
    await rowWords("Device not responding");
    expect(screen.getByLabelText("Group by")).toHaveValue("todo");
    expect(
      screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent),
    ).toEqual(["Still happening"]);
    cleanup();
  }
});

test("test_a_fold_is_one_row_that_opens", async () => {
  const key = "4:repair:new";
  const members = [0, 1, 2, 3, 4].map((n) =>
    row({
      id: 30 - n,
      title: `Unit changed on sensor ${String(n)}`,
      source: { id: 4, name: "ha-frontdesk" },
      stream: null,
      kind: "observation",
      level: null,
      fold: key,
      last_seen_ms: Date.now() - (n + 2) * MIN,
    }),
  );
  open(
    () =>
      page(
        [
          row({
            id: 31,
            title: "Before the fold",
            source: { id: 4, name: "ha-frontdesk" },
          }),
          members[0] as Body,
          members[1] as Body,
          row({
            id: 100,
            title: "Between them",
            source: { id: 4, name: "ha-frontdesk" },
          }),
          ...members.slice(2),
        ],
        {
          folds: [
            {
              key,
              label: "12 repairs are open in Home Assistant",
              count: 12,
              hosts: 1,
            },
          ],
        },
      ),
    "/issues?group=host",
    streamsDashboard([
      source({ id: 4, name: "ha-frontdesk", kind: "home_assistant" }),
    ]),
  );
  const fold = await rowWords("12 repairs are open in Home Assistant");
  expect(fold).toHaveAttribute("aria-expanded", "false");
  // The hub's sentence counts it, so it has no chip.
  expect(fold.querySelector(".lrow-count")).toBeNull();
  // The fold takes its first member's place, and the members are not rows.
  expect(
    rows().map(
      (li) =>
        li.querySelector(":scope > .lrow-main .lrow-headline")?.textContent,
    ),
  ).toEqual([
    "Before the fold",
    "12 repairs are open in Home Assistant",
    "Between them",
  ]);
  expect(screen.queryByText("Unit changed on sensor 0")).toBeNull();

  fireEvent.click(fold);
  expect(fold).toHaveAttribute("aria-expanded", "true");
  const list = document.getElementById(
    fold.getAttribute("aria-controls") ?? "",
  ) as HTMLElement;
  // Its members are lines, each a link to its page, then a link to the rest.
  expect(
    [...list.querySelectorAll(".lfold-name")].map((a) =>
      a.getAttribute("href"),
    ),
  ).toEqual([
    "/issues/30",
    "/issues/29",
    "/issues/28",
    "/issues/27",
    "/issues/26",
  ]);
  expect(screen.getByText("Unit changed on sensor 0")).toBeVisible();
  const rest = screen.getByRole("link", {
    name: "and 7 more of the same kind",
  });
  expect(rest).toHaveAttribute(
    "href",
    "/issues?source=4&type=observation&group=none",
  );

  fireEvent.click(fold);
  expect(fold).toHaveAttribute("aria-expanded", "false");
  expect(list).not.toBeInTheDocument();
  expect(
    screen.queryByRole("link", { name: /more of the same kind/ }),
  ).toBeNull();
});

test("a fold with every member loaded has no line for the rest", async () => {
  const key = "4:repair:new";
  open(
    () =>
      page(
        [0, 1, 2].map((n) =>
          row({
            id: 30 - n,
            title: `Repair ${String(n)}`,
            stream: null,
            kind: "observation",
            level: null,
            fold: key,
          }),
        ),
        {
          folds: [
            {
              key,
              label: "3 repairs are open in Home Assistant",
              count: 3,
              hosts: 1,
            },
          ],
        },
      ),
    "/issues?group=host",
  );
  fireEvent.click(await rowWords("3 repairs are open"));
  expect(screen.getByRole("link", { name: "Repair 2" })).toBeVisible();
  expect(screen.queryByText(/more of the same kind/)).toBeNull();
});

test("test_one_member_left_is_an_ordinary_row", async () => {
  open(() =>
    page([
      row({
        id: 30,
        title: "Lobby unit changed",
        stream: null,
        kind: "observation",
        level: null,
        fold: "1:repair:new",
      }),
    ]),
  );
  await rowWords("Lobby unit changed");
  expect(rowOf("Lobby unit changed")).toHaveAttribute("data-issue", "30");
  expect(screen.queryByRole("button", { name: /repairs/ })).toBeNull();
  expect(document.querySelector("li[data-fold]")).toBeNull();
});

test("ungrouped, a fold's members are rows of their own, so its link to the rest lists them", async () => {
  const key = "4:repair:new";
  open(
    () =>
      page(
        [0, 1, 2].map((n) =>
          row({
            id: 30 - n,
            title: `Repair ${String(n)}`,
            source: { id: 4, name: "ha-frontdesk" },
            stream: null,
            kind: "observation",
            level: null,
            fold: key,
          }),
        ),
        {
          folds: [
            {
              key,
              label: "12 repairs are open in Home Assistant",
              count: 12,
              hosts: 1,
            },
          ],
        },
      ),
    "/issues?source=4&type=observation&group=none",
  );
  await rowWords("Repair 0");
  expect(rowOf("Repair 0")).toHaveAttribute("data-issue", "30");
  expect(await rowWords("Repair 2")).toBeVisible();
  expect(screen.queryByRole("button", { name: /repairs are open/ })).toBeNull();
  expect(screen.queryByText(/more of the same kind/)).toBeNull();
});

test("the count of rows shown stays below the last page in every grouping", async () => {
  open(() => page([row({ id: 2 }), row({ id: 1, title: "Second" })]));
  await rowWords("Second");
  const list = screen.getByRole("region", { name: "open issues" });
  expect(list.querySelector(".list-foot")).toHaveTextContent("2 issues shown.");
  expect(within(list).queryByRole("button", { name: "Show more" })).toBeNull();
  fireEvent.change(screen.getByLabelText("Group by"), {
    target: { value: "none" },
  });
  expect(list.querySelector(".list-foot")).toHaveTextContent("2 issues shown.");
});

test("without a host heading, a row names its host over its stream", async () => {
  open(
    byBucket({
      live: [
        row({
          id: 3,
          title: "Unit changed",
          source: { id: 4, name: "ha-frontdesk" },
          stream: null,
          kind: "observation",
          level: null,
        }),
      ],
    }),
    "/issues",
    streamsDashboard([
      source({ id: 4, name: "ha-frontdesk", kind: "home_assistant" }),
    ]),
  );
  await rowWords("Unit changed");
  await waitFor(() => {
    expect(
      rowOf("Unit changed").querySelector(".lrow-stream"),
    ).toHaveTextContent("The whole instance");
  });
  expect(rowOf("Unit changed").querySelector(".lrow-host")?.textContent).toBe(
    "ha-frontdesk",
  );
  fireEvent.change(screen.getByLabelText("Group by"), {
    target: { value: "host" },
  });
  // Under its heading the host is not named again.
  await rowWords("Unit changed");
  expect(rowOf("Unit changed").querySelector(".lrow-host")).toBeNull();
});

test("the filters read as one sentence of inline selects, each kept labelled", async () => {
  const fetched = open(() => page([row()]));
  await rowWords("Device not responding");
  const sentence = document.querySelector("p.sentence") as HTMLElement;
  const picks = within(sentence).getAllByRole("combobox");
  expect(
    picks.map((p) => (p as HTMLSelectElement).selectedOptions[0]?.textContent),
  ).toEqual(["open", "every host", "not at all"]);
  expect(picks.map((p) => p.getAttribute("aria-label") ?? "")).toEqual(
    picks.map(() => ""),
  );
  // Each keeps its label for a screen reader, and is styled as text.
  for (const [label, pick] of [
    ["Status", picks[0]],
    ["Host", picks[1]],
    ["Group by", picks[2]],
  ] as const) {
    expect(screen.getByLabelText(label)).toBe(pick);
    expect(pick).toHaveClass("pick");
  }
  expect(selectsOutOfSystem()).toEqual([]);
  expect(sentence.textContent.startsWith("Showing")).toBe(true);
  // Set as the board sets it, with no stop at its end.
  expect(sentence.textContent).not.toMatch(/\./);
  // Its words stay apart when read as text, each pick saying its choice.
  // A clone forgets a select's choice, so the choices are taken first.
  const chosen = [...sentence.querySelectorAll("select")].map(
    (s) => s.selectedOptions[0]?.textContent ?? "",
  );
  const read = sentence.cloneNode(true) as HTMLElement;
  for (const label of read.querySelectorAll(".sr")) label.remove();
  read.querySelectorAll("select").forEach((pick, i) => {
    pick.replaceWith(chosen[i] ?? "");
  });
  expect(read.textContent.replace(/\s+/g, " ").trim()).toBe(
    "Showing open issues on every host grouped not at all Add a filter",
  );
  expect(optionsOf(picks[0] as HTMLElement)).toEqual([
    "open",
    "resolved",
    "all",
  ]);
  // The type is a row of chips under the sentence, not behind More filters.
  chooseType("Warnings");
  expect(window.location.search).toBe("?type=warning&group=none");
  await waitFor(() => {
    expect(query(fetched.to("GET /api/issues").at(-1) as Call)).toEqual({
      status: "open",
      type: "warning",
      limit: "50",
    });
  });
});

// A phone's width, as the page reads it through matchMedia.
function onPhone() {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: query === "(max-width: 719px)",
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  }));
}

test("Filters shows and hides the sentence and the chips, and starts open when a filter is set", async () => {
  onPhone();
  // Ungrouped is a choice in the sentence, so a filter is set.
  open(() => page([row()]), "/issues?group=none");
  await rowWords("Device not responding");
  const filters = screen.getByRole("button", { name: "Filters" });
  expect(filters).toHaveAttribute("aria-expanded", "true");
  expect(document.querySelector("p.sentence")).not.toBeNull();
  expect(chipsGroup()).toBeInTheDocument();
  // Beside the search, out of the head.
  const search = screen.getByRole("searchbox", { name: "Search issues" });
  expect(filters.parentElement).toContainElement(search);
  expect(document.querySelector(".ihead")).not.toContainElement(search);

  fireEvent.click(filters);
  expect(filters).toHaveAttribute("aria-expanded", "false");
  expect(document.querySelector("p.sentence")).toBeNull();
  expect(screen.queryByRole("group", { name: "Type" })).toBeNull();

  fireEvent.click(filters);
  expect(filters).toHaveAttribute("aria-expanded", "true");
  expect(document.querySelector("p.sentence")).not.toBeNull();
});

test("on a phone the filters start hidden while none is set, and the search offers no key", async () => {
  onPhone();
  open(
    byBucket({
      live: [
        row({
          id: 9,
          title: "Quiet one",
          status: "open",
          severity: "digest",
          action: "mute_week",
        }),
      ],
    }),
    "/issues",
    streamsDashboard(),
  );
  await rowWords("Quiet one");
  expect(screen.getByRole("button", { name: "Filters" })).toHaveAttribute(
    "aria-expanded",
    "false",
  );
  expect(document.querySelector("p.sentence")).toBeNull();
  // No key is offered where there is no keyboard.
  expect(document.querySelector(".searchbox kbd")).toBeNull();
});

// A width that can change, as a window resized across 720 px does.
function resizable() {
  const listeners: (() => void)[] = [];
  const media = {
    matches: false,
    addEventListener: (_: string, fn: () => void) => {
      listeners.push(fn);
    },
    removeEventListener: (_: string, fn: () => void) => {
      listeners.splice(listeners.indexOf(fn), 1);
    },
  };
  vi.stubGlobal("matchMedia", () => media);
  return {
    listeners,
    set(phone: boolean) {
      media.matches = phone;
      for (const fn of [...listeners]) fn();
    },
  };
}

test("rows ticked on a wide window are let go when it narrows to a phone, and the list reads again", async () => {
  const width = resizable();
  const fetched = open(() => page([row(), row({ id: 43, title: "Fan" })]));
  await rowWords("Device not responding");
  fireEvent.click(
    screen.getByRole("checkbox", { name: "Select Device not responding" }),
  );
  expect(screen.getByRole("group", { name: "Selected issues" })).toBeVisible();
  width.set(true);
  await waitFor(() => {
    expect(screen.queryByRole("group", { name: "Selected issues" })).toBeNull();
  });
  // Nothing is held any more: a read of the hub's reads the rows again.
  const reads = fetched.to("GET /api/issues").length;
  window.dispatchEvent(new Event("focus"));
  await waitFor(() => {
    expect(fetched.to("GET /api/issues").length).toBeGreaterThan(reads);
  });
  width.set(false);
  await waitFor(() => {
    expect(
      screen.getByRole("checkbox", { name: "Select Device not responding" }),
    ).not.toBeChecked();
  });
});

test("ticks let go on a phone take their count's sentence with them", async () => {
  const width = resizable();
  open(() => page([row(), row({ id: 43, title: "Fan" })]));
  await rowWords("Device not responding");
  fireEvent.click(
    screen.getByRole("checkbox", { name: "Select Device not responding" }),
  );
  const result = screen.getByRole("status");
  await waitFor(() => {
    expect(result).toHaveTextContent("1 selected.");
  });
  width.set(true);
  await waitFor(() => {
    expect(screen.queryByRole("group", { name: "Selected issues" })).toBeNull();
  });
  expect(result.textContent).toBe("");
});

test("the list reads the width once, not once for each row", async () => {
  const width = resizable();
  open(() =>
    page([
      row(),
      row({ id: 43, title: "Fan" }),
      row({ id: 44, title: "Disk" }),
    ]),
  );
  await rowWords("Disk");
  expect(width.listeners).toHaveLength(1);
});

test("on a phone the search has no key, and the slash is left alone", async () => {
  onPhone();
  open(() => page([row()]));
  await rowWords("Device not responding");
  const search = screen.getByRole("searchbox", { name: "Search issues" });
  expect(search).not.toHaveAttribute("aria-keyshortcuts");
  fireEvent.keyDown(document.body, { key: "/" });
  expect(document.activeElement).not.toBe(search);
});

test("on a phone, after resolving a whole group the focus goes to a row's words", async () => {
  onPhone();
  open(stoppedPages([stoppedRows([1, 2])], 2), "/issues", streamsDashboard(), {
    "POST /api/issues/1/resolve": { body: row({ id: 1, status: "resolved" }) },
    "POST /api/issues/2/resolve": { body: row({ id: 2, status: "resolved" }) },
  });
  await rowWords("Stopped 1");
  press("Resolve all 2");
  const box = (
    await screen.findByRole("heading", { name: "Resolve 2 stopped issues?" })
  ).closest(".confirm") as HTMLElement;
  fireEvent.click(within(box).getByRole("button", { name: "Resolve them" }));
  await screen.findByText("Resolved 2.", { selector: ".result" });
  await waitFor(() => {
    expect(document.activeElement).toHaveClass("lrow-words");
  });
});

test("above 720 px there is no Filters button and the sentence always shows", async () => {
  open(() => page([row()]));
  await rowWords("Device not responding");
  expect(screen.queryByRole("button", { name: "Filters" })).toBeNull();
  expect(document.querySelector("p.sentence")).not.toBeNull();
});

test("a host's card has a mini lane of its last day, and a host with no lane has none", async () => {
  const events = Array.from({ length: 24 }, (_, i) => (i < 4 ? null : i % 5));
  const marks = events.map((_, i) =>
    i === 23 ? "now" : i === 10 ? "down" : null,
  );
  stubApi(
    signedInRoutes({
      "GET /api/dashboard": streamsDashboard([
        source({ id: 1, name: "db-1" }),
        source({ id: 2, name: "web-1" }),
      ]),
      "GET /api/issues": page([
        row({ id: 2, source: { id: 1, name: "db-1" } }),
        row({ id: 1, title: "Other", source: { id: 2, name: "web-1" } }),
      ]),
      "GET /api/sources/lanes": {
        body: {
          first_hour_ms: 0,
          hours: 24,
          lanes: [{ source_id: 1, events, marks, need: null, can_wait: 0 }],
        },
      },
    }),
  );
  window.history.replaceState(null, "", "/issues?group=host");
  render(<App />);
  const db = (
    await screen.findByRole("heading", { level: 2, name: "db-1" })
  ).closest("section") as HTMLElement;
  const mini = await waitFor(() => {
    const found = db.querySelector(".cells.mini");
    expect(found).not.toBeNull();
    return found as HTMLElement;
  });
  // Decorative: the host's words say the same.
  expect(mini).toHaveAttribute("aria-hidden", "true");
  const cells = Array.from(mini.children);
  expect(cells).toHaveLength(24);
  expect(cells[0]).toHaveClass("none");
  expect(cells[10]).toHaveClass("down");
  expect(cells[23]).toHaveClass("now");
  expect(cells[5]?.className).toMatch(/^s[0-3]$/);
  const web = screen
    .getByRole("heading", { level: 2, name: "web-1" })
    .closest("section") as HTMLElement;
  expect(web.querySelector(".mini")).toBeNull();
});

test("the search field shows its shortcut and the slash focuses it", async () => {
  open(() => page([row()]));
  await rowWords("Device not responding");
  const search = screen.getByLabelText("Search issues");
  expect(search).toHaveAttribute("aria-keyshortcuts", "/");
  const hint = document.querySelector(".searchbox kbd") as HTMLElement;
  expect(hint).toHaveTextContent("/");
  expect(hint).toHaveAttribute("aria-hidden", "true");

  // preventDefault only where the key acts, so that the slash types elsewhere.
  expect(fireEvent.keyDown(document.body, { key: "/" })).toBe(false);
  expect(search).toHaveFocus();
});

test("the slash is left alone in a field, with a modifier, or while the owner edits text", async () => {
  open(() => page([row()]));
  await rowWords("Device not responding");
  const search = screen.getByLabelText("Search issues");
  const select = screen.getByLabelText("Status");

  select.focus();
  expect(fireEvent.keyDown(select, { key: "/" })).toBe(true);
  expect(select).toHaveFocus();

  search.focus();
  expect(fireEvent.keyDown(search, { key: "/" })).toBe(true);

  const area = document.createElement("textarea");
  document.body.append(area);
  expect(fireEvent.keyDown(area, { key: "/" })).toBe(true);
  const editable = document.createElement("div");
  editable.setAttribute("contenteditable", "true");
  document.body.append(editable);
  expect(fireEvent.keyDown(editable, { key: "/" })).toBe(true);
  const inside = document.createElement("span");
  editable.append(inside);
  expect(fireEvent.keyDown(inside, { key: "/" })).toBe(true);
  area.remove();
  editable.remove();

  (document.activeElement as HTMLElement).blur();
  for (const modifier of ["ctrlKey", "metaKey", "altKey"]) {
    expect(
      fireEvent.keyDown(document.body, { key: "/", [modifier]: true }),
    ).toBe(true);
  }
  expect(search).not.toHaveFocus();
  expect(fireEvent.keyDown(document.body, { key: "a" })).toBe(true);
});

test("the shortcuts are taken off when the list is left", async () => {
  stubApi(signedInRoutes({ "GET /api/issues": page([row()]) }));
  window.history.replaceState(null, "", "/issues?group=none");
  const added = vi.spyOn(document, "addEventListener");
  const removed = vi.spyOn(document, "removeEventListener");
  const { unmount } = render(<App />);
  await rowWords("Device not responding");
  const handlers = added.mock.calls
    .filter(([type]) => type === "keydown")
    .map(([, handler]) => handler);
  // The search's slash and the list's keys.
  expect(handlers).toHaveLength(2);
  unmount();
  // Effects are cleaned up after the paint.
  await waitFor(() => {
    for (const handler of handlers) {
      expect(removed).toHaveBeenCalledWith("keydown", handler);
    }
  });
  added.mockRestore();
  removed.mockRestore();
});

test("the list's own rules are held to its rows and a touch screen", () => {
  const plain = css.replace(/\/\*[\s\S]*?\*\//g, "");
  // Rules for the list's rows reach no other screen's rows.
  expect(plain).not.toMatch(/(^|[},]\s*)\.tr \.where span:first-child/m);
  expect(plain).toMatch(/\.lrow-main/);
  const coarse = [...plain.matchAll(/@media \(pointer: coarse\) \{/g)].map(
    (m) => plain.slice(m.index, plain.indexOf("\n}", m.index)),
  );
  // The inline selects and the quiet button are 44 px targets on a touch screen.
  expect(
    coarse.some((block) =>
      /[,\s]\.add-filter\s*\{[^}]*min-height: 44px;/.test(block),
    ),
  ).toBe(true);
  expect(
    coarse.some((block) => /\.pick\s*\{[^}]*min-height: 44px;/.test(block)),
  ).toBe(true);
  // The band's Review them and the type chips are 44 px targets too.
  expect(
    coarse.some((block) =>
      /\.suggest-band \.btn\s*\{[^}]*min-height: 44px;/.test(block),
    ),
  ).toBe(true);
  expect(
    coarse.some((block) =>
      /\.type-chips \.chip\s*\{[^}]*min-height: 44px;/.test(block),
    ),
  ).toBe(true);
  // The chip's own 30 px rule has the same specificity, so the touch rule has
  // to come after every rule that sets the chip's height.
  const touchChip = Math.max(
    ...[
      ...plain.matchAll(/\n\s+\.type-chips \.chip\s*\{[^}]*min-height: 44px;/g),
    ].map((m) => m.index),
  );
  const baseChips = [
    ...plain.matchAll(/\n\.type-chips \.chip\s*\{[^}]*min-height/g),
  ];
  expect(baseChips.length).toBeGreaterThan(0);
  for (const base of baseChips) {
    expect(touchChip).toBeGreaterThan(base.index);
  }
  // Each inline select keeps a ring when it has focus, and the mini lane's
  // colours survive a forced palette.
  expect(plain).toMatch(/\.pick:focus-visible\s*\{[^}]*outline: 2px solid/);
  expect(plain).toMatch(/\.cells\.mini i\s*\{[^}]*forced-color-adjust: none;/);
});

test("on a touch phone a fold member's wrapped name keeps its own lines in a 44 px target", () => {
  const plain = css.replace(/\/\*[\s\S]*?\*\//g, "");
  const blocks = (query: string) =>
    [...plain.matchAll(new RegExp(`@media ${query} \\{`, "g"))].map((m) =>
      plain.slice(m.index, plain.indexOf("\n}", m.index)),
    );
  const name =
    /\.lfold-members \.lfold-name,\s*\.lfold-members\.hosts \.lfold-name\s*\{[^}]*\}/;
  const phone = blocks("\\(max-width: 719px\\)")
    .map((block) => name.exec(block)?.[0])
    .find((rule) => rule !== undefined);
  // The touch screen's 44 px line height would give each wrapped line 44 px.
  expect(phone).toContain("line-height: inherit;");
  const touchPhone = blocks(
    "\\(max-width: 719px\\) and \\(pointer: coarse\\)",
  ).join("\n");
  expect(touchPhone).toMatch(
    /\.lfold-members \.lfold-name\s*\{[^}]*display: flex;[^}]*align-items: center;/,
  );
});

test("a type in the address is pressed among the chips and shows no more picks", async () => {
  open(() => page([]), "/issues?type=warning");
  await screen.findByText("No open issues match these filters.");
  expect(
    within(chipsGroup()).getByRole("button", {
      name: /^Warnings/,
    }),
  ).toHaveAttribute("aria-pressed", "true");
  expect(screen.queryByLabelText("Stream")).toBeNull();
  expect(
    screen.getByRole("button", { name: "Add a filter" }),
  ).toBeInTheDocument();
});

test("a long headline is cut with an ellipsis, and a heading wraps", () => {
  const block = (selector: string, at = 0) => {
    const start = css.indexOf(`${selector} {`, at);
    return start < 0 ? "" : css.slice(start, css.indexOf("}", start));
  };
  // A row's headline, summary, host and stream each keep to one line and
  // end in an ellipsis rather than widen the page.
  for (const part of ["headline", "summary", "host", "stream"]) {
    const rule = block(`\n.lrow-${part}`);
    expect(rule, part).toContain("overflow: hidden;");
    expect(rule, part).toContain("text-overflow: ellipsis;");
    expect(rule, part).toContain("white-space: nowrap;");
  }
  expect(block("\n.lrow-words")).toContain("min-width: 0;");
  // A host heading and a network heading break inside a long word.
  expect(block("\n.ig-name h2,\n.ig-name h3")).toContain(
    "overflow-wrap: anywhere;",
  );
  expect(block("\n.ig-name h2,\n.ig-name h3")).toContain("min-width: 0;");
  expect(block("\n.net h2,\n.net h3")).toContain("overflow-wrap: anywhere;");
  // A select as wide as its longest host name stays inside the sentence.
  expect(block("\n.pick")).toContain("max-width: 100%;");
});

test("filters in the address open the list on them, and an empty list says so per filter", async () => {
  const fetched = open(() => page([]), "/issues?status=resolved");
  expect(await screen.findByText("No resolved issues.")).toBeInTheDocument();
  expect(screen.getByLabelText("Status")).toHaveValue("resolved");
  expect(query(fetched.to("GET /api/issues")[0] as Call)).toMatchObject({
    status: "resolved",
  });

  fireEvent.change(screen.getByLabelText("Status"), {
    target: { value: "open" },
  });
  expect(await screen.findByText("No open issues.")).toBeInTheDocument();

  chooseType("Errors");
  expect(
    await screen.findByText("No open issues match these filters."),
  ).toBeInTheDocument();
  fireEvent.click(screen.getByRole("link", { name: "Clear the filters" }));
  expect(await screen.findByText("No open issues.")).toBeInTheDocument();
  expect(window.location.search).toBe("");
});

test("clearing the filters keeps the grouping", async () => {
  open(() => page([]), "/issues?type=error&group=host");
  fireEvent.click(
    await screen.findByRole("link", { name: "Clear the filters" }),
  );
  expect(await screen.findByText("No open issues.")).toBeInTheDocument();
  expect(window.location.search).toBe("?group=host");
});

test("a row shows its state in words, its summary, and hostile text as text", async () => {
  const hostile = '<script>alert("x")</script><b>bold</b>';
  open(() =>
    page([
      row({
        title: hostile,
        hard_rule: true,
        muted: true,
        status: "worse",
        summary: "<img src=x> The disk is nearly full.",
      }),
      row({ id: 7, stream: null, kind: "observation", level: null }),
    ]),
  );
  await rowWords("script");
  const line = rowOf("script");
  expect(document.querySelector("script")).toBeNull();
  expect(document.querySelector("img")).toBeNull();
  expect(line.querySelector(".lrow-headline")).toHaveTextContent(hostile);
  expect(line.querySelector(".lrow-summary")).toHaveTextContent(
    "<img src=x> The disk is nearly full.",
  );
  // A hard rule is serious whatever its status says.
  expect(line.querySelector(".lrow-state")).toHaveTextContent("Serious");
  expect(within(line).getByText("Muted")).toHaveClass("fact");
  expect(line.querySelector(".lrow-type")).toHaveTextContent("Error");
  expect(line.querySelector(".lrow-aside")).toHaveTextContent("5 seen");
  expect(line.querySelector(".lrow-rate")).toHaveTextContent("1 in 24 h");
  await rowWords("Device not responding");
  const other = rowOf("Device not responding");
  expect(other.querySelector(".lrow-type")).toHaveTextContent("Observation");
  expect(other.querySelector(".lrow-where")).toHaveTextContent(
    "The whole host",
  );
});

test("a list the hub refuses says why and can be read again", async () => {
  const fetched = open(() => ({
    status: 422,
    body: { detail: "status must be open, resolved or all." },
  }));
  expect(
    await screen.findByText("status must be open, resolved or all."),
  ).toBeInTheDocument();
  press("Try again");
  expect(fetched.to("GET /api/issues")).toHaveLength(2);
});

test("a page asked for under old filters never lands under new ones", async () => {
  const fetched = open((call) => {
    const q = query(call);
    if (q.before_id === "40") return { hang: true };
    if (q.type === "error") {
      return page([row({ id: 5, title: "Log only" })]);
    }
    return page([row({ id: 40, title: "Disk almost full" })], { next: 40 });
  });
  await rowWords("Disk almost full");
  press("Show more");
  chooseType("Errors");
  expect(await rowWords("Log only")).toBeVisible();
  expect(fetched.calls.some((c) => c.path.includes("before_id=40"))).toBe(true);
  // The page asked for under the old filters is given up.
  const init = vi
    .mocked(fetch)
    .mock.calls.find(([path]) =>
      (path as string).includes("before_id=40"),
    )?.[1];
  expect(init?.signal?.aborted).toBe(true);
  expect(screen.queryByRole("link", { name: /Disk almost full/ })).toBeNull();
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
});

test("each row's state is a mark and a word, with its facts beside it", async () => {
  open(() =>
    page([
      row({ status: "open", severity: "digest" }),
      row({ id: 43, title: "Restart loop", hard_rule: true, muted: true }),
      row({ id: 44, title: "Disk almost full", status: "worse" }),
    ]),
  );
  const digest = await rowWords("Device not responding");
  const loop = await rowWords("Restart loop");
  const worse = await rowWords("Disk almost full");
  // The severity leads the meta line, and is not said again as a tag.
  expect(within(digest).getByText("Digest")).toHaveClass("lrow-state", "quiet");
  expect(within(loop).getByText("Serious")).toHaveClass("lrow-state", "down");
  expect(within(loop).getByText("Muted")).toHaveClass("fact");
  expect(within(worse).getByText("Worse")).toHaveClass("lrow-state", "worse");
});

test("filters the list by severity and shows each row's word", async () => {
  const fetched = open(() =>
    page([
      row({ status: "open", severity: "digest" }),
      row({
        id: 43,
        title: "Disk almost full",
        status: "open",
        severity: "alert",
      }),
      row({ id: 44, title: "Not assessed", severity: null }),
    ]),
  );
  const first = await rowWords("Device not responding");
  fireEvent.click(screen.getByRole("button", { name: "Add a filter" }));
  const severity = screen.getByLabelText("Severity");
  expect(
    within(severity)
      .getAllByRole("option")
      .map((o) => o.textContent),
  ).toEqual([
    "any severity",
    "alert severity",
    "digest severity",
    "noise severity",
  ]);
  expect(within(first).getByText("Digest")).toHaveClass("lrow-state");
  expect(
    within(await rowWords("Disk almost full")).getByText("Alert"),
  ).toHaveClass("lrow-state");
  expect(
    within(await rowWords("Not assessed")).queryByText(
      /^(Alert|Digest|Ignore)$/,
    ),
  ).toBeNull();

  fireEvent.change(severity, { target: { value: "digest" } });
  expect(window.location.search).toBe("?severity=digest&group=none");
  await waitFor(() => {
    const calls = fetched.to("GET /api/issues");
    expect(query(calls[calls.length - 1] as Call)).toEqual({
      status: "open",
      severity: "digest",
      limit: "50",
    });
  });
});

test("a severity in the address the hub would refuse is no filter", async () => {
  const fetched = open(() => page([]), "/issues?severity=loud");
  await screen.findByText("No open issues.");
  expect(
    query(fetched.to("GET /api/issues")[0] as Call).severity,
  ).toBeUndefined();
  expect(screen.queryByLabelText("Severity")).toBeNull();
});

test("the stream and the text filter are kept in the address and sent to the hub", async () => {
  const fetched = open(() => page([row()]));
  await rowWords("Device not responding");
  fireEvent.click(screen.getByRole("button", { name: "Add a filter" }));
  await screen.findByRole("option", { name: "db" });

  fireEvent.change(screen.getByLabelText("Stream"), {
    target: { value: "12" },
  });
  fireEvent.input(screen.getByLabelText("Search issues"), {
    target: { value: "timed out" },
  });
  await waitFor(() => {
    expect(window.location.search).toBe("?stream=12&q=timed+out&group=none");
  });
  await waitFor(() => {
    const last = fetched.to("GET /api/issues").at(-1) as Call;
    expect(query(last)).toEqual({
      status: "open",
      stream_id: "12",
      q: "timed out",
      limit: "50",
    });
  });
});

test("a stream and a search in the address open the list on them, and are cleared with the rest", async () => {
  const fetched = open(() => page([]), "/issues?stream=11&q=refused");
  expect(
    await screen.findByText("No open issues match these filters."),
  ).toBeInTheDocument();
  expect(screen.getByLabelText("Search issues")).toHaveValue("refused");
  await screen.findByRole("option", { name: "app" });
  expect(screen.getByLabelText("Stream")).toHaveValue("11");
  expect(document.querySelector(".add-filter")).toBeNull();
  expect(query(fetched.to("GET /api/issues")[0] as Call)).toMatchObject({
    stream_id: "11",
    q: "refused",
  });
  fireEvent.click(screen.getByRole("link", { name: "Clear the filters" }));
  expect(await screen.findByText("No open issues.")).toBeInTheDocument();
  expect(window.location.search).toBe("");
});

test("a stream or a search the hub would refuse is no filter", async () => {
  const fetched = open(
    () => page([]),
    `/issues?stream=abc&q=${"x".repeat(101)}&group=none`,
  );
  expect(await screen.findByText("No open issues.")).toBeInTheDocument();
  expect(query(fetched.to("GET /api/issues")[0] as Call)).toEqual({
    status: "open",
    limit: "50",
  });
});

const LEARNING_LINE =
  "Issues from hosts that are still learning are listed here but not yet assessed or alerted on, so the Overview shows fewer.";

test("while a source learns, the Issues page says why it holds more than the Overview", async () => {
  open(
    () => page([]),
    "/issues?group=none",
    streamsDashboard([
      source({ learning_until_ms: Date.now() + 24 * 3_600_000 }),
    ]),
  );
  const line = await screen.findByText(
    /^Issues from hosts that are still learning/,
  );
  expect(line).toHaveTextContent(LEARNING_LINE);
  expect(
    within(line).getByRole("link", { name: "What learning does" }),
  ).toHaveAttribute("href", "/learning");
});

test("no learning line once every source has finished", async () => {
  open(
    () => page([row()]),
    "/issues?group=none",
    streamsDashboard([source({})]),
  );
  await rowWords("Device not responding");
  expect(screen.queryByText(/still learning/)).toBeNull();
});

// --- acting from the list ---------------------------------------------------

test("resolving from a row asks the hub, reads the list again and says so", async () => {
  let reads = 0;
  const fetched = open(
    () => {
      reads += 1;
      return page(
        reads === 1
          ? [row({ id: 9, title: "Disk is slow", action: "resolve" })]
          : [],
      );
    },
    "/issues?group=none",
    streamsDashboard(),
    {
      "POST /api/issues/9/resolve": {
        body: row({ id: 9, title: "Disk is slow", status: "resolved" }),
      },
    },
  );
  await rowWords("Disk is slow");
  fireEvent.click(
    within(rowOf("Disk is slow")).getByRole("button", { name: "Resolve" }),
  );
  await waitFor(() => {
    expect(fetched.to("GET /api/issues")).toHaveLength(2);
  });
  expect(fetched.to("POST /api/issues/9/resolve")).toHaveLength(1);
  const gets = fetched.to("GET /api/issues");
  expect(query(gets[1] as Call).limit).toBe("50");
  await waitFor(() => {
    expect(screen.getByRole("status")).toHaveTextContent("Resolved 1.");
  });
  // Held in place until a later read, so the next row stays where it was.
  expect(doneOf(rowOf("Disk is slow"))).toHaveTextContent("Resolved");
  expect(screen.queryByText("No open issues.")).toBeNull();
});

test("a suggested mute from a row sends the time it names", async () => {
  const fetched = open(
    () => page([row({ id: 9, title: "Disk is slow", action: "mute_day" })]),
    "/issues?group=none",
    streamsDashboard(),
    {
      "POST /api/issues/9/mute": {
        body: row({ id: 9, title: "Disk is slow", muted: true }),
      },
    },
  );
  await rowWords("Disk is slow");
  const line = rowOf("Disk is slow");
  fireEvent.click(within(line).getByRole("button", { name: "Mute for a day" }));
  await waitFor(() => {
    expect(screen.getByRole("status")).toHaveTextContent("Muted 1 for a day.");
  });
  expect(fetched.to("POST /api/issues/9/mute")[0]?.body).toEqual({
    for_minutes: 1440,
  });
});

test("ignoring from a row asks first and sends nothing until confirmed", async () => {
  const fetched = open(
    () =>
      page([row({ id: 9, title: "Disk is slow", action: "ignore_pattern" })]),
    "/issues?group=none",
    streamsDashboard(),
    {
      "POST /api/issues/9/ignore": {
        body: row({ id: 9, title: "Disk is slow", status: "resolved" }),
      },
    },
  );
  await rowWords("Disk is slow");
  const line = rowOf("Disk is slow");
  fireEvent.click(
    within(line).getByRole("button", { name: "Ignore this pattern…" }),
  );
  const confirm = within(line).getByRole("group", {
    name: "Ignore this pattern?",
  });
  expect(confirm).toHaveTextContent(/on app and resolves this issue/);
  expect(fetched.to("POST /api/issues/9/ignore")).toHaveLength(0);
  fireEvent.click(
    within(confirm).getByRole("button", { name: "Ignore the pattern" }),
  );
  await waitFor(() => {
    expect(screen.getByRole("status")).toHaveTextContent("Ignored 1 pattern.");
  });
  expect(fetched.to("POST /api/issues/9/ignore")).toHaveLength(1);
});

test("ticked rows are acted on together from the bar, in the order shown", async () => {
  let reads = 0;
  const fetched = open(
    () => {
      reads += 1;
      return page(
        reads === 1
          ? [
              row({ id: 9, title: "Disk is slow" }),
              row({ id: 8, title: "Fan is loud" }),
              row({ id: 7, title: "Left alone" }),
            ]
          : [row({ id: 7, title: "Left alone" })],
      );
    },
    "/issues?group=none",
    streamsDashboard(),
    {
      "POST /api/issues/9/resolve": {
        body: row({ id: 9, status: "resolved" }),
      },
      "POST /api/issues/8/resolve": {
        body: row({ id: 8, status: "resolved" }),
      },
    },
  );
  await rowWords("Disk is slow");
  expect(screen.queryByRole("group", { name: "Selected issues" })).toBeNull();
  fireEvent.click(
    screen.getByRole("checkbox", { name: "Select Disk is slow" }),
  );
  fireEvent.click(screen.getByRole("checkbox", { name: "Select Fan is loud" }));
  const bar = screen.getByRole("group", { name: "Selected issues" });
  expect(bar).toHaveTextContent("2 selected");
  for (const name of ["Resolve", "Mute…", "Ignore patterns…", "Clear"]) {
    expect(within(bar).getByRole("button", { name })).toBeInTheDocument();
  }
  fireEvent.click(within(bar).getByRole("button", { name: "Resolve" }));
  await waitFor(() => {
    expect(screen.getByRole("status")).toHaveTextContent("Resolved 2.");
  });
  expect(posted(fetched).map((c) => c.path)).toEqual([
    "/api/issues/9/resolve",
    "/api/issues/8/resolve",
  ]);
  expect(screen.queryByRole("group", { name: "Selected issues" })).toBeNull();
});

test("ignoring ticked rows asks for the patterns it fits, skips the rest and names a failure", async () => {
  const fetched = open(
    () =>
      page([
        row({ id: 9, title: "Disk is slow" }),
        row({ id: 8, title: "Fan is loud" }),
        row({
          id: 7,
          title: "Lobby sensor",
          kind: "observation",
          stream: null,
        }),
      ]),
    "/issues?group=none",
    streamsDashboard(),
    {
      "POST /api/issues/9/ignore": { body: row({ id: 9, status: "resolved" }) },
      "POST /api/issues/8/ignore": {
        status: 409,
        body: { detail: "This issue has no log pattern to ignore." },
      },
    },
  );
  await rowWords("Disk is slow");
  for (const title of ["Disk is slow", "Fan is loud", "Lobby sensor"]) {
    fireEvent.click(screen.getByRole("checkbox", { name: `Select ${title}` }));
  }
  const bar = screen.getByRole("group", { name: "Selected issues" });
  fireEvent.click(
    within(bar).getByRole("button", { name: "Ignore patterns…" }),
  );
  const confirm = within(bar).getByRole("group", {
    name: "Ignore 2 patterns?",
  });
  expect(confirm).toHaveTextContent(/1 ticked issue is not a log pattern/);
  expect(posted(fetched)).toHaveLength(0);
  fireEvent.click(
    within(confirm).getByRole("button", { name: "Ignore the patterns" }),
  );
  await waitFor(() => {
    expect(screen.getByRole("status")).toHaveTextContent(
      "1 failed: This issue has no log pattern to ignore. Ignored 1 pattern. 1 skipped.",
    );
  });
  expect(posted(fetched).map((c) => c.path)).toEqual([
    "/api/issues/9/ignore",
    "/api/issues/8/ignore",
  ]);
});

test("a change of filter or Clear empties the selection", async () => {
  open(() => page([row({ id: 9, title: "Disk is slow" })]));
  await rowWords("Disk is slow");
  fireEvent.click(
    screen.getByRole("checkbox", { name: "Select Disk is slow" }),
  );
  const bar = screen.getByRole("group", { name: "Selected issues" });
  fireEvent.click(within(bar).getByRole("button", { name: "Clear" }));
  expect(screen.queryByRole("group", { name: "Selected issues" })).toBeNull();

  fireEvent.click(
    screen.getByRole("checkbox", { name: "Select Disk is slow" }),
  );
  chooseType("Errors");
  await rowWords("Disk is slow");
  expect(
    screen.getByRole("checkbox", { name: "Select Disk is slow" }),
  ).not.toBeChecked();
  expect(screen.queryByRole("group", { name: "Selected issues" })).toBeNull();
});

test("opening another row closes the first", async () => {
  open(
    () =>
      page([
        row({ id: 9, title: "Disk is slow" }),
        row({ id: 8, title: "Fan is loud" }),
      ]),
    "/issues?group=none",
    streamsDashboard(),
    {
      "GET /api/issues/9": detailOf({ id: 9, title: "Disk is slow" }),
      "GET /api/issues/8": detailOf({ id: 8, title: "Fan is loud" }),
    },
  );
  fireEvent.click(await rowWords("Disk is slow"));
  await waitFor(() => {
    expect(rowOf("Disk is slow").querySelector(".lopen")).not.toBeNull();
  });
  fireEvent.click(await rowWords("Fan is loud"));
  await waitFor(() => {
    expect(rowOf("Fan is loud").querySelector(".lopen")).not.toBeNull();
  });
  expect(rowOf("Disk is slow").querySelector(".lopen")).toBeNull();
  expect(await rowWords("Disk is slow")).toHaveAttribute(
    "aria-expanded",
    "false",
  );
  expect(document.querySelectorAll(".lopen")).toHaveLength(1);
});

test("the open row is kept in the history entry and restored on the way back", async () => {
  const fetched = open(
    () => page([row({ id: 9, title: "Disk is slow" })]),
    "/issues?group=none",
    streamsDashboard(),
    { "GET /api/issues/9": detailOf({ id: 9, title: "Disk is slow" }) },
  );
  fireEvent.click(await rowWords("Disk is slow"));
  expect(window.history.state).toEqual({ open: 9 });
  fireEvent.click(await rowWords("Disk is slow"));
  expect(window.history.state).toEqual({});
  fireEvent.click(await rowWords("Disk is slow"));
  cleanup();

  // Back from the issue's page, the list comes up with the row open again.
  render(<App />);
  expect(await rowWords("Disk is slow")).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  await waitFor(() => {
    expect(rowOf("Disk is slow").querySelector(".lopen")).not.toBeNull();
  });
  expect(fetched.to("GET /api/issues/9").length).toBeGreaterThanOrEqual(2);
});

test("a filter chosen keeps the open row and the open folds in the history entry", async () => {
  let errorsOnly = false;
  open(
    (call) => {
      errorsOnly = query(call).type === "error";
      return page([
        row({ id: 9, title: "Disk is slow" }),
        ...(errorsOnly ? [] : [row({ id: 8, title: "Fan is loud" })]),
      ]);
    },
    "/issues?group=none",
    streamsDashboard(),
    {
      "GET /api/issues/9": detailOf({ id: 9, title: "Disk is slow" }),
      "GET /api/issues/8": detailOf({ id: 8, title: "Fan is loud" }),
    },
  );
  fireEvent.click(await rowWords("Disk is slow"));
  window.history.replaceState(
    { ...(window.history.state as object), folds: ["topic:disk"] },
    "",
  );
  chooseType("Errors");
  await waitFor(() => {
    expect(window.location.search).toContain("type=error");
  });
  expect(window.history.state).toEqual({ open: 9, folds: ["topic:disk"] });

  // A row that leaves the list with the next read is no longer the open one.
  fireEvent.click(await rowWords("Disk is slow"));
  chooseType("All");
  fireEvent.click(await rowWords("Fan is loud"));
  expect(window.history.state).toMatchObject({ open: 8 });
  chooseType("Errors");
  await waitFor(() => {
    expect(document.querySelectorAll(".lrow")).toHaveLength(1);
  });
  await waitFor(() => {
    expect(window.history.state).not.toHaveProperty("open");
  });
});

test("opening an issue keeps the list's place for the way back", async () => {
  open(
    () => page([row({ id: 9, title: "Disk is slow" })]),
    "/issues?type=error&group=none",
    streamsDashboard(),
    { "GET /api/issues/9": detailOf({ id: 9, title: "Disk is slow" }) },
  );
  await rowWords("Disk is slow");
  Object.defineProperty(window, "scrollY", { value: 640, configurable: true });
  const replace = vi.spyOn(window.history, "replaceState");
  await openIssue("Disk is slow");
  expect(replace).toHaveBeenCalledWith(
    expect.objectContaining({ scroll: 640, rows: 1 }),
    "",
  );
  expect(window.location.pathname).toBe("/issues/9");
  expect(window.history.state).toEqual({
    from: "/issues?type=error&group=none",
  });
  replace.mockRestore();
  Object.defineProperty(window, "scrollY", { value: 0, configurable: true });
});

test("coming back, the list reads as many rows as were shown and returns to its place", async () => {
  const scroll = vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/dashboard": streamsDashboard(),
      "GET /api/issues": () => page([row({ id: 9, title: "Disk is slow" })]),
    }),
  );
  window.history.replaceState(
    { scroll: 900, rows: 120 },
    "",
    "/issues?group=none",
  );
  render(<App />);
  await rowWords("Disk is slow");
  expect(query(fetched.to("GET /api/issues")[0] as Call).limit).toBe("120");
  await waitFor(() => {
    expect(scroll).toHaveBeenCalledWith(0, 900);
  });
  scroll.mockRestore();
});

test("the rows read on the way back never pass the hub's limit", async () => {
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/dashboard": streamsDashboard(),
      "GET /api/issues": () => page([row()]),
    }),
  );
  window.history.replaceState(
    { scroll: 0, rows: 5000 },
    "",
    "/issues?group=none",
  );
  render(<App />);
  await rowWords("Device not responding");
  expect(query(fetched.to("GET /api/issues")[0] as Call).limit).toBe("200");
});

// --- after review -------------------------------------------------------------

test("a filter changed while an action runs is the one the list ends on", async () => {
  const fetched = open(
    (call) =>
      page(
        query(call).type === "error"
          ? [row({ id: 5, title: "Only logs" })]
          : [row({ id: 9, title: "Disk is slow", action: "resolve" })],
      ),
    "/issues?group=none",
    streamsDashboard(),
    {
      "POST /api/issues/9/resolve": () => {
        // The owner changes the filter while the hub is still answering.
        chooseType("Errors");
        return { body: row({ id: 9, status: "resolved" }) };
      },
    },
  );
  await rowWords("Disk is slow");
  fireEvent.click(
    within(rowOf("Disk is slow")).getByRole("button", { name: "Resolve" }),
  );
  await waitFor(() => {
    expect(screen.getByRole("status")).toHaveTextContent("Resolved 1.");
  });
  expect(await rowWords("Only logs")).toBeInTheDocument();
  expect(screen.queryByRole("link", { name: /Disk is slow/ })).toBeNull();
  expect(window.location.search).toBe("?type=error&group=none");
  const after = fetched.calls.slice(fetched.calls.findIndex(isAction));
  expect(
    after
      .filter((c) => c.path.startsWith("/api/issues?"))
      .map((c) => query(c).type),
  ).toEqual(["error"]);
});

test("an issue that failed in a bulk action stays ticked and says why on its row", async () => {
  open(
    () =>
      page([
        row({ id: 9, title: "Disk is slow" }),
        row({ id: 8, title: "Fan is loud" }),
      ]),
    "/issues?group=none",
    streamsDashboard(),
    {
      "POST /api/issues/9/resolve": {
        status: 409,
        body: { detail: "The issue changed meanwhile." },
      },
      "POST /api/issues/8/resolve": {
        body: row({ id: 8, status: "resolved" }),
      },
    },
  );
  await rowWords("Disk is slow");
  fireEvent.click(
    screen.getByRole("checkbox", { name: "Select Disk is slow" }),
  );
  fireEvent.click(screen.getByRole("checkbox", { name: "Select Fan is loud" }));
  const bar = screen.getByRole("group", { name: "Selected issues" });
  fireEvent.click(within(bar).getByRole("button", { name: "Resolve" }));
  await waitFor(() => {
    expect(screen.getByRole("status")).toHaveTextContent(
      "1 failed: The issue changed meanwhile. Resolved 1.",
    );
  });
  expect(
    screen.getByRole("checkbox", { name: "Select Disk is slow" }),
  ).toBeChecked();
  expect(
    screen.getByRole("checkbox", { name: "Select Fan is loud" }),
  ).not.toBeChecked();
  expect(rowOf("Disk is slow")).toHaveTextContent(
    "The issue changed meanwhile.",
  );
});

test("after a row's own action the focus goes to its Undo, or stays where it was in the row", async () => {
  let reads = 0;
  open(
    () => {
      reads += 1;
      return page(
        reads === 1
          ? [
              row({ id: 9, title: "Disk is slow", action: "resolve" }),
              row({ id: 8, title: "Fan is loud", action: "mute_hour" }),
            ]
          : [
              row({
                id: 8,
                title: "Fan is loud",
                action: "mute_hour",
                muted: reads > 2,
              }),
            ],
      );
    },
    "/issues?group=none",
    streamsDashboard(),
    {
      "POST /api/issues/9/resolve": {
        body: row({ id: 9, status: "resolved" }),
      },
      "POST /api/issues/8/mute": { body: row({ id: 8, muted: true }) },
    },
  );
  await rowWords("Disk is slow");
  const resolve = within(rowOf("Disk is slow")).getByRole("button", {
    name: "Resolve",
  });
  resolve.focus();
  fireEvent.click(resolve);
  // The suggestion pressed has gone; Undo is in its place.
  await waitFor(() => {
    expect(document.activeElement).toBe(
      within(rowOf("Disk is slow")).getByRole("button", { name: /^Undo/ }),
    );
  });
  await waitFor(() => {
    expect(screen.getByRole("status")).toHaveTextContent("Resolved 1");
  });
  expect(document.activeElement).toBe(
    within(rowOf("Disk is slow")).getByRole("button", { name: /^Undo/ }),
  );
  // From the opened row, the focus stays on the button pressed.
  fireEvent.click(await rowWords("Fan is loud"));
  const well = await waitFor(() => {
    const found =
      rowOf("Fan is loud").querySelector<HTMLElement>(".lopen-actions");
    if (found === null) throw new Error("not opened");
    return found;
  });
  const mute = within(well).getByRole("button", { name: "Mute…" });
  mute.focus();
  fireEvent.click(mute);
  fireEvent.click(within(well).getByRole("button", { name: "1 hour" }));
  await waitFor(() => {
    expect(screen.getByRole("status")).toHaveTextContent("Muted 1");
  });
  await waitFor(() => {
    expect(doneOf(rowOf("Fan is loud"))).toHaveTextContent("Muted for an hour");
  });
  expect(rowOf("Fan is loud").contains(document.activeElement)).toBe(true);
});

test("after a bulk action on the last row the focus goes to the fold before it, not into its lines", async () => {
  const key = "4:repair:new";
  const members = [0, 1].map((n) =>
    row({
      id: 30 - n,
      title: `Repair ${String(n)}`,
      stream: null,
      kind: "observation",
      level: null,
      fold: key,
    }),
  );
  const last = row({ id: 9, title: "Disk is slow", action: "resolve" });
  let reads = 0;
  open(
    () => {
      reads += 1;
      return page(reads === 1 ? [...members, last] : members, {
        folds: [{ key, label: "5 repairs are open", count: 5, hosts: 1 }],
      });
    },
    "/issues?group=host",
    streamsDashboard(),
    {
      "POST /api/issues/9/resolve": {
        body: row({ id: 9, status: "resolved" }),
      },
    },
  );
  fireEvent.click(await foldWords(key));
  expect(
    screen.getByRole("link", { name: "and 3 more of the same kind" }),
  ).toBeVisible();
  fireEvent.click(
    screen.getByRole("checkbox", { name: "Select Disk is slow" }),
  );
  fireEvent.click(
    within(screen.getByRole("group", { name: "Selected issues" })).getByRole(
      "button",
      { name: "Resolve" },
    ),
  );
  // The last row left is the fold itself: its members are lines, not rows.
  await waitFor(() => {
    expect(document.activeElement).toBe(
      rowOf("5 repairs are open").querySelector(".lrow-words"),
    );
  });
});

test("after a bulk action the focus lands on a row's words, where the keys go on", async () => {
  const rows = [
    row({ id: 9, title: "Disk is slow" }),
    row({ id: 8, title: "Fan is loud" }),
    row({ id: 7, title: "Pool is full" }),
  ];
  let reads = 0;
  open(
    () => {
      reads += 1;
      return page(reads === 1 ? rows : rows.filter((r) => r.id !== 8));
    },
    "/issues?group=none",
    streamsDashboard(),
    {
      "POST /api/issues/8/resolve": {
        body: row({ id: 8, status: "resolved" }),
      },
    },
  );
  await rowWords("Fan is loud");
  fireEvent.click(screen.getByRole("checkbox", { name: "Select Fan is loud" }));
  fireEvent.click(
    within(screen.getByRole("group", { name: "Selected issues" })).getByRole(
      "button",
      { name: "Resolve" },
    ),
  );
  await waitFor(() => {
    expect(document.activeElement).toBe(
      rowOf("Pool is full").querySelector(".lrow-words"),
    );
  });
  fireEvent.keyDown(document.activeElement as HTMLElement, { key: "k" });
  expect(document.activeElement).toBe(
    rowOf("Disk is slow").querySelector(".lrow-words"),
  );
});

test("the bar comes before the rows and the count of ticked rows is announced", async () => {
  open(() =>
    page([
      row({ id: 9, title: "Disk is slow" }),
      row({ id: 8, title: "Fan is loud" }),
    ]),
  );
  await rowWords("Disk is slow");
  fireEvent.click(
    screen.getByRole("checkbox", { name: "Select Disk is slow" }),
  );
  fireEvent.click(screen.getByRole("checkbox", { name: "Select Fan is loud" }));
  const bar = screen.getByRole("group", { name: "Selected issues" });
  const first = screen.getByRole("checkbox", { name: "Select Disk is slow" });
  expect(
    bar.compareDocumentPosition(first) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  expect(screen.getByRole("status")).toHaveTextContent("2 selected.");
});

test("each row's buttons are described by the row's title", async () => {
  open(() => page([row({ id: 9, title: "Disk is slow", action: "resolve" })]));
  await rowWords("Disk is slow");
  const resolve = within(rowOf("Disk is slow")).getByRole("button", {
    name: "Resolve",
  });
  expect(resolve).toHaveAccessibleDescription("Disk is slow");
});

test("a resolved row offers nothing it cannot do, only Reopen", async () => {
  open(
    () => page([row({ id: 9, title: "Fixed one", status: "resolved" })]),
    "/issues?status=resolved&group=none",
  );
  await rowWords("Fixed one");
  const slot = rowOf("Fixed one").querySelector(".lrow-do") as HTMLElement;
  expect(
    within(slot)
      .queryAllByRole("button")
      .map((b) => b.getAttribute("aria-label") ?? b.textContent),
  ).toEqual(["Reopen", "Open Fixed one"]);
});

test("the ignore question says only what the hub does", async () => {
  open(() =>
    page([row({ id: 9, title: "Disk is slow", action: "ignore_pattern" })]),
  );
  await rowWords("Disk is slow");
  fireEvent.click(
    within(rowOf("Disk is slow")).getByRole("button", {
      name: "Ignore this pattern…",
    }),
  );
  const confirm = screen.getByRole("group", { name: "Ignore this pattern?" });
  expect(confirm).toHaveTextContent(
    "Panoptes stops raising this pattern on app and resolves this issue.",
  );
  expect(confirm.textContent).not.toMatch(/any other open issue/);
});

test("an open fold is open again on the way back, and the place is used once", async () => {
  const key = "4:repair:new";
  const members = [0, 1, 2].map((n) =>
    row({
      id: 30 - n,
      title: `Unit changed on sensor ${String(n)}`,
      source: { id: 4, name: "ha-frontdesk" },
      stream: null,
      kind: "observation",
      level: null,
      fold: key,
    }),
  );
  const routes = signedInRoutes({
    "GET /api/dashboard": streamsDashboard(),
    "GET /api/issues": () =>
      page(members, {
        folds: [{ key, label: "12 repairs are open", count: 12, hosts: 1 }],
      }),
  });
  stubApi(routes);
  vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  window.history.replaceState(
    { scroll: 300, rows: 3, folds: [key] },
    "",
    "/issues?group=host",
  );
  render(<App />);
  const fold = await rowWords("12 repairs are open");
  expect(fold).toHaveAttribute("aria-expanded", "true");
  await waitFor(() => {
    expect(window.history.state).toEqual({ folds: [key] });
  });
  fireEvent.click(fold);
  expect(window.history.state).toEqual({ folds: [] });
  vi.restoreAllMocks();
});

test("the tab's count follows the list after an action", async () => {
  let reads = 0;
  open(
    () => {
      reads += 1;
      return page(
        reads === 1
          ? [row({ id: 9, title: "Disk is slow", action: "resolve" })]
          : [],
        { totals: { ...TOTALS, needs: reads === 1 ? 1 : 0 } },
      );
    },
    "/issues?group=none",
    streamsDashboard(),
    {
      "POST /api/issues/9/resolve": {
        body: row({ id: 9, status: "resolved" }),
      },
    },
  );
  await rowWords("Disk is slow");
  await waitFor(() => {
    expect(document.querySelector(".needs-count")).toHaveTextContent("1");
  });
  fireEvent.click(
    within(rowOf("Disk is slow")).getByRole("button", { name: "Resolve" }),
  );
  // The row is held where it was, saying what was done, while the counts
  // are the hub's.
  await waitFor(() => {
    expect(document.querySelector(".needs-count")).toBeNull();
  });
  expect(doneOf(rowOf("Disk is slow"))).toHaveTextContent("Resolved");
});

test("ticks given before the list draws again all count", async () => {
  open(() =>
    page([
      row({ id: 9, title: "Disk is slow" }),
      row({ id: 8, title: "Fan is loud" }),
    ]),
  );
  await rowWords("Disk is slow");
  const first = screen.getByRole("checkbox", { name: "Select Disk is slow" });
  const second = screen.getByRole("checkbox", { name: "Select Fan is loud" });
  // Both in one go, as a quick hand or a script does, with no render between.
  first.click();
  second.click();
  await waitFor(() => {
    expect(screen.getByRole("status")).toHaveTextContent("2 selected.");
  });
  expect(
    screen.getByRole("group", { name: "Selected issues" }),
  ).toHaveTextContent("2 selected");
});

// --- related issues -------------------------------------------------------------------

const TOPIC_KEY = "topic:apple tv connection";

test("a host's issues with one topic are one row that opens", async () => {
  open(
    () =>
      page(
        [
          row({
            id: 9,
            title: "Connection lost",
            topic: "Apple TV connection",
            related: 2,
            fold: TOPIC_KEY,
          }),
          row({
            id: 8,
            title: "Response without a request",
            topic: "Apple TV connection",
            related: 2,
            fold: TOPIC_KEY,
          }),
        ],
        {
          folds: [
            {
              key: TOPIC_KEY,
              label: "Apple TV connection",
              count: 3,
              hosts: 1,
            },
          ],
        },
      ),
    "/issues?group=host",
  );
  const fold = await foldWords(TOPIC_KEY);
  expect(fold).toHaveTextContent("Apple TV connection");
  expect(fold).toHaveAttribute("aria-expanded", "false");
  expect(document.querySelector('li[data-issue="9"]')).toBeNull();
  expect(document.querySelector('a[href="/issues/9"]')).toBeNull();
  fireEvent.click(fold);
  expect(screen.getByRole("link", { name: "Connection lost" })).toHaveAttribute(
    "href",
    "/issues/9",
  );
  expect(
    screen.getByRole("link", { name: "and 1 more related" }),
  ).toHaveAttribute("href", "/issues?topic=Apple+TV+connection&group=none");
});

test("a topic in the address narrows the list and says how to widen it", async () => {
  const fetched = open(
    () =>
      page([
        row({ id: 9, title: "Connection lost", topic: "Apple TV connection" }),
      ]),
    "/issues?topic=Apple+TV+connection&group=none",
  );
  await rowWords("Apple TV connection");
  expect(query(fetched.to("GET /api/issues")[0] as Call).topic).toBe(
    "Apple TV connection",
  );
  const note = screen.getByText(/Only issues about/);
  expect(note).toHaveTextContent("Only issues about Apple TV connection.");
  expect(
    within(note).getByRole("link", { name: "Show every topic" }),
  ).toHaveAttribute("href", "/issues?group=none");
});

test("issues list reads maintenance filter from the address", async () => {
  const fetched = open(
    () =>
      page([
        row({
          id: 9,
          title: "Connection lost",
          status: "resolved",
          maintenance: { id: 3, words: "the Docker upgrade on <b>alpha</b>" },
        }),
      ]),
    "/issues?maintenance=3&group=none",
  );
  await rowWords("Connection lost");
  const asked = query(fetched.to("GET /api/issues")[0] as Call);
  expect(asked.maintenance).toBe("3");
  expect(asked.bucket).toBeUndefined();
  const note = screen.getByText(/Only issues after/);
  expect(note).toHaveTextContent(
    "Only issues after the Docker upgrade on <b>alpha</b>, open and resolved.",
  );
  expect(note.querySelector("b b")).toBeNull();
  expect(
    within(note).getByRole("link", { name: "Show every issue" }),
  ).toHaveAttribute("href", "/issues?group=none");
});

test("with no row on the page, the filter line names the window from the last day's", async () => {
  const at = Date.now() - 30 * MIN;
  open(
    () => page([], { totals: { ...TOTALS, open: 0 } }),
    "/issues?maintenance=3&group=none",
    streamsDashboard(),
    {
      "GET /api/maintenance": {
        body: {
          windows: [
            {
              id: 3,
              start_ms: at,
              end_ms: at + MIN,
              holds_until_ms: at + 11 * MIN,
              settled: true,
              events: [],
              more_events: 0,
              began: 0,
              stopped: 0,
              still: 0,
              words: "Docker upgraded on alpha",
            },
          ],
        },
      },
    },
  );
  const note = await screen.findByText(/Only issues of the window when/);
  expect(note).toHaveTextContent(
    "Only issues of the window when Docker upgraded on alpha, open and resolved.",
  );
  expect(
    await screen.findByText("No issues match these filters."),
  ).toBeInTheDocument();
});

test("without a row or a window, the filter line names no window", async () => {
  open(() => page([]), "/issues?maintenance=9&group=none");
  expect(
    await screen.findByText(
      /Only issues after one window of maintenance, open and resolved\./,
    ),
  ).toBeInTheDocument();
});

test("grouped by what to do, a maintenance filter still reads one list", async () => {
  const fetched = open(
    () => page([row({ id: 9, title: "Connection lost" })]),
    "/issues?maintenance=3",
  );
  await rowWords("Connection lost");
  const reads = fetched.to("GET /api/issues").map(query);
  expect(reads.every((r) => r.maintenance === "3")).toBe(true);
  expect(reads.some((r) => r.bucket !== undefined)).toBe(false);
});

test("the head shows the maintenance lines under the since line", async () => {
  const at = Date.now() - 30 * MIN;
  open(() => page([row()]), "/issues?group=none", streamsDashboard(), {
    "GET /api/maintenance": {
      body: {
        windows: [
          {
            id: 3,
            start_ms: at,
            end_ms: at + MIN,
            holds_until_ms: at + 11 * MIN,
            settled: true,
            events: [],
            more_events: 0,
            began: 2,
            stopped: 1,
            still: 1,
            words: "Docker upgraded on alpha",
          },
        ],
      },
    },
  });
  const line = await waitFor(() => {
    const found = document.querySelector<HTMLElement>(".ihead .maint-line");
    if (found === null) throw new Error("no maintenance line");
    return found;
  });
  expect(line).toHaveTextContent("· 2 issues began, 1 stopped. Show them");
});

test("resolving a row with related issues offers to resolve them too", async () => {
  let reads = 0;
  const fetched = open(
    (call) => {
      if (query(call).topic === "Apple TV connection") {
        return page([
          row({
            id: 8,
            title: "Response without a request",
            topic: "Apple TV connection",
          }),
          row({ id: 7, title: "Reconnected", topic: "Apple TV connection" }),
        ]);
      }
      reads += 1;
      return page(
        reads === 1
          ? [
              row({
                id: 9,
                title: "Connection lost",
                topic: "Apple TV connection",
                related: 2,
                action: "resolve",
              }),
            ]
          : [],
      );
    },
    "/issues?group=none",
    streamsDashboard(),
    {
      "POST /api/issues/9/resolve": {
        body: row({ id: 9, status: "resolved" }),
      },
      "POST /api/issues/8/resolve": {
        body: row({ id: 8, status: "resolved" }),
      },
      "POST /api/issues/7/resolve": {
        body: row({ id: 7, status: "resolved" }),
      },
    },
  );
  await rowWords("Apple TV connection");
  fireEvent.click(
    within(rowOf("Apple TV connection")).getByRole("button", {
      name: "Resolve",
    }),
  );
  const offer = await screen.findByRole("group", {
    name: "Related issues still open",
  });
  expect(offer).toHaveTextContent("2 related issues are still open.");
  expect(fetched.to("POST /api/issues/8/resolve")).toHaveLength(0);
  expect(
    within(offer).getByRole("link", { name: "Show them" }),
  ).toHaveAttribute("href", "/issues?topic=Apple+TV+connection&group=none");
  fireEvent.click(
    within(offer).getByRole("button", { name: "Resolve them too" }),
  );
  await waitFor(() => {
    expect(screen.getByRole("status")).toHaveTextContent("Resolved 2.");
  });
  expect(posted(fetched).map((c) => c.path)).toEqual([
    "/api/issues/9/resolve",
    "/api/issues/8/resolve",
    "/api/issues/7/resolve",
  ]);
  expect(
    screen.queryByRole("group", { name: "Related issues still open" }),
  ).toBeNull();
});

test("resolving its related issues reads the whole hub but no host as a whole", async () => {
  let reads = 0;
  const fetched = open(
    (call) => {
      if (query(call).topic === "Backup failing") {
        return page([
          row({
            id: 8,
            title: "Backup repository locked",
            topic: "Backup failing",
            source: { id: 2, name: "box-b" },
            stream: { id: 21, name: "restic" },
          }),
          row({
            id: 6,
            title: "obs:unreachable",
            kind: "observation",
            topic: "backup failing",
            source: { id: 3, name: "nas-c" },
            stream: null,
          }),
        ]);
      }
      reads += 1;
      return page(
        reads === 1
          ? [
              row({
                id: 9,
                title: "Backup cannot write",
                topic: "Backup failing",
                related: 1,
                action: "resolve",
              }),
            ]
          : [],
      );
    },
    "/issues?group=none",
    streamsDashboard(),
    {
      "POST /api/issues/9/resolve": {
        body: row({ id: 9, status: "resolved" }),
      },
      "POST /api/issues/8/resolve": {
        body: row({ id: 8, status: "resolved" }),
      },
      "POST /api/issues/6/resolve": {
        body: row({ id: 6, status: "resolved" }),
      },
    },
  );
  await rowWords("Backup failing");
  fireEvent.click(
    within(rowOf("Backup failing")).getByRole("button", { name: "Resolve" }),
  );
  const offer = await screen.findByRole("group", {
    name: "Related issues still open",
  });
  fireEvent.click(
    within(offer).getByRole("button", { name: "Resolve them too" }),
  );
  await waitFor(() => {
    expect(
      screen.queryByRole("group", { name: "Related issues still open" }),
    ).toBeNull();
  });
  const read = fetched
    .to("GET /api/issues")
    .map((c) => query(c))
    .find((q) => q.topic === "Backup failing");
  expect(read).toBeDefined();
  expect(read?.source_id).toBeUndefined();
  expect(posted(fetched).map((c) => c.path)).toEqual([
    "/api/issues/9/resolve",
    "/api/issues/8/resolve",
  ]);
});

test("a topic's fold stands under its most serious member's state", async () => {
  open(
    () =>
      page(
        [
          row({
            id: 9,
            title: "Crash logged",
            status: "open",
            severity: "digest",
            topic: "App crash loop",
            related: 1,
            fold: "topic:app crash loop",
          }),
          row({
            id: 8,
            title: "Keeps restarting",
            kind: "observation",
            hard_rule: true,
            topic: "App crash loop",
            related: 1,
            fold: "topic:app crash loop",
          }),
        ],
        {
          folds: [
            {
              key: "topic:app crash loop",
              label: "App crash loop",
              count: 2,
              hosts: 1,
            },
          ],
        },
      ),
    "/issues?group=host",
  );
  const fold = await foldWords("topic:app crash loop");
  expect(fold.querySelector(".lrow-state")).toHaveTextContent("Serious");
});

test("the offer to resolve related issues is announced", async () => {
  let reads = 0;
  open(
    () => {
      reads += 1;
      return page(
        reads === 1
          ? [
              row({
                id: 9,
                title: "Connection lost",
                topic: "Apple TV connection",
                related: 2,
                action: "resolve",
              }),
            ]
          : [],
      );
    },
    "/issues?group=none",
    streamsDashboard(),
    {
      "POST /api/issues/9/resolve": {
        body: row({ id: 9, status: "resolved" }),
      },
    },
  );
  await rowWords("Apple TV connection");
  fireEvent.click(
    within(rowOf("Apple TV connection")).getByRole("button", {
      name: "Resolve",
    }),
  );
  await waitFor(() => {
    expect(screen.getByRole("status")).toHaveTextContent(
      "Resolved 1. 2 related issues are still open.",
    );
  });
});

// --- the row ------------------------------------------------------------------------------

const H = 60 * MIN;

function ungrouped(issues: Body[], more: Parameters<typeof stubApi>[0] = {}) {
  return open(
    () => page(issues),
    "/issues?group=none",
    streamsDashboard(),
    more,
  );
}

async function findRow(title: string): Promise<HTMLElement> {
  await rowWords(title);
  return rowOf(title);
}

test("a row's headline is its topic, else its title, always as text", async () => {
  ungrouped([
    row({ id: 1, title: "ERROR a <n>", topic: "<b>Tunnel</b> down" }),
    row({ id: 2, title: "ERROR plain" }),
  ]);
  const topical = await findRow("Tunnel");
  expect(topical.querySelector(".lrow-headline")).toHaveTextContent(
    /^<b>Tunnel<\/b> down$/,
  );
  expect(topical.querySelector(".lrow-headline b")).toBeNull();
  expect(
    (await findRow("ERROR plain")).querySelector(".lrow-headline"),
  ).toHaveTextContent("ERROR plain");
});

test("the state leads the first line as a mark and a word", async () => {
  ungrouped([
    row({ id: 1, title: "digest one", status: "open", severity: "digest" }),
    row({ id: 2, title: "noise one", status: "open", severity: "ignore" }),
    row({ id: 3, title: "serious one", status: "open", hard_rule: true }),
    row({ id: 4, title: "worse one", status: "worse", severity: "alert" }),
    row({ id: 5, title: "alert one", status: "open", severity: "alert" }),
  ]);
  const state = async (t: string) =>
    (await findRow(t)).querySelector(".lrow-l1 .lrow-state") as HTMLElement;
  expect(await state("digest one")).toHaveTextContent("Digest");
  expect(await state("noise one")).toHaveTextContent("Noise");
  expect(await state("serious one")).toHaveTextContent("Serious");
  expect(await state("serious one")).toHaveClass("down");
  expect((await state("serious one")).querySelector("svg path")).not.toBeNull();
  expect(await state("worse one")).toHaveTextContent("Worse");
  expect(await state("alert one")).toHaveTextContent("Alert");
  // The severity is not a tag beside the headline.
  expect((await findRow("noise one")).querySelector(".lrow-l1 .fact")).toBe(
    null,
  );
});

test("the rate is read by the hub's clock, and a row last seen hours ago says when", async () => {
  const now = Date.now();
  ungrouped([
    row({ id: 1, title: "live one", last_seen_ms: now - 5 * MIN, count: 591 }),
    row({ id: 3, title: "old one", last_seen_ms: now - 2 * H - MIN }),
  ]);
  const rate = async (t: string) =>
    (await findRow(t)).querySelector(".lrow-rate") as HTMLElement;
  expect(await rate("live one")).toHaveTextContent("1 in 24 h");
  expect(
    (await findRow("live one")).querySelector(".lrow-aside"),
  ).toHaveTextContent("591 seen");
  expect(await rate("old one")).toHaveTextContent("Last 2 h ago");
  expect(
    (await findRow("live one")).querySelectorAll(".strip .h"),
  ).toHaveLength(24);
});

test("the model's suggestion is the row's first action, in the page's words", async () => {
  ungrouped([
    row({ id: 1, title: "mute me", status: "open", action: "mute_day" }),
    row({ id: 2, title: "resolve me", status: "open", action: "resolve" }),
    row({
      id: 3,
      title: "ignore me",
      status: "open",
      action: "ignore_pattern",
    }),
    row({ id: 4, title: "noise me", status: "open", action: "pin_ignore" }),
    row({ id: 5, title: "plain", status: "open", action: null }),
  ]);
  const first = async (t: string) =>
    (await findRow(t)).querySelector<HTMLElement>(".lrow-suggest");
  expect(await first("mute me")).toHaveTextContent("Mute for a day");
  expect(await first("resolve me")).toHaveTextContent("Resolve");
  expect(
    (await findRow("resolve me")).querySelector('[data-action="resolve"]'),
  ).toBeNull();
  expect(await first("ignore me")).toHaveTextContent("Ignore this pattern…");
  expect(
    (await findRow("ignore me")).querySelector('[data-action="ignore"]'),
  ).toBeNull();
  expect(await first("noise me")).toHaveTextContent("Set to Noise");
  expect(await first("plain")).toBeNull();
  expect(await findRow("plain")).not.toHaveTextContent("Suggested");
});

test("a suggested ignore asks first", async () => {
  ungrouped([
    row({
      id: 3,
      title: "ignore me",
      status: "open",
      action: "ignore_pattern",
    }),
  ]);
  fireEvent.click(
    (await findRow("ignore me")).querySelector(".lrow-suggest") as HTMLElement,
  );
  expect(
    await screen.findByRole("heading", { name: "Ignore this pattern?" }),
  ).toBeInTheDocument();
});

test("a suggested pin posts it", async () => {
  const fetched = ungrouped(
    [row({ id: 4, title: "noise me", status: "open", action: "pin_ignore" })],
    {
      "POST /api/issues/4/pin": { body: row({ id: 4, pin: "ignore" }) },
    },
  );
  fireEvent.click(
    (await findRow("noise me")).querySelector(".lrow-suggest") as HTMLElement,
  );
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/4/pin")[0]?.body).toEqual({
      pin: "ignore",
    });
  });
});

test("copy details for your agent reads them and copies them", async () => {
  const writeText = vi.fn(() => Promise.resolve());
  Object.defineProperty(navigator, "clipboard", {
    value: { writeText },
    configurable: true,
  });
  ungrouped([row({ id: 7, title: "fix me", status: "open", action: "fix" })], {
    "GET /api/issues/7": {
      body: { ...row({ id: 7 }), agent_details: "The details." },
    },
  });
  const button = (await findRow("fix me")).querySelector(
    ".lrow-suggest",
  ) as HTMLElement;
  expect(button).toHaveTextContent("Copy details for your agent");
  fireEvent.click(button);
  await waitFor(() => {
    expect(writeText).toHaveBeenCalledWith("The details.");
  });
});

// --- what was done, and Undo --------------------------------------------------------------

// The titles of a group's rows, in order.
function titlesIn(bucket: string): string[] {
  const group = document.querySelector(`.igroup.${bucket}`);
  return [
    ...(group?.querySelectorAll(".lrow[data-issue] .lrow-headline") ?? []),
  ].map((h) => h.textContent);
}

function doneOf(li: HTMLElement): HTMLElement | null {
  return li.querySelector<HTMLElement>(".lrow-done");
}

// Presses a row's Undo once the list has finished what it was doing.
async function pressUndo(title: string) {
  const undo = await waitFor(() => {
    const found = within(rowOf(title)).getByRole("button", { name: /^Undo/ });
    expect(found).not.toHaveAttribute("aria-disabled");
    return found;
  });
  fireEvent.click(undo);
}

test("an accepted suggestion shows what was done and Undo, and the row stays where it was", async () => {
  let reads = 0;
  const proxy = row({ id: 9, title: "Proxy drops", action: "mute_week" });
  const fan = row({ id: 8, title: "Fan is loud" });
  const fetched = open(
    () => {
      reads += 1;
      // Muted, the hub no longer lists it first.
      return page(reads === 1 ? [proxy, fan] : [fan]);
    },
    "/issues?group=none",
    streamsDashboard(),
    {
      "POST /api/issues/9/mute": {
        body: row({ id: 9, title: "Proxy drops", muted: true }),
      },
    },
  );
  const li = await findRow("Proxy drops");
  fireEvent.click(within(li).getByRole("button", { name: "Mute for a week" }));
  await waitFor(() => {
    expect(doneOf(rowOf("Proxy drops"))).toHaveTextContent("Muted for a week");
  });
  await waitFor(() => {
    expect(fetched.to("GET /api/issues")).toHaveLength(2);
  });
  const kept = rowOf("Proxy drops");
  expect(
    [...document.querySelectorAll<HTMLElement>(".lrow[data-issue]")].map(
      (r) => r.dataset.issue,
    ),
  ).toEqual(["9", "8"]);
  expect(kept.querySelector(".lrow-suggest")).toBeNull();
  expect(within(kept).getByRole("button", { name: /^Undo/ })).toBeVisible();
  // As it was before the press: no mute is said beside its headline.
  expect(kept.querySelector(".lrow-l1 .fact")).toBeNull();
  // The toast is kept, with its own offer.
  expect(toast()).toHaveTextContent("Muted 1 for a week.");
  // The row says it, so the list's own line is only heard.
  const result = document.querySelector(".result") as HTMLElement;
  expect(result.textContent).not.toBe("");
  expect(result).toHaveClass("sr");
});

test("Undo puts the row back as it was", async () => {
  let muted = false;
  const fetched = open(
    () =>
      page([row({ id: 9, title: "Proxy drops", action: "mute_week", muted })]),
    "/issues?group=none",
    streamsDashboard(),
    {
      "POST /api/issues/9/mute": () => {
        muted = true;
        return { body: row({ id: 9, title: "Proxy drops", muted: true }) };
      },
      "POST /api/issues/9/unmute": () => {
        muted = false;
        return { body: row({ id: 9, title: "Proxy drops" }) };
      },
    },
  );
  fireEvent.click(
    within(await findRow("Proxy drops")).getByRole("button", {
      name: "Mute for a week",
    }),
  );
  await pressUndo("Proxy drops");
  await waitFor(() => {
    expect(doneOf(rowOf("Proxy drops"))).toBeNull();
  });
  expect(fetched.to("POST /api/issues/9/unmute")).toHaveLength(1);
  await waitFor(() => {
    expect(fetched.to("GET /api/issues")).toHaveLength(3);
  });
  expect(rowOf("Proxy drops").querySelector(".lrow-suggest")).toHaveTextContent(
    "Mute for a week",
  );
});

test("a suggested ignore says the rule was added, and Undo removes it and reopens", async () => {
  const fetched = ungrouped(
    [row({ id: 3, title: "ignore me", action: "ignore_pattern" })],
    {
      "POST /api/issues/3/ignore": {
        body: { ...row({ id: 3, status: "resolved" }), rule_id: 31 },
      },
      "DELETE /api/ignore-rules/31": { status: 204 },
      "POST /api/issues/3/reopen": {
        body: { ...row({ id: 3 }), changed: true },
      },
    },
  );
  fireEvent.click(
    (await findRow("ignore me")).querySelector(".lrow-suggest") as HTMLElement,
  );
  press("Ignore the pattern");
  await waitFor(() => {
    expect(doneOf(rowOf("ignore me"))).toHaveTextContent("Ignore rule added");
  });
  await pressUndo("ignore me");
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/3/reopen")).toHaveLength(1);
  });
  expect(
    fetched.calls
      .filter((c) => c.method !== "GET" && c.path !== "/api/issues/looked")
      .map((c) => `${c.method} ${c.path}`),
  ).toEqual([
    "POST /api/issues/3/ignore",
    "DELETE /api/ignore-rules/31",
    "POST /api/issues/3/reopen",
  ]);
});

test("a press in the opened row marks the row done the same way", async () => {
  ungrouped([row({ id: 9, title: "Disk is slow", action: "resolve" })], {
    "GET /api/issues/9": detailOf({ id: 9, title: "Disk is slow" }),
    "POST /api/issues/9/resolve": {
      body: { ...row({ id: 9, status: "resolved" }), changed: true },
    },
  });
  fireEvent.click(await rowWords("Disk is slow"));
  const well = await waitFor(() => {
    const found =
      rowOf("Disk is slow").querySelector<HTMLElement>(".lopen-actions");
    if (found === null) throw new Error("not opened");
    return found;
  });
  fireEvent.click(within(well).getByRole("button", { name: "Resolve" }));
  await waitFor(() => {
    expect(doneOf(rowOf("Disk is slow"))).toHaveTextContent("Resolved");
  });
  expect(
    within(rowOf("Disk is slow")).getByRole("button", { name: /^Undo/ }),
  ).toBeVisible();
});

test("a bulk action from the bar marks no row", async () => {
  ungrouped([row({ id: 9, title: "Disk is slow", action: "resolve" })], {
    "POST /api/issues/9/resolve": {
      body: { ...row({ id: 9, status: "resolved" }), changed: true },
    },
  });
  await findRow("Disk is slow");
  fireEvent.click(
    screen.getByRole("checkbox", { name: "Select Disk is slow" }),
  );
  fireEvent.click(
    within(screen.getByRole("group", { name: "Selected issues" })).getByRole(
      "button",
      { name: "Resolve" },
    ),
  );
  await waitFor(() => {
    expect(screen.getByRole("status")).toHaveTextContent("Resolved 1.");
  });
  expect(document.querySelector(".lrow-done")).toBeNull();
});

test('a copy shows "Details copied" and no Undo', async () => {
  const writeText = vi.fn(() => Promise.resolve());
  Object.defineProperty(navigator, "clipboard", {
    value: { writeText },
    configurable: true,
  });
  ungrouped([row({ id: 7, title: "fix me", action: "fix" })], {
    "GET /api/issues/7": {
      body: { ...row({ id: 7 }), agent_details: "The details." },
    },
  });
  fireEvent.click(
    (await findRow("fix me")).querySelector(".lrow-suggest") as HTMLElement,
  );
  await waitFor(() => {
    expect(doneOf(rowOf("fix me"))).toHaveTextContent("Details copied");
  });
  expect(
    within(rowOf("fix me")).queryByRole("button", { name: /^Undo/ }),
  ).toBeNull();
});

test("details that could not be copied mark nothing done", async () => {
  Object.defineProperty(navigator, "clipboard", {
    value: { writeText: () => Promise.reject(new Error("No.")) },
    configurable: true,
  });
  ungrouped([row({ id: 7, title: "fix me", action: "fix" })], {
    "GET /api/issues/7": {
      body: { ...row({ id: 7 }), agent_details: "The details." },
    },
  });
  fireEvent.click(
    (await findRow("fix me")).querySelector(".lrow-suggest") as HTMLElement,
  );
  await waitFor(() => {
    expect(toast()).toHaveTextContent("could not be copied");
  });
  expect(doneOf(rowOf("fix me"))).toBeNull();
});

type MovingHub = {
  fetched: ReturnType<typeof open>;
  liveReads: () => number;
};

// Muted, the hub would put the proxy's issue under Can wait.
function movingHub(): MovingHub {
  const attention = (last: number) => ({
    body: {
      needs: 0,
      suggestions: 0,
      last_run_ms: last,
      next_run_ms: Date.now() + 10 * 60_000,
      interval_seconds: 300,
    },
  });
  let muted = false;
  let live = 0;
  const proxy = () =>
    row({
      id: 9,
      title: "Proxy drops",
      status: "open",
      action: "mute_week",
      muted,
    });
  const fan = row({ id: 8, title: "Fan is loud", status: "open" });
  const fetched = open(
    (call) => {
      if (query(call).bucket === "live") live += 1;
      return byBucket(
        muted ? { live: [fan], wait: [proxy()] } : { live: [proxy(), fan] },
      )(call);
    },
    "/issues",
    streamsDashboard(),
    {
      "GET /api/attention": [
        attention(1_000),
        attention(2_000),
        attention(3_000),
      ],
      "POST /api/issues/9/mute": () => {
        muted = true;
        return { body: proxy() };
      },
      "POST /api/issues/9/unmute": () => {
        muted = false;
        return { body: proxy() };
      },
    },
  );
  return { fetched, liveReads: () => live };
}

async function muteProxy(hub: MovingHub) {
  await rowWords("Proxy drops");
  await waitFor(() => {
    expect(hub.fetched.to("GET /api/attention").length).toBeGreaterThanOrEqual(
      1,
    );
  });
  fireEvent.click(
    within(rowOf("Proxy drops")).getByRole("button", {
      name: "Mute for a week",
    }),
  );
  await waitFor(() => {
    expect(doneOf(rowOf("Proxy drops"))).toHaveTextContent("Muted for a week");
  });
}

// The hub reads once more, and the list after it.
async function hubReads(hub: MovingHub, times: number) {
  const before = hub.liveReads();
  fireEvent.focus(window);
  await waitFor(() => {
    expect(hub.fetched.to("GET /api/attention").length).toBeGreaterThanOrEqual(
      times,
    );
  });
  await waitFor(() => {
    expect(hub.liveReads()).toBeGreaterThan(before);
  });
  await new Promise((resolve) => setTimeout(resolve, 30));
}

test("a hub read while a row shows what was done neither moves nor doubles it", async () => {
  const hub = movingHub();
  await muteProxy(hub);
  expect(titlesIn("live")).toEqual(["Proxy drops", "Fan is loud"]);
  await hubReads(hub, 2);
  expect(titlesIn("live")).toEqual(["Proxy drops", "Fan is loud"]);
  expect(titlesIn("wait")).toEqual([]);
  expect(document.querySelectorAll('.lrow[data-issue="9"]')).toHaveLength(1);
  expect(doneOf(rowOf("Proxy drops"))).toHaveTextContent("Muted for a week");
});

test("the next read after that clears the slot", async () => {
  const hub = movingHub();
  await muteProxy(hub);
  await hubReads(hub, 2);
  await hubReads(hub, 3);
  await waitFor(() => {
    expect(titlesIn("live")).toEqual(["Fan is loud"]);
  });
  expect(titlesIn("wait")).toEqual(["Proxy drops"]);
  expect(document.querySelector(".lrow-done")).toBeNull();
});

test("a row held with what was done does not deepen its group's next reads", async () => {
  let muted = false;
  const lives = Array.from({ length: 14 }, (_, n) =>
    row({
      id: 100 - n,
      title: `Live ${String(n)}`,
      status: "open",
      action: n === 0 ? "mute_week" : null,
    }),
  );
  const fetched = open(
    (call) => {
      const q = query(call);
      const live = muted ? lives.slice(1) : lives;
      const wait = muted ? [{ ...lives[0], muted: true }] : [];
      const rows = q.bucket === "wait" ? wait : q.bucket === "live" ? live : [];
      const limit = Number(q.limit ?? "50");
      const body = byBucket({ live, wait })(call).body as Record<
        string,
        unknown
      >;
      return {
        body: {
          ...body,
          issues: rows.slice(0, limit),
          cursor: rows.length > limit ? "next" : null,
        },
      };
    },
    "/issues",
    streamsDashboard(),
    {
      "POST /api/issues/100/mute": () => {
        muted = true;
        return { body: { ...lives[0], muted: true } };
      },
    },
  );
  await rowWords("Live 0");
  fireEvent.click(
    within(rowOf("Live 0")).getByRole("button", { name: "Mute for a week" }),
  );
  await waitFor(() => {
    expect(doneOf(rowOf("Live 0"))).toHaveTextContent("Muted for a week");
  });
  const liveLimits = () =>
    fetched
      .to("GET /api/issues")
      .map(query)
      .filter((q) => q.bucket === "live")
      .map((q) => q.limit);
  for (let n = 0; n < 2; n++) {
    const before = liveLimits().length;
    fireEvent.focus(window);
    await waitFor(() => {
      expect(liveLimits().length).toBeGreaterThan(before);
    });
    await new Promise((resolve) => setTimeout(resolve, 30));
  }
  expect(new Set(liveLimits())).toEqual(new Set(["10"]));
  // The held row and the ten the hub reads; the rest are Show more's.
  expect(titlesIn("live")).toHaveLength(11);
  expect(
    screen.getByRole("button", { name: /^Show 3 more/ }),
  ).toBeInTheDocument();
});

test("a group's only row stays with what was done though the hub now counts the group empty", async () => {
  let muted = false;
  const proxy = () =>
    row({
      id: 9,
      title: "Proxy drops",
      status: "open",
      action: "mute_week",
      muted,
    });
  open(
    (call) =>
      byBucket(muted ? { aside: [proxy()] } : { live: [proxy()] })(call),
    "/issues",
    streamsDashboard(),
    {
      "POST /api/issues/9/mute": () => {
        muted = true;
        return { body: proxy() };
      },
    },
  );
  await rowWords("Proxy drops");
  fireEvent.click(
    within(rowOf("Proxy drops")).getByRole("button", {
      name: "Mute for a week",
    }),
  );
  await waitFor(() => {
    expect(doneOf(rowOf("Proxy drops"))).toHaveTextContent("Muted for a week");
  });
  // The list's read after the action has landed.
  await actionEnds("Proxy drops");
  expect(titlesIn("live")).toEqual(["Proxy drops"]);
  expect(document.querySelector(".igroup.live .lhead-count")).toHaveTextContent(
    "1 issue",
  );
  // The group it counts has its tick box, as every group shown does.
  expect(
    screen.getByRole("checkbox", {
      name: "Select every issue in Still happening",
    }),
  ).toBeInTheDocument();
  expect(
    within(rowOf("Proxy drops")).getByRole("button", { name: /^Undo/ }),
  ).toBeVisible();
});

const VERDICT = {
  summary: "It stopped.",
  cause: null,
  next_step: null,
  by: "model",
  model: "m",
  note: null,
  at_ms: null,
  model_severity: null,
  base: "digest",
  action: "resolve",
  action_reason: "It stopped.",
};

// A row resolved from its suggestion, then opened in place.
async function resolvedThenOpened(
  more: Parameters<typeof stubApi>[0] = {},
): Promise<{ fetched: ReturnType<typeof open>; well: HTMLElement }> {
  const fetched = ungrouped(
    [row({ id: 9, title: "Disk is slow", status: "open", action: "resolve" })],
    {
      "GET /api/issues/9": detailOf({
        id: 9,
        title: "Disk is slow",
        assessment: VERDICT,
      }),
      "POST /api/issues/9/resolve": {
        body: { ...row({ id: 9, status: "resolved" }), changed: true },
      },
      ...more,
    },
  );
  fireEvent.click(
    within(await findRow("Disk is slow")).getByRole("button", {
      name: "Resolve",
    }),
  );
  await waitFor(() => {
    expect(doneOf(rowOf("Disk is slow"))).toHaveTextContent("Resolved");
  });
  await waitFor(() => {
    expect(
      within(rowOf("Disk is slow")).getByRole("button", { name: /^Undo/ }),
    ).not.toHaveAttribute("aria-disabled");
  });
  fireEvent.click(await rowWords("Disk is slow"));
  const well = await waitFor(() => {
    const found =
      rowOf("Disk is slow").querySelector<HTMLElement>(".lopen-actions");
    if (found === null) throw new Error("not opened");
    return found;
  });
  return { fetched, well };
}

test("a kept row's opened well acts on what the hub answered, and offers no suggestion", async () => {
  const { well } = await resolvedThenOpened();
  expect(within(well).getByRole("button", { name: "Reopen" })).toBeVisible();
  expect(within(well).queryByRole("button", { name: "Resolve" })).toBeNull();
  expect(within(well).queryByRole("button", { name: "Mute…" })).toBeNull();
  expect(rowOf("Disk is slow").querySelector(".lopen-suggested")).toBeNull();
  // The closed line is still drawn as it was.
  expect(
    rowOf("Disk is slow").querySelector(".lrow-state"),
  ).not.toHaveTextContent("Resolved");
});

test("an action on a kept row that changes nothing keeps its slot and its Undo", async () => {
  const { fetched, well } = await resolvedThenOpened({
    "POST /api/issues/9/reopen": {
      body: { ...row({ id: 9, status: "resolved" }), changed: false },
    },
  });
  fireEvent.click(within(well).getByRole("button", { name: "Reopen" }));
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/9/reopen")).toHaveLength(1);
  });
  await waitFor(() => {
    expect(screen.getByRole("status")).toHaveTextContent("1 skipped.");
  });
  expect(doneOf(rowOf("Disk is slow"))).toHaveTextContent("Resolved");
  expect(
    within(rowOf("Disk is slow")).getByRole("button", { name: /^Undo/ }),
  ).toBeVisible();
});

test("an action on a kept row that fails keeps its slot and its Undo", async () => {
  const { fetched, well } = await resolvedThenOpened({
    "POST /api/issues/9/reopen": { status: 500, body: { detail: "No." } },
  });
  fireEvent.click(within(well).getByRole("button", { name: "Reopen" }));
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/9/reopen")).toHaveLength(1);
  });
  await waitFor(() => {
    expect(screen.getByRole("status")).toHaveTextContent("1 failed");
  });
  expect(doneOf(rowOf("Disk is slow"))).toHaveTextContent("Resolved");
  expect(
    within(rowOf("Disk is slow")).getByRole("button", { name: /^Undo/ }),
  ).toBeVisible();
});

test("a mute's Undo when the row was already muted puts that mute back", async () => {
  const fetched = ungrouped(
    [
      row({
        id: 9,
        title: "Proxy drops",
        action: "mute_week",
        muted: true,
        muted_until_ms: null,
      }),
    ],
    {
      "POST /api/issues/9/mute": {
        body: row({ id: 9, muted: true, muted_until_ms: Date.now() }),
      },
    },
  );
  fireEvent.click(
    within(await findRow("Proxy drops")).getByRole("button", {
      name: "Mute for a week",
    }),
  );
  await pressUndo("Proxy drops");
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/9/mute")).toHaveLength(2);
  });
  expect(fetched.to("POST /api/issues/9/mute")[1]?.body).toEqual({
    for_minutes: null,
  });
  expect(fetched.to("POST /api/issues/9/unmute")).toHaveLength(0);
});

test("an Undo pressed after one of the hub's reads still works", async () => {
  const hub = movingHub();
  await muteProxy(hub);
  await hubReads(hub, 2);
  await pressUndo("Proxy drops");
  await waitFor(() => {
    expect(hub.fetched.to("POST /api/issues/9/unmute")).toHaveLength(1);
  });
  await waitFor(() => {
    expect(document.querySelector(".lrow-done")).toBeNull();
  });
});

test("a kept row is held out of a fold a later read makes of its relatives", async () => {
  const key = "topic:tunnel";
  const member = (id: number, title: string) =>
    row({ id, title, topic: null, fold: key, action: "resolve" });
  let resolved = false;
  const fetched = open(
    () =>
      resolved
        ? page(
            [member(9, "ERROR a"), member(8, "ERROR b"), member(7, "ERROR c")],
            { folds: [{ key, label: "Tunnel", count: 3, hosts: 1 }] },
          )
        : page([member(9, "ERROR a"), member(8, "ERROR b")]),
    "/issues?group=host",
    streamsDashboard(),
    {
      "POST /api/issues/9/resolve": () => {
        resolved = true;
        return {
          body: { ...row({ id: 9, status: "resolved" }), changed: true },
        };
      },
      "POST /api/issues/9/reopen": {
        body: { ...row({ id: 9 }), changed: true },
      },
    },
  );
  fireEvent.click(
    within(await findRow("ERROR a")).getByRole("button", { name: "Resolve" }),
  );
  await waitFor(() => {
    expect(fetched.to("GET /api/issues")).toHaveLength(2);
  });
  await waitFor(() => {
    expect(document.querySelector(`li[data-fold="${key}"]`)).not.toBeNull();
  });
  const kept = document.querySelector<HTMLElement>('li.lrow[data-issue="9"]');
  expect(kept).not.toBeNull();
  expect(doneOf(kept as HTMLElement)).toHaveTextContent("Resolved");
  await pressUndo("ERROR a");
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/9/reopen")).toHaveLength(1);
  });
});

test("undoLast takes back the latest change, then the one before", async () => {
  let value: ListActionsValue | null = null;
  // The list's own value is read as Preact makes its provider; the hook
  // that was there is kept, called and put back.
  const saved = Object.getOwnPropertyDescriptor(options, "vnode");
  const before = saved?.value as ((vnode: VNode) => void) | undefined;
  options.vnode = (vnode) => {
    if (vnode.type === ListActions.Provider) {
      value = (vnode.props as unknown as { value: ListActionsValue }).value;
    }
    before?.(vnode);
  };
  onTestFinished(() => {
    if (saved === undefined) delete options.vnode;
    else Object.defineProperty(options, "vnode", saved);
  });
  const fetched = ungrouped(
    [
      row({ id: 9, title: "Disk is slow", action: "resolve" }),
      row({ id: 8, title: "Fan is loud", action: "mute_hour" }),
    ],
    {
      "POST /api/issues/9/resolve": {
        body: { ...row({ id: 9, status: "resolved" }), changed: true },
      },
      "POST /api/issues/9/reopen": {
        body: { ...row({ id: 9 }), changed: true },
      },
      "POST /api/issues/8/mute": { body: row({ id: 8, muted: true }) },
      "POST /api/issues/8/unmute": { body: row({ id: 8 }) },
    },
  );
  const ready = async (title: string) => {
    await waitFor(() => {
      expect(
        within(rowOf(title)).getByRole("button", { name: /^Undo/ }),
      ).not.toHaveAttribute("aria-disabled");
    });
  };
  fireEvent.click(
    within(await findRow("Disk is slow")).getByRole("button", {
      name: "Resolve",
    }),
  );
  await ready("Disk is slow");
  fireEvent.click(
    within(rowOf("Fan is loud")).getByRole("button", {
      name: "Mute for an hour",
    }),
  );
  await ready("Fan is loud");
  const take = () => {
    value?.undoLast();
  };
  take();
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/8/unmute")).toHaveLength(1);
  });
  await waitFor(() => {
    expect(doneOf(rowOf("Fan is loud"))).toBeNull();
  });
  expect(fetched.to("POST /api/issues/9/reopen")).toHaveLength(0);
  await waitFor(() => {
    expect(value?.busy).toBe(false);
  });
  take();
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/9/reopen")).toHaveLength(1);
  });
});

test("a fold row leads with its topic and its lead's summary over the members' hours", async () => {
  const now = Date.now();
  const members = [
    row({
      id: 1,
      title: "ERROR a",
      topic: "Tunnel",
      summary: "The tunnel dropped.",
      fold: "topic:tunnel",
      last_day: [...Array<number>(23).fill(0), 2],
      last_seen_ms: now - MIN,
    }),
    row({
      id: 2,
      title: "ERROR b",
      topic: "Tunnel",
      fold: "topic:tunnel",
      last_day: [...Array<number>(23).fill(0), 3],
    }),
  ];
  open(
    () =>
      page(members, {
        folds: [{ key: "topic:tunnel", label: "Tunnel", count: 2, hosts: 1 }],
      }),
    "/issues?group=host",
  );
  const fold = (await foldWords("topic:tunnel")).closest("li") as HTMLElement;
  expect(fold.querySelector(".lrow-headline")).toHaveTextContent("Tunnel");
  expect(fold.querySelector(".lrow-count")).toHaveTextContent("2");
  expect(fold.querySelector(".lrow-summary")?.textContent).toBe(
    "The tunnel dropped.",
  );
  expect(fold.querySelector(".strip .h:last-child")).toHaveClass("s3");
});

// --- by what to do ------------------------------------------------------------------------

test("each group has its heading, count and line; an empty Needs you is not shown", async () => {
  open(
    byBucket({
      live: [
        row({ id: 1, title: "Live one", status: "open", severity: "digest" }),
      ],
      wait: [
        row({
          id: 2,
          title: "Waiting one",
          status: "open",
          severity: "digest",
        }),
      ],
    }),
    "/issues",
  );
  await rowWords("Live one");
  expect(document.querySelector(".needs-empty")).toBeNull();
  expect(screen.queryByText(/Needs you/)).toBeNull();
  const live = screen
    .getByRole("heading", { level: 2, name: "Still happening" })
    .closest("section") as HTMLElement;
  expect(live).toHaveTextContent("1 issue");
  expect(live.querySelector(".lhead-line")).toHaveTextContent(
    "Seen in the last hour. The digest covers them.",
  );
  // The title is the verdict, with no dot on a quiet day.
  const title = screen.getByRole("heading", { level: 1 });
  expect(title).toHaveTextContent(/^Nothing needs you\.$/);
  expect(document.querySelector(".ihead-dot")).toBeNull();
  expect(document.title).toMatch(/^(\(\d+\) )?Issues · Panoptes$/);
  // A quiet day has no amber on the page.
  expect(document.querySelector(".igroup.needs")).toBeNull();
});

test("the title is the verdict, with the amber dot when issues need the owner", async () => {
  open(
    byBucket({
      needs: [row({ id: 1, title: "Loop", hard_rule: true }), row({ id: 2 })],
      live: [row({ id: 3, title: "Live one", status: "open" })],
    }),
    "/issues",
  );
  await rowWords("Loop");
  expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(
    /^2 issues need you\.$/,
  );
  expect(document.querySelector(".ihead h1 .ihead-dot")).not.toBeNull();
});

test("the groups that hold anything are jump links in order, Needs you left out", async () => {
  open(
    byBucket({
      needs: [row({ id: 1, title: "Loop" })],
      live: [row({ id: 2, title: "Live one", status: "open" })],
      stopped: [row({ id: 3, title: "Stopped one", status: "open" })],
      aside: [row({ id: 4, title: "Aside one", status: "open" })],
    }),
    "/issues",
  );
  await rowWords("Loop");
  const jumps = document.querySelector(".ihead-jumps") as HTMLElement;
  expect(
    within(jumps)
      .getAllByRole("link")
      .map((a) => a.textContent),
  ).toEqual(["1 still happening", "1 stopped", "1 set aside"]);
});

test("a jump moves focus to its group's heading", async () => {
  open(
    byBucket({
      live: [row({ id: 2, title: "Live one", status: "open" })],
      wait: [row({ id: 3, title: "Waiting one", status: "open" })],
    }),
    "/issues",
  );
  await rowWords("Live one");
  fireEvent.click(screen.getByRole("link", { name: "1 can wait" }));
  expect(document.activeElement).toBe(
    screen.getByRole("heading", { level: 2, name: "Can wait" }),
  );
  // The address keeps the filters, not an anchor.
  expect(window.location.hash).toBe("");
});

const LOOKED = new Date(2026, 10, 19, 18, 4).getTime();

function withTotals(
  base: (call: Call) => Reply,
  more: Body,
): (call: Call) => Reply {
  return (call) => {
    const body = base(call).body as Body;
    return { body: { ...body, totals: { ...(body.totals as Body), ...more } } };
  };
}

test("the list asks for the counts since that look, on one of its reads", async () => {
  const fetched = open(
    withTotals(
      byBucket({ live: [row({ id: 2, title: "Live one", status: "open" })] }),
      { since: { needs: 2, new: 1, stopped: 2 } },
    ),
    "/issues",
    streamsDashboard(),
    { "POST /api/issues/looked": { body: { since_ms: LOOKED } } },
  );
  await rowWords("Live one");
  const reads = fetched.to("GET /api/issues").map(query);
  expect(reads.filter((q) => q.since === String(LOOKED))).toHaveLength(1);
  expect(reads.filter((q) => q.since !== undefined)).toHaveLength(1);
  expect(
    (await screen.findByText(/^Since you last looked/)).textContent,
  ).toMatch(/: 2 need you, 1 is new and 2 have stopped\.$/);
});

test("there is no since line on the first visit", async () => {
  const fetched = open(
    byBucket({ live: [row({ id: 2, title: "Live one", status: "open" })] }),
    "/issues",
    streamsDashboard(),
    { "POST /api/issues/looked": { body: { since_ms: null } } },
  );
  await rowWords("Live one");
  expect(document.querySelector(".ihead-since")).toBeNull();
  expect(
    fetched.to("GET /api/issues").some((c) => query(c).since !== undefined),
  ).toBe(false);
});

test("a look that moves since reads the list again, but not while a row is ticked", async () => {
  const later = LOOKED + 3 * 60 * MIN;
  const fetched = open(
    byBucket({ live: [row({ id: 2, title: "Live one", status: "open" })] }),
    "/issues",
    streamsDashboard(),
    {
      "POST /api/issues/looked": [
        { body: { since_ms: LOOKED } },
        { body: { since_ms: later } },
      ],
    },
  );
  const sinceReads = () =>
    fetched
      .to("GET /api/issues")
      .filter((c) => query(c).since === String(later));
  await rowWords("Live one");
  fireEvent.click(screen.getByRole("checkbox", { name: "Select Live one" }));
  document.dispatchEvent(new Event("visibilitychange"));
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/looked")).toHaveLength(2);
  });
  await new Promise((resolve) => setTimeout(resolve, 20));
  expect(sinceReads()).toHaveLength(0);
  // Once the tick is taken off, the read that waited is made.
  fireEvent.click(screen.getByRole("checkbox", { name: "Select Live one" }));
  await waitFor(() => {
    expect(sinceReads()).toHaveLength(1);
  });
});

test("a list read under an old look is read again for the new one", async () => {
  const later = LOOKED + 3 * 60 * MIN;
  const fetched = open(
    byBucket({ live: [row({ id: 2, title: "Live one", status: "open" })] }),
    "/issues",
    streamsDashboard(),
    {
      "POST /api/issues/looked": [
        { body: { since_ms: LOOKED } },
        { body: { since_ms: later } },
      ],
    },
  );
  // The first reads are held until the second look has been answered.
  const stubbed = globalThis.fetch;
  let release = () => {};
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  let held = 0;
  vi.stubGlobal("fetch", (input: string, init?: RequestInit) => {
    if (input.startsWith("/api/issues?") && held >= 0) {
      held += 1;
      return gate.then(() => stubbed(input, init));
    }
    return stubbed(input, init);
  });
  await waitFor(() => {
    expect(held).toBeGreaterThan(0);
  });
  document.dispatchEvent(new Event("visibilitychange"));
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/looked")).toHaveLength(2);
  });
  held = -1;
  release();
  await rowWords("Live one");
  await waitFor(() => {
    expect(
      fetched
        .to("GET /api/issues")
        .some((c) => query(c).since === String(later)),
    ).toBe(true);
  });
});

test("the head keeps its verdict, groups, since line and band through a read", async () => {
  open(
    withTotals(
      byBucket({
        needs: [row({ id: 3, title: "Need one", hard_rule: true })],
        live: [row({ id: 2, title: "Live one", status: "open" })],
      }),
      { since: { needs: 1, new: 0, stopped: 0 }, suggestions: 3 },
    ),
    "/issues",
    streamsDashboard(),
    { "POST /api/issues/looked": { body: { since_ms: LOOKED } } },
  );
  await rowWords("Live one");
  const verdict = screen.getByRole("heading", { level: 1 }).textContent;
  expect(verdict).toMatch(/need/);
  await screen.findByText(/^Since you last looked/);
  // The next reads are held, so that the page is caught while it reads.
  const stubbed = globalThis.fetch;
  vi.stubGlobal("fetch", (input: string, init?: RequestInit) =>
    input.startsWith("/api/issues?")
      ? new Promise<Response>(() => {})
      : stubbed(input, init),
  );
  chooseType("Errors");
  await waitFor(() => {
    expect(document.querySelector(".lrow")).toBeNull();
  });
  expect(screen.getByRole("heading", { level: 1 }).textContent).toBe(verdict);
  expect(document.querySelectorAll(".ihead-jumps a")).toHaveLength(1);
  expect(screen.getByText(/^Since you last looked/)).toBeInTheDocument();
  expect(document.querySelector(".suggest-band")).not.toBeNull();
});

test("the page looks on arrival and when its tab is shown again", async () => {
  const fetched = open(
    byBucket({ live: [row({ id: 2, title: "Live one", status: "open" })] }),
    "/issues",
    streamsDashboard(),
    { "POST /api/issues/looked": { body: { since_ms: LOOKED } } },
  );
  await rowWords("Live one");
  expect(fetched.to("POST /api/issues/looked")).toHaveLength(1);
  document.dispatchEvent(new Event("visibilitychange"));
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/looked")).toHaveLength(2);
  });
});

test("a row first seen since the look says New since you looked", async () => {
  open(
    byBucket({
      live: [
        row({
          id: 2,
          title: "Fresh one",
          status: "open",
          first_seen_ms: Date.now() - 5 * MIN,
        }),
        row({
          id: 3,
          title: "Old one",
          status: "open",
          first_seen_ms: LOOKED - 60 * MIN,
        }),
      ],
    }),
    "/issues",
    streamsDashboard(),
    { "POST /api/issues/looked": { body: { since_ms: LOOKED } } },
  );
  expect(await rowWords("Fresh one")).toHaveTextContent("New since you looked");
  expect(await rowWords("Old one")).not.toHaveTextContent(
    "New since you looked",
  );
});

test("a need first seen since the look is counted as a need, and its row does not say it is new", async () => {
  open(
    byBucket({
      needs: [
        row({
          id: 2,
          title: "Fresh need",
          hard_rule: true,
          first_seen_ms: Date.now() - 5 * MIN,
        }),
      ],
    }),
    "/issues",
    streamsDashboard(),
    { "POST /api/issues/looked": { body: { since_ms: LOOKED } } },
  );
  expect(await rowWords("Fresh need")).not.toHaveTextContent(
    "New since you looked",
  );
});

test("a row set aside, or grouped by host in needs, does not say it is new", async () => {
  const fresh = Date.now() - 5 * MIN;
  const rows = {
    needs: [
      row({
        id: 4,
        title: "Fresh need",
        hard_rule: true,
        first_seen_ms: fresh,
      }),
    ],
    live: [row({ id: 2, title: "Fresh live", first_seen_ms: fresh })],
    aside: [
      row({ id: 3, title: "Fresh aside", muted: true, first_seen_ms: fresh }),
    ],
  };
  open(byBucket(rows), "/issues?group=host", streamsDashboard(), {
    "POST /api/issues/looked": { body: { since_ms: LOOKED } },
  });
  expect(await rowWords("Fresh live")).toHaveTextContent(
    "New since you looked",
  );
  expect(await rowWords("Fresh need")).not.toHaveTextContent(
    "New since you looked",
  );
  expect(await rowWords("Fresh aside")).not.toHaveTextContent(
    "New since you looked",
  );
});

test("a list of resolved issues has no since line and no row says it is new", async () => {
  open(
    withTotals(
      () =>
        page([
          row({
            id: 2,
            title: "Fresh resolved",
            status: "resolved",
            bucket: null,
            first_seen_ms: Date.now() - 5 * MIN,
          }),
        ]),
      { since: { needs: 2, new: 1, stopped: 2 } },
    ),
    "/issues?status=resolved",
    streamsDashboard(),
    { "POST /api/issues/looked": { body: { since_ms: LOOKED } } },
  );
  expect(await rowWords("Fresh resolved")).not.toHaveTextContent(
    "New since you looked",
  );
  expect(screen.queryByText(/^Since you last looked/)).toBeNull();
});

test("the band shows while suggestions wait and links to the review with the list's filters", async () => {
  open(
    withTotals(
      byBucket({ live: [row({ id: 2, title: "Live one", status: "open" })] }),
      { suggestions: 3 },
    ),
    "/issues?source=3&type=error",
  );
  await rowWords("Live one");
  expect(document.querySelector(".suggest-band b")).toHaveTextContent(
    "3 suggestions are waiting.",
  );
  expect(screen.getByRole("link", { name: "Review them" })).toHaveAttribute(
    "href",
    "/issues/review?source=3&type=error",
  );
});

test("the band reads 1 suggestion is waiting for one, and is gone at zero", async () => {
  let n = 1;
  open(
    (call) =>
      withTotals(
        byBucket({
          live: [row({ id: 2, title: "Live one", status: "open" })],
        }),
        { suggestions: n },
      )(call),
    "/issues",
  );
  await rowWords("Live one");
  expect(document.querySelector(".suggest-band b")).toHaveTextContent(
    /^1 suggestion is waiting\.$/,
  );
  n = 0;
  window.dispatchEvent(new Event("focus"));
  await waitFor(() => {
    expect(document.querySelector(".suggest-band")).toBeNull();
  });
});

test("Add a filter shows the stream and severity picks, and Fewer filters hides them", async () => {
  open(() => page([row()]));
  await rowWords("Device not responding");
  const sentence = document.querySelector(".itools .sentence") as HTMLElement;
  expect(within(sentence).queryByLabelText("Stream")).toBeNull();
  expect(within(sentence).queryByLabelText("Severity")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Add a filter" }));
  expect(within(sentence).getByLabelText("Stream")).toHaveClass("pick");
  expect(within(sentence).getByLabelText("Severity")).toHaveClass("pick");
  expect(selectsOutOfSystem()).toEqual([]);
  fireEvent.click(screen.getByRole("button", { name: "Fewer filters" }));
  expect(within(sentence).queryByLabelText("Stream")).toBeNull();
  expect(
    screen.getByRole("button", { name: "Add a filter" }),
  ).toBeInTheDocument();
});

test("with a filter set its picks show from the start and there is no button", async () => {
  open(() => page([]), "/issues?severity=alert&group=none");
  await screen.findByText("No open issues match these filters.");
  expect(screen.getByLabelText("Severity")).toHaveValue("alert");
  expect(screen.getByLabelText("Stream")).toHaveValue("");
  expect(document.querySelector(".add-filter")).toBeNull();
});

test("the search field reads Search issues", async () => {
  open(() => page([row()]));
  await rowWords("Device not responding");
  const field = screen.getByLabelText("Search issues");
  expect(field).toHaveAttribute("placeholder", "Search issues");
  // The filters are a search landmark with a name.
  expect(screen.getByRole("search", { name: "Filter the issues" })).toHaveClass(
    "itools",
  );
  expect(field.closest("label")).toHaveClass("searchbox");
});

test("streams not read are said at the end of Needs you, with the way to the hosts", async () => {
  open((call) => {
    const reply = byBucket({ live: [row({ status: "open" })] })(call);
    const body = reply.body as Body;
    return {
      body: { ...body, totals: { ...(body.totals as Body), unread: 2 } },
    };
  }, "/issues");
  const link = await screen.findByRole("link", {
    name: "2 streams have not been read yet",
  });
  expect(link).toHaveAttribute("href", "/hosts");
});

test("show more reads the group's next rows after its cursor and skips one already shown", async () => {
  const first = Array.from({ length: 10 }, (_, i) =>
    row({ id: 100 - i, title: `Live ${String(i)}`, status: "open" }),
  );
  const fetched = open((call) => {
    const q = query(call);
    if (q.bucket !== "live") {
      return page([], {
        cursor: null,
        totals: {
          ...TOTALS,
          buckets: { needs: 0, live: 12, wait: 0, stopped: 0, aside: 0 },
        },
      });
    }
    const totals = {
      ...TOTALS,
      buckets: { needs: 0, live: 12, wait: 0, stopped: 0, aside: 0 },
    };
    if (q.after === "c1") {
      // The first row again, as a pass moved it, then two new ones.
      return page(
        [
          first[0] as Body,
          row({ id: 50, title: "Live 10", status: "open" }),
          row({ id: 49, title: "Live 11", status: "open" }),
        ],
        { cursor: null, totals },
      );
    }
    return page(first, { cursor: "c1", totals });
  }, "/issues");
  await rowWords("Live 9");
  press("Show 2 more");
  await rowWords("Live 11");
  const asked = fetched
    .to("GET /api/issues")
    .map(query)
    .find((q) => q.after === "c1");
  expect(asked).toMatchObject({ bucket: "live", after: "c1", limit: "50" });
  expect(document.querySelectorAll('[data-issue="100"]')).toHaveLength(1);
  expect(screen.queryByRole("button", { name: /^Show \d+ more$/ })).toBeNull();
});

test("set aside is read only when it is opened", async () => {
  const fetched = open(
    byBucket({
      live: [row({ id: 1, title: "Live one", status: "open" })],
      aside: [row({ id: 2, title: "Muted one", status: "open", muted: true })],
    }),
    "/issues",
  );
  await rowWords("Live one");
  const aside = screen
    .getByRole("heading", { level: 2, name: "Set aside" })
    .closest("section") as HTMLElement;
  expect(aside).toHaveTextContent(
    "Judged harmless, muted, or on a host you turned off. They never alert.",
  );
  expect(
    fetched.to("GET /api/issues").map((c) => query(c).bucket),
  ).not.toContain("aside");
  expect(within(aside).queryByRole("link")).toBeNull();
  fireEvent.click(within(aside).getByRole("button", { name: "Show them" }));
  await rowWords("Muted one");
});

test("shows the empty sentence when every group is empty", async () => {
  open(byBucket({}), "/issues?type=error");
  expect(
    await screen.findByText("No open issues match these filters."),
  ).toBeInTheDocument();
  // Nothing needs the owner and nothing is out of reach: no Needs you line.
  expect(document.querySelector(".needs-empty")).toBeNull();
});

test("coming back to the tab reads the groups again, but not while a row is ticked", async () => {
  let reads = 0;
  open((call) => {
    if (query(call).bucket === "live") reads += 1;
    return byBucket({
      live: [row({ id: 1, title: "Live one", status: "open" })],
    })(call);
  }, "/issues");
  await rowWords("Live one");
  expect(reads).toBe(1);
  fireEvent.focus(window);
  await waitFor(() => {
    expect(reads).toBe(2);
  });
  fireEvent.click(screen.getByRole("checkbox", { name: "Select Live one" }));
  fireEvent.focus(window);
  await new Promise((resolve) => setTimeout(resolve, 20));
  expect(reads).toBe(2);
  // Once the tick is taken off, the read that waited is made.
  fireEvent.click(screen.getByRole("checkbox", { name: "Select Live one" }));
  await waitFor(() => {
    expect(reads).toBe(3);
  });
});

test("coming back from an issue, each group reads as many rows as it showed", async () => {
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/dashboard": streamsDashboard(),
      "GET /api/issues": byBucket({ live: [row({ status: "open" })] }),
    }),
  );
  window.history.replaceState(
    {
      scroll: 0,
      rows: 70,
      cards: { live: 60, wait: 10, needs: 10, stopped: 10 },
    },
    "",
    "/issues",
  );
  render(<App />);
  await rowWords("Device not responding");
  const live = fetched
    .to("GET /api/issues")
    .map(query)
    .find((q) => q.bucket === "live");
  expect(live?.limit).toBe("60");
});

// --- clearing a group -----------------------------------------------------------------------

function stoppedRows(ids: number[], status = "open"): Body[] {
  return ids.map((id) =>
    row({ id, title: `Stopped ${String(id)}`, status, severity: "digest" }),
  );
}

function stoppedPages(pages: Body[][], total: number): (call: Call) => Reply {
  const totals = {
    ...TOTALS,
    unread: 0,
    buckets: { needs: 0, live: 0, wait: 0, stopped: total, aside: 0 },
    next_digest_ms: null,
  };
  return (call) => {
    const q = query(call);
    if (q.bucket !== "stopped") return page([], { cursor: null, totals });
    const at = q.after === undefined ? 0 : Number(q.after.slice(1));
    return page(pages[at] ?? [], {
      cursor: at + 1 < pages.length ? `p${String(at + 1)}` : null,
      totals,
    });
  };
}

test("resolve all reads the whole group, asks first and resolves each in order", async () => {
  const fetched = open(
    stoppedPages([stoppedRows([1, 2]), stoppedRows([3])], 3),
    "/issues",
    streamsDashboard(),
    {
      "POST /api/issues/1/resolve": {
        body: row({ id: 1, status: "resolved" }),
      },
      "POST /api/issues/2/resolve": {
        body: row({ id: 2, status: "resolved" }),
      },
      "POST /api/issues/3/resolve": {
        body: row({ id: 3, status: "resolved" }),
      },
    },
  );
  await rowWords("Stopped 1");
  press("Resolve all 3");
  const box = (
    await screen.findByRole("heading", { name: "Resolve 3 stopped issues?" })
  ).closest(".confirm") as HTMLElement;
  expect(box).toHaveTextContent(
    "Any that come back will open again and say so.",
  );
  expect(fetched.to("POST /api/issues/1/resolve")).toHaveLength(0);
  fireEvent.click(within(box).getByRole("button", { name: "Resolve them" }));
  await waitFor(() => {
    expect(posted(fetched).map((c) => c.path)).toEqual([
      "/api/issues/1/resolve",
      "/api/issues/2/resolve",
      "/api/issues/3/resolve",
    ]);
  });
  expect(
    await screen.findByText("Resolved 3.", { selector: ".result" }),
  ).toBeInTheDocument();
});

test("resolve all skips what is already resolved", async () => {
  open(
    stoppedPages([[...stoppedRows([1]), ...stoppedRows([2], "resolved")]], 2),
    "/issues",
    streamsDashboard(),
    {
      "POST /api/issues/1/resolve": {
        body: row({ id: 1, status: "resolved" }),
      },
    },
  );
  await rowWords("Stopped 1");
  press("Resolve all 2");
  const box = (
    await screen.findByRole("heading", { name: "Resolve 2 stopped issues?" })
  ).closest(".confirm") as HTMLElement;
  fireEvent.click(within(box).getByRole("button", { name: "Resolve them" }));
  expect(
    await screen.findByText("Resolved 1. 1 skipped.", { selector: ".result" }),
  ).toBeInTheDocument();
});

test("cancelling resolve all sends nothing", async () => {
  const fetched = open(stoppedPages([stoppedRows([1])], 1), "/issues");
  await rowWords("Stopped 1");
  press("Resolve all 1");
  const box = (
    await screen.findByRole("heading", { name: "Resolve 1 stopped issue?" })
  ).closest(".confirm") as HTMLElement;
  fireEvent.click(within(box).getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("heading", { name: /stopped issue/ })).toBeNull();
  expect(posted(fetched)).toHaveLength(0);
});

test("resolve all says when only the first thousand are taken", async () => {
  const pages = Array.from({ length: 21 }, (_, p) =>
    stoppedRows(Array.from({ length: 50 }, (_, i) => 10_000 + p * 50 + i)),
  );
  open(stoppedPages(pages, 1050), "/issues");
  await rowWords("Stopped 10000");
  press("Resolve all 1,050");
  const box = (
    await screen.findByRole("heading", {
      name: "Resolve 1,000 stopped issues?",
    })
  ).closest(".confirm") as HTMLElement;
  expect(box).toHaveTextContent("Only the first 1,000 are resolved.");
});

test("add suggested ignore rules lists exactly those patterns and adds each", async () => {
  const aside = [
    row({
      id: 1,
      title: "Noisy a",
      status: "open",
      severity: "ignore",
      action: "ignore_pattern",
    }),
    row({
      id: 2,
      title: "Noisy b",
      status: "open",
      severity: "ignore",
      action: "ignore_pattern",
    }),
    row({ id: 3, title: "Muted c", status: "open", muted: true }),
  ];
  const fetched = open(byBucket({ aside }), "/issues", streamsDashboard(), {
    "POST /api/issues/1/ignore": { body: row({ id: 1, status: "resolved" }) },
    "POST /api/issues/2/ignore": { body: row({ id: 2, status: "resolved" }) },
  });
  await screen.findByRole("heading", { level: 2, name: "Set aside" });
  // Counted by the hub, so offered before the group is read.
  press("Add 2 suggested ignore rules");
  const box = (
    await screen.findByRole("heading", { name: "Add 2 ignore rules?" })
  ).closest(".confirm") as HTMLElement;
  expect(box).toHaveTextContent("Noisy a");
  expect(box).toHaveTextContent("Noisy b");
  expect(box).not.toHaveTextContent("Muted c");
  fireEvent.click(within(box).getByRole("button", { name: "Add the rules" }));
  await waitFor(() => {
    expect(posted(fetched).map((c) => c.path)).toEqual([
      "/api/issues/1/ignore",
      "/api/issues/2/ignore",
    ]);
  });
});

test("set aside offers no rules when none are suggested", async () => {
  open(
    byBucket({
      aside: [row({ id: 3, title: "Muted c", status: "open", muted: true })],
    }),
    "/issues",
  );
  const card = (
    await screen.findByRole("heading", { level: 2, name: "Set aside" })
  ).closest("section") as HTMLElement;
  fireEvent.click(within(card).getByRole("button", { name: "Show them" }));
  await rowWords("Muted c");
  expect(
    screen.queryByRole("button", { name: /suggested ignore rules/ }),
  ).toBeNull();
});

// --- after review ---------------------------------------------------------------------------

test("a need with relatives in another group is its own row, not a fold of theirs", async () => {
  const key = "topic:tunnel";
  const needs = [
    row({
      id: 1,
      title: "Need X",
      hard_rule: true,
      status: "open",
      topic: "Tunnel",
      related: 2,
      fold: key,
    }),
  ];
  const live = [
    row({
      id: 2,
      title: "Live A",
      status: "open",
      topic: "Tunnel",
      related: 2,
      fold: key,
    }),
    row({
      id: 3,
      title: "Live B",
      status: "open",
      topic: "Tunnel",
      related: 2,
      fold: key,
    }),
  ];
  const totals = {
    ...TOTALS,
    unread: 0,
    buckets: { needs: 1, live: 2, wait: 0, stopped: 0, aside: 0 },
    next_digest_ms: null,
  };
  open((call) => {
    const b = query(call).bucket;
    if (b === "needs") return page(needs, { cursor: null, totals, folds: [] });
    if (b === "live") {
      return page(live, {
        cursor: null,
        totals,
        folds: [{ key, label: "Tunnel", count: 2, hosts: 1 }],
      });
    }
    return page([], { cursor: null, totals });
  }, "/issues");
  // The need is a row of its own under Needs you.
  await foldWords(key);
  const need = document.querySelector('li[data-issue="1"]') as HTMLElement;
  expect(need.closest("section")).toHaveTextContent("Needs you");
  expect(need.parentElement?.closest("li")).toBeNull();
  expect(need).toBeVisible();
});

test("hosts out of reach before their issue is raised are said under Needs you", async () => {
  open((call) => {
    const reply = byBucket({ live: [row({ status: "open" })] })(call);
    const body = reply.body as Body;
    return {
      body: { ...body, totals: { ...(body.totals as Body), down: 1 } },
    };
  }, "/issues");
  const link = await screen.findByRole("link", {
    name: "1 host cannot be reached",
  });
  expect(link).toHaveAttribute("href", "/hosts");
  expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(
    /^1 needs you\.$/,
  );
  // The quiet line below, kept as built, holds the link.
  expect(link.closest(".needs-empty")).toHaveTextContent(
    "Needs you · 1 host cannot be reached",
  );
  // Something needs the owner, so the title has its amber dot.
  expect(document.querySelector(".ihead h1 .ihead-dot")).not.toBeNull();
});

test("resolve all acts only on what is still stopped when it is confirmed", async () => {
  let reads = 0;
  const totals = {
    ...TOTALS,
    unread: 0,
    buckets: { needs: 0, live: 0, wait: 0, stopped: 3, aside: 0 },
    next_digest_ms: null,
  };
  const fetched = open(
    (call) => {
      const q = query(call);
      if (q.bucket !== "stopped") return page([], { cursor: null, totals });
      if (q.limit === "50") reads += 1;
      // By the time the owner confirms, a pass has seen 2 again.
      const ids = reads >= 2 ? [1, 3] : [1, 2, 3];
      return page(stoppedRows(ids), { cursor: null, totals });
    },
    "/issues",
    streamsDashboard(),
    {
      "POST /api/issues/1/resolve": {
        body: row({ id: 1, status: "resolved" }),
      },
      "POST /api/issues/3/resolve": {
        body: row({ id: 3, status: "resolved" }),
      },
    },
  );
  await rowWords("Stopped 1");
  press("Resolve all 3");
  const box = (
    await screen.findByRole("heading", { name: "Resolve 3 stopped issues?" })
  ).closest(".confirm") as HTMLElement;
  fireEvent.click(within(box).getByRole("button", { name: "Resolve them" }));
  expect(
    await screen.findByText("Resolved 2. 1 skipped.", { selector: ".result" }),
  ).toBeInTheDocument();
  expect(posted(fetched).map((c) => c.path)).toEqual([
    "/api/issues/1/resolve",
    "/api/issues/3/resolve",
  ]);
});

test("copy details writes to the clipboard within the click, as Safari needs", async () => {
  const write = vi.fn<(items: unknown[]) => Promise<void>>(() =>
    Promise.resolve(),
  );
  class Item {
    constructor(public items: Record<string, Promise<Blob>>) {}
  }
  vi.stubGlobal("ClipboardItem", Item);
  Object.defineProperty(navigator, "clipboard", {
    value: { write, writeText: vi.fn() },
    configurable: true,
  });
  ungrouped([row({ id: 7, title: "fix me", status: "open", action: "fix" })], {
    "GET /api/issues/7": {
      body: { ...row({ id: 7 }), agent_details: "The details." },
    },
  });
  const button = (await findRow("fix me")).querySelector(
    ".lrow-suggest",
  ) as HTMLElement;
  fireEvent.click(button);
  // Asked for at once, with the text still on its way.
  expect(write).toHaveBeenCalledTimes(1);
  const [item] = write.mock.calls[0]?.[0] as Item[];
  const blob = await (item as Item).items["text/plain"];
  expect(await blob?.text()).toBe("The details.");
  vi.unstubAllGlobals();
});

// --- the minors ---------------------------------------------------------------------------

test("a group with more to read but none counted says Show more", async () => {
  const rows = Array.from({ length: 10 }, (_, i) =>
    row({ id: 100 - i, title: `Live ${String(i)}`, status: "open" }),
  );
  const totals = {
    ...TOTALS,
    unread: 0,
    buckets: { needs: 0, live: 10, wait: 0, stopped: 0, aside: 0 },
    next_digest_ms: null,
  };
  open(
    (call) =>
      query(call).bucket === "live"
        ? page(rows, { cursor: "c1", totals })
        : page([], { cursor: null, totals }),
    "/issues",
  );
  await rowWords("Live 9");
  expect(screen.getByRole("button", { name: "Show more" })).toBeInTheDocument();
});

test("a row shown by show more in one group leaves the group it was in", async () => {
  const totals = {
    ...TOTALS,
    unread: 0,
    buckets: { needs: 0, live: 1, wait: 11, stopped: 0, aside: 0 },
    next_digest_ms: null,
  };
  const moved = row({ id: 5, title: "Aged one", status: "open" });
  open((call) => {
    const q = query(call);
    if (q.bucket === "live") return page([moved], { cursor: null, totals });
    if (q.bucket === "wait") {
      // As the hub does, a page holds as many rows as were asked for while
      // more remain.
      return q.after === "w1"
        ? page([moved], { cursor: null, totals })
        : page(
            Array.from({ length: Number(q.limit) }, (_, i) =>
              row({
                id: 20 + i,
                title: `Waiting ${String(i)}`,
                status: "open",
              }),
            ),
            { cursor: "w1", totals },
          );
    }
    return page([], { cursor: null, totals });
  }, "/issues");
  await rowWords("Waiting 9");
  press(/^Show \d+ more$/);
  await waitFor(() => {
    const wait = screen
      .getByRole("heading", { level: 2, name: "Can wait" })
      .closest("section") as HTMLElement;
    expect(within(wait).queryByText("Aged one")).not.toBeNull();
  });
  expect(document.querySelectorAll('[data-issue="5"]')).toHaveLength(1);
});

test("closing a row's menu makes the read that waited for it", async () => {
  let reads = 0;
  open((call) => {
    if (query(call).bucket === "live") reads += 1;
    return byBucket({
      live: [
        row({
          id: 1,
          title: "Live one",
          status: "open",
          action: "ignore_pattern",
        }),
      ],
    })(call);
  }, "/issues");
  await rowWords("Live one");
  const li = rowOf("Live one");
  fireEvent.click(li.querySelector(".lrow-suggest") as HTMLElement);
  fireEvent.focus(window);
  await new Promise((resolve) => setTimeout(resolve, 20));
  expect(reads).toBe(1);
  fireEvent.keyDown(li.querySelector(".confirm") as HTMLElement, {
    key: "Escape",
  });
  expect(li.querySelector(".confirm")).toBeNull();
  expect(document.activeElement).toBe(li.querySelector(".lrow-suggest"));
  await waitFor(() => {
    expect(reads).toBe(2);
  });
});

test("a row says it is still happening by the hub's clock", async () => {
  const now = Date.now();
  open((call) => {
    const reply = byBucket({
      live: [
        row({
          id: 1,
          title: "Clock one",
          status: "open",
          last_seen_ms: now - 90 * MIN,
        }),
      ],
    })(call);
    return { body: { ...(reply.body as Body), now_ms: now - 2 * H } };
  }, "/issues");
  await rowWords("Clock one");
  // Seen half an hour before the hub's clock, so its rate, not "Last … ago".
  expect(rowOf("Clock one").querySelector(".lrow-rate")).toHaveTextContent(
    "1 in 24 h",
  );
});

test("coming back to a group longer than the hub reads at once reads it in pages", async () => {
  const totals = {
    ...TOTALS,
    unread: 0,
    buckets: { needs: 0, live: 260, wait: 0, stopped: 0, aside: 0 },
    next_digest_ms: null,
  };
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/dashboard": streamsDashboard(),
      "GET /api/issues": (call) => {
        const q = query(call);
        if (q.bucket !== "live") return page([], { cursor: null, totals });
        const start = q.after === undefined ? 0 : 200;
        const n = Number(q.limit);
        return page(
          Array.from({ length: n }, (_, i) =>
            row({
              id: 10_000 - start - i,
              title: `Row ${String(start + i)}`,
              status: "open",
            }),
          ),
          { cursor: start === 0 ? "l200" : null, totals },
        );
      },
    }),
  );
  window.history.replaceState(
    {
      scroll: 0,
      rows: 290,
      cards: { needs: 10, live: 260, wait: 10, stopped: 10 },
    },
    "",
    "/issues",
  );
  render(<App />);
  await rowWords("Row 259");
  const live = fetched
    .to("GET /api/issues")
    .map(query)
    .filter((q) => q.bucket === "live");
  expect(live.map((q) => [q.limit, q.after])).toEqual([
    ["200", undefined],
    ["60", "l200"],
  ]);
});

test("only the first page of the first group's read asks for what changed since the look", async () => {
  const totals = {
    ...TOTALS,
    unread: 0,
    buckets: { needs: 0, live: 260, wait: 0, stopped: 0, aside: 0 },
    next_digest_ms: null,
  };
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/dashboard": streamsDashboard(),
      "POST /api/issues/looked": { body: { since_ms: LOOKED } },
      "GET /api/issues": (call) => {
        const q = query(call);
        const counted = {
          ...totals,
          ...(q.since === undefined
            ? {}
            : { since: { needs: 0, new: 2, stopped: 0 } }),
        };
        const start = q.after === undefined ? 0 : 200;
        const n = Number(q.limit);
        return page(
          Array.from({ length: n }, (_, i) =>
            row({
              id: 10_000 - start - i,
              title: `Row ${String(start + i)}`,
              status: "open",
            }),
          ),
          { cursor: start === 0 ? "l200" : null, totals: counted },
        );
      },
    }),
  );
  window.history.replaceState(
    { scroll: 0, rows: 260, cards: { live: 260 } },
    "",
    "/issues",
  );
  render(<App />);
  await rowWords("Row 259");
  const reads = fetched.to("GET /api/issues").map(query);
  expect(reads.map((q) => [q.after, q.since])).toEqual([
    [undefined, String(LOOKED)],
    ["l200", undefined],
  ]);
  expect(
    (await screen.findByText(/^Since you last looked/)).textContent,
  ).toMatch(/2 are new/);
});

test("an issue resolved before the request came is counted as skipped", async () => {
  open(stoppedPages([stoppedRows([1, 2])], 2), "/issues", streamsDashboard(), {
    "POST /api/issues/1/resolve": {
      body: { ...row({ id: 1, status: "resolved" }), changed: true },
    },
    "POST /api/issues/2/resolve": {
      body: { ...row({ id: 2, status: "resolved" }), changed: false },
    },
  });
  await rowWords("Stopped 1");
  press("Resolve all 2");
  const box = (
    await screen.findByRole("heading", { name: "Resolve 2 stopped issues?" })
  ).closest(".confirm") as HTMLElement;
  fireEvent.click(within(box).getByRole("button", { name: "Resolve them" }));
  expect(
    await screen.findByText("Resolved 1. 1 skipped.", { selector: ".result" }),
  ).toBeInTheDocument();
});

test("show more after the hub has read again reads the group afresh, not after its cursor", async () => {
  const attention = (last: number) => ({
    body: {
      needs: 0,
      suggestions: 0,
      last_run_ms: last,
      next_run_ms: Date.now() + 10 * 60_000,
      interval_seconds: 300,
    },
  });
  const totals = {
    ...TOTALS,
    unread: 0,
    buckets: { needs: 0, live: 30, wait: 0, stopped: 0, aside: 0 },
    next_digest_ms: null,
  };
  const fetched = open(
    (call) => {
      const q = query(call);
      if (q.bucket !== "live") return page([], { cursor: null, totals });
      return page(
        Array.from({ length: Math.min(30, Number(q.limit)) }, (_, i) =>
          row({ id: 500 - i, title: `Live ${String(i)}`, status: "open" }),
        ),
        { cursor: Number(q.limit) < 30 ? "c" : null, totals },
      );
    },
    "/issues",
    streamsDashboard(),
    { "GET /api/attention": [attention(1_000), attention(2_000)] },
  );
  await rowWords("Live 9");
  // Held by a tick, the hub reads again.
  fireEvent.click(
    screen.getAllByRole("checkbox", { name: /Select/ })[0] as HTMLElement,
  );
  fireEvent.focus(window);
  await waitFor(() => {
    expect(fetched.to("GET /api/attention").length).toBeGreaterThanOrEqual(2);
  });
  await new Promise((resolve) => setTimeout(resolve, 20));
  press(/^Show \d+ more$/);
  await rowWords("Live 29");
  const last = fetched
    .to("GET /api/issues")
    .map(query)
    .filter((q) => q.bucket === "live")
    .pop();
  expect(last).toMatchObject({ limit: "60" });
  expect(last?.after).toBeUndefined();
});

// --- reopening -----------------------------------------------------------------------------

function toast(): HTMLElement {
  const found = document.querySelector<HTMLElement>(".toaster .toast");
  if (found === null) throw new Error("No toast is shown");
  return found;
}

test("a resolve from a row is taken back by the toast's Undo", async () => {
  const fetched = ungrouped(
    [row({ id: 9, title: "Disk is slow", status: "open", action: "resolve" })],
    {
      "POST /api/issues/9/resolve": {
        body: { ...row({ id: 9, status: "resolved" }), changed: true },
      },
      "POST /api/issues/9/reopen": {
        body: { ...row({ id: 9, status: "open" }), changed: true },
      },
    },
  );
  const li = await findRow("Disk is slow");
  fireEvent.click(within(li).getByRole("button", { name: "Resolve" }));
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Resolved 1.");
  });
  fireEvent.click(within(toast()).getByRole("button", { name: "Undo" }));
  expect(
    await screen.findByText("Reopened 1.", { selector: ".result" }),
  ).toBeInTheDocument();
  expect(fetched.to("POST /api/issues/9/reopen")).toHaveLength(1);
});

test("resolve all is taken back by Undo for every issue it resolved", async () => {
  const fetched = open(
    stoppedPages([stoppedRows([1, 2])], 2),
    "/issues",
    streamsDashboard(),
    {
      "POST /api/issues/1/resolve": {
        body: { ...row({ id: 1, status: "resolved" }), changed: true },
      },
      "POST /api/issues/2/resolve": {
        body: { ...row({ id: 2, status: "resolved" }), changed: true },
      },
      "POST /api/issues/1/reopen": {
        body: { ...row({ id: 1, status: "open" }), changed: true },
      },
      "POST /api/issues/2/reopen": {
        body: { ...row({ id: 2, status: "open" }), changed: true },
      },
    },
  );
  await rowWords("Stopped 1");
  press("Resolve all 2");
  const box = (
    await screen.findByRole("heading", { name: "Resolve 2 stopped issues?" })
  ).closest(".confirm") as HTMLElement;
  fireEvent.click(within(box).getByRole("button", { name: "Resolve them" }));
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Resolved 2.");
  });
  fireEvent.click(within(toast()).getByRole("button", { name: "Undo" }));
  await waitFor(() => {
    expect(
      fetched.calls
        .filter((c) => c.path.endsWith("/reopen"))
        .map((c) => c.path),
    ).toEqual(["/api/issues/1/reopen", "/api/issues/2/reopen"]);
  });
});

test("a resolved row offers Reopen in place of Resolve and Mute", async () => {
  const fetched = open(
    () => page([row({ id: 9, title: "Old one", status: "resolved" })]),
    "/issues?status=resolved",
    streamsDashboard(),
    {
      "POST /api/issues/9/reopen": {
        body: { ...row({ id: 9, status: "open" }), changed: true },
      },
    },
  );
  const li = await findRow("Old one");
  expect(within(li).queryByRole("button", { name: "Resolve" })).toBeNull();
  expect(within(li).queryByRole("button", { name: /Mute/ })).toBeNull();
  fireEvent.click(within(li).getByRole("button", { name: "Reopen" }));
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/9/reopen")).toHaveLength(1);
  });
});

test("hovering a row shades the whole row, its tick box and actions included", () => {
  expect(css).toMatch(
    /\n\.lrow-main:hover \{[^}]*background: color-mix\(in srgb, var\(--sunk\) 70%, transparent\);/,
  );
  // The words are drawn on nothing of their own, so the shade is the row's.
  expect(css).not.toMatch(/\.lrow-words:hover/);
  expect(css).toMatch(/\n\.lrow-words \{[^}]*background: transparent;/);
});

test("the bar for ticked rows sits at the foot of the window", () => {
  expect(css).toMatch(/\n\.bulk-dock \{[^}]*position: fixed;[^}]*bottom:/);
});

// --- group actions --------------------------------------------------------------------------

test("a group's tick box selects every issue in it, those not yet shown too", async () => {
  const rows = Array.from({ length: 12 }, (_, i) =>
    row({ id: 300 - i, title: `Live ${String(i)}`, status: "open" }),
  );
  const totals = {
    ...TOTALS,
    unread: 0,
    buckets: { needs: 0, live: 12, wait: 0, stopped: 0, aside: 0 },
    next_digest_ms: null,
  };
  const fetched = open(
    (call) => {
      const q = query(call);
      if (q.bucket !== "live") return page([], { cursor: null, totals });
      const n = Number(q.limit);
      return page(rows.slice(0, n), {
        cursor: n < rows.length ? "c" : null,
        totals,
      });
    },
    "/issues",
    streamsDashboard(),
    Object.fromEntries(
      rows.map((r) => [
        `POST /api/issues/${String(r.id)}/resolve`,
        { body: { ...r, status: "resolved", changed: true } },
      ]),
    ),
  );
  await rowWords("Live 9");
  fireEvent.click(
    screen.getByRole("checkbox", {
      name: "Select every issue in Still happening",
    }),
  );
  const bar = await screen.findByRole("group", { name: "Selected issues" });
  await waitFor(() => {
    expect(bar).toHaveTextContent("12 selected");
  });
  fireEvent.click(within(bar).getByRole("button", { name: "Resolve" }));
  await waitFor(() => {
    expect(
      fetched.calls.filter((c) => c.path.endsWith("/resolve")),
    ).toHaveLength(12);
  });
});

test("ticking a group's box again clears it", async () => {
  open(
    byBucket({
      live: [
        row({ id: 1, title: "Live a", status: "open" }),
        row({ id: 2, title: "Live b", status: "open" }),
      ],
    }),
    "/issues",
  );
  await rowWords("Live a");
  const box = screen.getByRole("checkbox", {
    name: "Select every issue in Still happening",
  });
  fireEvent.click(box);
  await screen.findByRole("group", { name: "Selected issues" });
  fireEvent.click(box);
  await waitFor(() => {
    expect(screen.queryByRole("group", { name: "Selected issues" })).toBeNull();
  });
});

test("a fold's tick box selects all its issues without opening it", async () => {
  const key = "topic:tunnel";
  const members = [
    row({
      id: 1,
      title: "Tunnel a",
      status: "open",
      topic: "Tunnel",
      related: 2,
      fold: key,
    }),
    row({
      id: 2,
      title: "Tunnel b",
      status: "open",
      topic: "Tunnel",
      related: 2,
      fold: key,
    }),
  ];
  const third = row({
    id: 3,
    title: "Tunnel c",
    status: "open",
    topic: "Tunnel",
    related: 2,
    fold: key,
  });
  const fetched = open(
    (call) => {
      const q = query(call);
      if (q.topic === "Tunnel") return page([...members, third]);
      return byBucket(
        { live: members },
        { folds: [{ key, label: "Tunnel", count: 3, hosts: 1 }] },
      )(call);
    },
    "/issues",
    streamsDashboard(),
    Object.fromEntries(
      [...members, third].map((r) => [
        `POST /api/issues/${String(r.id as number)}/resolve`,
        { body: { ...r, status: "resolved", changed: true } },
      ]),
    ),
  );
  fireEvent.click(
    await screen.findByRole("checkbox", { name: "Select Tunnel" }),
  );
  const bar = await screen.findByRole("group", { name: "Selected issues" });
  await waitFor(() => {
    expect(bar).toHaveTextContent("3 selected");
  });
  fireEvent.click(within(bar).getByRole("button", { name: "Resolve" }));
  await waitFor(() => {
    expect(
      fetched.calls
        .filter((c) => c.path.endsWith("/resolve"))
        .map((c) => c.path),
    ).toEqual([
      "/api/issues/1/resolve",
      "/api/issues/2/resolve",
      "/api/issues/3/resolve",
    ]);
  });
});

test("grouped by host, a pattern on several hosts is a row under each host, not a fold", async () => {
  const key = "hosts:ERR registry query timed out";
  const title = "ERR registry query timed out";
  const members = [1, 2].map((id) =>
    row({
      id,
      title,
      status: "open",
      source: { id, name: `db-${String(id)}` },
      fold: key,
    }),
  );
  open(
    () => page(members, { folds: [{ key, label: title, count: 2, hosts: 2 }] }),
    "/issues?group=host",
  );
  await waitFor(() => {
    expect(document.querySelectorAll(".lrow[data-issue]")).toHaveLength(2);
  });
  expect(document.querySelector(`.lrow[data-fold="${key}"]`)).toBeNull();
  const groups = [...document.querySelectorAll(".igroup")];
  expect(groups).toHaveLength(2);
  for (const group of groups) {
    expect(group.querySelectorAll(".lrow[data-issue]")).toHaveLength(1);
  }
});

test("grouped by host, a topic across hosts is a row under each host, not a fold", async () => {
  const key = "topic:tunnel unavailable";
  const members = [1, 2].map((id) =>
    row({
      id,
      title: `ERR tunnel down id=${String(id)}`,
      topic: "Tunnel unavailable",
      status: "open",
      source: { id, name: `edge-${String(id)}` },
      fold: key,
    }),
  );
  open(
    () =>
      page(members, {
        folds: [{ key, label: "Tunnel unavailable", count: 2, hosts: 2 }],
      }),
    "/issues?group=host",
  );
  await waitFor(() => {
    expect(document.querySelectorAll(".lrow[data-issue]")).toHaveLength(2);
  });
  expect(document.querySelector(`.lrow[data-fold="${key}"]`)).toBeNull();
  const groups = [...document.querySelectorAll(".igroup")];
  expect(groups).toHaveLength(2);
  for (const group of groups) {
    expect(group.querySelectorAll(".lrow[data-issue]")).toHaveLength(1);
  }
});

test("grouped by host, a topic across hosts is not a fold with one member on the page", async () => {
  const key = "topic:tunnel unavailable";
  const member = row({
    id: 1,
    title: "ERR tunnel down",
    topic: "Tunnel unavailable",
    status: "open",
    source: { id: 1, name: "edge-1" },
    fold: key,
  });
  open(
    () =>
      page([member], {
        folds: [{ key, label: "Tunnel unavailable", count: 2, hosts: 2 }],
      }),
    "/issues?group=host",
  );
  await waitFor(() => {
    expect(document.querySelectorAll(".lrow[data-issue]")).toHaveLength(1);
  });
  expect(document.querySelector(`.lrow[data-fold="${key}"]`)).toBeNull();
});

test("ticking a hosts fold reads the members not shown by exact title, in its group under the filters", async () => {
  const key = "hosts:ERR registry query timed out";
  const title = "ERR registry query timed out";
  const shown = [1, 2].map((id) =>
    row({
      id,
      title,
      status: "open",
      source: { id, name: `db-${String(id)}` },
      fold: key,
    }),
  );
  const elsewhere = row({
    id: 3,
    title,
    status: "open",
    source: { id: 3, name: "store-2" },
    fold: key,
  });
  // One of the same title that the hub does not fold with them.
  const apart = row({ id: 4, title, status: "open", fold: null });
  const fetched = open((call) => {
    if (query(call).title === title) {
      return page([...shown, elsewhere, apart]);
    }
    return byBucket(
      { live: shown },
      { folds: [{ key, label: title, count: 3, hosts: 2 }] },
    )(call);
  }, "/issues?q=registry");
  fireEvent.click(
    await screen.findByRole("checkbox", { name: `Select ${title}` }),
  );
  const bar = await screen.findByRole("group", { name: "Selected issues" });
  await waitFor(() => {
    expect(bar).toHaveTextContent("3 selected");
  });
  const read = fetched
    .to("GET /api/issues")
    .map(query)
    .find((q) => q.title !== undefined);
  expect(read).toEqual({
    status: "open",
    q: "registry",
    kind: "log",
    title,
    bucket: "live",
    limit: "200",
  });
});

// --- reasons ---------------------------------------------------------------------------------

test("a mute from the bar can carry a reason", async () => {
  const fetched = ungrouped([row({ id: 9, title: "Disk is slow" })], {
    "POST /api/issues/9/mute": { body: row({ id: 9, muted: true }) },
  });
  await findRow("Disk is slow");
  fireEvent.click(
    screen.getByRole("checkbox", { name: "Select Disk is slow" }),
  );
  const bar = screen.getByRole("group", { name: "Selected issues" });
  fireEvent.click(within(bar).getByRole("button", { name: "Mute…" }));
  fireEvent.input(within(bar).getByLabelText("Reason (optional)"), {
    target: { value: "Planned work" },
  });
  fireEvent.click(within(bar).getByRole("button", { name: "1 day" }));
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/9/mute")[0]?.body).toEqual({
      for_minutes: 1440,
      reason: "Planned work",
    });
  });
});

test("an ignore from a row can carry a reason", async () => {
  const fetched = ungrouped(
    [row({ id: 9, title: "Disk is slow", action: "ignore_pattern" })],
    {
      "POST /api/issues/9/ignore": {
        body: row({ id: 9, status: "resolved" }),
      },
    },
  );
  const line = await findRow("Disk is slow");
  fireEvent.click(
    within(line).getByRole("button", { name: "Ignore this pattern…" }),
  );
  fireEvent.input(within(line).getByLabelText("Reason (optional)"), {
    target: { value: "Vendor noise" },
  });
  fireEvent.click(
    within(line).getByRole("button", { name: "Ignore the pattern" }),
  );
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/9/ignore")[0]?.body).toEqual({
      reason: "Vendor noise",
    });
  });
});

test("a reason for a resolve can be added from its toast", async () => {
  const fetched = ungrouped(
    [row({ id: 9, title: "Disk is slow", status: "open", action: "resolve" })],
    {
      "POST /api/issues/9/resolve": {
        body: { ...row({ id: 9, status: "resolved" }), changed: true },
      },
      "POST /api/issues/9/reason": { body: row({ id: 9, status: "resolved" }) },
    },
  );
  const li = await findRow("Disk is slow");
  fireEvent.click(within(li).getByRole("button", { name: "Resolve" }));
  fireEvent.click(await screen.findByRole("button", { name: "Add a reason" }));
  fireEvent.input(screen.getByRole("textbox", { name: "Reason" }), {
    target: { value: "Replaced the disk." },
  });
  fireEvent.click(screen.getByRole("button", { name: "Keep reason" }));
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/9/reason")[0]?.body).toEqual({
      reason: "Replaced the disk.",
    });
  });
});

// --- types ---------------------------------------------------------------------------------

const TYPE_COUNTS = {
  observation: 6,
  critical: 0,
  error: 47,
  warning: 22,
  info: 1,
  debug: 0,
  other: 0,
};

test("the types are chips with their counts, and one narrows the list", async () => {
  // With the app's stylesheet, so that a name is worked out as a browser does: the
  // out-of-sight space between a chip's type and its count is a block of its own.
  const sheet = document.createElement("style");
  sheet.textContent = css;
  document.head.append(sheet);
  onTestFinished(() => {
    sheet.remove();
  });
  const fetched = open(
    () =>
      page([row()], {
        totals: { ...TOTALS, types: TYPE_COUNTS },
      }),
    "/issues?group=none",
  );
  await rowWords("Device not responding");
  const chips = chipsGroup();
  expect(
    within(chips)
      .getAllByRole("button")
      .map((b) => b.textContent.replace(/\s+/g, " ")),
    // The count is set apart by the chip's gap, and by a space for a screen reader.
  ).toEqual(["All 76", "Observations 6", "Errors 47", "Warnings 22", "Info 1"]);
  expect(
    within(chips).getByRole("button", { name: "Errors 47" }),
  ).toBeInTheDocument();
  // Each type's glyph is drawn in the chip, in its colour.
  expect(within(chips).getByRole("button", { name: /^Errors/ })).toHaveClass(
    "type-error",
  );
  expect(
    within(chips)
      .getByRole("button", { name: /^Errors/ })
      .querySelector("svg"),
  ).toHaveAttribute("aria-hidden", "true");
  expect(within(chips).getByRole("button", { name: /^All/ })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  fireEvent.click(within(chips).getByRole("button", { name: /^Errors/ }));
  expect(window.location.search).toBe("?type=error&group=none");
  await waitFor(() => {
    const calls = fetched.to("GET /api/issues");
    expect(query(calls[calls.length - 1] as Call).type).toBe("error");
  });
  expect(
    within(chipsGroup()).getByRole("button", {
      name: /^Errors/,
    }),
  ).toHaveAttribute("aria-pressed", "true");
  // The sentence no longer asks for a kind or a level.
  expect(screen.queryByLabelText("Kind")).toBeNull();
  expect(screen.queryByLabelText("Level")).toBeNull();
});

test("an old address by kind reads as its type", async () => {
  const fetched = open(
    () => page([row()]),
    "/issues?kind=observation&group=none",
  );
  await rowWords("Device not responding");
  expect(query(fetched.to("GET /api/issues")[0] as Call).type).toBe(
    "observation",
  );
});

test("each row says its type as a tinted tag", async () => {
  ungrouped([
    row({ id: 1, title: "an error", level: 40 }),
    row({ id: 2, title: "a warning", level: 30 }),
    row({
      id: 3,
      title: "an observation",
      kind: "observation",
      level: null,
      stream: null,
    }),
  ]);
  const tag = async (t: string) =>
    (await findRow(t)).querySelector(".type-tag") as HTMLElement;
  expect(await tag("an error")).toHaveClass("type-error");
  expect(await tag("an error")).toHaveTextContent("Error");
  expect(await tag("a warning")).toHaveClass("type-warning");
  expect(await tag("an observation")).toHaveClass("type-observation");
});

// --- a row acted on leaves its group ------------------------------------------------------

// The list's own timers run on a clock the test moves; the rest keep time.
function fakeTimers() {
  vi.useFakeTimers({
    shouldAdvanceTime: true,
    toFake: ["setTimeout", "clearTimeout"],
  });
  onTestFinished(() => {
    vi.useRealTimers();
  });
}

// Once the list has finished acting, which a row's Undo shows.
async function actionEnds(title: string) {
  await waitFor(() => {
    expect(
      within(rowOf(title)).getByRole("button", { name: /^Undo/ }),
    ).not.toHaveAttribute("aria-disabled");
  });
}

function resolvingList() {
  let resolved = false;
  return open(
    () =>
      page(
        resolved
          ? [row({ id: 8, title: "Fan is loud" })]
          : [
              row({ id: 9, title: "Disk is slow", action: "resolve" }),
              row({ id: 8, title: "Fan is loud" }),
            ],
      ),
    "/issues?group=none",
    streamsDashboard(),
    {
      "POST /api/issues/9/resolve": () => {
        resolved = true;
        return {
          body: { ...row({ id: 9, status: "resolved" }), changed: true },
        };
      },
    },
  );
}

test("a resolved row says so for a moment and then leaves the list", async () => {
  fakeTimers();
  resolvingList();
  fireEvent.click(
    within(await findRow("Disk is slow")).getByRole("button", {
      name: "Resolve",
    }),
  );
  await waitFor(() => {
    expect(doneOf(rowOf("Disk is slow"))).toHaveTextContent("Resolved");
  });
  await actionEnds("Disk is slow");
  vi.advanceTimersByTime(DONE_SHOWN_MS);
  await waitFor(() => {
    expect(document.querySelector('.lrow[data-issue="9"]')).toBeNull();
  });
  expect(rowOf("Fan is loud")).toBeVisible();
});

test("a row that leaves gives the focus to the row now in its place", async () => {
  fakeTimers();
  resolvingList();
  fireEvent.click(
    within(await findRow("Disk is slow")).getByRole("button", {
      name: "Resolve",
    }),
  );
  await waitFor(() => {
    expect(document.activeElement).toHaveClass("lrow-undo");
  });
  vi.advanceTimersByTime(DONE_SHOWN_MS);
  await waitFor(() => {
    expect(document.querySelector('.lrow[data-issue="9"]')).toBeNull();
  });
  await waitFor(() => {
    expect(document.activeElement).toBe(
      rowOf("Fan is loud").querySelector(".lrow-words"),
    );
  });
});

test("a row acted on stays while it is open, and leaves once it is closed", async () => {
  fakeTimers();
  resolvingList();
  fireEvent.click(
    within(await findRow("Disk is slow")).getByRole("button", {
      name: "Resolve",
    }),
  );
  await waitFor(() => {
    expect(doneOf(rowOf("Disk is slow"))).toHaveTextContent("Resolved");
  });
  const words = await rowWords("Disk is slow");
  fireEvent.click(words);
  vi.advanceTimersByTime(DONE_SHOWN_MS * 2);
  await new Promise((resolve) => setTimeout(resolve, 30));
  expect(doneOf(rowOf("Disk is slow"))).toHaveTextContent("Resolved");
  fireEvent.click(words);
  vi.advanceTimersByTime(DONE_SHOWN_MS);
  await waitFor(() => {
    expect(document.querySelector('.lrow[data-issue="9"]')).toBeNull();
  });
});

test("a mute is taken back by the toast's Undo once its row has left", async () => {
  fakeTimers();
  let muted = false;
  const fetched = open(
    () =>
      page(
        muted
          ? []
          : [row({ id: 9, title: "Proxy drops", action: "mute_week" })],
      ),
    "/issues?group=none",
    streamsDashboard(),
    {
      "POST /api/issues/9/mute": () => {
        muted = true;
        return { body: row({ id: 9, title: "Proxy drops", muted: true }) };
      },
      "POST /api/issues/9/unmute": () => {
        muted = false;
        return { body: row({ id: 9, title: "Proxy drops" }) };
      },
    },
  );
  fireEvent.click(
    within(await findRow("Proxy drops")).getByRole("button", {
      name: "Mute for a week",
    }),
  );
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Muted 1 for a week.");
  });
  await actionEnds("Proxy drops");
  // The row leaves while the toast, with its Undo, stays.
  vi.advanceTimersByTime(DONE_SHOWN_MS);
  await waitFor(() => {
    expect(document.querySelector('.lrow[data-issue="9"]')).toBeNull();
  });
  fireEvent.click(within(toast()).getByRole("button", { name: "Undo" }));
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/9/unmute")).toHaveLength(1);
  });
  expect(await findRow("Proxy drops")).toBeVisible();
});

test("a read again after a failed one does not bring back the head from before it", async () => {
  let phase: "ok" | "fail" | "hang" = "ok";
  const hub = byBucket({ needs: [row({ id: 9, title: "Disk is slow" })] });
  open(
    (call) =>
      phase === "ok"
        ? hub(call)
        : phase === "fail"
          ? { status: 500, body: { detail: "The hub is busy." } }
          : { hang: true },
    "/issues",
  );
  await screen.findByRole("heading", { level: 1, name: "1 issue needs you." });
  phase = "fail";
  fireEvent.input(screen.getByLabelText("Search issues"), {
    target: { value: "disk" },
  });
  expect(await screen.findByText("The hub is busy.")).toBeInTheDocument();
  phase = "hang";
  press("Try again");
  await screen.findByText("Reading the issues.");
  expect(
    screen.queryByRole("heading", { level: 1, name: "1 issue needs you." }),
  ).toBeNull();
});

test("Show more counts a held row the hub returns there as the hub's again", async () => {
  let muted = false;
  const lives = Array.from({ length: 14 }, (_, n) =>
    row({
      id: 100 - n,
      title: `Live ${String(n)}`,
      status: "open",
      action: n === 0 ? "mute_week" : null,
    }),
  );
  const first = lives[0] as Body;
  // Muted, it is read again further down its group, past the first page.
  const order = () =>
    muted
      ? [...lives.slice(1, 12), { ...first, muted: true }, ...lives.slice(12)]
      : lives;
  const fetched = open(
    (call) => {
      const q = query(call);
      const all = q.bucket === "live" ? order() : [];
      const from = q.after === "next" ? 10 : 0;
      const limit = Number(q.limit ?? "50");
      const body = byBucket({ live: order() })(call).body as Record<
        string,
        unknown
      >;
      return {
        body: {
          ...body,
          issues: all.slice(from, from + limit),
          cursor: all.length > from + limit ? "next" : null,
        },
      };
    },
    "/issues",
    streamsDashboard(),
    {
      "POST /api/issues/100/mute": () => {
        muted = true;
        return { body: { ...first, muted: true } };
      },
    },
  );
  await rowWords("Live 0");
  fireEvent.click(
    within(rowOf("Live 0")).getByRole("button", { name: "Mute for a week" }),
  );
  await waitFor(() => {
    expect(doneOf(rowOf("Live 0"))).toHaveTextContent("Muted for a week");
  });
  await actionEnds("Live 0");
  fireEvent.click(screen.getByRole("button", { name: /^Show 4 more/ }));
  await waitFor(() => {
    expect(titlesIn("live")).toHaveLength(14);
  });
  const liveLimits = () =>
    fetched
      .to("GET /api/issues")
      .map(query)
      .filter((q) => q.bucket === "live" && q.after === undefined)
      .map((q) => q.limit);
  const before = liveLimits().length;
  fireEvent.focus(window);
  await waitFor(() => {
    expect(liveLimits().length).toBeGreaterThan(before);
  });
  expect(liveLimits().at(-1)).toBe("14");
});

test("an assessment asked for from an opened row is read into its closed line at once", async () => {
  let assessed = false;
  const before = row({ id: 9, title: "Disk is slow", summary: "Old words." });
  const after = row({
    id: 9,
    title: "Disk is slow",
    summary: "New words.",
    action: "resolve",
  });
  open(
    () => page([assessed ? after : before]),
    "/issues?group=none",
    streamsDashboard(),
    {
      "GET /api/issues/9": detailOf({ id: 9, title: "Disk is slow" }),
      "POST /api/issues/9/assess": () => {
        assessed = true;
        return detailOf({ id: 9, title: "Disk is slow", assessment: VERDICT });
      },
    },
  );
  fireEvent.click(await rowWords("Disk is slow"));
  const again = await waitFor(() =>
    within(rowOf("Disk is slow")).getByRole("button", {
      name: /^Assess (now|again)$/,
    }),
  );
  fireEvent.click(again);
  await waitFor(() => {
    expect(
      rowOf("Disk is slow").querySelector(".lrow-summary"),
    ).toHaveTextContent("New words.");
  });
});

test("the list does not wait long for a look the hub is slow to record, and counts from it once it lands", async () => {
  vi.useFakeTimers({
    shouldAdvanceTime: true,
    toFake: ["setTimeout", "clearTimeout"],
  });
  onTestFinished(() => {
    vi.useRealTimers();
  });
  let release = () => {};
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/dashboard": streamsDashboard(),
      "GET /api/issues": () => page([row({ id: 9, title: "Disk is slow" })]),
      "POST /api/issues/looked": { body: { since_ms: Date.now() - H } },
    }),
  );
  const stubbed = globalThis.fetch;
  vi.stubGlobal("fetch", (input: string, init?: RequestInit) =>
    input === "/api/issues/looked"
      ? gate.then(() => stubbed(input, init))
      : stubbed(input, init),
  );
  window.history.replaceState(null, "", "/issues?group=none");
  render(<App />);
  await screen.findByRole("searchbox", { name: "Search issues" });
  expect(fetched.to("GET /api/issues")).toHaveLength(0);
  vi.advanceTimersByTime(LOOK_WAIT_MS);
  await rowWords("Disk is slow");
  expect(query(fetched.to("GET /api/issues")[0] as Call).since).toBeUndefined();
  release();
  await waitFor(() => {
    expect(
      fetched.to("GET /api/issues").some((c) => query(c).since !== undefined),
    ).toBe(true);
  });
});
