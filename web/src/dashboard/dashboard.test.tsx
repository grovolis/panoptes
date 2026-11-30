import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/preact";
import { afterEach, expect, test, vi } from "vitest";

import { App } from "../app";
import { clock } from "../format";
import css from "../style.css?raw";
import { navigate } from "../router";
import {
  authState,
  fill,
  healthy,
  press,
  stubApi,
  type Reply,
} from "../test-helpers";

const MIN = 60_000;
const H = 60 * MIN;
// Two days ahead, so that the time is always shown with its day.
const LEARNS_UNTIL = Date.now() + 2 * 24 * H;

type Body = Record<string, unknown>;

function stream(overrides: Body = {}): Body {
  return {
    id: 11,
    name: "app",
    key: "app",
    state: "reading",
    events_per_hour: 312,
    last_event_ms: Date.now() - 2_000,
    open_issues: 0,
    no_logs: null,
    error: null,
    ...overrides,
  };
}

function source(overrides: Body = {}): Body {
  return {
    id: 1,
    name: "nas",
    network: null,
    kind: "docker_local",
    enabled: true,
    state: "healthy",
    error: null,
    events_per_hour: 312,
    last_read_ms: Date.now() - 2 * MIN,
    open_issues: 0,
    learning_until_ms: Date.now() - 86_400_000,
    streams: [stream()],
    ...overrides,
  };
}

function need(overrides: Body = {}): Body {
  return {
    reason: "new",
    title: "ERROR one",
    issue_id: 42,
    source: { id: 1, name: "nas" },
    stream: { id: 11, name: "app" },
    since_ms: Date.now() - 52 * MIN,
    count: 5,
    level: 40,
    error: null,
    muted: false,
    alert_sent_ms: null,
    summary: null,
    fold: null,
    topic: null,
    related: 0,
    folded: 1,
    ...overrides,
  };
}

function dashboard(
  overrides: {
    verdict?: Body;
    needs?: Body[];
    needs_more?: number;
    can_wait?: Body[];
    can_wait_more?: number;
    pipeline?: Body;
    model?: Body;
    sources?: Body[];
    interval_seconds?: number;
    next_digest_ms?: number | null;
    heartbeat?: Body;
    extra?: Body;
  } = {},
): Body {
  const now = Date.now();
  return {
    verdict: {
      state: "quiet",
      needs: 0,
      streams: 1,
      sources: 1,
      last_run_ms: now - 30_000,
      next_run_ms: now + 270_000,
      learning: [],
      ...overrides.verdict,
    },
    needs: overrides.needs ?? [],
    needs_more: overrides.needs_more ?? 0,
    can_wait: overrides.can_wait ?? [],
    can_wait_more: overrides.can_wait_more ?? 0,
    pipeline: {
      events_read: 184302,
      candidates: 2911,
      patterns: 47,
      known_or_ignored: 43,
      new_issues: 0,
      runs: 12,
      triaged: 0,
      model_cost_usd: "0.000000",
      model_cost_known: true,
      digest_items: 0,
      alerts: 0,
      ...overrides.pipeline,
    },
    model: {
      state: "off",
      reason: "no_provider",
      sentence: "No model provider is set up, so issues are judged by rules.",
      preset: null,
      model: null,
      priced: false,
      last_error: null,
      ...overrides.model,
    },
    sources: overrides.sources ?? [source()],
    interval_seconds: overrides.interval_seconds ?? 300,
    next_digest_ms:
      overrides.next_digest_ms === undefined ? null : overrides.next_digest_ms,
    heartbeat: {
      configured: false,
      last_ms: null,
      ok: null,
      failing_since_ms: null,
      ...overrides.heartbeat,
    },
    ...overrides.extra,
  };
}

function lane(sourceId: number, overrides: Body = {}): Body {
  return {
    source_id: sourceId,
    events: Array.from({ length: 24 }, (_, i) => (i % 5) * 10),
    marks: Array.from({ length: 24 }, () => null),
    need: null,
    can_wait: 0,
    ...overrides,
  };
}

function lanes(items: Body[] = [lane(1)]): Reply {
  return {
    body: { first_hour_ms: Date.now() - 23 * H, hours: 24, lanes: items },
  };
}

function open(body: Body | Reply[], extra: Parameters<typeof stubApi>[0] = {}) {
  window.history.replaceState(null, "", "/");
  const fetched = stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": authState({ signed_in: true }),
    "GET /api/settings/pipeline": {
      body: { values: { interval_seconds: 300 } },
    },
    "GET /api/dashboard": Array.isArray(body) ? body : { body },
    "GET /api/sources/lanes": lanes(),
    "GET /api/maintenance": { body: { windows: [] } },
    ...extra,
  });
  render(<App />);
  return fetched;
}

function rows(region: HTMLElement): HTMLElement[] {
  return Array.from(region.querySelectorAll<HTMLElement>("a.need"));
}

// Every block that opens with this media query, joined.
function withinMedia(media: string): string {
  const opening = `@media ${media} {`;
  const blocks: string[] = [];
  for (
    let start = css.indexOf(opening);
    start >= 0;
    start = css.indexOf(opening, start + 1)
  ) {
    const body = start + opening.length;
    let depth = 1;
    for (let i = body; i < css.length; i += 1) {
      if (css[i] === "{") depth += 1;
      if (css[i] === "}") depth -= 1;
      if (depth === 0) {
        blocks.push(css.slice(body, i));
        break;
      }
    }
  }
  return blocks.join("\n");
}

