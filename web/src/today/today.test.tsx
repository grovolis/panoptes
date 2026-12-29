import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/preact";
import { afterEach, expect, test, vi } from "vitest";

import { App } from "../app";
import { clock, midnight } from "../format";
import { forgetKept } from "../kept";
import { navigate } from "../router";
import css from "../style.css?raw";
import {
  amberOrRedIn,
  authState,
  deletedClassesIn,
  fill,
  healthy,
  press,
  type Reply,
  ruleFor,
  rulesMatching,
  stubApi,
} from "../test-helpers";
import { firstHour } from "./model";

const MIN = 60_000;
const H = 60 * MIN;
// Two days ahead, so that the time is always shown with its day.
// Ten seconds before an hour turns, so that the reads of a test that runs
// for minutes cross into the next clock hour, as they do on a real hub.
const BEFORE_THE_HOUR = Date.UTC(2026, 11, 3, 15, 59, 50);
const HEARTBEAT_FAILED =
  /The heartbeat to your outside monitor has failed since/;
const NEEDS = "GET /api/issues/problems?tab=needs&limit=50";
const ONGOING = "GET /api/issues/problems?tab=ongoing&limit=5";

type Body = Record<string, unknown>;

function stream(overrides: Body = {}): Body {
  return {
    id: 11,
    name: "app",
    key: "app",
    state: "reading",
    gone: false,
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
    first_read_ms: Date.now() - 86_400_000,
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
    folded: 1,
    ...overrides,
  };
}

function dashboard(
  overrides: {
    verdict?: Body;
    needs?: Body[];
    pipeline?: Body;
    model?: Body;
    sources?: Body[];
    interval_seconds?: number;
    next_digest_ms?: number | null;
    heartbeat?: Body;
    assurance?: Body;
  } = {},
): Body {
  const now = Date.now();
  return {
    verdict: {
      state: "quiet",
      needs: 0,
      things: 0,
      streams: 1,
      sources: 1,
      last_run_ms: now - 30_000,
      next_run_ms: now + 270_000,
      ...overrides.verdict,
    },
    needs: overrides.needs ?? [],
    needs_more: 0,
    can_wait: [],
    can_wait_more: 0,
    pipeline: {
      events_read: 118_402,
      candidates: 4_310,
      patterns: 900,
      known_or_ignored: 850,
      new_issues: 12,
      runs: 200,
      triaged: 46,
      model_cost_usd: "0.140000",
      model_cost_known: true,
      digest_items: 13,
      alerts: 2,
      ignored_events: 2_604,
      known_events: 1_362,
      ...overrides.pipeline,
    },
    model: {
      state: "on",
      reason: null,
      sentence: null,
      preset: "anthropic",
      model: "a-model",
      priced: true,
      last_error: null,
      ...overrides.model,
    },
    sources: overrides.sources ?? [source()],
    interval_seconds: overrides.interval_seconds ?? 300,
    next_digest_ms:
      overrides.next_digest_ms === undefined ? null : overrides.next_digest_ms,
    assurance: {
      watching: {
        state: "ok",
        why: null,
        read_ms: now - 30_000,
        hosts: [{ id: 1, name: "nas", read_ms: now - 30_000, why: null }],
        services: [],
        services_unread: 0,
        ignored: 0,
      },
      judging: {
        state: "ok",
        why: null,
        waiting: 0,
        oldest_ms: null,
        answered_ms: now - 60_000,
      },
      reaching: {
        state: "ok",
        why: null,
        sent_ms: now - 40_000,
        since_ms: null,
        channels: [
          {
            id: 1,
            name: "Email",
            sent_ms: now - 40_000,
            failing_since_ms: null,
            error: null,
          },
        ],
      },
      ...overrides.assurance,
    },
    heartbeat: {
      configured: false,
      last_ms: null,
      ok: null,
      failing_since_ms: null,
      ...overrides.heartbeat,
    },
  };
}

const lines = () =>
  within(screen.getByRole("list", { name: "What this rests on" }))
    .getAllByRole("listitem")
    .map((line) => [
      within(line).getAllByRole("img")[0]?.getAttribute("aria-label"),
      line.querySelector("b")?.textContent,
      line.querySelector("button > span")?.textContent,
    ]);

function attention(needs: Body[] = [need()], verdict: Body = {}): Body {
  return dashboard({
    verdict: {
      state: "attention",
      needs: needs.length,
      things: needs.length,
      ...verdict,
    },
    needs,
  });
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
    body: { first_hour_ms: firstHour(Date.now()), hours: 24, lanes: items },
  };
}

function row(overrides: Body = {}): Body {
  return {
    id: 42,
    title: "ERROR one",
    topic: null,
    kind: "log",
    status: "new",
    hard_rule: false,
    first_seen_ms: Date.now() - 3 * H,
    last_seen_ms: Date.now() - 2 * MIN,
    source: { id: 1, name: "nas" },
    stream: { id: 11, name: "app" },
    alert_sent_ms: null,
    summary: null,
    present: null,
    action: null,
    story: null,
    ...overrides,
  };
}

function problem(lead: Body = {}, rest: Body = {}): Body {
  const made = row(lead);
  return {
    lead: made,
    ids: [made.id],
    members: 1,
    patterns: [],
    count: 5,
    last_day: Array.from({ length: 24 }, (_, i) => (i >= 21 ? 4 : 0)),
    baseline_per_hour: null,
    first_seen_ms: made.first_seen_ms,
    last_seen_ms: made.last_seen_ms,
    ...rest,
  };
}

function problems(items: Body[] = [], ongoing = items.length): Reply {
  return {
    body: {
      problems: items,
      total: items.length,
      offset: 0,
      tab: "needs",
      tabs: { needs: 0, ongoing, quiet: 0, aside: 0, resolved: 0 },
      now_ms: Date.now(),
    },
  };
}

function detail(overrides: Body = {}): Reply {
  return {
    body: {
      ...row(),
      assessment: {
        summary: "The backup has run for three hours.",
        cause: "It is writing a second copy.",
        next_step: "Stop the second copy.",
      },
      agent_details: null,
      changes: [],
      ...overrides,
    },
  };
}

function maintenanceWindow(overrides: Body = {}): Body {
  const at = Date.now() - 10 * H;
  return {
    id: 7,
    start_ms: at - 4 * MIN,
    end_ms: at + 14 * MIN,
    holds_until_ms: at + 60 * MIN,
    settled: true,
    events: [
      {
        kind: "ha_updated",
        words: "Home Assistant Core updated",
        source_id: 1,
        host: "nas",
        at_ms: at,
      },
    ],
    more_events: 0,
    began: 123,
    stopped: 123,
    still: 0,
    words: "Home Assistant Core updated",
    ...overrides,
  };
}

function handled(extra: Body = {}): Reply {
  return {
    body: {
      first_hour_ms: firstHour(Date.now()),
      hours: 24,
      alerts: [],
      windows: [],
      ...extra,
    },
  };
}

function change(overrides: Body = {}): Body {
  return {
    kind: "issue_new",
    at_ms: Date.now() - H,
    source: { id: 1, name: "nas" },
    stream: { id: 11, name: "app" },
    issue_id: 42,
    title: "ERROR one",
    topic: null,
    bucket: "live",
    reason: null,
    image: null,
    from: null,
    to: null,
    since_ms: null,
    ...overrides,
  };
}

function changes(items: Body[] = [], more = false): Reply {
  return {
    body: { since_ms: 0, now_ms: Date.now(), more, changes: items },
  };
}

function trouble(issues: Body[] = [], maintenance: Body[] = []): Reply {
  return {
    body: {
      first_hour_ms: firstHour(Date.now()),
      hours: 24,
      issues,
      more: 0,
      maintenance,
      services: 1,
    },
  };
}

function spend(overrides: Body = {}): Reply {
  return {
    body: {
      cap_usd: "10.000000",
      token_cap: null,
      spent_usd: "2.310000",
      spent_known: true,
      tokens: 956_070,
      ...overrides,
    },
  };
}

function suggestion(overrides: Body = {}): Body {
  return {
    id: 5,
    kind: "quiet_hours",
    status: "open",
    title: "Quiet hours for caddy on web-1",
    why: "The warning came at this time on 7 of the last 7 nights.",
    revision: 3,
    undoable: true,
    ...overrides,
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
    "GET /api/issues/trouble": trouble(),
    "GET /api/timeline": {
      body: {
        first_hour_ms: firstHour(Date.now()),
        hours: 24,
        sent: Array.from({ length: 24 }, () => 0),
      },
    },
    "GET /api/handled": handled(),
    "GET /api/issues/problems": problems(),
    "GET /api/stories": { body: { stories: [] } },
    "GET /api/settings/spend": spend(),
    "GET /api/suggestions": { body: { open: [], open_total: 0 } },
    "POST /api/issues/looked": { body: { since_ms: null } },
    "GET /api/changes": changes(),
    ...extra,
  });
  render(<App />);
  return fetched;
}

// The page shown again in a session of its own, which has kept nothing.
function anew() {
  cleanup();
  forgetKept();
}

// The page's own part of the frame.
function page(): HTMLElement {
  const found = document.querySelector<HTMLElement>(".today");
  if (found === null) throw new Error("Today is not shown");
  return found;
}

