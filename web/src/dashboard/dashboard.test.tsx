import {
  act,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/preact";
import { afterEach, expect, test, vi } from "vitest";

import { App } from "../app";
import { clock } from "../format";
import { authState, healthy, stubApi, type Reply } from "../test-helpers";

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
    ...overrides,
  };
}

function dashboard(
  overrides: {
    verdict?: Body;
    needs?: Body[];
    needs_more?: number;
    kpis?: Body;
    pipeline?: Body;
    model?: Body;
    sources?: Body[];
    activity?: Body[];
    interval_seconds?: number;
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
    kpis: {
      streams_watched: 1,
      streams_total: 1,
      open_issues: 0,
      events_today: 184302,
      patterns_today: 47,
      ...overrides.kpis,
    },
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
    activity: overrides.activity ?? [],
    interval_seconds: overrides.interval_seconds ?? 300,
  };
}

function open(body: Body | Reply[], extra: Parameters<typeof stubApi>[0] = {}) {
  const fetched = stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": authState({ signed_in: true }),
    "GET /api/settings/pipeline": {
      body: { values: { interval_seconds: 300 } },
    },
    "GET /api/dashboard": Array.isArray(body) ? body : { body },
    ...extra,
  });
  render(<App />);
  return fetched;
}

afterEach(() => {
  vi.useRealTimers();
});

test("asks for today from the browser's midnight", async () => {
  const fetched = open(dashboard());
  await screen.findByText("Nothing needs your attention");
  const [call] = fetched.to("GET /api/dashboard");
  const midnight = new Date();
  midnight.setHours(0, 0, 0, 0);
  expect(call?.path).toBe(
    `/api/dashboard?day_start_ms=${String(midnight.getTime())}`,
  );
});

test("an untriaged need is marked Untriaged, and a new one New", async () => {
  open(
    dashboard({
      needs: [
        need({ reason: "untriaged", title: "ERROR waiting", issue_id: 50 }),
        need({ reason: "new", title: "ERROR fresh", issue_id: 51 }),
      ],
    }),
  );
  const panel = await screen.findByRole("region", { name: "Needs attention" });
  const [waiting, fresh] = within(panel).getAllByRole("row").slice(1) as [
    HTMLElement,
    HTMLElement,
  ];
  expect(within(waiting).getByText("Untriaged")).toHaveClass("state", "new");
  expect(within(waiting).queryByText("New")).toBeNull();
  expect(within(fresh).getByText("New")).toHaveClass("state", "new");
});

test("each verdict state shows its sentence and its state", async () => {
  const cases: [Body, Body[], string, string, string][] = [
    [
      { state: "quiet" },
      [],
      "Nothing needs your attention",
      "All quiet",
      "quiet",
    ],
    [
      { state: "attention", needs: 1 },
      [need()],
      "1 issue needs your attention",
      "Attention",
      "new",
    ],
    [
      { state: "attention", needs: 3 },
      [need(), need({ issue_id: 43 }), need({ issue_id: 44 })],
      "3 issues need your attention",
      "Attention",
      "new",
    ],
    [
      {
        state: "learning",
        learning: [
          {
            source_id: 1,
            name: "nas",
            until_ms: LEARNS_UNTIL,
          },
        ],
      },
      [],
      "Learning what normal looks like",
      "Learning",
      "quiet",
    ],
    [
      { state: "reading", last_run_ms: null, next_run_ms: null },
      [],
      "Reading your sources…",
      "Reading",
      "quiet",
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
      "Not watching",
      "quiet",
    ],
  ];
  for (const [verdict, needs, sentence, word, mark] of cases) {
    open(dashboard({ verdict, needs }));
    const heading = await screen.findByRole("heading", {
      level: 2,
      name: sentence,
    });
    const region = heading.closest("section");
    expect(region).not.toBeNull();
    expect(within(region as HTMLElement).getByText(word)).toHaveClass(
      "state",
      mark,
    );
    if (verdict.state === "learning") {
      expect(within(region as HTMLElement).getByText(/nas/)).toHaveTextContent(
        `nas learns until ${clock(LEARNS_UNTIL)}`,
      );
    }
    if (verdict.state === "empty") {
      expect(
        within(region as HTMLElement).getByRole("link", { name: "Sources" }),
      ).toHaveAttribute("href", "/settings/sources");
    }
    // The verdict is read fresh each time, so no stale note.
    expect(
      screen.queryByText(/could not be refreshed|more than two intervals/),
    ).toBeNull();
    await act(() => {
      document.body.innerHTML = "";
    });
  }
});