// The body of the first rule whose whole selector is this one, inside the
// given media query or anywhere without one.
function rule(selector: string, media?: string): string {
  const text = media === undefined ? css : withinMedia(media);
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return (
    new RegExp(`(?:^|[{}]\\s*)${escaped} \\{([^}]*)\\}`).exec(text)?.[1] ?? ""
  );
}

afterEach(() => {
  vi.useRealTimers();
});

test("asks for today from the browser's midnight, and for three days of lanes", async () => {
  const fetched = open(dashboard());
  await screen.findByRole("heading", {
    level: 1,
    name: "Nothing needs your attention",
  });
  const [call] = fetched.to("GET /api/dashboard");
  const midnight = new Date();
  midnight.setHours(0, 0, 0, 0);
  expect(call?.path).toBe(
    `/api/dashboard?day_start_ms=${String(midnight.getTime())}`,
  );
  expect(fetched.to("GET /api/sources/lanes")[0]?.path).toBe(
    "/api/sources/lanes?hours=72",
  );
});

test("one quiet host with no network and nothing read today shows no amber or red and no network", async () => {
  const now = Date.now();
  open(
    dashboard({
      pipeline: {
        events_read: 0,
        candidates: 0,
        patterns: 0,
        known_or_ignored: 0,
        triaged: 0,
        digest_items: 0,
        alerts: 0,
      },
      verdict: { last_run_ms: now - 30_000, next_run_ms: now + 270_000 },
    }),
  );
  expect(
    await screen.findByRole("heading", {
      level: 1,
      name: "Nothing needs your attention",
    }),
  ).toBeInTheDocument();
  expect(document.title).toBe("Overview · Panoptes");
  expect(
    screen.getByText(
      `1 host, 1 stream. Last read ${clock(now - 30_000)}, next ${clock(now + 270_000)}.`,
    ),
  ).toBeInTheDocument();
  expect(
    document.querySelector(".mark.down, .mark.worse, .mark.new"),
  ).toBeNull();

  const needs = screen.getByRole("region", { name: "Needs attention" });
  expect(rows(needs)).toHaveLength(0);
  expect(foot(needs)).toBeNull();

  const hosts = screen.getByRole("region", { name: "Hosts" });
  expect(within(hosts).queryByRole("heading", { level: 3 })).toBeNull();
  expect(within(hosts).queryByText("No network")).toBeNull();
  const host = within(hosts).getByRole("link", { name: /nas/ });
  expect(host).toHaveAttribute("href", "/hosts/1");
  expect(within(host).getByText("Quiet")).toHaveClass("state", "quiet");

  expect(document.querySelector(".funnel")?.innerHTML).not.toContain("NaN");
});

test("the verdict carries a pulse while something needs attention and none on a quiet day", async () => {
  open(
    dashboard({
      verdict: { state: "attention", needs: 1 },
      needs: [need()],
    }),
  );
  const title = await screen.findByRole("heading", {
    level: 1,
    name: "1 issue needs your attention",
  });
  const pulse = title.querySelector(".pulse");
  expect(pulse).not.toBeNull();
  expect(pulse).toHaveAttribute("aria-hidden", "true");
  cleanup();

  open(dashboard());
  const quiet = await screen.findByRole("heading", {
    level: 1,
    name: "Nothing needs your attention",
  });
  expect(quiet.querySelector(".pulse")).toBeNull();
  expect(document.querySelector(".pulse")).toBeNull();
});

test("the Lanes and List switch sits in the verdict's row, not in the hosts window", async () => {
  open(dashboard());
  const control = await screen.findByRole("group", { name: "Hosts view" });
  const row = screen
    .getByRole("heading", { level: 1 })
    .closest(".verdict-head") as HTMLElement;
  expect(row).toContainElement(control);
  const hosts = screen.getByRole("region", { name: "Hosts" });
  expect(within(hosts).queryByRole("group", { name: "Hosts view" })).toBeNull();
});

test("the verdict is withheld while the first read is out", async () => {
  open([{ hang: true }]);
  expect(
    await screen.findByRole("heading", { level: 1, name: "Overview" }),
  ).toBeInTheDocument();
  expect(screen.getByRole("status")).toHaveTextContent("Reading the hub");
  expect(screen.queryByText(/Nothing needs your attention/)).toBeNull();
  expect(document.title).toBe("Overview · Panoptes");
});

test("each verdict state shows its sentence as the page title", async () => {
  const cases: [Body, Body[], string][] = [
    [{ state: "quiet" }, [], "Nothing needs your attention"],
    [
      { state: "attention", needs: 1 },
      [need()],
      "1 issue needs your attention",
    ],
    [
      { state: "attention", needs: 3 },
      [need(), need({ issue_id: 43 }), need({ issue_id: 44 })],
      "3 issues need your attention",
    ],
    [
      {
        state: "learning",
        learning: [{ source_id: 1, name: "nas", until_ms: LEARNS_UNTIL }],
      },
      [],
      "Learning what normal looks like",
    ],
    [
      { state: "reading", last_run_ms: null, next_run_ms: null },
      [],
      "Reading your sources…",
    ],
    [
      {
        state: "empty",
        sources: 0,
        streams: 0,
        last_run_ms: null,
        next_run_ms: null,
      },
      [],
      "Not watching anything yet",
    ],
  ];
  for (const [verdict, needs, sentence] of cases) {
    open(dashboard({ verdict, needs }));
    await screen.findByRole("heading", { level: 1, name: sentence });
    const count = typeof verdict.needs === "number" ? verdict.needs : 0;
    await vi.waitFor(() => {
      expect(document.title).toBe(
        count > 0
          ? `(${String(count)}) Overview · Panoptes`
          : "Overview · Panoptes",
      );
    });
    const main = screen.getByRole("main");
    if (verdict.state === "learning") {
      expect(within(main).getByText(/^Learning until/)).toHaveTextContent(
        `Learning until ${clock(LEARNS_UNTIL)} (nas).`,
      );
      expect(within(main).queryByText(/not raised as issues/)).toBeNull();
    }
    if (verdict.state === "empty") {
      expect(within(main).getByRole("link", { name: "Hosts" })).toHaveAttribute(
        "href",
        "/hosts",
      );
    }
    if (verdict.state === "reading") {
      expect(within(main).getByText(/No run has finished yet/)).toBeVisible();
    }
    expect(
      screen.queryByText(/could not be refreshed|more than two intervals/),
    ).toBeNull();
    await act(() => {
      document.body.innerHTML = "";
    });
  }
});