function region(name: string | RegExp): HTMLElement {
  return screen.getByRole("region", { name });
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

afterEach(() => {
  vi.useRealTimers();
});

test("the verdict is withheld while the first read is out", async () => {
  const fetched = open([{ hang: true }]);
  expect(
    await screen.findByRole("heading", { level: 1, name: "Today" }),
  ).toBeInTheDocument();
  // Said once, for a screen reader; the eye sees the page's shapes held.
  expect(within(page()).getByRole("status")).toHaveTextContent(
    "Reading the hub.",
  );
  expect(within(page()).getByRole("status")).toHaveClass("sr");
  expect(page().querySelector(".head .lede .held")).not.toBeNull();
  expect(
    page().querySelectorAll(".held:not(.head .held)").length,
  ).toBeGreaterThan(1);
  expect(screen.queryByText(/Nothing needs you\./)).toBeNull();
  expect(document.title).toBe("Today · Panoptes");
  // Nothing is read beside a dashboard that has not answered.
  expect(fetched.to("GET /api/handled")).toHaveLength(0);
  expect(
    within(page()).getByRole("link", { name: "Earlier digests" }),
  ).toHaveAttribute("href", "/digests");
});

test("opened again, Today draws its last answer at once while it reads afresh", async () => {
  open(dashboard());
  await screen.findByText("Nothing needs you.");
  expect(
    await screen.findByText(/Nothing has had to be handled/),
  ).toBeInTheDocument();
  cleanup();

  open([{ hang: true }], {
    "GET /api/handled": { hang: true },
    "GET /api/sources/lanes": { hang: true },
  });
  expect(await screen.findByText("Nothing needs you.")).toBeInTheDocument();
  expect(screen.getByText(/Nothing has had to be handled/)).toBeInTheDocument();
  expect(screen.queryByText("Reading the hub.")).toBeNull();
});

test("a refresh that fails keeps the last answer and says it is out of date", async () => {
  open(dashboard());
  await screen.findByText("Nothing needs you.");
  cleanup();

  open([{ status: 500, body: { detail: "The database is busy." } }]);
  expect(await screen.findByText(/could not be refreshed/)).toHaveTextContent(
    "The database is busy.",
  );
  expect(
    screen.getByText("Nothing needs you, as far as Panoptes can tell."),
  ).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
});

test("what is read beside the verdict holds its place with still shapes until it lands", async () => {
  const hang = { hang: true };
  open(dashboard(), {
    "GET /api/handled": hang,
    "GET /api/sources/lanes": hang,
    "GET /api/issues/trouble": hang,
    "GET /api/timeline": hang,
    "GET /api/changes": hang,
    [ONGOING]: hang,
  });
  await screen.findByText("Nothing needs you.");
  for (const name of [
    /^Handled/,
    /^Changed in the last 24 hours/,
    "Carrying on as usual",
  ]) {
    const block = region(name);
    expect(block.querySelector(".held"), String(name)).not.toBeNull();
    expect(within(block).getByRole("status")).toHaveClass("sr");
  }
  // The strips are held, not drawn empty, which would read as a quiet day.
  const day = page().querySelector<HTMLElement>(".day");
  expect(day?.querySelector(".cellstrip")).toBeNull();
  expect(day?.querySelectorAll(".held-strip")).toHaveLength(1);
  expect(day).toHaveAttribute("aria-busy", "true");
  expect(screen.queryByText("Reading what was handled.")).toHaveClass("sr");
});

test("the month's spend holds its place in the day's cost until it is read", async () => {
  open(dashboard(), { "GET /api/settings/spend": { hang: true } });
  await screen.findByText("Nothing needs you.");
  expect(page().querySelector(".cost .held-month")).not.toBeNull();
});

test("each verdict state shows its sentence as the heading, with Today as the tab's name", async () => {
  const cases: [Body, Body[], string][] = [
    [{ state: "quiet" }, [], "Nothing needs you."],
    [
      { state: "attention", needs: 1, things: 1 },
      [need()],
      "One thing needs you.",
    ],
    [
      { state: "attention", needs: 3, things: 2 },
      [need(), need({ issue_id: 43 }), need({ issue_id: 44 })],
      "Two things need you.",
    ],
    [
      { state: "reading", last_run_ms: null, next_run_ms: null },
      [],
      "Reading your hosts.",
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
      "Not watching anything yet.",
    ],
  ];
  for (const [verdict, needs, sentence] of cases) {
    const fetched = open(dashboard({ verdict, needs }));
    await screen.findByRole("heading", { level: 1, name: sentence });
    // The tab counts things, as the heading does.
    const things = verdict.things ?? verdict.needs;
    const count = typeof things === "number" ? things : 0;
    await vi.waitFor(() => {
      expect(document.title).toBe(
        count > 0 ? `(${String(count)}) Today · Panoptes` : "Today · Panoptes",
      );
    });
    const main = page();
    if (verdict.state === "empty") {
      expect(within(main).getByRole("link", { name: "Hosts" })).toHaveAttribute(
        "href",
        "/hosts",
      );
      // A hub that watches nothing has nothing else to read or to show.
      expect(fetched.to("GET /api/handled")).toHaveLength(0);
      expect(fetched.to("POST /api/issues/looked")).toHaveLength(1);
      expect(fetched.to("GET /api/changes")).toHaveLength(0);
      expect(main.querySelector(".sieve")).toBeNull();
    }
    if (verdict.state === "reading") {
      expect(
        within(main).getByText(
          "1 host and 1 service, read every 5 min. No run has finished yet.",
        ),
      ).toBeVisible();
    }
    expect(
      screen.queryByText(/could not be refreshed|more than two intervals/),
    ).toBeNull();
    expect(deletedClassesIn()).toEqual([]);
    anew();
  }
});

test("the hosts' 24 hours come before what was done with the day's lines, whatever the day", async () => {
  const days: [Body, Body[], string][] = [
    [{ state: "quiet" }, [], "Nothing needs you."],
    [
      { state: "attention", needs: 1, things: 1 },
      [need()],
      "One thing needs you.",
    ],
    [
      { state: "reading", last_run_ms: null, next_run_ms: null },
      [],
      "Reading your hosts.",
    ],
  ];
  for (const [verdict, needs, sentence] of days) {
    open(dashboard({ verdict, needs }));
    await screen.findByRole("heading", { level: 1, name: sentence });
    const hosts = region("The last 24 hours, host by host");
    const lines = region("What Panoptes did with today's lines");
    expect(
      hosts.compareDocumentPosition(lines) & Node.DOCUMENT_POSITION_FOLLOWING,
      sentence,
    ).toBeTruthy();
    anew();
  }
});

test("the funnel is a slim band, whose aside explains the widths only where they are drawn", async () => {
  // The figures lead their columns, over the stage's name.
  expect(css).toMatch(/\.today \.sieve \.part b \{[^}]*font-size: 22px;/);
  open(dashboard());
  await screen.findByRole("heading", { level: 1, name: "Nothing needs you." });
  expect(
    region("What Panoptes did with today's lines").querySelector(
      ".heading > .sub",
    ),
  ).toHaveTextContent(
    /^Since midnight\. Widths are drawn on a compressed scale\.$/,
  );
  anew();

  // On a phone the drawing gives way to its figures, so there are no widths.
  vi.stubGlobal(
    "matchMedia",
    vi.fn((asked: string) => ({
      matches: asked === "(max-width: 820px)",
      media: asked,
      addEventListener: () => {},
      removeEventListener: () => {},
    })),
  );
  open(dashboard());
  await screen.findByRole("heading", { level: 1, name: "Nothing needs you." });
  const day = region("What Panoptes did with today's lines");
  expect(within(day).getByText("Since midnight.")).toBeVisible();
  expect(within(day).queryByText(/compressed scale/)).toBeNull();
  vi.unstubAllGlobals();
});

test("the bar counts down to the next read the dashboard gave", async () => {
  open(dashboard());
  await screen.findByText(/^4:\d\d$/);
  expect(topBar()).toHaveTextContent(/Next read in 4:\d\d/);
});

test("refreshes every interval and on focus, with what is read beside it, and the stale note still shows", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  // The test advances its clock by minutes, which just before midnight would
  // change the browser's midnight the dashboard asks for.
  vi.setSystemTime(new Date(2026, 10, 20, 12, 0));
  const fetched = open([
    { body: dashboard({ interval_seconds: 60 }) },
    { body: dashboard({ interval_seconds: 60, pipeline: { triaged: 7 } }) },
    { body: dashboard({ interval_seconds: 60, pipeline: { triaged: 8 } }) },
    { status: 502 },
  ]);
  await screen.findByText("Nothing needs you.");
  expect(fetched.to("GET /api/dashboard")).toHaveLength(1);
  await vi.waitFor(() => {
    expect(fetched.to("GET /api/sources/lanes")).toHaveLength(1);
  });

  // Preact installs the timer up to 100 ms after the render, so a whole interval
  // is not always enough.
  await act(async () => {
    await vi.advanceTimersByTimeAsync(61_000);
  });
  expect(fetched.to("GET /api/dashboard")).toHaveLength(2);
  expect(await screen.findByText(/^7 patterns judged today/)).toBeVisible();
  for (const beside of [
    "GET /api/sources/lanes",
    "GET /api/handled",
    "GET /api/issues/trouble",
    "GET /api/timeline",
    "GET /api/settings/spend",
    "GET /api/suggestions",
    "GET /api/changes",
    ONGOING,
  ]) {
    expect(fetched.to(beside), beside).toHaveLength(2);
  }
  // The look is noted once a visit, however often the page reads.
  expect(fetched.to("POST /api/issues/looked")).toHaveLength(1);

  await act(() => {
    fireEvent.focus(window);
  });
  expect(fetched.to("GET /api/dashboard")).toHaveLength(3);
  expect(await screen.findByText(/^8 patterns judged today/)).toBeVisible();

  // The hub stops answering: the verdict stays, but says how old it is.
  await act(async () => {
    await vi.advanceTimersByTimeAsync(3 * 60_000);
  });
  expect(
    screen.getByText("Nothing needs you, as far as Panoptes can tell."),
  ).toBeInTheDocument();
  // Old evidence is no evidence.
  expect(lines().map(([look]) => look)).toEqual(Array(3).fill("Not known now"));
  const note = screen.getByText(/could not be refreshed/);
  expect(note.closest(".note")).toHaveTextContent(/^Out of date/);
});

test("reads again five seconds after the next run is due, then every 15 s while it is still due", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true, now: BEFORE_THE_HOUR });
  const start = Date.now();
  const fetched = open([
    { body: dashboard({ verdict: { next_run_ms: start + 20_000 } }) },
    // The pass has not written its row yet, so the next run is still past.
    { body: dashboard({ verdict: { next_run_ms: start + 20_000 } }) },
    { body: dashboard({ verdict: { next_run_ms: start + 320_000 } }) },
  ]);
  await screen.findByText("Nothing needs you.");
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
  await screen.findByText("Nothing needs you.");
  // A step at a time, so that each answer is in before the next is planned.
  for (let step = 0; step < 18; step += 1) {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(15_500);
    });
  }
  // Nine reads in all, and none from the interval's own beat at 300 s yet.
  expect(fetched.to("GET /api/dashboard")).toHaveLength(9);
});

