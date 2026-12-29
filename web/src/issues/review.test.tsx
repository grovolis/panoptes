import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/preact";
import { expect, test, vi } from "vitest";

import {
  held,
  press,
  pickerSources,
  stubApi,
  type Call,
  type Reply,
} from "../test-helpers";
import { navigate } from "../router";
import type { IssueDetail } from "./issue";
import { effectWords, ReviewPage } from "./review";

const MIN = 60_000;
const H = 60 * MIN;
const NOW = new Date(2026, 10, 20, 14, 55).getTime();

type Body = Record<string, unknown>;

function row(overrides: Body): Body {
  return {
    title: "Something happened",
    kind: "log",
    status: "open",
    hard_rule: false,
    level: 30,
    count: 5,
    first_seen_ms: NOW - 3 * 24 * H,
    last_seen_ms: NOW - 2 * MIN,
    source: { id: 1, name: "web-1" },
    stream: { id: 11, name: "caddy" },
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
    bucket: "live",
    last_day: Array<number>(24).fill(0),
    present: null,
    action: null,
    action_reason: null,
    baseline_per_hour: null,
    ...overrides,
  };
}

const BRIDGE = row({
  id: 1,
  kind: "observation",
  level: null,
  title: "Integration failed to set up: bridge.example.org",
  source: { id: 2, name: "Home Assistant" },
  stream: null,
  topic: "Bridge integration offline",
  summary: "Fourteen devices behind the bridge are offline.",
  count: 294,
  first_seen_ms: new Date(2026, 10, 17, 9, 12).getTime(),
  present: Array<boolean>(24).fill(true),
  action: "fix",
  action_reason: "An agent that can reach the bridge can check its radio.",
});

const BACKUP = row({
  id: 2,
  title: "WARNING Option <str> does not exist",
  source: { id: 2, name: "Home Assistant" },
  stream: { id: 21, name: "Supervisor" },
  topic: "Backup add-on configuration",
  summary: "The add-on warns about an option it no longer reads.",
  count: 298,
  last_day: Array<number>(24).fill(4),
  action: "ignore_pattern",
  action_reason: "The add-on works.",
});

const PROXY = row({
  id: 3,
  title: "warn reverse_proxy: aborting with incomplete response",
  topic: "Proxy live stream interruptions",
  summary: "Live event streams through the proxy are cut off by the client.",
  count: 111,
  first_seen_ms: new Date(2026, 10, 12, 10, 4).getTime(),
  last_seen_ms: new Date(2026, 10, 20, 14, 2).getTime(),
  last_day: [
    1, 0, 0, 2, 0, 0, 1, 0, 0, 3, 0, 0, 1, 0, 0, 2, 0, 0, 1, 0, 0, 2, 0, 3,
  ],
  action: "mute_week",
  action_reason: "The client closes these streams itself.",
});

const LOOP = row({
  id: 4,
  title: "Container restarting in a loop",
  kind: "observation",
  level: null,
  stream: { id: 12, name: "db" },
  topic: "Database restart loop",
  bucket: "needs",
  action: "resolve",
  action_reason: "It has not restarted since the fix.",
});

const OLD = row({
  id: 5,
  title: "ERR old failure",
  topic: "An old failure",
  bucket: "stopped",
  last_seen_ms: NOW - 20 * H,
  action: "pin_digest",
  action_reason: "It never needed an alert.",
});

const SOURCES = pickerSources([
  {
    id: 1,
    name: "web-1",
    network: null,
    kind: "docker_agent",
    enabled: true,
    state: "healthy",
    error: null,
    events_per_hour: 0,
    last_read_ms: null,
    open_issues: 0,
    learning_until_ms: 0,
    streams: [],
  },
  {
    id: 2,
    name: "Home Assistant",
    network: null,
    kind: "home_assistant",
    enabled: true,
    state: "healthy",
    error: null,
    events_per_hour: 0,
    last_read_ms: null,
    open_issues: 0,
    learning_until_ms: 0,
    streams: [],
  },
]);