test("the figures and the sidebar count come from the dashboard", async () => {
  open(
    dashboard({
      verdict: { state: "attention", needs: 1 },
      needs: [need()],
      kpis: { streams_watched: 20, streams_total: 24, open_issues: 3 },
    }),
  );
  await screen.findByText("1 issue needs your attention");
  const figures = screen.getByRole("list", { name: "Today in figures" });
  expect(
    within(figures).getByText("Streams watched").nextSibling,
  ).toHaveTextContent("20 of 24");
  const open_ = within(figures).getByText("Open issues")
    .nextSibling as HTMLElement;
  expect(open_).toHaveTextContent("3");
  expect(open_).toHaveClass("att");
  expect(
    within(figures).getByText("Events today").nextSibling,
  ).toHaveTextContent("184,302");
  expect(
    within(figures).getByText("Patterns today").nextSibling,
  ).toHaveTextContent("47");
  const side = screen.getByRole("complementary", { name: "Panoptes" });
  expect(within(side).getByRole("link", { name: /Issues/ })).toHaveTextContent(
    "Issues3",
  );
});

test("the figures and the pipeline say what they count", async () => {
  open(dashboard());
  const figures = await screen.findByRole("list", { name: "Today in figures" });
  expect(
    within(figures).getByText("Events today").closest("li"),
  ).toHaveTextContent("logged since midnight");
  const panel = screen.getByRole("region", { name: "Today's pipeline" });
  expect(
    within(panel).getByText("Events read").closest("li"),
  ).toHaveTextContent("read by runs since midnight, history included");
});

test("the streams are headed by their last log line, the source by its last read", async () => {
  open(dashboard());
  const panel = await screen.findByRole("region", { name: "Sources" });
  expect(
    within(panel)
      .getAllByRole("columnheader", { hidden: true })
      .map((th) => th.textContent),
  ).toEqual([
    "Source",
    "Status",
    "Events",
    "Last read",
    "Streams",
    "Last log line",
  ]);
});

test("a Home Assistant source is a card of its core, Supervisor, host and add-ons", async () => {
  open(
    dashboard({
      sources: [
        source(),
        source({
          id: 2,
          name: "Home Assistant",
          kind: "home_assistant",
          events_per_hour: 185,
          streams: [
            stream({ id: 21, name: "Home Assistant Core", key: "core" }),
            stream({ id: 22, name: "Supervisor", key: "supervisor" }),
            stream({ id: 23, name: "Home Assistant OS", key: "host" }),
            stream({
              id: 24,
              name: "Example MQTT",
              key: "addon:example_mqtt",
              state: "silent",
            }),
          ],
        }),
      ],
    }),
  );
  const panel = await screen.findByRole("region", { name: "Sources" });
  // The name already says what it is, so the kind is not said twice.
  const toggle = within(panel).getByRole("button", {
    name: "Home Assistant",
  });
  expect(toggle).toHaveAttribute("aria-expanded", "false");
  expect(within(panel).getByText("Home Assistant · 4 streams")).toBeVisible();
  fireEvent.click(toggle);
  for (const [name, id] of [
    ["Home Assistant Core", 21],
    ["Supervisor", 22],
    ["Home Assistant OS", 23],
    ["Example MQTT", 24],
  ] as const) {
    expect(within(panel).getByRole("link", { name })).toHaveAttribute(
      "href",
      `/logs?stream=${String(id)}`,
    );
  }
});

test("a Home Assistant source with another name is labelled by its kind", async () => {
  open(
    dashboard({
      sources: [
        source({ id: 2, name: "Cabin", kind: "home_assistant", streams: [] }),
      ],
    }),
  );
  const panel = await screen.findByRole("region", { name: "Sources" });
  expect(
    within(panel).getByRole("button", { name: "Home Assistant · Cabin" }),
  ).toBeInTheDocument();
});

test("a source with no streams has no streams heading", async () => {
  open(dashboard({ sources: [source({ streams: [] })] }));
  const panel = await screen.findByRole("region", { name: "Sources" });
  expect(
    within(panel).queryByRole("columnheader", {
      name: "Last log line",
      hidden: true,
    }),
  ).toBeNull();
});