test("leaving Today stops its extra reads", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const fetched = open(
    dashboard({ verdict: { next_run_ms: Date.now() + 20_000 } }),
  );
  await screen.findByText("Nothing needs you.");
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
  const found = document.querySelector<HTMLElement>("header.masthead");
  if (found === null) throw new Error("the page has no top bar");
  return found;
}

function expectBarForgotten() {
  const bar = topBar();
  expect(bar.querySelector(".n.hot")).toBeNull();
  expect(bar).not.toHaveTextContent(/Next read|Reading/);
  expect(document.querySelector(".next-read")).toBeNull();
  expect(document.title).not.toMatch(/^\(3\)/);
}

const THREE = attention([
  need(),
  need({ issue_id: 43 }),
  need({ issue_id: 44 }),
]);

test("signing out forgets the count and the run, so the next session starts without them", async () => {
  open([{ body: THREE }, { hang: true }], {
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
  await screen.findByText("Three things need you.");
  const bar = topBar();
  // The frame counts what the hub counts as needing attention.
  expect(bar.querySelector(".n.hot")).toHaveTextContent("3");
  expect(
    screen.getByRole("link", { name: "Issues 3 need you" }),
  ).toBeInTheDocument();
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
  open([{ body: THREE }, { status: 401 }, { hang: true }], {
    "GET /api/auth/state": [
      authState({ signed_in: true, csrf: "token-session" }),
      authState({ csrf: "token-after" }),
      authState({ signed_in: true, csrf: "token-again" }),
    ],
    "POST /api/auth/sign-in": {
      body: { csrf: "token-again", recovery_codes_left: 10 },
    },
  });
  await screen.findByText("Three things need you.");
  await act(() => {
    fireEvent.focus(window);
  });
  await signInAgain();
  // Today's read after signing in never answers, so whatever the bar shows
  // is left over from the session before.
  await screen.findByRole("heading", { level: 1, name: "Today" });
  expectBarForgotten();
});

test("three lines say what the verdict rests on, in the same order", async () => {
  open(dashboard());
  await screen.findByRole("heading", { level: 1, name: "Nothing needs you." });
  expect(lines()).toEqual([
    [
      "Working",
      "Watching",
      expect.stringMatching(/^1 host read (at )?.*\d\d:\d\d$/),
    ],
    ["Working", "Judging", "46 patterns judged today, none waiting"],
    [
      "Working",
      "Reaching you",
      expect.stringMatching(/^Last message sent (at )?.*\d\d:\d\d$/),
    ],
  ]);
});

const FAILING = {
  judging: {
    state: "trouble",
    why: "failing",
    waiting: 12,
    oldest_ms: Date.now() - H,
    answered_ms: null,
  },
};

test("trouble keeps its place and qualifies the verdict", async () => {
  open(dashboard({ assurance: FAILING }));
  await screen.findByRole("heading", {
    level: 1,
    name: "Nothing needs you, as far as Panoptes can tell.",
  });
  expect(lines()[1]).toEqual([
    "In trouble",
    "Judging",
    "The model is not answering. 12 problems are waiting.",
  ]);
});

test("trouble leaves the sentence alone when something needs the owner", async () => {
  open({
    ...attention(),
    assurance: dashboard({ assurance: FAILING }).assurance,
  });
  await screen.findByRole("heading", {
    level: 1,
    name: "One thing needs you.",
  });
  expect(lines()[1]?.[0]).toBe("In trouble");
});

test("a line opens to its details and closes again", async () => {
  open(dashboard());
  const button = await screen.findByRole("button", { name: /Reaching you/ });
  expect(screen.queryByText("Email")).toBeNull();
  fireEvent.click(button);
  expect(button).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByText("Email")).toBeVisible();
  expect(screen.getByRole("link", { name: "Notifications" })).toHaveAttribute(
    "href",
    "/settings/notifications",
  );
  fireEvent.click(button);
  expect(screen.queryByText("Email")).toBeNull();
});

test("no lines stand under a hub that watches nothing", async () => {
  open(dashboard({ verdict: { state: "empty", sources: 0 } }));
  await screen.findByText("Not watching anything yet.");
  expect(screen.queryByRole("list", { name: "What this rests on" })).toBeNull();
});

test("a dashboard the hub refuses says so and can be read again", async () => {
  open([
    { status: 500, body: { detail: "The database is busy." } },
    { body: dashboard() },
  ]);
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The database is busy.",
  );
  expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Today");
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByText("Nothing needs you.")).toBeInTheDocument();
  expect(screen.queryByRole("alert")).toBeNull();
});

test("a read the hub never answers is given up, and the verdict says it is old", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true, now: BEFORE_THE_HOUR });
  const fetched = open([
    { body: dashboard({ interval_seconds: 60 }) },
    { hang: true },
  ]);
  await screen.findByText("Nothing needs you.");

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
  expect(
    screen.getByText("Nothing needs you, as far as Panoptes can tell."),
  ).toBeInTheDocument();
  // Old evidence is no evidence.
  expect(lines().map(([look]) => look)).toEqual(Array(3).fill("Not known now"));
  expect(screen.getByText(/could not be refreshed/)).toBeInTheDocument();
});

test("no heartbeat note while the heartbeat answers or is not set", async () => {
  open(
    dashboard({
      heartbeat: { configured: true, last_ms: Date.now(), ok: true },
    }),
  );
  await screen.findByText("Nothing needs you.");
  expect(screen.queryByText(HEARTBEAT_FAILED)).toBeNull();
  expect(document.querySelector(".notes")).toBeNull();
  anew();
  open(dashboard({ heartbeat: { configured: false, ok: false } }));
  await screen.findByText("Nothing needs you.");
  expect(screen.queryByText(HEARTBEAT_FAILED)).toBeNull();
});

test("a failing heartbeat is said on Today, with a link to its page", async () => {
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
  const note = line.closest<HTMLElement>(".note");
  if (note === null) throw new Error("the heartbeat is not a note");
  expect(note).toHaveTextContent(/^Heartbeat failing/);
  expect(within(note).getByRole("link", { name: "Heartbeat" })).toHaveAttribute(
    "href",
    "/settings/heartbeat",
  );
});

test("asks for today from the page's midnight, and beside it for the 24 hours and what changed since the last look", async () => {
  pinClockAt(new Date(2026, 11, 3, 15, 30).getTime());
  const looked = Date.now() - 30 * H;
  const fetched = open(dashboard(), {
    "POST /api/issues/looked": { body: { since_ms: looked } },
  });
  await screen.findByRole("heading", { level: 1, name: "Nothing needs you." });
  const asked = (path: string) => fetched.to(path).map((call) => call.path);
  expect(asked("GET /api/dashboard")).toEqual([
    `/api/dashboard?day_start_ms=${String(midnight(Date.now()))}`,
  ]);
  await vi.waitFor(() => {
    expect(asked("GET /api/changes")).toEqual([
      `/api/changes?since_ms=${String(looked)}`,
    ]);
  });
  expect(asked("GET /api/sources/lanes")).toEqual([
    "/api/sources/lanes?hours=24",
  ]);
  expect(asked("GET /api/issues/trouble")).toEqual([
    "/api/issues/trouble?hours=24",
  ]);
  expect(asked("GET /api/timeline")).toEqual(["/api/timeline?hours=24"]);
  expect(asked("GET /api/handled")).toEqual(["/api/handled"]);
  expect(asked("GET /api/settings/spend")).toEqual(["/api/settings/spend"]);
  expect(asked("GET /api/issues/problems")).toEqual([
    "/api/issues/problems?tab=ongoing&limit=5",
  ]);
  // On a day with nothing needing the owner neither the needs nor the
  // stories are asked for.
  expect(asked("GET /api/stories")).toEqual([]);
  expect(fetched.to("POST /api/issues/looked")).toHaveLength(1);
});

function pinClockAt(at: number) {
  vi.useFakeTimers({ toFake: ["Date"], shouldAdvanceTime: true });
  vi.setSystemTime(at);
}

test("a quiet day says what carries on and shows what was handled where the needs would be, with no amber and no red", async () => {
  const digest = Date.now() + 9 * H;
  open(dashboard({ next_digest_ms: digest }), {
    [ONGOING]: problems([problem()], 8),
    "GET /api/handled": handled({
      windows: [maintenanceWindow()],
      alerts: [
        {
          id: 1,
          at_ms: Date.now() - 3 * H,
          sent_ms: Date.now() - 3 * H,
          issues: [
            {
              id: 9,
              title: "certificate expires in <n> days",
              topic: "Certificate expires in 3 days",
              status: "resolved",
              resolved_ms: Date.now() - 2 * H,
              source: { id: 2, name: "web-1" },
              stream: { id: 5, name: "caddy" },
            },
          ],
        },
      ],
    }),
  });
  await screen.findByRole("heading", { level: 1, name: "Nothing needs you." });
  const known = await screen.findByRole("link", { name: "8 known problems" });
  expect(known).toHaveAttribute("href", "/issues?tab=ongoing");
  expect(known.closest(".lede")).toHaveTextContent(
    `8 known problems are carrying on as usual, and the digest at ${clock(digest, digest)} covers them.`,
  );
  const today = region("Handled without you today");
  const links = await within(today).findAllByRole("link");
  expect(links.map((link) => link.getAttribute("href"))).toEqual([
    "/issues/9",
    "/issues?maintenance=7",
  ]);
  expect(links[0]).toHaveTextContent(
    `${clock(Date.now() - 3 * H)}Alert sent: certificate expires in 3 days`,
  );
  expect(links[1]).toHaveTextContent(
    "Home Assistant Core updated123 issues began and stopped with it. No alert.",
  );
  expect(links[0]).toHaveClass("well");
  expect(links[0]?.querySelector(".chip")).toHaveTextContent(
    clock(Date.now() - 3 * H),
  );
  // It stands under the verdict, before the hosts' 24 hours and then the
  // day's lines.
  expect(today.closest(".panel")).toContainElement(
    screen.getByRole("heading", { level: 1 }),
  );
  const order = [
    today,
    region("The last 24 hours, host by host"),
    region("What Panoptes did with today's lines"),
  ];
  expect(
    [...order].sort((a, b) =>
      a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1,
    ),
  ).toEqual(order);
  expect(screen.queryByRole("region", { name: "What needs you" })).toBeNull();
  expect(screen.queryByRole("region", { name: "Handled without you" })).toBe(
    null,
  );
  expect(page().querySelector(".s-needs, .s-serious, .needs")).toBeNull();
  expect(deletedClassesIn()).toEqual([]);
});