test("the bar counts down to the next read the dashboard gave", async () => {
  open(dashboard());
  const count = await screen.findByText(/^Next read in 4:\d\d$/);
  expect(document.querySelector(".topbar")).toContainElement(count);
});

test("the Issues count is what needs attention", async () => {
  open(
    dashboard({ verdict: { state: "attention", needs: 3 }, needs: [need()] }),
  );
  await screen.findByText("3 issues need your attention");
  expect(
    screen.getByRole("link", { name: "Issues 3 need attention" }),
  ).toBeInTheDocument();
});

test("a need row is one link with its host tile, title, summary, state, where, count and since", async () => {
  const sent = new Date().setHours(13, 12, 0, 0);
  const since = Date.now() - 52 * MIN;
  open(
    dashboard({
      verdict: { state: "attention", needs: 24 },
      sources: [
        source({ id: 1, name: "db-1", state: "attention" }),
        source({ id: 2, name: "backup-1", state: "unreachable" }),
      ],
      needs: [
        need({
          reason: "worse",
          title: "Replication is falling further behind",
          source: { id: 1, name: "db-1" },
          stream: { id: 11, name: "postgres" },
          summary: "The standby is 2.1 GB behind.",
          alert_sent_ms: sent,
          count: 41,
          since_ms: since,
        }),
        need({
          reason: "unreachable",
          title: "The source cannot be reached",
          issue_id: null,
          source: { id: 2, name: "backup-1" },
          stream: null,
          count: 1,
          level: null,
          error: "Cannot connect to the agent.",
          muted: true,
        }),
        need({ reason: "urgent", issue_id: 45, title: "ERROR urgent" }),
      ],
      needs_more: 21,
    }),
    {
      "GET /api/sources/lanes": lanes([lane(1), lane(2)]),
    },
  );
  const region = await screen.findByRole("region", { name: "Needs attention" });
  const [worse, down, urgent] = rows(region) as [
    HTMLElement,
    HTMLElement,
    HTMLElement,
  ];
  expect(worse).toHaveAttribute("href", "/issues/42");
  // The tile says which host in two letters and is not read out; the dot
  // is amber for attention and red for a host out of reach.
  const tile = worse.querySelector(".tile") as HTMLElement;
  expect(tile).toHaveTextContent("D1");
  expect(tile).toHaveAttribute("aria-hidden", "true");
  expect(tile).toHaveClass("attn");
  expect(down.querySelector(".tile")).toHaveClass("down");
  expect(urgent.querySelector(".tile")).toHaveClass("attn");
  expect(worse.querySelector(".head")).toBeNull();
  // The text column is not the page's padded .body.
  expect(worse.querySelector(".body")).toBeNull();
  expect(worse.querySelector(".words")).not.toBeNull();
  expect(within(worse).getByText("Worse")).toHaveClass("state", "worse");
  expect(
    within(worse).getByText("Replication is falling further behind"),
  ).toBeInTheDocument();
  expect(
    within(worse).getByText("The standby is 2.1 GB behind."),
  ).toBeInTheDocument();
  const tag = within(worse).getByText("Alert sent 13:12");
  expect(tag).toHaveClass("fact", "sent");
  expect(tag.querySelector(".mark")).toBeNull();
  const where = worse.querySelector(".where") as HTMLElement;
  expect(Array.from(where.children).map((c) => c.textContent)).toEqual([
    "db-1",
    "postgres",
  ]);
  expect(worse.querySelector(".seen")).toHaveTextContent("Seen 41");
  expect(worse.querySelector(".since")).toHaveTextContent(
    `since ${clock(since)}`,
  );

  // A need without an issue goes to its host, and says why under its title.
  expect(down).toHaveAttribute("href", "/hosts/2");
  expect(within(down).getByText("Unreachable")).toHaveClass("state", "down");
  expect(within(down).getByText("Muted")).toHaveClass("fact");
  expect(
    within(down).getByText("Cannot connect to the agent."),
  ).toBeInTheDocument();
  expect(within(down).getByText("the whole host")).toBeInTheDocument();
  expect(down.querySelector(".seen")?.textContent).toBe("");
  expect(down.querySelector(".since")).toHaveTextContent("since ");
  expect(within(worse).queryByText("Muted")).toBeNull();

  expect(within(urgent).getByText("Urgent")).toHaveClass("state", "new");
  expect(
    within(urgent).getByText("The model judged this urgent."),
  ).toBeInTheDocument();

  expect(
    within(region).getByRole("link", { name: "and 21 more" }),
  ).toHaveAttribute("href", "/issues");
  // The columns' head row is gone: each row says what its figures are.
  expect(region.querySelector(".h")).toBeNull();
  const all = within(region).getByRole("link", { name: "All issues" });
  expect(all).toHaveAttribute("href", "/issues");
  expect(all).toHaveClass("go");
  expect(within(region).getByRole("link", { name: "and 21 more" })).toHaveClass(
    "go",
  );
});

