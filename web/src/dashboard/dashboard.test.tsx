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
import { clock, count } from "../format";
import css from "../style.css?raw";
import { navigate } from "../router";
import { resolvedWhen } from "./timeline-model";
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
// Ten seconds before an hour turns, so that the reads of a test that runs
// for minutes cross into the next clock hour, as they do on a real hub.
const BEFORE_THE_HOUR = Date.UTC(2026, 11, 3, 15, 59, 50);
const HEARTBEAT_FAILED =
  /The heartbeat to your outside monitor has failed since/;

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
    body: { first_hour_ms: firstHour(), hours: 24, lanes: items },
  };
}

function firstHour(): number {
  const now = Date.now();
  return now - (now % H) - 23 * H;
}

// The hours an issue was seen in, from `from` hours ago to the current one.
function seenSince(from: number): number[] {
  return Array.from({ length: 24 }, (_, i) => (i >= 23 - from ? 3 : 0));
}

function issue(overrides: Body = {}): Body {
  return {
    id: 42,
    title: "ERROR backup <n> of <n> is still running",
    topic: "Backup running far longer than usual",
    kind: "log",
    status: "open",
    level: 30,
    count: 412,
    first_seen_ms: Date.now() - 3 * H,
    last_seen_ms: Date.now() - 2 * MIN,
    source: { id: 1, name: "nas" },
    stream: { id: 11, name: "app" },
    flapping: false,
    alert_sent_ms: null,
    bucket: "live",
    last_day: seenSince(3),
    present: null,
    resolved_ms: null,
    ...overrides,
  };
}

function timeline(issues: Body[] = [], extra: Body = {}): Reply {
  return {
    body: {
      first_hour_ms: firstHour(),
      hours: 24,
      now_ms: Date.now(),
      issues,
      volume: [{ source_id: 1, events: Array.from({ length: 24 }, () => 0) }],
      sent: Array.from({ length: 24 }, () => 0),
      left_out: 0,
      ...extra,
    },
  };
}

// Midnight six days before today's, where the week view begins.
function weekStart(): number {
  const at = new Date();
  return new Date(at.getFullYear(), at.getMonth(), at.getDate() - 6).getTime();
}

function weekHours(): number {
  const now = Date.now();
  return Math.round((now - (now % H) - weekStart()) / H) + 1;
}

function detail(overrides: Body = {}): Reply {
  return {
    body: {
      ...issue(),
      samples: [
        { at_ms: Date.now() - 60 * MIN, slot: "first", text: "older line" },
        { at_ms: Date.now() - 5 * MIN, slot: "recent", text: "newest line" },
      ],
      assessment: {
        summary: "The backup has run for three hours.",
        cause: "It is writing a second copy.",
        next_step: null,
        action: null,
      },
      agent_details: null,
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
      first_hour_ms: Date.now() - 23 * H,
      hours: 24,
      alerts: [],
      windows: [],
      ...extra,
    },
  };
}

function alerted(overrides: Body = {}): Body {
  return {
    id: 7,
    title: "certificate expires in <n> days",
    topic: "Certificate for mail.example.org expires in 3 days",
    kind: "log",
    status: "resolved",
    resolved_ms: Date.now() - 2 * H,
    role: "sent",
    source: { id: 2, name: "web-1" },
    stream: { id: 5, name: "caddy" },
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
    "GET /api/maintenance": { body: { windows: [] } },
    "GET /api/timeline": timeline(),
    "GET /api/handled": handled(),
    ...extra,
  });
  render(<App />);
  return fetched;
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

test("the verdict carries a pulse while something needs attention and none on a quiet day", async () => {
  open(
    dashboard({
      verdict: { state: "attention", needs: 1 },
      needs: [need()],
    }),
  );
  const title = await screen.findByRole("heading", {
    level: 1,
    name: "One thing needs you.",
  });
  const pulse = title.querySelector(".pulse");
  expect(pulse).not.toBeNull();
  expect(pulse).toHaveAttribute("aria-hidden", "true");
  cleanup();

  open(dashboard());
  const quiet = await screen.findByRole("heading", {
    level: 1,
    name: "Nothing needs you.",
  });
  expect(quiet.querySelector(".pulse")).toBeNull();
  expect(document.querySelector(".pulse")).toBeNull();
});