test("a quiet day on which no alert was sent draws nothing in amber or red", async () => {
  pinClockAt(new Date(2026, 11, 3, 15, 30).getTime());
  const last = [...Array<number>(22).fill(0), 26, 0];
  open(dashboard({ pipeline: { alerts: 0 } }), {
    // Well above its usual rate, and still nothing the owner has to do.
    [ONGOING]: problems(
      [problem({}, { last_day: last, baseline_per_hour: 10 })],
      1,
    ),
    "GET /api/issues/trouble": trouble([
      {
        id: 42,
        title: "ERROR one",
        topic: "Camera streams reconnecting",
        source: { id: 1, name: "nas" },
        stream: { id: 11, name: "app" },
        seen: [5, 22],
        counts: [2, 26],
        baseline_per_hour: 10,
        needs_from_ms: null,
      },
    ]),
  });
  await screen.findByRole("heading", { level: 1, name: "Nothing needs you." });
  const day = region("What Panoptes did with today's lines");
  const drawing = within(day).getByRole("img");
  expect(drawing).toHaveAccessibleName(
    "Today's lines narrowing from 118,402 read to 0 alerts",
  );
  const drawn = region("The last 24 hours, host by host");
  await vi.waitFor(() => {
    expect(
      within(drawn).getByRole("img", { name: /^nas over/ }),
    ).toHaveAccessibleName("nas over the last 24 hours: trouble in 2 hours");
  });
  // Only what is drawn is explained, beside the two shades of the ramp.
  expect(drawn.querySelector(".legend")?.textContent).toBe(
    "Known trouble at its usual rateAbove usual, or new",
  );
  const known = await screen.findByRole("region", {
    name: "Carrying on as usual",
  });
  expect(await within(known).findByRole("img")).toHaveAccessibleName(
    "26 an hour now, usually about 10 an hour",
  );
  expect(amberOrRedIn()).toEqual([]);
});

test("a day on which nothing was handled says so, and one whose list cannot be read says that", async () => {
  open(dashboard());
  expect(
    await within(
      await screen.findByRole("region", { name: /^Handled/ }),
    ).findByText(/Nothing has had to be handled in the last 24 hours/),
  ).toBeVisible();
  anew();
  open(dashboard(), { "GET /api/handled": { status: 500 } });
  expect(
    await within(
      await screen.findByRole("region", { name: /^Handled/ }),
    ).findByText(/This could not be read/),
  ).toBeVisible();
});

test("what needs the owner is a block with its state, where, since when, the assessment, the next step and its 24 hours", async () => {
  pinClockAt(new Date(2026, 11, 3, 15, 30).getTime());
  const first = firstHour(Date.now());
  const since = Date.now() - 52 * MIN;
  const alertedAt = Date.now() - 40 * MIN;
  open(
    attention([need({ reason: "urgent", since_ms: since })], { things: 7 }),
    {
      [NEEDS]: problems([
        problem(
          {
            topic: "Disk nearly full",
            summary: "The row's own summary.",
            alert_sent_ms: alertedAt,
            action: "fix",
          },
          { baseline_per_hour: 2 },
        ),
      ]),
      [ONGOING]: problems([problem({ id: 7 })], 1),
      "GET /api/issues/42": detail({
        agent_details: "Panoptes found the problem below.",
        changes: [
          { at_ms: first + 20 * H, kind: "updated", detail: { to: "2.4.1" } },
        ],
      }),
    },
  );
  const block = await screen.findByRole("article");
  const inside = within(block);
  await vi.waitFor(() => {
    expect(block.querySelector(".meta")).toHaveTextContent(
      `UrgentSince ${clock(since)}Alert sent ${clock(alertedAt)}`,
    );
  });
  expect(inside.getByText("Urgent").closest(".chip")).toHaveClass("amber");
  expect(block.querySelector(".emblem.amber .s-needs .mark")).not.toBeNull();
  expect(inside.getByText("app on nas")).toBeVisible();
  expect(
    inside.getByRole("heading", { level: 3, name: "Disk nearly full" }),
  ).toBeVisible();
  expect(
    inside.getByRole("link", { name: "Disk nearly full" }),
  ).toHaveAttribute("href", "/issues/42");
  // The assessment's own words once the issue is read, in place of the row's.
  expect(
    await inside.findByText("The backup has run for three hours."),
  ).toBeVisible();
  expect(inside.queryByText("The row's own summary.")).toBeNull();
  expect(block.querySelector(".next")).toHaveTextContent(
    "Next stepStop the second copy.",
  );
  expect(inside.getByRole("link", { name: "Open" })).toHaveAttribute(
    "href",
    "/issues/42",
  );
  expect(inside.getByRole("button", { name: "Resolve" })).toBeVisible();
  expect(inside.getByRole("button", { name: "Mute for a day" })).toBeVisible();
  expect(
    inside.getByRole("button", { name: "Copy details for your agent" }),
  ).toBeVisible();
  expect(block.querySelector(".cap")).toHaveTextContent(
    "Last 24 hours4 an hour now",
  );
  const bars = inside.getByRole("img");
  expect(bars).toHaveAccessibleName(
    `Seen 12 times over the last 24 hours, by the hour, against a usual 2 an hour. Alert, ${clock(alertedAt, alertedAt)}. Update, ${clock(first + 20 * H, first + 20 * H)}`,
  );
  // Amber from the hour it began to need the owner, and the ramp before it.
  expect(bars.querySelectorAll("rect.b")).toHaveLength(3);
  expect(bars.querySelectorAll("rect.b.hot")).toHaveLength(2);
  expect(bars.querySelector(".usual")).not.toBeNull();
  // The hub counts seven things and one block is shown.
  expect(
    within(region("What needs you")).getByRole("link", { name: "and 6 more" }),
  ).toHaveAttribute("href", "/issues");
  // What carries on has a panel of its own beside the verdict.
  expect(
    within(region("Carrying on as usual")).getByRole("link", {
      name: "All 1 in Issues",
    }),
  ).toHaveAttribute("href", "/issues?tab=ongoing");
  // Handled sits beside what changed while something needs the owner.
  expect(region("Handled without you").closest(".cols")).not.toBeNull();
  expect(deletedClassesIn()).toEqual([]);
});

test("at most five blocks are shown, and the rest are counted with the way to them", async () => {
  const ids = [1, 2, 3, 4, 5, 6, 7];
  open(attention(ids.map((id) => need({ issue_id: id }))), {
    [NEEDS]: problems(
      ids.map((id) => problem({ id, title: `ERROR ${String(id)}` })),
    ),
  });
  await vi.waitFor(() => {
    expect(screen.getAllByRole("article")).toHaveLength(5);
  });
  expect(screen.getByRole("link", { name: "and 2 more" })).toBeVisible();
  // Only the blocks shown have their issue read.
  expect(screen.queryByRole("link", { name: "ERROR 6" })).toBeNull();
});

test("until the problems are read the blocks are the dashboard's own needs, and an issue not assessed says so", async () => {
  open(attention([need({ topic: "Disk nearly full" })]), {
    [NEEDS]: { hang: true },
    "GET /api/issues/42": detail({ assessment: null }),
  });
  const block = await screen.findByRole("article");
  expect(
    within(block).getByRole("link", { name: "Disk nearly full" }),
  ).toHaveAttribute("href", "/issues/42");
  expect(within(block).getByText("Not assessed yet.")).toBeVisible();
  expect(block.querySelector(".next")).toBeNull();
  expect(within(block).queryByRole("img")).toBeNull();
  expect(
    within(block).queryByRole("button", {
      name: "Copy details for your agent",
    }),
  ).toBeNull();
});

test("the issues that began with it are listed under a block, and Resolve and Mute act on them all, with Undo", async () => {
  const members = [
    { issue_id: 1, bucket: "needs" },
    { issue_id: 2, bucket: "live" },
    { issue_id: 3, bucket: "wait" },
  ].map((member) => ({
    title: `issue ${String(member.issue_id)}`,
    source: { id: 1, name: "nas" },
    stream: { id: 12, name: "db" },
    shown: true,
    ...member,
  }));
  const after = (id: number) => ({ body: row({ id, status: "resolved" }) });
  const fetched = open(attention([need({ issue_id: 1 })]), {
    [NEEDS]: problems([problem({ id: 1, topic: "Postgres is refusing" })]),
    "GET /api/stories": {
      body: { stories: [{ id: 4, title: "Began together", members }] },
    },
    "GET /api/issues/1": detail(),
    "POST /api/issues/1/resolve": after(1),
    "POST /api/issues/2/resolve": after(2),
    // Resolved by a pass before the request came.
    "POST /api/issues/3/resolve": {
      body: { ...row({ id: 3 }), changed: false },
    },
    "POST /api/issues/1/reopen": after(1),
    "POST /api/issues/2/reopen": after(2),
    "POST /api/issues/1/mute": after(1),
    "POST /api/issues/2/mute": { status: 500, body: { detail: "It is busy." } },
    "POST /api/issues/3/mute": after(3),
    "POST /api/issues/1/unmute": after(1),
    "POST /api/issues/3/unmute": after(3),
  });
  const block = await screen.findByRole("article");
  const list = await within(block).findByRole("list", {
    name: "Began with it",
  });
  expect(
    within(list)
      .getAllByRole("link")
      .map((link) => [link.textContent, link.getAttribute("href")]),
  ).toEqual([
    ["issue 2 db on nas", "/issues/2"],
    ["issue 3 db on nas", "/issues/3"],
  ]);
  for (const link of within(list).getAllByRole("link")) {
    expect(link).toHaveClass("chip");
  }

  fireEvent.click(within(block).getByRole("button", { name: "Resolve all 3" }));
  await screen.findByText("Resolved 2.");
  expect(fetched.to("POST /api/issues/3/resolve")).toHaveLength(1);
  // The page reads again after what was done.
  await vi.waitFor(() => {
    expect(fetched.to("GET /api/dashboard")).toHaveLength(2);
  });
  fireEvent.click(screen.getByRole("button", { name: "Undo" }));
  await screen.findByText("Reopened.");
  expect(fetched.to("POST /api/issues/1/reopen")).toHaveLength(1);
  expect(fetched.to("POST /api/issues/2/reopen")).toHaveLength(1);
  // What the hub had left as it was is not undone.
  expect(fetched.to("POST /api/issues/3/reopen")).toHaveLength(0);

  fireEvent.click(
    within(screen.getByRole("article")).getByRole("button", {
      name: "Mute for a day",
    }),
  );
  await screen.findByText("Muted 2 for a day. It is busy.");
  expect(fetched.to("POST /api/issues/1/mute")[0]?.body).toEqual({
    for_minutes: 1440,
  });
  fireEvent.click(screen.getByRole("button", { name: "Undo" }));
  await screen.findByText("Unmuted.");
  expect(fetched.to("POST /api/issues/3/unmute")).toHaveLength(1);
});