function detail(issue: Body, samples: Body[] = []): Reply {
  return {
    body: {
      ...issue,
      samples,
      hours: [],
      events: [],
      changes: [],
      first_logged_ms: null,
      last_logged_ms: null,
      assessment: null,
      source_first_read_ms: null,
      agent_details: null,
      related_issues: [],
    },
  };
}

function bucketOf(call: Call): string {
  return new URL(call.path, "http://hub").searchParams.get("bucket") ?? "";
}

// The page's four reads, one group each, answered from the rows given.
function open(rows: Body[], path = "/issues/review", more: Body = {}) {
  window.history.replaceState(null, "", path);
  const fetched = stubApi({
    "GET /api/sources/streams": SOURCES,
    "GET /api/issues": (call) => ({
      body: {
        issues: rows.filter((r) => r.bucket === bucketOf(call)),
        next: null,
        folds: [],
        totals: { open: rows.length },
        cursor: null,
        now_ms: NOW,
      },
    }),
    "GET /api/issues/1": detail(BRIDGE),
    "GET /api/issues/2": detail(BACKUP),
    "GET /api/issues/3": detail(PROXY, [
      {
        at_ms: new Date(2026, 10, 20, 14, 2).getTime(),
        slot: "recent",
        text: "warn  reverse_proxy: aborting with incomplete response\n      reading: context canceled",
      },
    ]),
    "GET /api/issues/4": detail(LOOP),
    "GET /api/issues/5": detail(OLD),
    "POST /api/issues/1/resolve": { body: { ...BRIDGE, status: "resolved" } },
    "POST /api/issues/2/ignore": {
      body: { ...BACKUP, status: "resolved", rule_id: 9 },
    },
    "POST /api/issues/3/mute": { body: { ...PROXY, muted: true } },
    "POST /api/issues/3/unmute": { body: PROXY },
    "POST /api/issues/3/resolve": { body: { ...PROXY, status: "resolved" } },
    "POST /api/issues/4/resolve": { body: { ...LOOP, status: "resolved" } },
    "POST /api/issues/4/reopen": { body: LOOP },
    ...more,
  });
  render(<ReviewPage />);
  return fetched;
}

function posts(fetched: { calls: Call[] }): string[] {
  return fetched.calls
    .filter((c) => c.method !== "GET")
    .map((c) => `${c.method} ${c.path}`);
}

function card(): HTMLElement {
  return document.querySelector(".iss-rv-card") as HTMLElement;
}

function sideRows(): string[] {
  return Array.from(document.querySelectorAll(".iss-rv-side-row")).map((r) =>
    r.textContent.trim(),
  );
}

async function shown(position: string): Promise<void> {
  await waitFor(() => {
    expect(document.querySelector(".iss-rv-position")).toHaveTextContent(
      position,
    );
  });
}

function key(name: string, init: KeyboardEventInit = {}, target?: Element) {
  return fireEvent.keyDown(target ?? document.body, { key: name, ...init });
}

test("the queue is the four groups' suggestions in the page's order", async () => {
  const fetched = open([OLD, PROXY, BRIDGE, LOOP, BACKUP]);
  await shown("Suggestion 1 of 5");
  expect(sideRows().map((r) => r.split(" on ")[0])).toEqual([
    expect.stringContaining("Database restart loop"),
    expect.stringContaining("Proxy live stream interruptions"),
    expect.stringContaining("Bridge integration offline"),
    expect.stringContaining("Backup add-on configuration"),
    expect.stringContaining("An old failure"),
  ]);
  const reads = fetched.to("GET /api/issues").map((c) => {
    const query = new URL(c.path, "http://hub").searchParams;
    return [query.get("bucket"), query.get("suggested"), query.get("limit")];
  });
  expect(reads).toEqual([
    ["needs", "1", "200"],
    ["live", "1", "200"],
    ["wait", "1", "200"],
    ["stopped", "1", "200"],
  ]);
});