test("needs rows link to their issue and say how long", async () => {
  open(
    dashboard({
      verdict: { state: "attention", needs: 24 },
      needs: [
        need({
          reason: "unreachable",
          title: "The source cannot be reached",
          issue_id: null,
          stream: null,
          since_ms: Date.now() - 14 * MIN - 5_000,
          count: 1,
          level: null,
          error: "Cannot connect to the Docker daemon.",
          muted: true,
        }),
        need({ reason: "worse", since_ms: Date.now() - 52 * MIN - 5_000 }),
        need({
          reason: "silent",
          title: "No logs for 26 hours",
          issue_id: 44,
          since_ms: Date.now() - 26 * H - 5_000,
          count: 1,
        }),
      ],
      needs_more: 21,
    }),
  );
  const panel = await screen.findByRole("region", { name: "Needs attention" });
  const rows = within(panel).getAllByRole("row").slice(1);
  expect(rows).toHaveLength(3);

  const [down, worse, silent] = rows as [HTMLElement, HTMLElement, HTMLElement];
  expect(within(down).getByText("Unreachable")).toHaveClass("state", "down");
  expect(within(down).getByText("Muted")).toHaveClass("fact");
  expect(within(down).queryByRole("link")).toBeNull();
  expect(
    within(down).getByText("The source cannot be reached"),
  ).toBeInTheDocument();
  expect(
    within(down).getByText("Cannot connect to the Docker daemon."),
  ).toBeInTheDocument();
  expect(within(down).getByText("docker · nas")).toBeInTheDocument();
  expect(within(down).getByText("14 min")).toBeInTheDocument();

  expect(within(worse).getByText("Worse")).toHaveClass("state", "worse");
  expect(within(worse).queryByText("Muted")).toBeNull();
  expect(
    within(worse).getByRole("link", { name: "ERROR one" }),
  ).toHaveAttribute("href", "/issues/42");
  expect(within(worse).getByText("Seen 5 times")).toBeInTheDocument();
  expect(within(worse).getByText("app · docker · nas")).toBeInTheDocument();
  expect(within(worse).getByText("52 min")).toBeInTheDocument();

  expect(within(silent).getByText("Silent")).toHaveClass("state", "quiet");
  expect(within(silent).getByText("26 h")).toBeInTheDocument();

  expect(
    within(panel).getByRole("link", { name: "and 21 more" }),
  ).toHaveAttribute("href", "/issues");
});

test("a source with a problem opens its streams", async () => {
  open(
    dashboard({
      verdict: { state: "attention", needs: 1 },
      needs: [need()],
      sources: [
        source({
          id: 1,
          name: "quiet-host",
          streams: [stream({ id: 1, name: "web" })],
        }),
        source({
          id: 2,
          name: "busy-host",
          state: "attention",
          open_issues: 1,
          streams: [
            stream({
              id: 2,
              name: "worker",
              state: "attention",
              open_issues: 1,
            }),
            stream({
              id: 3,
              name: "relay",
              state: "no_logs",
              no_logs:
                "logs unavailable: the none log driver cannot be read back",
            }),
          ],
        }),
      ],
    }),
  );
  const panel = await screen.findByRole("region", { name: "Sources" });
  expect(within(panel).getByText("2 sources · 3 streams")).toBeInTheDocument();
  const quiet = within(panel).getByRole("button", { name: /quiet-host/ });
  const busy = within(panel).getByRole("button", { name: /busy-host/ });
  expect(quiet).toHaveAttribute("aria-expanded", "false");
  expect(busy).toHaveAttribute("aria-expanded", "true");
  expect(within(panel).queryByRole("link", { name: "web" })).toBeNull();
  const worker = within(panel).getByRole("link", { name: "worker" });
  expect(worker).toHaveAttribute("href", "/logs?stream=2");
  expect(within(panel).getByText(/none log driver/)).toBeInTheDocument();
  expect(within(panel).getByText("No logs")).toHaveClass("state", "quiet");

  fireEvent.click(quiet);
  expect(quiet).toHaveAttribute("aria-expanded", "true");
  expect(within(panel).getByRole("link", { name: "web" })).toBeInTheDocument();
  fireEvent.click(busy);
  expect(within(panel).queryByRole("link", { name: "worker" })).toBeNull();
});

test("a Docker host read through an agent is named as docker · media-box", async () => {
  open(
    dashboard({
      sources: [
        source(),
        source({ id: 5, name: "media-box", kind: "docker_agent" }),
      ],
    }),
  );
  const panel = await screen.findByRole("region", { name: "Sources" });
  expect(within(panel).getByText("docker · media-box")).toBeInTheDocument();
  expect(within(panel).getByText("docker · nas")).toBeInTheDocument();
});