test("the issues under a block may stop with it only where evidence ties them to it", async () => {
  const members = [1, 2].map((id) => ({
    issue_id: id,
    title: `issue ${String(id)}`,
    source: { id: 1, name: "nas" },
    stream: { id: 12, name: "db" },
    bucket: "needs",
    shown: true,
  }));
  open(attention([need({ issue_id: 1 })]), {
    [NEEDS]: problems([problem({ id: 1 })]),
    "GET /api/stories": {
      body: {
        stories: [
          {
            id: 4,
            title: "Began together",
            members,
            cause_issue_id: 1,
            link: "caused",
          },
        ],
      },
    },
    "GET /api/issues/1": detail(),
  });
  const block = await screen.findByRole("article");
  expect(await within(block).findByRole("list")).toHaveAccessibleName(
    "Began with it, and may stop with it",
  );
});

test("one issue is resolved by its own word, and a refusal is said", async () => {
  const fetched = open(attention(), {
    [NEEDS]: problems([problem()]),
    "GET /api/issues/42": detail(),
    "POST /api/issues/42/resolve": [
      { status: 409, body: { detail: "It is already resolved." } },
      { body: row({ status: "resolved" }) },
    ],
    "POST /api/issues/42/reopen": { status: 500 },
  });
  const block = await screen.findByRole("article");
  await within(block).findByRole("img");
  press("Resolve");
  await screen.findByText("It is already resolved.");
  expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
  press("Resolve");
  await screen.findByText("Resolved.");
  fireEvent.click(screen.getByRole("button", { name: "Undo" }));
  await screen.findByText("That could not be undone.");
  expect(fetched.to("POST /api/issues/42/reopen")).toHaveLength(1);
});

test("a host out of reach and a stream not read are blocks too, with the way to the host and nothing to resolve", async () => {
  const down = Date.now() - 5 * H;
  open(
    attention(
      [
        need({
          reason: "unreachable",
          title: "The host cannot be reached",
          issue_id: 23,
          source: { id: 4, name: "store-1" },
          stream: null,
          since_ms: down,
          error: "connection refused by store-1",
        }),
        need({
          reason: "unread",
          title: "The stream could not be read",
          issue_id: null,
          stream: { id: 12, name: "db" },
          error: null,
        }),
      ],
      { things: 2 },
    ),
    {
      [NEEDS]: problems([
        problem({
          id: 23,
          kind: "observation",
          source: { id: 4, name: "store-1" },
          stream: null,
        }),
      ]),
      "GET /api/issues/23": { status: 500 },
      "GET /api/sources/lanes": lanes([
        lane(1),
        lane(4, {
          marks: Array.from({ length: 24 }, (_, i) =>
            i >= 19 ? "down" : null,
          ),
        }),
      ]),
    },
  );
  await vi.waitFor(() => {
    expect(screen.getAllByRole("article")).toHaveLength(2);
  });
  const [host, unread] = screen.getAllByRole("article");
  if (host === undefined || unread === undefined) throw new Error("no blocks");
  expect(host).toHaveClass("serious");
  expect(within(host).getByText("Out of reach").closest(".chip")).toHaveClass(
    "red",
  );
  expect(host.querySelector(".emblem .s-serious .mark")).not.toBeNull();
  expect(host.querySelector(".meta")).toHaveTextContent(
    `Out of reachSince ${clock(down)}`,
  );
  expect(
    within(host).getByRole("link", { name: "store-1 cannot be reached" }),
  ).toHaveAttribute("href", "/hosts/4");
  expect(within(host).getByText("connection refused by store-1")).toBeVisible();
  expect(within(host).getByRole("link", { name: "Open" })).toHaveAttribute(
    "href",
    "/hosts/4",
  );
  expect(within(host).queryByRole("button")).toBeNull();
  const bars = await within(host).findByRole("img");
  expect(bars).toHaveAccessibleName(
    "The hours store-1 was out of reach, over the last 24",
  );
  expect(bars.querySelectorAll("rect.b.red")).toHaveLength(5);
  expect(host.querySelector(".cap")).toHaveTextContent(
    "Out of reach, last 24 hours",
  );

  expect(within(unread).getByText("Not read").closest(".chip")).toHaveClass(
    "amber",
  );
  expect(
    within(unread).getByRole("link", { name: "db on nas could not be read" }),
  ).toHaveAttribute("href", "/hosts/1");
  expect(
    within(unread).getByText(/Its log could not be read at the last read/),
  ).toBeVisible();
  expect(within(unread).queryByRole("img")).toBeNull();
  expect(screen.queryByRole("link", { name: /and \d+ more/ })).toBeNull();
});

test("the day's lines are a funnel of six stages, each a link, with the day's cost and the month against its cap", async () => {
  // An hour ago must be today: in the first hour after midnight it is not.
  pinClockAt(new Date(2026, 11, 3, 15, 30).getTime());
  const sent = Date.now() - H;
  open(dashboard({ next_digest_ms: Date.now() + 5 * H }), {
    "GET /api/handled": handled({
      alerts: [
        {
          id: 1,
          at_ms: sent,
          sent_ms: sent,
          issues: [
            {
              id: 9,
              title: "disk",
              topic: "Disk nearly full",
              status: "open",
              resolved_ms: null,
              source: { id: 2, name: "db-1" },
              stream: null,
            },
          ],
        },
      ],
    }),
  });
  await screen.findByRole("heading", { level: 1, name: "Nothing needs you." });
  const day = region("What Panoptes did with today's lines");
  expect(
    within(day).getByText(
      "Since midnight. Widths are drawn on a compressed scale.",
    ),
  ).toBeVisible();
  const stages = [...day.querySelectorAll<HTMLAnchorElement>("a.part")];
  expect(
    stages.map((stage) => [
      stage.querySelector("b")?.textContent,
      stage.querySelector("span")?.textContent,
      stage.getAttribute("href"),
    ]),
  ).toEqual([
    ["118,402", "Lines read", "/logs"],
    ["4,310", "Worth a look", "/tuning/rules"],
    ["344", "New or changed", "/logs"],
    ["46", "Patterns sent to the model", "/issues?tab=aside"],
    ["15", "Worth telling you", "/issues?tab=ongoing"],
    ["2", "Alerts sent", "/issues"],
  ]);
  expect(stages[0]?.querySelector("small")).toHaveTextContent(
    "114,092 were routine: below the level Panoptes watches, and nothing that reads badly.",
  );
  await vi.waitFor(() => {
    expect(stages[5]?.querySelector("small")).toHaveTextContent(
      "For Disk nearly full on db-1.",
    );
  });
  const drawing = within(day).getByRole("img");
  expect(drawing).toHaveAccessibleName(
    "Today's lines narrowing from 118,402 read to 2 alerts",
  );
  // One band, as wide as the six columns under it.
  expect(drawing.querySelectorAll("path")).toHaveLength(1);
  expect(drawing.closest(".inset")).toContainElement(stages[0] ?? null);
  const foot = day.querySelector(".cost");
  expect(foot).toHaveTextContent("The model cost $0.14 today");
  expect(foot?.querySelectorAll(":scope > .chip").length).toBeGreaterThan(1);
  await vi.waitFor(() => {
    expect(foot).toHaveTextContent("This month $2.31 of a $10.00 cap");
  });
  expect(foot).toHaveTextContent(
    "Only the new patterns left your network, redacted first",
  );
});

test("the month is told in tokens under a token cap, and without a cap says so with the way to set one", async () => {
  open(dashboard(), {
    "GET /api/settings/spend": spend({ cap_usd: null, token_cap: 2_000_000 }),
  });
  const foot = () =>
    region("What Panoptes did with today's lines").querySelector(".cost");
  await vi.waitFor(() => {
    expect(foot()).toHaveTextContent("This month 956,070 of 2,000,000 tokens");
  });
  anew();
  open(dashboard({ pipeline: { model_cost_known: false } }), {
    "GET /api/settings/spend": spend({ cap_usd: null, spent_known: false }),
  });
  await vi.waitFor(() => {
    expect(foot()).toHaveTextContent(
      "This month cost unknown, with no cap set",
    );
  });
  expect(foot()).toHaveTextContent("The model cost cost unknown today");
  expect(
    within(foot() as HTMLElement).getByRole("link", { name: "no cap" }),
  ).toHaveAttribute("href", "/settings/spending");
});

test("without a model the day says so in place of what left the network", async () => {
  open(
    dashboard({
      pipeline: { triaged: 0 },
      model: {
        state: "off",
        reason: "no_provider",
        sentence: "No model provider is set up, so issues are judged by rules.",
      },
    }),
  );
  await screen.findByRole("heading", { level: 1, name: "Nothing needs you." });
  const day = region("What Panoptes did with today's lines");
  const line = within(day).getByText(/No model provider is set up/);
  expect(
    within(line).getByRole("link", { name: "Model providers" }),
  ).toHaveAttribute("href", "/settings/model");
  expect(within(day).queryByText(/left your network today/)).toBeNull();
  anew();
  open(dashboard({ pipeline: { triaged: 0 } }));
  await screen.findByRole("heading", { level: 1, name: "Nothing needs you." });
  expect(
    within(region("What Panoptes did with today's lines")).getByText(
      "Nothing left your network today",
    ),
  ).toBeVisible();
});