test("it reads under the filters in its address", async () => {
  const fetched = open(
    [BRIDGE],
    "/issues/review?source=2&q=bridge&type=observation&topic=Bridge",
  );
  await shown("Suggestion 1 of 1");
  for (const call of fetched.to("GET /api/issues")) {
    const query = new URL(call.path, "http://hub").searchParams;
    expect(query.get("status")).toBe("open");
    expect(query.get("source_id")).toBe("2");
    expect(query.get("q")).toBe("bridge");
    expect(query.get("type")).toBe("observation");
    expect(query.get("topic")).toBe("Bridge");
  }
  expect(
    within(document.querySelector(".iss-rv-top") as HTMLElement).getByRole(
      "link",
      { name: "Issues" },
    ),
  ).toHaveAttribute(
    "href",
    "/issues?source=2&q=bridge&type=observation&topic=Bridge",
  );
});

test("the card shows the position, where, the headline, the summary, the suggestion with its reason and what accepting does, the last day and the latest lines", async () => {
  open([PROXY, BRIDGE]);
  await shown("Suggestion 1 of 2");
  const here = card();
  expect(here.querySelectorAll(".iss-rv-bars > span")).toHaveLength(2);
  expect(here.querySelector(".iss-rv-where")).toHaveTextContent(
    /^Warning web-1 caddy$/,
  );
  expect(
    within(here).getByRole("heading", {
      level: 2,
      name: "Proxy live stream interruptions",
    }),
  ).toBeInTheDocument();
  expect(
    within(here).getByText(
      "Live event streams through the proxy are cut off by the client.",
    ),
  ).toBeInTheDocument();
  const well = here.querySelector(".iss-rv-well") as HTMLElement;
  expect(well).toHaveTextContent("Panoptes suggests");
  expect(well.querySelector(".iss-rv-action")).toHaveTextContent(
    /^Mute for a week$/,
  );
  expect(well).toHaveTextContent("The client closes these streams itself.");
  expect(well).toHaveTextContent(
    "It leaves this list and the digest until 27 November. If it gets worse before then, it comes back under Needs you.",
  );
  const evidence = here.querySelector(".iss-rv-evidence") as HTMLElement;
  expect(evidence).toHaveTextContent("Last 24 hours");
  expect(evidence.querySelectorAll(".cellstrip > i")).toHaveLength(24);
  expect(
    within(evidence).getByRole("img", {
      name: "Last 24 hours: seen 16 times in 9 of them",
    }),
  ).toBeInTheDocument();
  expect(evidence).toHaveTextContent(
    "About every 2 h 111 seen since 12 November",
  );
  await waitFor(() => {
    expect(evidence).toHaveTextContent("Latest lines, 14:02");
  });
  expect(evidence.querySelector("pre")).toHaveTextContent(
    "reading: context canceled",
  );
  expect(
    within(here).getByRole("link", { name: "Open the issue" }),
  ).toHaveAttribute("href", "/issues/3");
});

test("an observation's card has no lines", async () => {
  open([BRIDGE]);
  await shown("Suggestion 1 of 1");
  const here = card();
  expect(here.querySelector(".iss-rv-where")).toHaveTextContent(
    /^Observation Home Assistant The whole instance$/,
  );
  expect(here.querySelector(".iss-rv-evidence")).toHaveTextContent(
    "All day 294 seen since 17 November",
  );
  await new Promise((r) => setTimeout(r, 20));
  expect(here.querySelector("pre")).toBeNull();
  expect(here).not.toHaveTextContent("Latest lines");
  expect(here.querySelector(".iss-rv-well")).toHaveTextContent(
    "Copies what Panoptes knows as one block of text. Nothing on the issue changes.",
  );
});

test("an ignore's card shows the pattern", async () => {
  open([BACKUP]);
  await shown("Suggestion 1 of 1");
  const here = card();
  expect(here.querySelector(".iss-rv-action")).toHaveTextContent(
    /^Ignore this pattern$/,
  );
  expect(here).toHaveTextContent("The pattern the rule would match");
  expect(here.querySelector("pre")).toHaveTextContent(
    "WARNING Option <str> does not exist",
  );
  expect(here.querySelector(".iss-rv-well")).toHaveTextContent(
    "Adds one ignore rule for this pattern on the Supervisor stream. Lines that match are no longer counted or sent to the model.",
  );
});