test("an alert sent on an earlier day names the day", async () => {
  const sent = new Date(2026, 10, 3, 9, 12).getTime();
  open(
    dashboard({
      verdict: { state: "attention", needs: 1 },
      needs: [need({ alert_sent_ms: sent })],
    }),
  );
  await screen.findByRole("region", { name: "Needs attention" });
  expect(screen.getByText(`Alert sent ${clock(sent)}`)).toBeInTheDocument();
});

test("an untriaged need is marked Untriaged, and a new one New", async () => {
  open(
    dashboard({
      verdict: { state: "attention", needs: 2 },
      needs: [
        need({ reason: "untriaged", title: "ERROR waiting", issue_id: 50 }),
        need({ reason: "new", title: "ERROR fresh", issue_id: 51 }),
      ],
    }),
  );
  const region = await screen.findByRole("region", { name: "Needs attention" });
  const [waiting, fresh] = rows(region) as [HTMLElement, HTMLElement];
  expect(within(waiting).getByText("Untriaged")).toHaveClass("state", "new");
  expect(within(waiting).queryByText("New")).toBeNull();
  expect(within(fresh).getByText("New")).toHaveClass("state", "new");
});

test("a stream that could not be read needs attention and says why", async () => {
  const reason = "Docker stopped sending this stream's log.";
  open(
    dashboard({
      verdict: { state: "attention", needs: 1 },
      needs: [
        need({
          reason: "unread",
          title: "The stream could not be read",
          issue_id: null,
          count: 1,
          level: null,
          error: reason,
        }),
      ],
    }),
  );
  const region = await screen.findByRole("region", { name: "Needs attention" });
  const [row] = rows(region) as [HTMLElement];
  expect(row).toHaveAttribute("href", "/hosts/1");
  expect(within(row).getByText("Not read")).toHaveClass("state", "new");
  expect(within(row).getByText(reason)).toBeInTheDocument();
});

test("a Home Assistant left with its kind's name is named once", async () => {
  const whole = {
    issue_id: null,
    source: { id: 4, name: "Home Assistant" },
    stream: null,
  };
  open(
    dashboard({
      verdict: { state: "attention", needs: 1 },
      sources: [
        source({ id: 4, name: "Home Assistant", kind: "home_assistant" }),
      ],
      needs: [need({ ...whole, title: "A repair is open", issue_id: 70 })],
    }),
    { "GET /api/sources/lanes": lanes([lane(4)]) },
  );
  const needs = await screen.findByRole("region", { name: "Needs attention" });
  const where = rows(needs)[0]?.querySelector(".where") as HTMLElement;
  expect(Array.from(where.children).map((c) => c.textContent)).toEqual([
    "Home Assistant",
  ]);
});

test("a Home Assistant with its own name says its kind under it, ", async () => {
  const whole = {
    source: { id: 4, name: "ha-frontdesk" },
    stream: null,
  };
  open(
    dashboard({
      verdict: { state: "attention", needs: 1 },
      sources: [
        source({ id: 4, name: "ha-frontdesk", kind: "home_assistant" }),
      ],
      needs: [need({ ...whole, title: "A repair is open", issue_id: 70 })],
    }),
    { "GET /api/sources/lanes": lanes([lane(4)]) },
  );
  const needs = await screen.findByRole("region", { name: "Needs attention" });
  const where = rows(needs)[0]?.querySelector(".where") as HTMLElement;
  expect(Array.from(where.children).map((c) => c.textContent)).toEqual([
    "ha-frontdesk",
    "Home Assistant",
  ]);
});

test("a folded need links to its host's issues and counts what it holds", async () => {
  open(
    dashboard({
      verdict: { state: "attention", needs: 1 },
      sources: [
        source({ id: 4, name: "ha-frontdesk", kind: "home_assistant" }),
      ],
      needs: [
        need({
          title: "12 repairs are open in Home Assistant",
          issue_id: null,
          source: { id: 4, name: "ha-frontdesk" },
          stream: null,
          count: 12,
          fold: "4:repair:new",
          folded: 12,
        }),
      ],
    }),
    { "GET /api/sources/lanes": lanes([lane(4)]) },
  );
  const region = await screen.findByRole("region", { name: "Needs attention" });
  const [row] = rows(region) as [HTMLElement];
  expect(row).toHaveAttribute("href", "/issues?source=4");
  expect(
    within(row).getByText("12 repairs are open in Home Assistant"),
  ).toBeInTheDocument();
  expect(row.querySelector(".seen")).toHaveTextContent("12");
});

function foot(region: HTMLElement): HTMLElement | null {
  return region.querySelector<HTMLElement>("a.foot-link");
}