test("the 24 hours are drawn host by host under their networks, each with its cells and its state", async () => {
  pinClockAt(new Date(2026, 11, 3, 15, 30).getTime());
  const first = firstHour(Date.now());
  const down = Date.now() - 4 * H;
  const sources = [
    source({
      state: "attention",
      network: "Office",
      streams: [
        stream(),
        stream({ id: 12, state: "gone", gone: true }),
        // Gone, though the hub still says that the owner ignored it.
        stream({ id: 13, state: "ignored", gone: true }),
      ],
    }),
    source({ id: 2, name: "pi", network: "Office" }),
    source({
      id: 3,
      name: "store-1",
      network: "Warehouse",
      state: "unreachable",
    }),
    source({ id: 4, name: "old", enabled: false }),
  ];
  open(
    {
      ...attention(
        [
          need({
            reason: "unreachable",
            issue_id: null,
            source: { id: 3, name: "store-1" },
            stream: null,
            since_ms: down,
          }),
          need({ issue_id: 42 }),
        ],
        { things: 2 },
      ),
      sources,
    },
    {
      [NEEDS]: problems([problem()]),
      "GET /api/issues/42": detail(),
      "GET /api/sources/lanes": lanes([
        lane(1, { events: Array.from({ length: 24 }, () => 100) }),
        lane(2, { events: Array.from({ length: 24 }, () => 50) }),
        lane(3, {
          events: Array.from({ length: 24 }, () => null),
          marks: Array.from({ length: 24 }, (_, i) =>
            i >= 20 ? "down" : i === 2 ? "maintenance" : null,
          ),
        }),
        // A host that is turned off is not drawn or counted.
        lane(4, { events: Array.from({ length: 24 }, () => 1000) }),
      ]),
      "GET /api/timeline": {
        body: {
          first_hour_ms: first,
          hours: 24,
          sent: Array.from({ length: 24 }, (_, i) => (i === 23 ? 150 : 0)),
        },
      },
      "GET /api/issues/trouble": trouble([
        {
          id: 42,
          title: "ERROR one",
          topic: "Disk nearly full",
          source: { id: 1, name: "nas" },
          stream: { id: 11, name: "app" },
          seen: [5, 22, 23],
          counts: [2, 9, 9],
          baseline_per_hour: 2,
          needs_from_ms: first + 22 * H,
        },
      ]),
      "POST /api/issues/looked": { body: { since_ms: Date.now() - 30 * H } },
      "GET /api/changes": changes([
        change({
          kind: "service_updated",
          at_ms: first + 10 * H + MIN,
          source: { id: 2, name: "pi" },
          stream: { id: 21, name: "web" },
          to: "2.4.1",
        }),
      ]),
    },
  );
  await screen.findByRole("heading", {
    level: 1,
    name: "Two things need you.",
  });
  const drawn = region("The last 24 hours, host by host");
  expect(
    within(drawn).getByRole("link", {
      name: "Every service, and up to 30 days",
    }),
  ).toHaveAttribute("href", "/hosts");
  const grid = drawn.querySelector<HTMLElement>(".day");
  if (grid === null) throw new Error("the day is not drawn");
  // The network with trouble first, and in it the host with trouble.
  await vi.waitFor(() => {
    expect(
      [...grid.querySelectorAll(".network, .who")].map((el) => el.textContent),
    ).toEqual([
      "Office",
      "nas 1 service",
      "pi 1 service",
      "Warehouse",
      "store-1 1 service",
    ]);
  });
  expect(
    [...grid.querySelectorAll<HTMLAnchorElement>("a.who")].map((a) =>
      a.getAttribute("href"),
    ),
  ).toEqual(["/hosts/1", "/hosts/2", "/hosts/3"]);
  expect(
    [...grid.querySelectorAll(".tail .chip")].map((el) => [
      el.className,
      el.textContent,
    ]),
  ).toEqual([
    ["chip amber", "Needs you"],
    ["chip", "Quiet"],
    ["chip red", `Out of reach since ${clock(down)}`],
  ]);
  // The lines read each hour, with what was sent to the model.
  const volume = await within(grid).findByRole("img", { name: /^Lines read/ });
  await vi.waitFor(() => {
    expect(volume).toHaveAccessibleName(
      "Lines read each hour over the last 24 hours, 3,600 in all, with 150 patterns sent to the model",
    );
  });
  expect(volume.children).toHaveLength(24);
  const last = volume.children[23] as HTMLElement;
  expect(last.dataset.tip).toBe(
    `${clock(first + 23 * H, first + 23 * H)}. 150 lines read, 150 patterns sent to the model`,
  );
  expect((last.firstElementChild as HTMLElement).style.height).toBe("100%");
  expect(grid.querySelector(".tail.sub")).toHaveTextContent(
    "3,600 in 24 hours",
  );
  const strips = within(grid).getAllByRole("img", {
    name: /over the last 24 hours:/,
  });
  await vi.waitFor(() => {
    expect(strips[0]).toHaveAccessibleName(
      "nas over the last 24 hours: trouble in 3 hours, needing you in 2",
    );
  });
  const cells = (strip: HTMLElement | undefined) =>
    [...(strip?.children ?? [])].map((cell) => cell.className);
  expect(cells(strips[0])[5]).toBe("v1");
  expect(cells(strips[0]).slice(22)).toEqual(["a3", "a3"]);
  expect((strips[0]?.children[22] as HTMLElement).dataset.tip).toBe(
    `${clock(first + 22 * H, first + 22 * H)}. Disk nearly full`,
  );
  await vi.waitFor(() => {
    expect(strips[1]).toHaveAccessibleName(
      "pi over the last 24 hours: trouble in 0 hours, an update in 1",
    );
  });
  expect(cells(strips[1])[10]).toBe("chg");
  expect(strips[2]).toHaveAccessibleName(
    "store-1 over the last 24 hours: trouble in 0 hours, out of reach in 4, maintenance in 1",
  );
  expect(cells(strips[2])[2]).toBe("maint");
  expect(cells(strips[2]).slice(20)).toEqual(["down", "down", "down", "down"]);
  expect(drawn.querySelector(".legend")).toHaveTextContent(
    "Known trouble at its usual rateAbove usual, or newNeeds youOut of reachMaintenanceA service was updated",
  );
  expect(deletedClassesIn()).toEqual([]);
});