test("accepting runs the suggestion and moves on", async () => {
  const fetched = open([PROXY, BRIDGE]);
  await shown("Suggestion 1 of 2");
  press(/^Mute for a week/);
  await shown("Suggestion 2 of 2");
  expect(posts(fetched)).toEqual(["POST /api/issues/3/mute"]);
  expect(fetched.to("POST /api/issues/3/mute")[0]?.body).toEqual({
    for_minutes: 10080,
  });
  expect(sideRows()[0]).toContain("Accepted");
  expect(
    within(card()).getByRole("heading", {
      level: 2,
      name: "Bridge integration offline",
    }),
  ).toBeInTheDocument();
});

test("accepting an ignore adds the rule without asking again", async () => {
  const fetched = open([BACKUP, PROXY]);
  await shown("Suggestion 1 of 2");
  press(/^Ignore this pattern/);
  await shown("Suggestion 2 of 2");
  expect(posts(fetched)).toEqual(["POST /api/issues/2/ignore"]);
  expect(screen.queryByText("Ignore this pattern?")).toBeNull();
});

test("Skip changes nothing and moves on", async () => {
  const fetched = open([PROXY, BRIDGE]);
  await shown("Suggestion 1 of 2");
  press(/^Skip/);
  await shown("Suggestion 2 of 2");
  expect(posts(fetched)).toEqual([]);
  expect(sideRows()[0]).toContain("Skipped");
});

test("Do something else shows Resolve, Mute and Ignore under the foot", async () => {
  const fetched = open([PROXY, BRIDGE]);
  await shown("Suggestion 1 of 2");
  const other = screen.getByRole("button", { name: "Do something else…" });
  expect(other).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(other);
  expect(other).toHaveAttribute("aria-expanded", "true");
  const under = card().querySelector(".iss-rv-else") as HTMLElement;
  expect(card().querySelector(".iss-rv-foot")?.nextElementSibling).toBe(under);
  expect(
    within(under)
      .getAllByRole("button")
      .map((b) => b.textContent),
  ).toEqual(["Resolve", "Mute for a day", ""]);
  fireEvent.click(within(under).getByRole("button", { name: "More actions" }));
  expect(
    within(within(under).getByRole("group", { name: "More actions" }))
      .getAllByRole("button")
      .map((b) => b.textContent),
  ).toEqual([
    "Mute for another length…",
    "Ignore this pattern…",
    "Watch this…",
  ]);
  fireEvent.click(within(under).getByRole("button", { name: "Resolve" }));
  await shown("Suggestion 2 of 2");
  expect(posts(fetched)).toEqual(["POST /api/issues/3/resolve"]);
  expect(sideRows()[0]).toContain("Resolved");
  expect(card().querySelector(".iss-rv-else")).toBeNull();
});

test("on a phone too, what else can be done stays under the foot, never in a bar over the navigation", async () => {
  vi.stubGlobal(
    "matchMedia",
    vi.fn((asked: string) => ({
      matches: asked === "(max-width: 820px)",
      media: asked,
      addEventListener: () => {},
      removeEventListener: () => {},
    })),
  );
  open([PROXY, BRIDGE]);
  await shown("Suggestion 1 of 2");
  press("Do something else…");
  const under = card().querySelector(".iss-rv-else") as HTMLElement;
  expect(
    within(under).getByRole("button", { name: "Resolve" }),
  ).toBeInTheDocument();
  expect(under.querySelector(".actionbar")).toBeNull();
});

test("the side list says Reviewing now, Up next, Accepted and Skipped", async () => {
  open([PROXY, BRIDGE, BACKUP]);
  await shown("Suggestion 1 of 3");
  const side = screen.getByRole("heading", {
    level: 2,
    name: "In this review",
  });
  expect(side).toBeInTheDocument();
  expect(sideRows()).toEqual([
    "Proxy live stream interruptions Mute for a week on web-1 Reviewing now",
    "Bridge integration offline Copy details for your agent on Home Assistant Up next",
    "Backup add-on configuration Ignore this pattern on Home Assistant Up next",
  ]);
  press(/^Mute for a week/);
  await shown("Suggestion 2 of 3");
  press(/^Skip/);
  await shown("Suggestion 3 of 3");
  expect(
    sideRows().map((r) => r.replace(/^.*(Home Assistant|web-1) /, "")),
  ).toEqual(["Accepted", "Skipped", "Reviewing now"]);
});