test("the card ends in a link to what can wait and says when the digest goes", async () => {
  const digest = new Date();
  digest.setDate(digest.getDate() + 1);
  digest.setHours(8, 0, 0, 0);
  open(
    dashboard({
      verdict: { state: "attention", needs: 1 },
      needs: [need()],
      can_wait: Array.from({ length: 5 }, (_, i) =>
        need({ reason: "digest", issue_id: 60 + i }),
      ),
      can_wait_more: 4,
      next_digest_ms: digest.getTime(),
    }),
  );
  const region = await screen.findByRole("region", { name: "Needs attention" });
  const link = foot(region) as HTMLElement;
  expect(link).toHaveAttribute("href", "/issues?severity=digest");
  expect(link.querySelector("b")).toHaveTextContent("9 can wait");
  expect(link).toHaveTextContent("9 can wait for tomorrow's digest at 08:00");
  expect(link.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
  // The issues that can wait are not listed as rows of their own.
  expect(screen.queryByRole("region", { name: "Can wait" })).toBeNull();
  expect(rows(region)).toHaveLength(1);
});

test("one that can wait is said in the singular, and with no digest due it says the next", async () => {
  open(
    dashboard({
      verdict: { state: "attention", needs: 1 },
      needs: [need()],
      can_wait: [need({ reason: "digest", issue_id: 60 })],
      next_digest_ms: null,
    }),
  );
  const region = await screen.findByRole("region", { name: "Needs attention" });
  expect(foot(region)).toHaveTextContent("1 can wait for the next digest");
});

test("a digest later today is said to be today's, and one further off names its day", async () => {
  const later = new Date();
  later.setHours(23, 30, 0, 0);
  const far = new Date();
  far.setDate(far.getDate() + 3);
  far.setHours(8, 0, 0, 0);
  open(
    dashboard({
      verdict: { state: "attention", needs: 1 },
      needs: [need()],
      can_wait: [need({ reason: "digest", issue_id: 60 })],
      next_digest_ms: later.getTime(),
    }),
  );
  const region = await screen.findByRole("region", { name: "Needs attention" });
  expect(foot(region)).toHaveTextContent(
    "1 can wait for today's digest at 23:30",
  );
  cleanup();
  open(
    dashboard({
      verdict: { state: "attention", needs: 1 },
      needs: [need()],
      can_wait: [need({ reason: "digest", issue_id: 60 })],
      next_digest_ms: far.getTime(),
    }),
  );
  const again = await screen.findByRole("region", { name: "Needs attention" });
  expect(foot(again)).toHaveTextContent(
    `1 can wait for the digest at ${clock(far.getTime())}`,
  );
});

test("there is no foot link when nothing can wait", async () => {
  open(
    dashboard({ verdict: { state: "attention", needs: 1 }, needs: [need()] }),
  );
  const region = await screen.findByRole("region", { name: "Needs attention" });
  expect(foot(region)).toBeNull();
});

test("a quiet card still ends in the link when something can wait", async () => {
  open(
    dashboard({
      can_wait: [need({ reason: "digest", issue_id: 60 })],
      next_digest_ms: new Date(2026, 10, 20, 8, 0).getTime(),
    }),
  );
  const region = await screen.findByRole("region", { name: "Needs attention" });
  expect(
    within(region).getByText("Nothing needs your attention right now."),
  ).toBeInTheDocument();
  expect(foot(region)).toHaveAttribute("href", "/issues?severity=digest");
});

test("there are no figure tiles, no pipeline bars and no activity", async () => {
  open(
    dashboard({
      extra: {
        kpis: {
          streams_watched: 1,
          streams_total: 1,
          open_issues: 215,
          events_today: 7,
          patterns_today: 47,
        },
        activity: [
          {
            at_ms: Date.now(),
            kind: "change",
            text: "app image changed",
            issue_id: null,
            digest_id: null,
          },
        ],
      },
    }),
  );
  await screen.findByText("Nothing needs your attention");
  expect(screen.queryByRole("list", { name: "Today in figures" })).toBeNull();
  expect(screen.queryByRole("region", { name: "Recent activity" })).toBeNull();
  expect(screen.queryByRole("region", { name: "Today's pipeline" })).toBeNull();
  expect(screen.queryByRole("region", { name: "Sources" })).toBeNull();
  expect(screen.queryByText("app image changed")).toBeNull();
  expect(screen.queryByText("215")).toBeNull();
});

test("the hosts are listed by network, troubled first, each with its words and a day of bars", async () => {
  localStorage.setItem("panoptes.hosts-view", "list");
  open(
    dashboard({
      verdict: { state: "attention", needs: 2, sources: 5 },
      sources: [
        source({ id: 1, name: "web-1", network: "Office" }),
        source({ id: 2, name: "web-2", network: "Office" }),
        source({
          id: 3,
          name: "db-1",
          network: "Warehouse",
          state: "attention",
        }),
        source({ id: 4, name: "ha-frontdesk", kind: "home_assistant" }),
        source({
          id: 5,
          name: "backup-1",
          network: "Warehouse",
          state: "unreachable",
        }),
      ],
    }),
    {
      "GET /api/sources/lanes": lanes([
        lane(1),
        lane(2),
        lane(3, {
          need: { reason: "worse", title: "Replication", stream: "postgres" },
        }),
        lane(4, { can_wait: 2 }),
        lane(5, {
          need: {
            reason: "unreachable",
            title: "backup-1 cannot be reached",
            stream: null,
          },
        }),
      ]),
    },
  );
  const hosts = await screen.findByRole("region", { name: "Hosts" });
  await within(hosts).findByText("Worse, postgres");
  // Warehouse has a host in trouble, so it comes before Office.
  expect(
    within(hosts)
      .getAllByRole("heading", { level: 3 })
      .map((h) => h.textContent),
  ).toEqual(["Warehouse", "Office", "No network"]);
  const links = within(hosts)
    .getAllByRole("link")
    .filter((a) => a.classList.contains("host-row"));
  expect(links.map((a) => a.getAttribute("href"))).toEqual([
    "/hosts/5",
    "/hosts/3",
    "/hosts/1",
    "/hosts/2",
    "/hosts/4",
  ]);
  const words = links.map((a) => a.querySelector(".state")?.textContent);
  expect(words).toEqual([
    "Unreachable",
    "Worse, postgres",
    "Quiet",
    "Quiet",
    "Quiet, 2 can wait",
  ]);
  for (const link of links) {
    const spark = link.querySelector(".spark");
    expect(spark).toHaveAttribute("aria-hidden", "true");
    expect(spark?.querySelectorAll("i")).toHaveLength(24);
  }
});

test("the list keeps the hosts' names and states when the hours cannot be read", async () => {
  localStorage.setItem("panoptes.hosts-view", "list");
  open(
    dashboard({
      sources: [source({ state: "unreachable", name: "backup-1" })],
    }),
    { "GET /api/sources/lanes": { status: 500, body: { detail: "Busy." } } },
  );
  const hosts = await screen.findByRole("region", { name: "Hosts" });
  expect(
    await within(hosts).findByText("The hosts' activity could not be read."),
  ).toBeInTheDocument();
  const link = within(hosts).getByRole("link", { name: /backup-1/ });
  expect(within(link).getByText("Unreachable")).toHaveClass("state", "down");
  expect(link.querySelector(".spark")).toBeNull();
});

test("hostile text from the API renders as text", async () => {
  const hostile = "<script>alert(1)</script>";
  open(
    dashboard({
      verdict: { state: "attention", needs: 1 },
      needs: [
        need({
          title: hostile,
          summary: hostile,
          stream: { id: 11, name: hostile },
          source: { id: 1, name: hostile },
        }),
      ],
      sources: [source({ name: hostile, network: hostile })],
    }),
  );
  await screen.findByText("1 issue needs your attention");
  expect(document.querySelector("script")).toBeNull();
  expect(
    screen.getAllByText(hostile, { exact: false }).length,
  ).toBeGreaterThanOrEqual(5);
});

test("refreshes every interval and on focus, and the stale note still shows", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  // The test advances its clock by minutes, which just before midnight would
  // change the browser's midnight the dashboard asks for.
  vi.setSystemTime(new Date(2026, 10, 20, 12, 0));
  const fetched = open([
    { body: dashboard({ interval_seconds: 60 }) },
    { body: dashboard({ interval_seconds: 60, verdict: { streams: 7 } }) },
    { body: dashboard({ interval_seconds: 60, verdict: { streams: 8 } }) },
    { status: 502 },
  ]);
  await screen.findByText("Nothing needs your attention");
  expect(fetched.to("GET /api/dashboard")).toHaveLength(1);
  expect(fetched.to("GET /api/sources/lanes")).toHaveLength(1);

  // Preact installs the timer up to 100 ms after the render, so a whole interval
  // is not always enough.
  await act(async () => {
    await vi.advanceTimersByTimeAsync(61_000);
  });
  expect(fetched.to("GET /api/dashboard")).toHaveLength(2);
  expect(await screen.findByText(/7 streams/)).toBeInTheDocument();
  expect(fetched.to("GET /api/sources/lanes")).toHaveLength(2);

  await act(() => {
    fireEvent.focus(window);
  });
  expect(fetched.to("GET /api/dashboard")).toHaveLength(3);
  expect(await screen.findByText(/8 streams/)).toBeInTheDocument();

  // The hub stops answering: the verdict stays, but says how old it is.
  await act(async () => {
    await vi.advanceTimersByTimeAsync(3 * 60_000);
  });
  expect(screen.getByText("Nothing needs your attention")).toBeInTheDocument();
  expect(screen.getByText(/could not be refreshed/)).toBeInTheDocument();
});