test("a quiet host and one not read yet say so at the end of their rows, and trouble that cannot be read says that", async () => {
  open(
    dashboard({
      sources: [source(), source({ id: 2, name: "pi", state: "not_read" })],
    }),
    {
      "GET /api/issues/trouble": { status: 500 },
      "GET /api/sources/lanes": { status: 500 },
    },
  );
  await screen.findByRole("heading", { level: 1, name: "Nothing needs you." });
  const hosts = region("The last 24 hours, host by host");
  expect(
    [...hosts.querySelectorAll(".tail .chip")].map((el) => el.textContent),
  ).toEqual(["Quiet", "Not read yet"]);
  expect(
    await within(hosts).findByText(/The hosts' trouble could not be read/),
  ).toBeVisible();
  expect(hosts.querySelector(".tail.sub")).toHaveTextContent(
    "Could not be read",
  );
});

test("what changed since the owner last looked is listed with its state, its words and the way to it", async () => {
  pinClockAt(new Date(2026, 11, 3, 15, 30).getTime());
  const looked = new Date(2026, 11, 2, 22, 14).getTime();
  const at = Date.now() - H;
  const fetched = open(dashboard(), {
    "POST /api/issues/looked": { body: { since_ms: looked } },
    "GET /api/changes": changes(
      [
        change({ at_ms: at, topic: "Disk nearly full", bucket: "needs" }),
        change({
          kind: "host_unreachable",
          at_ms: at - H,
          stream: null,
          issue_id: null,
          title: null,
        }),
        change({
          kind: "service_updated",
          at_ms: at - 2 * H,
          issue_id: null,
          title: null,
          to: "2.4.1",
        }),
        change({ kind: "issue_stopped", at_ms: at - 3 * H, bucket: "stopped" }),
        // From before the look: asked for to mark the hosts' cells, not listed.
        change({ kind: "issue_resolved", at_ms: looked - H }),
      ],
      true,
    ),
  });
  const list = await screen.findByRole("region", {
    name: "Changed since you last looked",
  });
  expect(within(list).getByText("Yesterday at 22:14")).toBeVisible();
  expect(
    within(list).getByRole("link", { name: "Everything today" }),
  ).toHaveAttribute("href", "/timeline");
  const rows = await within(list).findAllByRole("listitem");
  expect(
    rows.map((item) => [
      item.querySelector(".state")?.className,
      item.querySelector(".state")?.textContent,
      item.querySelector("a")?.textContent,
      item.querySelector("a")?.getAttribute("href"),
      item.querySelector(".sub")?.textContent,
    ]),
  ).toEqual([
    [
      "state s-needs",
      "New",
      "Disk nearly full, app on nas",
      "/issues/42",
      clock(at),
    ],
    [
      "state s-serious",
      "Out of reach",
      "nas stopped answering",
      "/hosts/1",
      clock(at - H),
    ],
    [
      "state s-ongoing",
      "Updated",
      "app on nas moved to 2.4.1",
      "/hosts/1/services/11",
      clock(at - 2 * H),
    ],
    [
      "state s-quiet",
      "Stopped",
      "ERROR one, app on nas",
      "/issues/42",
      clock(at - 3 * H),
    ],
  ]);
  expect(within(list).getByText("Older changes are not listed.")).toBeVisible();
  // A look within the 24 hours still asks for them all, for the hosts' cells.
  expect(fetched.to("GET /api/changes")[0]?.path).toBe(
    `/api/changes?since_ms=${String(firstHour(Date.now()))}`,
  );
});

test("with no earlier look the list is of the last 24 hours, the first ten until asked for more, and says when nothing changed", async () => {
  const many = Array.from({ length: 13 }, (_, i) =>
    change({ at_ms: Date.now() - (i + 1) * MIN, title: `ERROR ${String(i)}` }),
  );
  open(dashboard(), {
    "GET /api/changes": changes([
      ...many,
      change({ at_ms: Date.now() - 25 * H, title: "ERROR older" }),
    ]),
  });
  const list = await screen.findByRole("region", {
    name: "Changed in the last 24 hours",
  });
  await vi.waitFor(() => {
    expect(within(list).getAllByRole("listitem")).toHaveLength(10);
  });
  fireEvent.click(within(list).getByRole("button", { name: "Show 3 more" }));
  expect(within(list).getAllByRole("listitem")).toHaveLength(13);
  expect(within(list).queryByText(/ERROR older/)).toBeNull();
  anew();
  open(dashboard());
  expect(
    await screen.findByText("Nothing has changed in the last 24 hours."),
  ).toBeVisible();
  anew();
  open(dashboard(), {
    "POST /api/issues/looked": { body: { since_ms: Date.now() - H } },
  });
  expect(
    await screen.findByText("Nothing has changed since you last looked."),
  ).toBeVisible();
  anew();
  // A look the hub could not note still lists the day.
  open(dashboard(), {
    "POST /api/issues/looked": { status: 500 },
    "GET /api/changes": { status: 500 },
  });
  expect(
    await within(
      await screen.findByRole("region", {
        name: "Changed in the last 24 hours",
      }),
    ).findByText(/This could not be read/),
  ).toBeVisible();
});

test("the known problems that carry on are listed with now against usual, at most five, with the way to them all", async () => {
  const last = (now: number) => [...Array<number>(22).fill(0), now, 0];
  open(dashboard(), {
    [ONGOING]: problems(
      [
        problem(
          { id: 1, topic: "Camera streams reconnecting" },
          { last_day: last(26), baseline_per_hour: 10, members: 3 },
        ),
        problem({ id: 2, title: "ERROR two" }, { last_day: last(0) }),
        problem(
          {
            id: 3,
            kind: "observation",
            title: "Backup running far longer than usual",
            present: Array.from({ length: 24 }, (_, i) => i >= 20),
          },
          { last_day: last(0) },
        ),
        problem({ id: 4 }),
        problem({ id: 5 }),
        problem({ id: 6, title: "ERROR six" }),
      ],
      48,
    ),
  });
  const known = await screen.findByRole("region", {
    name: "Carrying on as usual",
  });
  expect(
    await within(known).findByRole("link", { name: "All 48 in Issues" }),
  ).toHaveAttribute("href", "/issues?tab=ongoing");
  const rows = within(known).getAllByRole("listitem");
  expect(rows).toHaveLength(5);
  expect(within(known).queryByText("ERROR six")).toBeNull();
  const [first, second, third] = rows;
  if (first === undefined || second === undefined || third === undefined) {
    throw new Error("no rows");
  }
  expect(within(first).getByRole("link")).toHaveAttribute("href", "/issues/1");
  expect(within(first).getByRole("link")).toHaveTextContent(
    /^Camera streams reconnectingapp on nas3 patterns\. 2\.6 times its usual rate\.$/,
  );
  // Where a pointer rests on the row or the keyboard reaches it, all of it
  // is shown, the name too, which may be cut.
  expect(within(first).getByRole("link")).toHaveAttribute(
    "data-tip",
    "Camera streams reconnecting, app on nas. 3 patterns. 2.6 times its usual rate.",
  );
  const bullet = within(first).getByRole("img");
  expect(bullet).toHaveAccessibleName(
    "26 an hour now, usually about 10 an hour",
  );
  expect(bullet.querySelector("i")).toHaveClass("over");
  expect(within(second).getByRole("link").dataset.tip).toMatch(
    /^ERROR two, app on nas\. Last seen /,
  );
  expect(within(second).getByRole("img")).toHaveAccessibleName(
    "0 an hour now, with no usual rate yet",
  );
  // A condition that holds or does not has no rate: its hours are drawn.
  const strip = within(third).getByRole("img");
  expect(strip).toHaveAccessibleName("It held in 4 hours of the last 24");
  expect(strip).toHaveClass("cellstrip", "thin");
  expect(strip.querySelectorAll(".v2")).toHaveLength(4);
  anew();
  open(dashboard());
  expect(
    await screen.findByText("No known problem is going on."),
  ).toBeVisible();
  expect(screen.queryByRole("link", { name: /^All/ })).toBeNull();
});

test("the first open suggestion can be accepted or dismissed here, with Undo, and the frame's count follows", async () => {
  const listing = (open: Body[], total: number) => ({
    body: { open, open_total: total },
  });
  const fetched = open(dashboard(), {
    "GET /api/suggestions": [
      listing([suggestion(), suggestion({ id: 6, title: "Another" })], 4),
      listing([suggestion({ id: 6, title: "Another" })], 3),
      listing([suggestion(), suggestion({ id: 6, title: "Another" })], 4),
    ],
    "POST /api/suggestions/5/accept": {
      body: suggestion({ status: "accepted", revision: 4 }),
    },
    "POST /api/suggestions/5/undo": {
      body: suggestion({ status: "undone", revision: 5 }),
    },
  });
  const waiting = await screen.findByRole("region", {
    name: "A suggestion is waiting",
  });
  expect(
    within(waiting).getByText("Quiet hours for caddy on web-1"),
  ).toBeVisible();
  expect(
    within(waiting).getByText(
      "The warning came at this time on 7 of the last 7 nights.",
    ),
  ).toBeVisible();
  expect(within(waiting).getByRole("link", { name: "All 4" })).toHaveAttribute(
    "href",
    "/tuning",
  );
  expect(
    await screen.findByRole("link", { name: "Tuning 4 suggestions" }),
  ).toBeInTheDocument();
  fireEvent.click(within(waiting).getByRole("button", { name: "Accept" }));
  await screen.findByText("Accepted.");
  expect(fetched.to("POST /api/suggestions/5/accept")[0]?.body).toEqual({
    revision: 3,
  });
  // The next one takes its place, and the frame counts one fewer.
  expect(await screen.findByText("Another")).toBeVisible();
  expect(
    await screen.findByRole("link", { name: "Tuning 3 suggestions" }),
  ).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Undo" }));
  await screen.findByText("Undone.");
  // The decision as the hub committed it is what is undone.
  expect(fetched.to("POST /api/suggestions/5/undo")[0]?.body).toEqual({
    revision: 4,
  });
  expect(
    await screen.findByText("Quiet hours for caddy on web-1"),
  ).toBeVisible();
});

test("a suggestion dismissed that cannot come back has no Undo, a refusal is said, and none waiting shows nothing", async () => {
  open(dashboard(), {
    "GET /api/suggestions": {
      body: { open: [suggestion()], open_total: 1 },
    },
    "POST /api/suggestions/5/dismiss": [
      { status: 409, body: { detail: "It was decided elsewhere." } },
      { body: suggestion({ status: "dismissed", undoable: false }) },
    ],
  });
  await screen.findByRole("region", { name: "A suggestion is waiting" });
  press("Dismiss");
  await screen.findByText("It was decided elsewhere.");
  press("Dismiss");
  await screen.findByText("Dismissed.");
  // Said at once, and its Undo taken away once the hub says it cannot be.
  await waitFor(() => {
    expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
  });
  anew();
  open(dashboard());
  await screen.findByRole("region", { name: "Carrying on as usual" });
  expect(
    screen.queryByRole("region", { name: "A suggestion is waiting" }),
  ).toBeNull();
});

test("a notice says how many recovery codes are left once they run low", async () => {
  window.history.replaceState(null, "", "/");
  stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": [
      authState(),
      authState({ signed_in: true, csrf: "token-session" }),
    ],
    "POST /api/auth/sign-in": {
      body: { csrf: "token-session", recovery_codes_left: 0 },
    },
    "GET /api/dashboard": { body: dashboard() },
  });
  render(<App />);
  await screen.findByRole("heading", { level: 1, name: "Sign in" });
  fill("User name", "owner");
  fill("Password", "a long synthetic passphrase");
  fill("Code from your authenticator", "aaaa-bbbb-cccc");
  press("Sign in");
  const note = (
    await screen.findByText(/You have no recovery codes left\./)
  ).closest<HTMLElement>(".note");
  if (note === null) throw new Error("the codes are not a note");
  expect(
    within(note).getByRole("link", { name: "Account and security" }),
  ).toHaveAttribute("href", "/settings/account");
});

test("hostile text from the API renders as text", async () => {
  const hostile = "<script>alert(1)</script>";
  open(
    {
      ...attention([need({ title: hostile })]),
      sources: [source({ name: hostile, network: hostile })],
    },
    {
      [NEEDS]: problems([
        problem({
          title: hostile,
          summary: hostile,
          source: { id: 1, name: hostile },
        }),
      ]),
      [ONGOING]: problems([problem({ id: 7, topic: hostile })], 1),
      "GET /api/issues/42": detail({
        assessment: { summary: hostile, next_step: hostile },
      }),
      "GET /api/changes": changes([change({ title: hostile })]),
      "GET /api/suggestions": {
        body: {
          open: [suggestion({ title: hostile, why: hostile })],
          open_total: 1,
        },
      },
      "GET /api/handled": handled({
        windows: [maintenanceWindow({ words: hostile })],
      }),
    },
  );
  await screen.findByText("One thing needs you.");
  await screen.findByRole("region", { name: "A suggestion is waiting" });
  await vi.waitFor(() => {
    expect(
      screen.getAllByText(hostile, { exact: false }).length,
    ).toBeGreaterThanOrEqual(10);
  });
  expect(document.querySelector("script")).toBeNull();
});