test('at the end it says "All reviewed." with the tally, and Undo all takes each accepted change back, last first', async () => {
  const fetched = open([LOOP, PROXY, BRIDGE]);
  await shown("Suggestion 1 of 3");
  press(/^Resolve/);
  await shown("Suggestion 2 of 3");
  press(/^Mute for a week/);
  await shown("Suggestion 3 of 3");
  press(/^Skip/);
  await shown("Done");
  expect(
    within(card()).getByRole("heading", { level: 2, name: "All reviewed." }),
  ).toBeInTheDocument();
  expect(card()).toHaveTextContent(
    "2 accepted, 1 skipped. Anything you skipped keeps its suggestion in its row.",
  );
  expect(
    within(card()).getByRole("link", { name: "Back to Issues" }),
  ).toHaveAttribute("href", "/issues");
  press("Undo all");
  await shown("Suggestion 1 of 3");
  await waitFor(() => {
    expect(posts(fetched)).toEqual([
      "POST /api/issues/4/resolve",
      "POST /api/issues/3/mute",
      "POST /api/issues/3/unmute",
      "POST /api/issues/4/reopen",
    ]);
  });
  expect(sideRows().every((r) => !r.endsWith("Accepted"))).toBe(true);
});

test("Enter accepts, S skips, Z undoes the last one, Esc goes back to Issues, and none acts while typing or with a modifier", async () => {
  const fetched = open([PROXY, BRIDGE, BACKUP], "/issues/review?source=1");
  await shown("Suggestion 1 of 3");
  key("Enter", { ctrlKey: true });
  key("s", { metaKey: true });
  key("S", { altKey: true });
  const field = document.createElement("input");
  document.body.appendChild(field);
  key("Enter", {}, field);
  key("s", {}, field);
  await new Promise((r) => setTimeout(r, 20));
  expect(posts(fetched)).toEqual([]);
  expect(document.querySelector(".iss-rv-position")).toHaveTextContent(
    "Suggestion 1 of 3",
  );
  field.remove();

  key("Enter");
  await shown("Suggestion 2 of 3");
  expect(posts(fetched)).toEqual(["POST /api/issues/3/mute"]);
  key("s");
  await shown("Suggestion 3 of 3");
  key("z");
  await shown("Suggestion 1 of 3");
  expect(posts(fetched)).toEqual([
    "POST /api/issues/3/mute",
    "POST /api/issues/3/unmute",
  ]);
  expect(sideRows()[0]).toContain("Reviewing now");
  expect(sideRows()[1]).toContain("Skipped");

  key("Escape");
  expect(window.location.pathname + window.location.search).toBe(
    "/issues?source=1",
  );
});

test("an empty queue says so and links back", async () => {
  open([], "/issues/review?q=nothing");
  expect(
    await screen.findByRole("heading", {
      level: 2,
      name: "Nothing to review.",
    }),
  ).toBeInTheDocument();
  expect(
    screen.getByText(
      "No open issue under these filters has a suggestion waiting.",
    ),
  ).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Back to Issues" })).toHaveAttribute(
    "href",
    "/issues?q=nothing",
  );
  expect(document.querySelector(".iss-rv-side")).toBeNull();
});

test("a failed read shows the hub's sentence", async () => {
  window.history.replaceState(null, "", "/issues/review");
  stubApi({
    "GET /api/sources/streams": SOURCES,
    "GET /api/issues": {
      status: 500,
      body: { detail: "The issues could not be read." },
    },
  });
  render(<ReviewPage />);
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The issues could not be read.",
  );
});