test("reads again five seconds after the next run is due, then every 15 s while it is still due", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const start = Date.now();
  const fetched = open([
    { body: dashboard({ verdict: { next_run_ms: start + 20_000 } }) },
    // The pass has not written its row yet, so the next run is still past.
    { body: dashboard({ verdict: { next_run_ms: start + 20_000 } }) },
    { body: dashboard({ verdict: { next_run_ms: start + 320_000 } }) },
  ]);
  await screen.findByText("Nothing needs your attention");
  expect(fetched.to("GET /api/dashboard")).toHaveLength(1);

  await act(async () => {
    await vi.advanceTimersByTimeAsync(24_000);
  });
  expect(fetched.to("GET /api/dashboard")).toHaveLength(1);
  await act(async () => {
    await vi.advanceTimersByTimeAsync(1_500);
  });
  expect(fetched.to("GET /api/dashboard")).toHaveLength(2);

  await act(async () => {
    await vi.advanceTimersByTimeAsync(15_500);
  });
  expect(fetched.to("GET /api/dashboard")).toHaveLength(3);

  // The answer is no longer due, so nothing more until its own time.
  await act(async () => {
    await vi.advanceTimersByTimeAsync(60_000);
  });
  expect(fetched.to("GET /api/dashboard")).toHaveLength(3);
});

test("a next run that stays due is read again at most eight times", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const fetched = open(
    dashboard({ verdict: { next_run_ms: Date.now() - 1_000 } }),
  );
  await screen.findByText("Nothing needs your attention");
  // A step at a time, so that each answer is in before the next is planned.
  for (let step = 0; step < 18; step += 1) {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(15_500);
    });
  }
  // Nine reads in all, and none from the interval's own beat at 300 s yet.
  expect(fetched.to("GET /api/dashboard")).toHaveLength(9);
});

test("leaving the overview stops its extra reads", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const fetched = open(
    dashboard({ verdict: { next_run_ms: Date.now() + 20_000 } }),
  );
  await screen.findByText("Nothing needs your attention");
  cleanup();
  await act(async () => {
    await vi.advanceTimersByTimeAsync(60_000);
  });
  expect(fetched.to("GET /api/dashboard")).toHaveLength(1);
});

async function signInAgain() {
  await screen.findByRole("heading", { level: 1, name: "Sign in" });
  fill("User name", "owner");
  fill("Password", "a long synthetic passphrase");
  fill("Code from your authenticator", "123456");
  press("Sign in");
}