test("every link and button of the page is a 44 px target on a touch screen, and the page fits a narrow one", () => {
  const coarse = withinMedia("(pointer: coarse)");
  for (const target of [
    ".today a.more",
    ".today .day .who",
    ".today .changes > li > a",
    ".today .sieve .part",
    ".today .calm a",
    ".today .known a",
    "a.chip",
    "button.chip",
  ]) {
    expect(coarse, target).toContain(target);
  }
  const phone = withinMedia("all and (max-width: 820px)");
  // The funnel's drawing gives way to its figures, two by two.
  expect(phone).toMatch(/\.today \.sieve svg \{\s*display: none;/);
  expect(phone).toMatch(
    /\.today \.sieve \.parts \{\s*grid-template-columns: repeat\(2, minmax\(0, 1fr\)\);/,
  );
  // A host's state stays, beside its name.
  expect(phone).toMatch(/\.today \.day \{[^}]*grid-auto-flow: row dense;/);
  expect(phone).not.toMatch(/\.today \.day[^{]*\.tail \{\s*display: none/);
  // What is drawn in shades keeps them under a forced palette.
  for (const drawn of [".today .sieve svg", ".today .day .vol"]) {
    const escaped = drawn.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    expect(css, drawn).toMatch(
      new RegExp(`${escaped} \\{[^}]*forced-color-adjust: none;`),
    );
  }
});

// A reply that waits until the test lets it go.
function held(reply: Reply): { reply: Reply; release: () => void } {
  let release: () => void = () => undefined;
  const after = new Promise<void>((resolve) => {
    release = resolve;
  });
  return { reply: { ...reply, after }, release };
}

test("Accept takes the suggestion away at once, and a refusal brings it back and says why", async () => {
  const accepted = held({
    body: suggestion({ status: "accepted", revision: 4 }),
  });
  const refused = held({
    status: 409,
    body: { detail: "It was decided elsewhere." },
  });
  open(dashboard(), {
    "GET /api/suggestions": {
      body: {
        open: [suggestion(), suggestion({ id: 6, title: "Another" })],
        open_total: 2,
      },
    },
    "POST /api/suggestions/5/accept": accepted.reply,
    "POST /api/suggestions/6/dismiss": refused.reply,
  });
  const waiting = await screen.findByRole("region", {
    name: "A suggestion is waiting",
  });
  fireEvent.click(within(waiting).getByRole("button", { name: "Accept" }));
  // Before the hub has answered.
  expect(await screen.findByText("Another")).toBeVisible();
  expect(screen.queryByText("Quiet hours for caddy on web-1")).toBeNull();
  expect(screen.getByText("Accepted.")).toBeInTheDocument();
  accepted.release();
  fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
  await waitFor(() => {
    expect(screen.queryByText("Another")).toBeNull();
  });
  refused.release();
  await screen.findByText("It was decided elsewhere.");
  expect(await screen.findByText("Another")).toBeVisible();
});

test("each assurance line is a chip that opens what it rests on", async () => {
  open(dashboard());
  const watching = await screen.findByRole("button", { name: /Watching/ });
  expect(watching).toHaveClass("chip");
  expect(watching).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(watching);
  expect(watching).toHaveAttribute("aria-expanded", "true");
  const opened = document.getElementById(
    watching.getAttribute("aria-controls") ?? "",
  );
  expect(opened).toHaveClass("well");
  expect(within(opened as HTMLElement).getByText("nas")).toBeVisible();
});

test("a chip that says something is wrong is wrapped, never cut", () => {
  for (const selector of [
    ".today .assurance .chip > span",
    ".today .cost .chip > span",
  ]) {
    expect(ruleFor(selector), selector).toMatch(/white-space: normal;/);
  }
});

test("what needs the owner says its state, since when and its alert in chips", async () => {
  pinClockAt(new Date(2026, 11, 3, 22, 47).getTime());
  const at = (h: number, m: number) => new Date(2026, 11, 3, h, m).getTime();
  open(
    attention([
      need({
        topic: "Disk nearly full",
        since_ms: at(19, 10),
        alert_sent_ms: at(22, 40),
      }),
    ]),
    {
      [NEEDS]: problems([
        problem({ topic: "Disk nearly full", alert_sent_ms: at(22, 40) }),
      ]),
      "GET /api/issues/42": detail(),
    },
  );
  const thing = await screen.findByRole("article", {
    name: "Disk nearly full",
  });
  expect(
    within(thing)
      .getByText(`Since ${clock(at(19, 10))}`)
      .closest(".chip"),
  ).not.toBeNull();
  expect(
    within(thing)
      .getByText(`Alert sent ${clock(at(22, 40))}`)
      .closest(".chip"),
  ).not.toBeNull();
  expect(within(thing).getByRole("link", { name: "Open" })).toBeInTheDocument();
});

test("what changed since the owner last looked is still on the page", async () => {
  open(attention(), {
    [NEEDS]: problems([problem()]),
    "GET /api/issues/42": detail(),
    "POST /api/issues/looked": { body: { since_ms: Date.now() - H } },
  });
  const heading = await screen.findByRole("heading", {
    name: "Changed since you last looked",
  });
  expect(heading.closest("section")).toHaveClass("panel");
});

test("a hub with one host draws one row and no empty network heading", async () => {
  open(dashboard());
  await screen.findByRole("heading", { level: 1, name: "Nothing needs you." });
  const hosts = region("The last 24 hours, host by host");
  expect(
    within(hosts).getAllByRole("link", { name: /1 service$/ }),
  ).toHaveLength(1);
  expect(hosts.querySelectorAll(".tail .chip")).toHaveLength(1);
  expect(hosts.querySelector(".network")).toBeNull();
});

test("a phone is given the assurance lines short while all is well, and the other problems under what needs the owner", async () => {
  vi.stubGlobal(
    "matchMedia",
    vi.fn((asked: string) => ({
      matches: asked === "(max-width: 820px)",
      media: asked,
      addEventListener: () => {},
      removeEventListener: () => {},
    })),
  );
  open(attention(), {
    [NEEDS]: problems([problem()]),
    [ONGOING]: problems([], 47),
    "GET /api/issues/42": detail(),
  });
  const other = await screen.findByRole("link", { name: "47 other problems" });
  expect(other.closest(".lede")).toHaveTextContent(
    /^47 other problems are known and carrying on as usual\.$/,
  );
  expect(
    region("What needs you").compareDocumentPosition(other) &
      Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  expect(lines().map(([, name, words]) => [name, words])).toEqual([
    ["Watching", "1 host"],
    ["Judging", "none waiting"],
    ["Reaching you", expect.stringMatching(/\d\d:\d\d$/)],
  ]);
  anew();
  // In trouble it says the whole of it.
  open(dashboard({ assurance: FAILING }));
  await screen.findByRole("heading", { level: 1, name: /^Nothing needs you/ });
  expect(lines()[1]?.[2]).toBe(
    "The model is not answering. 12 problems are waiting.",
  );
  vi.unstubAllGlobals();
});

test("how a known problem goes is read out always, and shown where nothing can point at it", async () => {
  open(dashboard(), {
    [ONGOING]: problems([problem({ id: 1, topic: "Slow queries" })], 1),
  });
  const known = await screen.findByRole("region", {
    name: "Carrying on as usual",
  });
  const link = await within(known).findByRole("link", { name: /Slow queries/ });
  const trend = link.querySelector(".trend");
  expect(trend).toHaveTextContent(/\S/);
  expect(trend).toHaveClass("sr", "sub");
  expect(trend).not.toHaveAttribute("aria-hidden");
  const coarse = withinMedia("(pointer: coarse)");
  expect(coarse).toMatch(
    /\.today \.known \.trend \{[^}]*position: static;[^}]*clip: auto;/,
  );
});

test("what began with it is one run of text, broken only where its card ends", async () => {
  const members = [
    { issue_id: 1, title: "Disk nearly full" },
    { issue_id: 2, title: "Backup running far longer than usual" },
  ].map((member) => ({
    source: { id: 1, name: "db-1" },
    stream: { id: 12, name: "backup" },
    bucket: "live",
    shown: true,
    ...member,
  }));
  open(attention([need({ issue_id: 1 })]), {
    [NEEDS]: problems([problem({ id: 1, topic: "Disk nearly full" })]),
    "GET /api/stories": {
      body: { stories: [{ id: 4, title: "Began together", members }] },
    },
    "GET /api/issues/1": detail(),
  });
  const list = await screen.findByRole("list", { name: "Began with it" });
  const name = within(list).getByText("Backup running far longer than usual");
  const words = name.parentElement;
  // The name and where it is share a line while there is room for both: as
  // boxes of their own, one was squeezed on to two lines beside the other.
  expect(words).toHaveTextContent(
    /^Backup running far longer than usual backup on db-1$/,
  );
  expect(words?.parentElement).toHaveClass("chip");
  // However long the name, its mark keeps its size.
  expect(ruleFor(".today .need .with .state")).toMatch(/flex: none;/);
  // A name from a log may be one long word, which is broken anywhere.
  const text = ruleFor(".today .need .with .chip > :not(.state)");
  expect(text).toMatch(/white-space: normal;/);
  expect(text).toMatch(/overflow-wrap: anywhere;/);
  for (const { body } of rulesMatching(/^\.today \.need \.with \.chip/)) {
    expect(body).not.toMatch(/(min|max)-width:|flex:/);
  }
});

test("what a chip opens stands after all three, so that the keyboard goes as the page is drawn", async () => {
  open(dashboard());
  const watching = await screen.findByRole("button", { name: /Watching/ });
  const reaching = screen.getByRole("button", { name: /Reaching you/ });
  fireEvent.click(watching);
  const opened = screen.getByRole("region", { name: "Watching" });
  expect(watching).toHaveAttribute("aria-controls", opened.id);
  expect(
    screen.getByRole("list", { name: "What this rests on" }),
  ).not.toContainElement(opened);
  expect(
    reaching.compareDocumentPosition(opened) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  // One place for what is open: another chip takes it over.
  fireEvent.click(reaching);
  expect(watching).toHaveAttribute("aria-expanded", "false");
  expect(watching).not.toHaveAttribute("aria-controls");
  expect(screen.queryByRole("region", { name: "Watching" })).toBeNull();
  expect(screen.getByRole("region", { name: "Reaching you" })).toBeVisible();
  // Neither the order nor the list's own meaning is changed by the styles.
  for (const { body } of rulesMatching(/^\.today \.assurance/)) {
    expect(body).not.toMatch(/display: contents|(^|\s)order:/);
  }
});