test("what accepting does, for each kind of suggestion", () => {
  const issue = { ...PROXY } as unknown as IssueDetail;
  const week =
    "It leaves this list and the digest until 27 November. If it gets worse before then, it comes back under Needs you.";
  expect(effectWords("mute_week", issue, NOW)).toBe(week);
  expect(effectWords("mute_day", issue, NOW)).toBe(
    week.replace("27 November", "21 November"),
  );
  // A mute that ends today ends at a time.
  expect(effectWords("mute_hour", issue, NOW)).toBe(
    week.replace("27 November", "15:55"),
  );
  expect(effectWords("ignore_pattern", issue, NOW)).toBe(
    "Adds one ignore rule for this pattern on the caddy stream. Lines that match are no longer counted or sent to the model.",
  );
  expect(effectWords("fix", issue, NOW)).toBe(
    "Copies what Panoptes knows as one block of text. Nothing on the issue changes.",
  );
  expect(effectWords("resolve", issue, NOW)).toBe(
    "Marks it resolved. If it happens again it comes back as Returned.",
  );
  expect(effectWords("pin_ignore", issue, NOW)).toBe(
    "Sets it to Noise. It is never alerted or put in the digest, and stays under Set aside.",
  );
  expect(effectWords("pin_digest", issue, NOW)).toBe(
    "Sets it to Digest only. It is never alerted, whatever is found later.",
  );
  expect(effectWords("pin_alert", issue, NOW)).toBe(
    "Sets it to Always alert. Each time it comes back or gets worse, you are alerted.",
  );
});

test("after a press on Skip the focus is on the card, so Enter accepts the next one", async () => {
  const fetched = open([BRIDGE, PROXY]);
  await shown("Suggestion 1 of 2");
  const skipButton = screen.getByRole("button", { name: /^Skip/ });
  skipButton.focus();
  fireEvent.click(skipButton);
  await shown("Suggestion 2 of 2");
  expect(document.activeElement).toBe(
    document.querySelector(".iss-rv-position"),
  );
  key("Enter", {}, document.activeElement ?? document.body);
  await shown("Done");
  expect(posts(fetched)).toEqual(["POST /api/issues/3/mute"]);
});

test("Esc closes Do something else first, and leaves only when nothing is open", async () => {
  open([PROXY]);
  await shown("Suggestion 1 of 1");
  press("Do something else…");
  expect(card().querySelector(".iss-rv-else")).not.toBeNull();
  key("Escape");
  expect(card().querySelector(".iss-rv-else")).toBeNull();
  expect(window.location.pathname).toBe("/issues/review");
  key("Escape");
  expect(window.location.pathname).toBe("/issues");
});

test("an accept the hub says changed nothing is counted as skipped", async () => {
  open([PROXY, BRIDGE], "/issues/review", {
    "POST /api/issues/3/mute": { body: { ...PROXY, changed: false } },
  });
  await shown("Suggestion 1 of 2");
  press(/^Mute for a week/);
  await shown("Suggestion 2 of 2");
  await waitFor(() => {
    expect(sideRows()[0]).toMatch(/Skipped$/);
  });
  press(/^Skip/);
  await shown("Done");
  expect(card()).toHaveTextContent("0 accepted, 2 skipped.");
});

test("a new set of filters reads the queue again and starts it over", async () => {
  open([PROXY, BRIDGE]);
  await shown("Suggestion 1 of 2");
  press(/^Skip/);
  await shown("Suggestion 2 of 2");
  navigate("/issues/review?source=1");
  await shown("Suggestion 1 of 2");
  expect(sideRows().some((r) => r.endsWith("Skipped"))).toBe(false);
});

test("Undo all removes only the rule the accept added and puts back an earlier mute", async () => {
  const muted = {
    ...PROXY,
    action: "mute_day",
    muted: true,
    muted_until_ms: NOW + 30 * MIN,
  };
  const fetched = open([BACKUP, muted], "/issues/review", {
    "POST /api/issues/3/mute": { body: muted },
    "POST /api/issues/2/reopen": { body: BACKUP },
    "DELETE /api/ignore-rules/9": { status: 204 },
  });
  await shown("Suggestion 1 of 2");
  press(/^Ignore this pattern/);
  await shown("Suggestion 2 of 2");
  press(/^Mute for a day/);
  await shown("Done");
  press("Undo all");
  await shown("Suggestion 1 of 2");
  await waitFor(() => {
    expect(posts(fetched)).toEqual([
      "POST /api/issues/2/ignore",
      "POST /api/issues/3/mute",
      "POST /api/issues/3/mute",
      "DELETE /api/ignore-rules/9",
      "POST /api/issues/2/reopen",
    ]);
  });
  expect(fetched.to("POST /api/issues/3/mute")[1]?.body).toEqual({
    for_minutes: 30,
  });
});