function topBar(): HTMLElement {
  const found = document.querySelector<HTMLElement>("header.topbar");
  if (found === null) throw new Error("the page has no top bar");
  return found;
}

function expectBarForgotten() {
  const bar = topBar();
  expect(bar.querySelector(".needs-count")).toBeNull();
  expect(bar).not.toHaveTextContent(/Next read|Reading/);
  expect(document.querySelector(".read-label")).toBeNull();
  expect(document.title).not.toMatch(/^\(3\)/);
}

const ATTENTION = {
  verdict: { state: "attention", needs: 3 },
  needs: [need(), need({ issue_id: 43 }), need({ issue_id: 44 })],
};

test("signing out forgets the count and the run, so the next session starts without them", async () => {
  open([{ body: dashboard(ATTENTION) }, { hang: true }], {
    "GET /api/auth/state": [
      authState({ signed_in: true, csrf: "token-session" }),
      authState({ csrf: "token-after" }),
      authState({ signed_in: true, csrf: "token-again" }),
    ],
    "POST /api/auth/sign-out": { status: 204 },
    "POST /api/auth/sign-in": {
      body: { csrf: "token-again", recovery_codes_left: 10 },
    },
  });
  await screen.findByText("3 issues need your attention");
  const bar = topBar();
  expect(bar.querySelector(".needs-count")).toHaveTextContent("3");
  expect(bar).toHaveTextContent(/Next read in/);

  await act(() => {
    navigate("/settings/account");
  });
  fireEvent.click(await screen.findByRole("button", { name: "Sign out" }));
  await signInAgain();
  await screen.findByRole("heading", {
    level: 1,
    name: "Account and security",
  });
  expectBarForgotten();
});

test("a session that ends with a 401 forgets the count and the run", async () => {
  open([{ body: dashboard(ATTENTION) }, { status: 401 }, { hang: true }], {
    "GET /api/auth/state": [
      authState({ signed_in: true, csrf: "token-session" }),
      authState({ csrf: "token-after" }),
      authState({ signed_in: true, csrf: "token-again" }),
    ],
    "POST /api/auth/sign-in": {
      body: { csrf: "token-again", recovery_codes_left: 10 },
    },
  });
  await screen.findByText("3 issues need your attention");
  await act(() => {
    fireEvent.focus(window);
  });
  await signInAgain();
  // The overview's read after signing in never answers, so whatever the bar
  // shows is left over from the session before.
  await screen.findByRole("heading", { level: 1, name: "Overview" });
  expectBarForgotten();
});

test("a verdict from a run more than two intervals old says so", async () => {
  open(
    dashboard({
      verdict: {
        last_run_ms: Date.now() - 11 * MIN,
        next_run_ms: Date.now() - 6 * MIN,
      },
    }),
  );
  await screen.findByText("Nothing needs your attention");
  expect(
    screen.getByText(/last run finished .* more than two intervals ago/i),
  ).toBeInTheDocument();
});

test("a dashboard the hub refuses says so and can be read again", async () => {
  open([
    { status: 500, body: { detail: "The database is busy." } },
    { body: dashboard() },
  ]);
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The database is busy.",
  );
  expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(
    "Overview",
  );
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(
    await screen.findByText("Nothing needs your attention"),
  ).toBeInTheDocument();
});

test("a read the hub never answers is given up, and the verdict says it is old", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const fetched = open([
    { body: dashboard({ interval_seconds: 60 }) },
    { hang: true },
  ]);
  await screen.findByText("Nothing needs your attention");

  // The second read hangs; after 15 s it is given up, so the next one goes out.
  await act(async () => {
    await vi.advanceTimersByTimeAsync(60_000 + 15_000);
  });
  expect(fetched.to("GET /api/dashboard")).toHaveLength(2);
  await act(async () => {
    // The interval started a moment after the first answer.
    await vi.advanceTimersByTimeAsync(46_000);
  });
  expect(fetched.to("GET /api/dashboard")).toHaveLength(3);

  // Every read since hangs too, yet the clock moves on and the note appears.
  await act(async () => {
    await vi.advanceTimersByTimeAsync(30_000);
  });
  expect(screen.getByText("Nothing needs your attention")).toBeInTheDocument();
  expect(screen.getByText(/could not be refreshed/)).toBeInTheDocument();
});

test("a title's varying parts are chips, and a title is only ever text", async () => {
  open(
    dashboard({
      verdict: { state: "attention", needs: 1 },
      needs: [
        need({
          title: "Connection from <ip> refused after <n> tries <b>x</b>",
        }),
      ],
    }),
  );
  const region = await screen.findByRole("region", { name: "Needs attention" });
  const [row] = rows(region) as [HTMLElement];
  expect(
    Array.from(row.querySelectorAll(".t .tok")).map((c) => c.textContent),
  ).toEqual(["ip", "n"]);
  expect(row.querySelector(".t b")).toBeNull();
  expect(row.querySelector(".t")).toHaveTextContent(
    "Connection from ip refused after n tries <b>x</b>",
  );
});

test("the funnel sits beside the issue tables, and the old band is gone", async () => {
  open(dashboard());
  await screen.findByRole("region", { name: "Needs attention" });
  const grid = document.querySelector(".overview-issues") as HTMLElement;
  expect(grid.querySelector(".funnel")).not.toBeNull();
  expect(document.querySelector(".funnel svg")).toBeNull();
});

test("the funnel's bars hold still under reduced motion and stay drawn in forced colours", () => {
  expect(css).toMatch(
    /prefers-reduced-motion: reduce\) \{[^}]*\*[^}]*animation: none !important;/,
  );
  expect(css).toMatch(
    /forced-colors: active\) \{[\s\S]*?\.funnel \.track i[\s\S]*?forced-color-adjust: none;/,
  );
});