test("an unreachable source opens and says why", async () => {
  open(
    dashboard({
      verdict: { state: "attention", needs: 1 },
      sources: [
        source({
          state: "unreachable",
          error: "Cannot connect to the Docker daemon.",
        }),
      ],
    }),
  );
  const panel = await screen.findByRole("region", { name: "Sources" });
  expect(within(panel).getByRole("button", { name: /nas/ })).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  expect(within(panel).getByText("Unreachable")).toHaveClass("state", "down");
  expect(
    within(panel).getByText("Cannot connect to the Docker daemon."),
  ).toBeInTheDocument();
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
          since_ms: Date.now() - 4 * MIN - 5_000,
          count: 1,
          level: null,
          error: reason,
        }),
      ],
      sources: [
        source({
          state: "attention",
          streams: [stream({ state: "unread", error: reason })],
        }),
      ],
    }),
  );
  const needs = await screen.findByRole("region", { name: "Needs attention" });
  const [row] = within(needs).getAllByRole("row").slice(1) as [HTMLElement];
  expect(within(row).getByText("Not read")).toHaveClass("state", "new");
  expect(within(row).queryByRole("link")).toBeNull();
  expect(
    within(row).getByText("The stream could not be read"),
  ).toBeInTheDocument();
  expect(within(row).getByText(reason)).toBeInTheDocument();
  expect(within(row).getByText("app · docker · nas")).toBeInTheDocument();
  expect(within(row).getByText("4 min")).toBeInTheDocument();

  const panel = screen.getByRole("region", { name: "Sources" });
  const app = within(panel).getByRole("link", { name: "app" });
  const streamRow = app.closest("tr") as HTMLElement;
  expect(within(streamRow).getByText("Not read")).toHaveClass("state", "new");
  expect(within(streamRow).getByText(reason)).toHaveClass("sub", "problem");
});

test("pipeline bars use a log scale and show the counts as text", async () => {
  open(
    dashboard({
      pipeline: {
        events_read: 99999,
        candidates: 999,
        patterns: 9,
        known_or_ignored: 0,
        new_issues: 1,
        runs: 12,
      },
    }),
  );
  const panel = await screen.findByRole("region", { name: "Today's pipeline" });
  const stages = within(panel).getAllByRole("listitem");
  const read = stages.map((item) => [
    item.querySelector(".name")?.textContent,
    item.querySelector(".val")?.textContent,
    item.querySelector<HTMLElement>(".fill")?.style.width,
  ]);
  expect(read).toEqual([
    ["Events read", "99,999", "100%"],
    ["Warnings or errors", "999", "60%"],
    ["Distinct patterns", "9", "20%"],
    ["Known or ignored", "0", "0%"],
    // log10(2) / 5 is about 6 %, still visible.
    ["New issues", "1", "6.0206%"],
  ]);
  expect(within(panel).getByText("since midnight")).toBeInTheDocument();
  expect(within(panel).getByText(/12 runs/)).toBeInTheDocument();
});

test("recent activity shows its text and links to an issue", async () => {
  open(
    dashboard({
      activity: [
        {
          at_ms: new Date().setHours(0, 5, 0, 0),
          kind: "issue",
          text: 'app: "ERROR one" appeared',
          issue_id: 42,
        },
        {
          at_ms: Date.now() - 2 * MIN,
          kind: "change",
          text: "app image changed",
          issue_id: null,
        },
      ],
    }),
  );
  const panel = await screen.findByRole("region", { name: "Recent activity" });
  expect(
    within(panel).getByRole("link", { name: 'app: "ERROR one" appeared' }),
  ).toHaveAttribute("href", "/issues/42");
  expect(within(panel).getByText("00:05")).toBeInTheDocument();
  expect(within(panel).getByText("app image changed")).toBeInTheDocument();
});