test("Undo all removes no rule when the accept's ignore found its rule already there", async () => {
  const fetched = open([BACKUP], "/issues/review", {
    "POST /api/issues/2/ignore": {
      body: { ...BACKUP, status: "resolved", rule_id: null },
    },
    "POST /api/issues/2/reopen": { body: BACKUP },
  });
  await shown("Suggestion 1 of 1");
  press(/^Ignore this pattern/);
  await shown("Done");
  press("Undo all");
  await shown("Suggestion 1 of 1");
  await waitFor(() => {
    expect(posts(fetched)).toEqual([
      "POST /api/issues/2/ignore",
      "POST /api/issues/2/reopen",
    ]);
  });
  expect(fetched.to("DELETE /api/ignore-rules/9")).toHaveLength(0);
});

test("no key acts while a modal dialog or a menu or confirm is open", async () => {
  const fetched = open([PROXY, BRIDGE]);
  await shown("Suggestion 1 of 2");
  const modal = document.createElement("div");
  modal.setAttribute("aria-modal", "true");
  document.body.appendChild(modal);
  key("Enter");
  key("s");
  key("Escape");
  modal.remove();
  press("Do something else…");
  press("More actions");
  press("Mute for another length…");
  expect(card().querySelector(".iss-menu")).not.toBeNull();
  key("Enter");
  key("s");
  key("Escape");
  await new Promise((r) => setTimeout(r, 20));
  expect(posts(fetched)).toEqual([]);
  expect(document.querySelector(".iss-rv-position")).toHaveTextContent(
    "Suggestion 1 of 2",
  );
  expect(window.location.pathname).toBe("/issues/review");
});

// The position as drawn now, without waiting for anything.
function position(): string {
  return document.querySelector(".iss-rv-position")?.textContent ?? "";
}

test("an accept moves to the next card at once, before the hub answers", async () => {
  const mute = held({ body: { ...PROXY, muted: true } });
  const fetched = open([PROXY, BRIDGE], "/issues/review", {
    "POST /api/issues/3/mute": mute.reply,
  });
  await shown("Suggestion 1 of 2");
  press(/^Mute for a week/);
  expect(position()).toBe("Suggestion 2 of 2");
  expect(sideRows()[0]).toContain("Accepted");
  await waitFor(() => {
    expect(posts(fetched)).toEqual(["POST /api/issues/3/mute"]);
  });
  mute.release();
  await new Promise((r) => setTimeout(r, 20));
  expect(position()).toBe("Suggestion 2 of 2");
  expect(sideRows()[0]).toContain("Accepted");
});

test("quick keys each act at once, and their requests go one after another", async () => {
  const resolve = held({ body: { ...LOOP, status: "resolved" } });
  const fetched = open([PROXY, LOOP, BACKUP], "/issues/review", {
    "POST /api/issues/4/resolve": resolve.reply,
  });
  await shown("Suggestion 1 of 3");
  key("Enter");
  expect(position()).toBe("Suggestion 2 of 3");
  key("Enter");
  expect(position()).toBe("Suggestion 3 of 3");
  key("s");
  expect(position()).toBe("Done");
  await new Promise((r) => setTimeout(r, 20));
  // The second waits for the first.
  expect(posts(fetched)).toEqual(["POST /api/issues/4/resolve"]);
  resolve.release();
  await waitFor(() => {
    expect(posts(fetched)).toEqual([
      "POST /api/issues/4/resolve",
      "POST /api/issues/3/mute",
    ]);
  });
  expect(card()).toHaveTextContent("2 accepted, 1 skipped.");
});