test("long titles and names shrink inside their cells, never widening the page", () => {
  expect(rule(".funnel .v")).toContain("overflow-wrap: anywhere;");
  expect(rule(".host-row .n")).toContain("min-width: 0;");
  expect(rule(".need .where")).toContain("min-width: 0;");
  expect(rule(".need .where span")).toContain("overflow-wrap: anywhere;");
  expect(rule(".need .words")).toContain("min-width: 0;");
  expect(rule(".need .words")).not.toContain("padding");
  expect(css).not.toMatch(/\.need \.body/);
  expect(css).toMatch(
    /@media \(pointer: coarse\) \{\s*\.foot-link \{\s*min-height: 44px;/,
  );
  expect(rule(".need .t")).toContain("overflow-wrap: anywhere;");
  expect(rule(".need .tile")).toContain("position: relative;");
});

test("a long host name carries its whole self as a title in the lane and on its card", async () => {
  const name = "production-database-replica-in-the-far-cupboard-01";
  open(
    dashboard({
      verdict: { state: "attention", needs: 1 },
      needs: [need({ source: { id: 1, name } })],
      sources: [source({ name })],
    }),
  );
  await screen.findByText("1 issue needs your attention");
  const lane = document.querySelector<HTMLElement>(
    ".lane:not(.lane-head) .name b",
  );
  expect(lane).toHaveTextContent(name);
  expect(lane).toHaveAttribute("title", name);
  const card = document.querySelector<HTMLElement>("a.need .where span");
  expect(card).toHaveTextContent(name);
  expect(card).toHaveAttribute("title", name);
});

const HEARTBEAT_FAILED =
  /The heartbeat to your outside monitor has failed since/;

test("maintenance of the last day is a line under the verdict", async () => {
  const at = Date.now() - 20 * MIN;
  const fetched = open(dashboard(), {
    "GET /api/maintenance": {
      body: {
        windows: [
          {
            id: 7,
            start_ms: at,
            end_ms: at + 2 * MIN,
            holds_until_ms: Date.now() + 5 * MIN,
            settled: false,
            events: [
              {
                kind: "docker_upgraded",
                words: "Docker upgraded on alpha",
                source_id: 1,
                host: "alpha",
                at_ms: at,
              },
            ],
            more_events: 0,
            began: 4,
            stopped: 0,
            still: 4,
            words: "Docker upgraded on alpha",
          },
        ],
      },
    },
  });
  const line = await vi.waitFor(() => {
    const found = document.querySelector<HTMLElement>(
      ".verdict-notes .maint-line",
    );
    if (found === null) throw new Error("no maintenance line");
    return found;
  });
  expect(line).toHaveTextContent(
    `Docker upgraded on alpha at ${clock(at)} · holding alerts until ${clock(Date.now() + 5 * MIN)}. Show them`,
  );
  expect(fetched.to("GET /api/maintenance")[0]?.path).toBe(
    "/api/maintenance?hours=24",
  );
});

test("no heartbeat line while the heartbeat answers or is not set", async () => {
  open(
    dashboard({
      heartbeat: { configured: true, last_ms: Date.now(), ok: true },
    }),
  );
  await screen.findByText("Nothing needs your attention");
  expect(screen.queryByText(HEARTBEAT_FAILED)).toBeNull();
  cleanup();
  open(dashboard({ heartbeat: { configured: false, ok: false } }));
  await screen.findByText("Nothing needs your attention");
  expect(screen.queryByText(HEARTBEAT_FAILED)).toBeNull();
});

test("a failing heartbeat is said on the overview, with a link to its page", async () => {
  const since = Date.now() - 3 * H;
  open(
    dashboard({
      heartbeat: {
        configured: true,
        last_ms: Date.now() - MIN,
        ok: false,
        failing_since_ms: since,
      },
    }),
  );
  const line = await screen.findByText(HEARTBEAT_FAILED);
  expect(line.textContent).toContain(clock(since));
  const link = within(line.closest("p") as HTMLElement).getByRole("link");
  expect(link).toHaveAttribute("href", "/settings/heartbeat");
});

const LEARNING_NOTE =
  "Problems their logs show are recorded on the Issues page, but kept off this page and not sent to the model or alerted on until then. Health checks and crashes still show here.";

test("the learning note shows while something needs attention", async () => {
  const other = LEARNS_UNTIL + 12 * H;
  open(
    dashboard({
      verdict: {
        state: "attention",
        needs: 3,
        learning: [
          { source_id: 1, name: "nas", until_ms: LEARNS_UNTIL },
          { source_id: 2, name: "pi", until_ms: other },
        ],
      },
      needs: [need(), need({ issue_id: 43 }), need({ issue_id: 44 })],
    }),
  );
  await screen.findByRole("heading", {
    level: 1,
    name: "3 issues need your attention",
  });
  const note = screen.getByText(/^Learning until/);
  expect(note).toHaveTextContent(
    `Learning until ${clock(LEARNS_UNTIL)} (nas) and ${clock(other)} (pi). ${LEARNING_NOTE}`,
  );
  expect(
    within(note).getByRole("link", { name: "What learning does" }),
  ).toHaveAttribute("href", "/learning");
});

test("no learning note once no source learns", async () => {
  open(dashboard({ verdict: { state: "quiet", learning: [] } }));
  await screen.findByRole("heading", {
    level: 1,
    name: "Nothing needs your attention",
  });
  expect(screen.queryByText(/^Learning until/)).toBeNull();
});