test('need shows "Alert sent 13:13"', async () => {
  const sent = new Date().setHours(13, 13, 0, 0);
  open(
    dashboard({
      verdict: { state: "attention", needs: 2 },
      needs: [
        need({ alert_sent_ms: sent }),
        need({ issue_id: 43, title: "ERROR two" }),
      ],
    }),
  );
  const needs = await screen.findByRole("region", { name: "Needs attention" });
  const table = within(needs).getByRole("table");
  const [alerted, quiet] = within(table).getAllByRole("row").slice(1);
  const tag = within(alerted as HTMLElement).getByText("Alert sent 13:13");
  // A fact, not a state: a tag without a state's mark.
  expect(tag).toHaveClass("fact", "sent");
  expect(tag.querySelector(".mark")).toBeNull();
  expect(within(quiet as HTMLElement).queryByText(/Alert sent/)).toBeNull();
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

test("alert and digest lines in the activity link where they can", async () => {
  open(
    dashboard({
      activity: [
        {
          at_ms: Date.now() - MIN,
          kind: "alert",
          text: "Alert sent: zigbee2mqtt",
          issue_id: null,
          digest_id: null,
        },
        {
          at_ms: Date.now() - 2 * MIN,
          kind: "digest",
          text: "Daily digest sent",
          issue_id: null,
          digest_id: 7,
        },
        {
          at_ms: Date.now() - 3 * MIN,
          kind: "delivery",
          text: "A notification could not be delivered",
          issue_id: null,
          digest_id: null,
        },
      ],
    }),
  );
  const panel = await screen.findByRole("region", { name: "Recent activity" });
  expect(
    within(panel).getByText("Alert sent: zigbee2mqtt"),
  ).toBeInTheDocument();
  expect(
    within(panel).queryByRole("link", { name: "Alert sent: zigbee2mqtt" }),
  ).toBeNull();
  expect(
    within(panel).getByRole("link", { name: "Daily digest sent" }),
  ).toHaveAttribute("href", "/digests/7");
  expect(
    within(panel).getByText("A notification could not be delivered"),
  ).toBeInTheDocument();
});

test("shows the model stages and today's cost", async () => {
  open(
    dashboard({
      model: { state: "on", reason: null, sentence: null },
      pipeline: {
        new_issues: 5,
        triaged: 4,
        model_cost_usd: "0.004213",
        digest_items: 1,
        alerts: 0,
      },
    }),
  );
  const panel = await screen.findByRole("region", { name: "Today's pipeline" });
  const stages = within(panel).getAllByRole("listitem");
  const read = stages.map((item) => [
    item.querySelector(".name")?.textContent,
    item.querySelector(".val")?.textContent,
    item.classList.contains("lit"),
  ]);
  expect(read.slice(4)).toEqual([
    ["New issues", "5", false],
    ["Sent to the model", "4 $0.0042", true],
    ["Digest items", "1", false],
    ["Alerts", "0", true],
  ]);
  expect(
    within(panel).getByText(/12 runs since midnight\./),
  ).toBeInTheDocument();
  expect(within(panel).queryByRole("link")).toBeNull();
});

test("keeps the model stages once it has worked today, even if it is off now", async () => {
  open(
    dashboard({
      model: { state: "off", reason: "capped" },
      pipeline: { triaged: 2, model_cost_usd: "0.100000" },
    }),
  );
  const panel = await screen.findByRole("region", { name: "Today's pipeline" });
  expect(within(panel).getByText("Sent to the model")).toBeInTheDocument();
  expect(within(panel).getByText("$0.10")).toBeInTheDocument();
});

test("stops at new issues without the model", async () => {
  open(dashboard());
  const panel = await screen.findByRole("region", { name: "Today's pipeline" });
  expect(within(panel).getAllByRole("listitem")).toHaveLength(5);
  expect(within(panel).queryByText("Sent to the model")).toBeNull();
  expect(within(panel).queryByText(/later version/)).toBeNull();
});

test("says it runs without the model and links to the fix", async () => {
  open(
    dashboard({
      model: {
        state: "off",
        reason: "capped",
        sentence: "The monthly cap is reached, so issues are judged by rules.",
      },
    }),
  );
  const panel = await screen.findByRole("region", { name: "Today's pipeline" });
  expect(
    within(panel).getByText(/The monthly cap is reached/),
  ).toBeInTheDocument();
  expect(within(panel).getByRole("link", { name: "Spending" })).toHaveAttribute(
    "href",
    "/settings/spending",
  );
  const banner = screen.getByRole("region", {
    name: "Nothing needs your attention",
  });
  expect(
    within(banner).getByText(/The monthly cap is reached/),
  ).toBeInTheDocument();
});

test("says the provider failed", async () => {
  open(
    dashboard({
      model: {
        state: "failing",
        reason: null,
        sentence: "The provider did not answer, so issues are judged by rules.",
      },
    }),
  );
  const panel = await screen.findByRole("region", { name: "Today's pipeline" });
  expect(within(panel).getByText(/did not answer/)).toBeInTheDocument();
  expect(
    within(panel).getByRole("link", { name: "Model providers" }),
  ).toHaveAttribute("href", "/settings/model");
});

test("says nothing about the model in the banner when it is on", async () => {
  open(dashboard({ model: { state: "on", reason: null, sentence: null } }));
  const banner = await screen.findByRole("region", {
    name: "Nothing needs your attention",
  });
  expect(within(banner).queryByRole("link")).toBeNull();
});

test("leaves the model out of the banner when nothing is watched", async () => {
  open(
    dashboard({
      verdict: { state: "empty", streams: 0, sources: 0 },
      model: { state: "off", reason: "no_provider", sentence: "Rules only." },
    }),
  );
  const banner = await screen.findByRole("region", {
    name: "Not watching anything yet",
  });
  expect(within(banner).queryByText(/Rules only/)).toBeNull();
});

test("labels an urgent need", async () => {
  open(
    dashboard({
      verdict: { state: "attention", needs: 1 },
      needs: [need({ reason: "urgent" })],
    }),
  );
  const row = (await screen.findByRole("link", { name: "ERROR one" })).closest(
    "tr",
  ) as HTMLElement;
  expect(within(row).getByText("Urgent")).toHaveClass("state", "new");
  expect(within(row).getByText("The model judged this urgent.")).toHaveClass(
    "sub",
  );
});

test("hostile text from the API renders as text and wraps", async () => {
  const hostile = "<script>alert(1)</script>";
  open(
    dashboard({
      verdict: { state: "attention", needs: 1 },
      needs: [need({ title: hostile, stream: { id: 11, name: hostile } })],
      sources: [
        source({
          name: hostile,
          state: "attention",
          streams: [stream({ name: hostile, state: "attention" })],
        }),
      ],
      activity: [
        { at_ms: Date.now(), kind: "change", text: hostile, issue_id: null },
      ],
    }),
  );
  await screen.findByText("1 issue needs your attention");
  expect(document.querySelector("script")).toBeNull();
  expect(
    screen.getAllByText(hostile, { exact: false }).length,
  ).toBeGreaterThanOrEqual(4);
});

test("refreshes every interval and on focus, and says when it is stale", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const fetched = open([
    { body: dashboard({ interval_seconds: 60 }) },
    { body: dashboard({ interval_seconds: 60, kpis: { events_today: 7 } }) },
    { body: dashboard({ interval_seconds: 60, kpis: { events_today: 8 } }) },
    { status: 502 },
  ]);
  await screen.findByText("Nothing needs your attention");
  expect(fetched.to("GET /api/dashboard")).toHaveLength(1);

  // Preact installs the timer up to 100 ms after the render, so a whole interval
  // is not always enough.
  await act(async () => {
    await vi.advanceTimersByTimeAsync(61_000);
  });
  expect(fetched.to("GET /api/dashboard")).toHaveLength(2);
  expect(await screen.findByText("7")).toBeInTheDocument();

  await act(() => {
    fireEvent.focus(window);
  });
  expect(fetched.to("GET /api/dashboard")).toHaveLength(3);
  expect(await screen.findByText("8")).toBeInTheDocument();

  // The hub stops answering: the verdict stays, but says how old it is.
  await act(async () => {
    await vi.advanceTimersByTimeAsync(3 * 60_000);
  });
  expect(screen.getByText("Nothing needs your attention")).toBeInTheDocument();
  expect(screen.getByText(/could not be refreshed/)).toBeInTheDocument();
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

test("times on the page move on between reads", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  open(dashboard());
  const panel = await screen.findByRole("region", { name: "Sources" });
  expect(within(panel).getByText("2 min ago")).toBeInTheDocument();
  await act(async () => {
    await vi.advanceTimersByTimeAsync(61_000);
  });
  expect(within(panel).getByText("3 min ago")).toBeInTheDocument();
});

test("writes today's cost as unknown when a call had no known cost", async () => {
  open(
    dashboard({
      model: { state: "on", reason: null, sentence: null },
      pipeline: { triaged: 4, model_cost_known: false },
    }),
  );
  const panel = await screen.findByRole("region", { name: "Today's pipeline" });
  expect(within(panel).getByText("cost unknown")).toBeInTheDocument();
  expect(within(panel).queryByText("$0.00")).toBeNull();
});

test("stops at new issues when only rules and templates worked today", async () => {
  open(dashboard({ pipeline: { triaged: 0, digest_items: 2, alerts: 1 } }));
  const panel = await screen.findByRole("region", { name: "Today's pipeline" });
  expect(within(panel).getAllByRole("listitem")).toHaveLength(5);
  expect(within(panel).queryByText("Sent to the model")).toBeNull();
});