test("the verdict is withheld while the first read is out", async () => {
  open([{ hang: true }]);
  expect(
    await screen.findByRole("heading", { level: 1, name: "Overview" }),
  ).toBeInTheDocument();
  expect(screen.getByRole("status")).toHaveTextContent("Reading the hub.");
  expect(screen.queryByText(/Nothing needs you\./)).toBeNull();
  expect(document.title).toBe("Overview · Panoptes");
});

test("each verdict state shows its sentence as the page title", async () => {
  const cases: [Body, Body[], string][] = [
    [{ state: "quiet" }, [], "Nothing needs you."],
    [{ state: "attention", needs: 1 }, [need()], "One thing needs you."],
    [
      { state: "attention", needs: 3 },
      [need(), need({ issue_id: 43 }), need({ issue_id: 44 })],
      "3 things need you.",
    ],
    [
      {
        state: "learning",
        learning: [{ source_id: 1, name: "nas", until_ms: LEARNS_UNTIL }],
      },
      [],
      "Learning what normal looks like.",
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

test("the sidebar counts down to the next read the dashboard gave", async () => {
  open(dashboard());
  const count = await screen.findByText(/^Next read in 4:\d\d$/);
  expect(document.querySelector(".sidebar")).toContainElement(count);
});

test("the Issues count is what needs attention", async () => {
  open(
    dashboard({ verdict: { state: "attention", needs: 3 }, needs: [need()] }),
  );
  await screen.findByText("3 things need you.");
  expect(
    screen.getByRole("link", { name: "Issues 3 need you" }),
  ).toBeInTheDocument();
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
  await screen.findByText("Nothing needs you.");
  expect(fetched.to("GET /api/dashboard")).toHaveLength(1);
  expect(fetched.to("GET /api/sources/lanes")).toHaveLength(1);

  // Preact installs the timer up to 100 ms after the render, so a whole interval
  // is not always enough.
  await act(async () => {
    await vi.advanceTimersByTimeAsync(61_000);
  });
  expect(fetched.to("GET /api/dashboard")).toHaveLength(2);
  expect(await screen.findByText(/7 services/)).toBeInTheDocument();
  expect(fetched.to("GET /api/sources/lanes")).toHaveLength(2);

  await act(() => {
    fireEvent.focus(window);
  });
  expect(fetched.to("GET /api/dashboard")).toHaveLength(3);
  expect(await screen.findByText(/8 services/)).toBeInTheDocument();

  // The hub stops answering: the verdict stays, but says how old it is.
  await act(async () => {
    await vi.advanceTimersByTimeAsync(3 * 60_000);
  });
  expect(screen.getByText("Nothing needs you.")).toBeInTheDocument();
  expect(screen.getByText(/could not be refreshed/)).toBeInTheDocument();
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

test("leaving the overview stops its extra reads", async () => {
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

function sidebar(): HTMLElement {
  const found = document.querySelector<HTMLElement>("header.sidebar");
  if (found === null) throw new Error("the page has no sidebar");
  return found;
}

function expectBarForgotten() {
  const bar = sidebar();
  expect(bar.querySelector(".n.hot")).toBeNull();
  expect(bar).not.toHaveTextContent(/Next read|Reading/);
  expect(document.querySelector(".next-read")).toBeNull();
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
  await screen.findByText("3 things need you.");
  const bar = sidebar();
  expect(bar.querySelector(".n.hot")).toHaveTextContent("3");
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
  await screen.findByText("3 things need you.");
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
  await screen.findByText("Nothing needs you.");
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
  expect(await screen.findByText("Nothing needs you.")).toBeInTheDocument();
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
  expect(screen.getByText("Nothing needs you.")).toBeInTheDocument();
  expect(screen.getByText(/could not be refreshed/)).toBeInTheDocument();
});

test("no heartbeat line while the heartbeat answers or is not set", async () => {
  open(
    dashboard({
      heartbeat: { configured: true, last_ms: Date.now(), ok: true },
    }),
  );
  await screen.findByText("Nothing needs you.");
  expect(screen.queryByText(HEARTBEAT_FAILED)).toBeNull();
  cleanup();
  open(dashboard({ heartbeat: { configured: false, ok: false } }));
  await screen.findByText("Nothing needs you.");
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
  const link = within(line.closest("p") as HTMLElement).getByRole("link", {
    name: "Heartbeat",
  });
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
    name: "3 things need you.",
  });
  const note = screen.getByText(/^Learning until/);
  expect(note).toHaveTextContent(
    `Learning until ${clock(LEARNS_UNTIL)} (nas) and ${clock(other)} (pi). ${LEARNING_NOTE}`,
  );
  expect(
    within(note).getByRole("link", { name: "What learning does" }),
  ).toHaveAttribute("href", "/tuning/learning");
});

test("no learning note once no source learns", async () => {
  open(dashboard({ verdict: { state: "quiet", learning: [] } }));
  await screen.findByRole("heading", {
    level: 1,
    name: "Nothing needs you.",
  });
  expect(screen.queryByText(/^Learning until/)).toBeNull();
});

test("asks for the timeline's 24 hours: the day's figures from its first hour, the lanes and the issues", async () => {
  const fetched = open(dashboard());
  await screen.findByRole("heading", { level: 1, name: "Nothing needs you." });
  const [call] = fetched.to("GET /api/dashboard");
  expect(call?.path).toBe(`/api/dashboard?day_start_ms=${String(firstHour())}`);
  expect(fetched.to("GET /api/sources/lanes")[0]?.path).toBe(
    "/api/sources/lanes?hours=24",
  );
  await vi.waitFor(() => {
    expect(fetched.to("GET /api/timeline")).toHaveLength(1);
  });
  expect(fetched.to("GET /api/maintenance")[0]?.path).toBe(
    "/api/maintenance?hours=24",
  );
});

test("a quiet day says what is watched and shows no amber, no red and nothing chosen", async () => {
  open(
    dashboard({
      verdict: { sources: 5, streams: 96, last_run_ms: Date.now() - 30_000 },
    }),
  );
  await screen.findByRole("heading", { level: 1, name: "Nothing needs you." });
  expect(
    screen.getByText(
      `5 hosts and 96 services, read every 5 min. Last read ${clock(Date.now() - 30_000)}.`,
    ),
  ).toBeInTheDocument();
  const watch = screen.getByRole("region", {
    name: "What is happening, and since when",
  });
  await within(watch).findByText("nas");
  expect(document.querySelector(".pulse, .mark.new, .mark.down")).toBeNull();
  expect(document.querySelector(".tl-bar")).toBeNull();
  expect(screen.getByText("Nothing is selected.")).toBeInTheDocument();
});

test("what needs the owner is named under the verdict by the model's name for it", async () => {
  open(
    dashboard({
      verdict: { state: "attention", needs: 1 },
      needs: [
        need({ title: "WARNING: disk at <n>", topic: "Disk nearly full" }),
      ],
    }),
  );
  expect(
    await screen.findByText(/^Disk nearly full on nas\. Everything else/),
  ).toBeInTheDocument();
  expect(screen.queryByText(/WARNING: disk at/)).toBeNull();
});

test("what needs the owner is named under the verdict, chosen on the timeline and read in the panel", async () => {
  const disk = issue({
    id: 9,
    kind: "observation",
    level: null,
    title: "Disk nearly full",
    topic: "",
    bucket: "needs",
    count: 44,
    first_seen_ms: Date.now() - 3 * H,
    alert_sent_ms: Date.now() - 7 * MIN,
    last_day: Array.from({ length: 24 }, () => 0),
    present: Array.from({ length: 24 }, (_, i) => i >= 20),
  });
  open(
    dashboard({
      verdict: { state: "attention", needs: 1 },
      needs: [need({ issue_id: 9, title: "Disk nearly full" })],
    }),
    {
      "GET /api/timeline": timeline([disk, issue()]),
      "GET /api/sources/lanes": lanes([lane(1, { need: { reason: "new" } })]),
      "GET /api/issues/9": detail({ ...disk, samples: [] }),
    },
  );
  await screen.findByRole("heading", {
    level: 1,
    name: "One thing needs you.",
  });
  expect(
    screen.getByText(/Disk nearly full on nas\. Everything else is quiet\./),
  ).toBeInTheDocument();
  const bar = await screen.findByRole("button", {
    name: "Disk nearly full, Needs you",
  });
  expect(bar).toHaveAttribute("aria-pressed", "true");
  expect(bar).toHaveClass("need");
  expect(bar.closest(".tl-svc")).toHaveClass("needs");
  expect(bar.parentElement?.querySelector(".tl-pin")).not.toBeNull();
  const panel = document.querySelector<HTMLElement>(".chosen") as HTMLElement;
  expect(within(panel).getByRole("heading", { level: 2 })).toHaveTextContent(
    "Disk nearly full",
  );
  expect(within(panel).getByText("Needs you")).toHaveClass("need");
  expect(within(panel).getByRole("button", { name: "Resolve" })).toBeVisible();
  expect(within(panel).getByText("reads found it")).toBeInTheDocument();
  const host = screen.getByText("Needs you", { selector: ".tl-tail .state" });
  expect(host.querySelector(".mark.new")).not.toBeNull();
});

test("a bar is drawn to the hour, coloured by its type, dashed while it keeps recurring", async () => {
  const first = firstHour();
  open(dashboard(), {
    "GET /api/timeline": timeline([
      issue({
        id: 1,
        level: 40,
        title: "Export failed",
        topic: null,
        last_day: seenSince(3),
      }),
      issue({
        id: 2,
        topic: "Timeouts to billing",
        stream: null,
        first_seen_ms: first - 9 * 24 * H,
        count: 955,
        last_day: seenSince(23),
      }),
    ]),
  });
  const failed = await screen.findByRole("button", {
    name: "Export failed, Can wait",
  });
  expect(failed).toHaveClass("t-error");
  expect(failed).not.toHaveClass("rec");
  // The page took its clock when it drew, a few milliseconds before this one,
  // which can move the third decimal of the share.
  expect(failed.style.left).toMatch(/^\d+(\.\d+)?%$/);
  expect(parseFloat(failed.style.left)).toBeCloseTo(
    ((20 * H) / (Date.now() - first)) * 100,
    2,
  );
  const billing = screen.getByRole("button", {
    name: "Timeouts to billing, Can wait",
  });
  expect(billing).toHaveClass("t-warning", "rec");
  expect(billing.style.left).toBe("0%");
  expect(screen.getByText("About 4 an hour")).toBeInTheDocument();
});

test("a timeline that leaves issues out says how many, and only then", async () => {
  open(dashboard(), {
    "GET /api/timeline": timeline([issue()], { left_out: 37 }),
  });
  const note = await screen.findByText(/older issues are not drawn/);
  expect(note).toHaveClass("tl-note");
  expect(note).toHaveTextContent(
    "37 older issues are not drawn. The Issues page lists every one.",
  );
  expect(
    within(note).getByRole("link", { name: "The Issues page" }),
  ).toHaveAttribute("href", "/issues");
  cleanup();
  open(dashboard(), { "GET /api/timeline": timeline([issue()]) });
  await screen.findByRole("button", {
    name: "Backup running far longer than usual, Can wait",
  });
  expect(screen.queryByText(/not drawn/)).toBeNull();
});

test("choosing a bar shows it in the panel and the address, and Escape puts it down", async () => {
  open(dashboard(), {
    "GET /api/timeline": timeline([issue()]),
    "GET /api/issues/42": detail(),
  });
  const bar = await screen.findByRole("button", {
    name: "Backup running far longer than usual, Can wait",
  });
  expect(bar).toHaveAttribute("aria-pressed", "false");
  fireEvent.click(bar);
  expect(window.location.search).toBe("?issue=42");
  await screen.findByText(
    "The backup has run for three hours. It is writing a second copy.",
  );
  expect(bar).toHaveAttribute("aria-pressed", "true");
  const lines = Array.from(document.querySelectorAll(".chosen-lines > div"));
  expect(lines.map((l) => l.textContent)).toEqual([
    expect.stringContaining("newest line"),
    expect.stringContaining("older line"),
  ]);
  expect(screen.getByRole("link", { name: "Open the issue" })).toHaveAttribute(
    "href",
    "/issues/42",
  );
  expect(
    screen.getByRole("link", { name: "See these lines in Logs" }),
  ).toHaveAttribute("href", "/logs?stream=11");
  expect(screen.queryByRole("button", { name: "Resolve" })).toBeNull();
  fireEvent.keyDown(document, { key: "Escape" });
  expect(await screen.findByText("Nothing is selected.")).toBeInTheDocument();
  expect(window.location.search).toBe("?chosen=none");
});

test("an address that names an issue opens with it chosen", async () => {
  open(dashboard(), {
    "GET /api/timeline": timeline([issue()]),
    "GET /api/issues/42": detail(),
  });
  await act(() => {
    navigate("/?issue=42", { replace: true });
  });
  expect(
    await screen.findByRole("heading", {
      level: 2,
      name: "Backup running far longer than usual",
    }),
  ).toBeInTheDocument();
});

test("a maintenance window is a band with its count, and choosing it tells the window", async () => {
  open(dashboard(), {
    "GET /api/maintenance": { body: { windows: [maintenanceWindow()] } },
  });
  const burst = await screen.findByRole("button", {
    name: "Home Assistant Core updated: 123 began and stopped",
  });
  expect(burst).toHaveTextContent("123 began and stopped");
  expect(document.querySelector(".tl-host .tl-mnt")).not.toBeNull();
  fireEvent.click(burst);
  expect(window.location.search).toBe("?window=7");
  expect(
    await screen.findByRole("link", { name: "Show the 123 issues" }),
  ).toHaveAttribute("href", "/issues?maintenance=7&group=none");
  expect(screen.getByText("Explained")).toBeInTheDocument();
});

test("the hosts are grouped by network and the network can be chosen", async () => {
  open(
    dashboard({
      sources: [
        source({ id: 1, name: "db-1", network: "Office" }),
        source({ id: 2, name: "build-1", network: "Warehouse" }),
      ],
    }),
    { "GET /api/sources/lanes": lanes([lane(1), lane(2, { can_wait: 3 })]) },
  );
  const watch = await screen.findByRole("region", {
    name: "What is happening, and since when",
  });
  await within(watch).findByText("Office");
  expect(within(watch).getByText("Warehouse")).toBeInTheDocument();
  expect(within(watch).getByText("Quiet, 3 can wait")).toBeInTheDocument();
  fireEvent.change(screen.getByRole("combobox", { name: "Network" }), {
    target: { value: "Warehouse" },
  });
  expect(within(watch).queryByText("db-1")).toBeNull();
  expect(within(watch).getByText("build-1")).toBeInTheDocument();
});

test("the 7-day view reads the week from midnight six days ago, by the day, and keeps what is chosen", async () => {
  const hours = weekHours();
  const oom = issue({
    id: 7,
    topic: "Out of memory, container restarted",
    status: "resolved",
    bucket: null,
    first_seen_ms: Date.now() - 3 * 24 * H,
    last_day: Array.from({ length: hours }, (_, i) =>
      i === hours - 1 - 72 ? 61 : 0,
    ),
    resolved_ms: Date.now() - 3 * 24 * H + 30 * MIN,
  });
  const week = timeline([oom], {
    first_hour_ms: weekStart(),
    hours,
    volume: [{ source_id: 1, events: Array.from({ length: hours }, () => 10) }],
    sent: Array.from({ length: hours }, (_, i) => (i === 0 ? 5 : 0)),
  });
  const fetched = open(dashboard(), {
    "GET /api/timeline": (call) =>
      call.path === "/api/timeline" ? timeline() : week,
  });
  const period = await screen.findByRole("group", { name: "Period" });
  const day = within(period).getByRole("button", { name: "24 hours" });
  const seven = within(period).getByRole("button", { name: "7 days" });
  expect(day).toHaveAttribute("aria-pressed", "true");
  fireEvent.click(seven);
  expect(seven).toHaveAttribute("aria-pressed", "true");
  expect(window.location.search).toBe("?range=168");
  await screen.findByRole("button", {
    name: "Out of memory, container restarted, Resolved",
  });
  expect(fetched.to("GET /api/timeline").at(-1)?.path).toBe(
    `/api/timeline?hours=${String(hours)}`,
  );
  expect(fetched.to("GET /api/maintenance").at(-1)?.path).toBe(
    "/api/maintenance?hours=168",
  );
  // Resolved earlier in the week, it says on which day.
  expect(
    screen.getByText(
      `Resolved ${new Date(Date.now() - 3 * 24 * H + 30 * MIN).toLocaleDateString("en-GB", { weekday: "long" })}`,
    ),
  ).toBeInTheDocument();
  expect(screen.getByText(/Lines read each 6 hours/)).toBeInTheDocument();
  expect(document.querySelectorAll(".tl-col")).toHaveLength(
    Math.ceil(hours / 6),
  );
  expect(screen.getByText(count(hours * 10))).toBeInTheDocument();
  expect(screen.getByText("5 sent")).toBeInTheDocument();
  // A tick for each midnight after the first, named by the day it begins.
  const ticks = [...document.querySelectorAll(".tl-tick")].map(
    (t) => t.textContent,
  );
  expect(ticks).toHaveLength(6);
  expect(ticks.at(-1)).toBe(
    ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"][new Date().getDay()],
  );
  fireEvent.click(
    screen.getByRole("button", {
      name: "Out of memory, container restarted, Resolved",
    }),
  );
  expect(window.location.search).toBe("?range=168&issue=7");
  fireEvent.click(day);
  expect(window.location.search).toBe("?issue=7");
});

test("the strip sums the lines read each hour, and a host's quiet services fold under one button", async () => {
  open(
    dashboard({
      sources: [
        source({
          streams: [
            stream({ id: 11, name: "app" }),
            stream({ id: 12, name: "db" }),
          ],
        }),
      ],
    }),
    {
      "GET /api/timeline": timeline([], {
        volume: [
          { source_id: 1, events: Array.from({ length: 24 }, () => 100) },
          // A host not shown counts for nothing.
          { source_id: 9, events: Array.from({ length: 24 }, () => 7) },
        ],
        sent: Array.from({ length: 24 }, (_, i) => (i === 23 ? 90 : 1)),
      }),
    },
  );
  expect(await screen.findByText("2,400")).toBeInTheDocument();
  expect(screen.getByText("113 sent")).toBeInTheDocument();
  expect(document.querySelectorAll(".tl-col")).toHaveLength(24);
  // What each hour sent to the model is a second track under the lines.
  const sent = [...document.querySelectorAll<HTMLElement>(".tl-sent")];
  expect(sent).toHaveLength(24);
  expect(sent[23]?.style.opacity).toBe("1");
  expect(Number(sent[0]?.style.opacity)).toBeLessThan(0.3);
  const more = screen.getByRole("button", { name: "2 more, all quiet" });
  expect(more).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(more);
  expect(more).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByText("app, db")).toBeInTheDocument();
});

test("the day's figures say what can wait for the digest and what left the network", async () => {
  open(
    dashboard({
      can_wait: [need(), need({ issue_id: 43 })],
      can_wait_more: 52,
      next_digest_ms: Date.now() + 3 * H,
      pipeline: {
        events_read: 98782,
        triaged: 436,
        alerts: 2,
        model_cost_usd: "0.140000",
      },
      model: { state: "on", reason: null, sentence: null },
    }),
  );
  const day = await screen.findByRole("region", {
    name: "Handled today without you",
  });
  expect(within(day).getByText("54 can wait")).toBeInTheDocument();
  expect(
    within(day).getByRole("link", {
      name: `The digest at ${clock(Date.now() + 3 * H, Date.now() + 3 * H)} covers them`,
    }),
  ).toHaveAttribute("href", "/issues?severity=digest");
  expect(within(day).getByText("98,782")).toBeInTheDocument();
  expect(within(day).getByText("alerts sent")).toBeInTheDocument();
  expect(
    within(day).getByText(
      "Only the 436 new patterns left your network, at a cost of $0.14.",
    ),
  ).toBeInTheDocument();
});

test("handled today lists the windows and the alerts whose issues resolved, newest first", async () => {
  const now = Date.now();
  open(dashboard(), {
    "GET /api/handled": handled({
      alerts: [
        {
          id: 3,
          at_ms: now - 10 * MIN,
          sent_ms: now - 9 * MIN,
          issues: [alerted({ id: 9, status: "open", resolved_ms: null })],
        },
        {
          id: 2,
          at_ms: now - 5 * H,
          sent_ms: now - 5 * H,
          issues: [alerted()],
        },
        {
          id: 1,
          at_ms: now - 8 * H,
          sent_ms: null,
          issues: [
            alerted({ id: 11, topic: null, title: "Queue backed up" }),
            alerted({ id: 12, role: "cool_down", resolved_ms: now - 6 * H }),
          ],
        },
      ],
      windows: [
        {
          id: 4,
          start_ms: now - 3 * H,
          end_ms: now - 3 * H + 18 * MIN,
          holds_until_ms: now - 2 * H,
          settled: true,
          events: [
            {
              kind: "ha_updated",
              words: "Home Assistant updated",
              source_id: 3,
              host: "Home Assistant",
              at_ms: now - 3 * H + 4 * MIN,
            },
          ],
          more_events: 0,
          began: 123,
          stopped: 123,
          still: 0,
          words: "Home Assistant updated",
        },
      ],
    }),
  });
  const day = await screen.findByRole("region", {
    name: "Handled today without you",
  });
  const rows = await within(day).findAllByRole("button");
  expect(rows.map((r) => r.textContent)).toEqual([
    `${clock(now - 3 * H + 4 * MIN, now)}Home Assistant updated123 issues began and stopped with it. No alert.`,
    `${clock(now - 5 * H, now)}Alert sent: certificate for mail.example.org expires in 3 daysResolved ${resolvedWhen(now - 2 * H, now)}.`,
    // Every delivery failed or was only logged, so the alert never reached the
    // owner.
    `${clock(now - 8 * H, now)}Alert not delivered: queue backed up and 1 moreAll resolved by ${resolvedWhen(now - 2 * H, now)}.`,
  ]);
  fireEvent.click(rows[1] as HTMLElement);
  await vi.waitFor(() => {
    expect(window.location.search).toBe("?issue=7");
  });
  fireEvent.click(rows[0] as HTMLElement);
  await vi.waitFor(() => {
    expect(window.location.search).toBe("?window=4");
  });
});

test("without a model the day says so in place of what left the network", async () => {
  open(dashboard());
  const day = await screen.findByRole("region", {
    name: "Handled today without you",
  });
  expect(
    within(day).getByText(/No model provider is set up/),
  ).toBeInTheDocument();
  expect(
    within(day).getByText("Nothing is waiting for the digest."),
  ).toBeVisible();
});

test("resolving what needs the owner is done from the panel and can be undone", async () => {
  const disk = issue({ id: 9, bucket: "needs" });
  const fetched = open(
    dashboard({
      verdict: { state: "attention", needs: 1 },
      needs: [need({ issue_id: 9 })],
    }),
    {
      "GET /api/timeline": timeline([disk]),
      "GET /api/issues/9": detail(disk),
      "POST /api/issues/9/resolve": { body: disk },
      "POST /api/issues/9/reopen": { body: disk },
    },
  );
  fireEvent.click(await screen.findByRole("button", { name: "Resolve" }));
  await screen.findByText("Resolved.");
  expect(fetched.to("POST /api/issues/9/resolve")).toHaveLength(1);
  fireEvent.click(screen.getByRole("button", { name: "Undo" }));
  await vi.waitFor(() => {
    expect(fetched.to("POST /api/issues/9/reopen")).toHaveLength(1);
  });
});

test("when the timeline cannot be read the hosts still show and it says so", async () => {
  open(dashboard(), { "GET /api/timeline": { status: 500 } });
  expect(
    await screen.findByText("What happened today could not be read."),
  ).toBeInTheDocument();
  expect(screen.getByText("nas")).toBeInTheDocument();
});

test("hostile text from the API renders as text", async () => {
  const hostile = "<script>alert(1)</script>";
  open(
    dashboard({
      verdict: { state: "attention", needs: 1 },
      needs: [need({ title: hostile, source: { id: 1, name: hostile } })],
      sources: [source({ name: hostile, network: hostile })],
    }),
    {
      "GET /api/timeline": timeline([
        issue({ topic: hostile, source: { id: 1, name: hostile } }),
      ]),
    },
  );
  await screen.findByText("One thing needs you.");
  await screen.findByRole("button", { name: `${hostile}, Can wait` });
  expect(document.querySelector("script")).toBeNull();
  expect(
    screen.getAllByText(hostile, { exact: false }).length,
  ).toBeGreaterThanOrEqual(3);
});

test("the period switch is a 44 px target on a touch screen and keeps its state under a forced palette", () => {
  expect(rule(".seg button", "(pointer: coarse)")).toContain(
    "min-height: 44px;",
  );
  expect(withinMedia("(forced-colors: active)")).toMatch(
    /\.tl-bar,[\s\S]*forced-color-adjust: none;/,
  );
});