test("a refused accept brings its card back and says the hub's sentence", async () => {
  const refused = held({
    status: 409,
    body: { detail: "The issue changed while you looked." },
  });
  open([PROXY, BRIDGE], "/issues/review", {
    "POST /api/issues/3/mute": refused.reply,
  });
  await shown("Suggestion 1 of 2");
  press(/^Mute for a week/);
  expect(position()).toBe("Suggestion 2 of 2");
  refused.release();
  await shown("Suggestion 1 of 2");
  expect(within(card()).getByRole("alert")).toHaveTextContent(
    "The issue changed while you looked.",
  );
  expect(sideRows()[0]).toContain("Reviewing now");
});

test("Z takes the last accept back at once, before the hub answers the undo", async () => {
  const unmute = held({ body: PROXY });
  const fetched = open([PROXY, BRIDGE], "/issues/review", {
    "POST /api/issues/3/unmute": unmute.reply,
  });
  await shown("Suggestion 1 of 2");
  key("Enter");
  await waitFor(() => {
    expect(posts(fetched)).toEqual(["POST /api/issues/3/mute"]);
  });
  key("z");
  expect(position()).toBe("Suggestion 1 of 2");
  await waitFor(() => {
    expect(posts(fetched)).toEqual([
      "POST /api/issues/3/mute",
      "POST /api/issues/3/unmute",
    ]);
  });
  unmute.release();
});

test("a refused undo puts the change back and says why", async () => {
  open([PROXY, BRIDGE], "/issues/review", {
    "POST /api/issues/3/unmute": {
      status: 409,
      body: { detail: "The issue changed while you looked." },
    },
  });
  await shown("Suggestion 1 of 2");
  key("Enter");
  await shown("Suggestion 2 of 2");
  key("z");
  expect(position()).toBe("Suggestion 1 of 2");
  await shown("Suggestion 2 of 2");
  expect(sideRows()[0]).toContain("Accepted");
  expect(within(card()).getByRole("alert")).toHaveTextContent(
    "The issue changed while you looked.",
  );
});

test("Undo all starts the review again at once, before the hub answers", async () => {
  const unmute = held({ body: PROXY });
  const fetched = open([LOOP, PROXY], "/issues/review", {
    "POST /api/issues/3/unmute": unmute.reply,
  });
  await shown("Suggestion 1 of 2");
  key("Enter");
  key("Enter");
  expect(position()).toBe("Done");
  await waitFor(() => {
    expect(posts(fetched)).toHaveLength(2);
  });
  press("Undo all");
  expect(position()).toBe("Suggestion 1 of 2");
  await waitFor(() => {
    expect(posts(fetched)).toContain("POST /api/issues/3/unmute");
  });
  // The earlier one waits for the later one's undo.
  expect(posts(fetched)).not.toContain("POST /api/issues/4/reopen");
  unmute.release();
  await waitFor(() => {
    expect(posts(fetched)).toContain("POST /api/issues/4/reopen");
  });
  expect(position()).toBe("Suggestion 1 of 2");
});

test("an Undo all the hub refuses part way puts back what it did not take back", async () => {
  open([LOOP, PROXY], "/issues/review", {
    "POST /api/issues/4/reopen": {
      status: 409,
      body: { detail: "The issue changed while you looked." },
    },
  });
  await shown("Suggestion 1 of 2");
  key("Enter");
  key("Enter");
  press("Undo all");
  expect(position()).toBe("Suggestion 1 of 2");
  await shown("Suggestion 2 of 2");
  expect(sideRows()[0]).toContain("Accepted");
  expect(within(card()).getByRole("alert")).toHaveTextContent(
    "The issue changed while you looked.",
  );
});

test("a suggestion is a panel: where it is from as chips, and what it rests on in a well", async () => {
  open([PROXY, BRIDGE]);
  await shown("Suggestion 1 of 2");
  const here = card();
  expect(here).toHaveClass("panel");
  expect(
    Array.from(here.querySelectorAll(".iss-rv-where > .chip")).map(
      (chip) => chip.textContent,
    ),
  ).toEqual(["Warning", "web-1", "caddy"]);
  expect(here.querySelector(".iss-rv-evidence")).toHaveClass("well");
  expect(here.querySelector(".iss-rv-well")).toHaveClass("well");
  expect(document.querySelector(".iss-rv-side")).toHaveClass("panel");
});
