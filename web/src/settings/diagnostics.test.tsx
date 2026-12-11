import { fireEvent, render, screen, within } from "@testing-library/preact";
import { expect, test } from "vitest";

import { App } from "../app";
import { keep } from "../kept";
import { clock } from "../format";
import { signedInRoutes, stubApi } from "../test-helpers";

const PRESETS = [{ id: "anthropic", name: "Anthropic" }];

function model(overrides: Record<string, unknown> = {}) {
  return {
    state: "on",
    reason: null,
    sentence: null,
    preset: "anthropic",
    model: "small-model",
    priced: true,
    last_error: null,
    ...overrides,
  };
}

function run(overrides: Record<string, unknown> = {}) {
  return {
    id: 1,
    started_ms: Date.UTC(2026, 10, 12, 9, 0, 0),
    finished_ms: Date.UTC(2026, 10, 12, 9, 0, 42),
    events_read: 1234,
    candidates: 9,
    new_issues: 2,
    triaged: 2,
    cost_usd: "0.004213",
    cost_known: true,
    digest_items: 3,
    alerts: 1,
    errors: [],
    ...overrides,
  };
}

function delivery(overrides: Record<string, unknown> = {}) {
  return {
    id: 1,
    created_ms: Date.UTC(2026, 10, 12, 9, 0, 0),
    kind: "alert",
    title: "web is down",
    channel: "Phone",
    status: "sent",
    attempts: 1,
    sent_ms: Date.UTC(2026, 10, 12, 9, 0, 5),
    error: null,
    ...overrides,
  };
}

async function openDiagnostics(body: {
  model?: unknown;
  runs?: unknown[];
  deliveries?: { failed_24h: number; latest: unknown[] };
  heartbeat?: unknown;
}) {
  stubApi(
    signedInRoutes({
      "GET /api/diagnostics": {
        body: {
          model: model(),
          runs: [run()],
          deliveries: { failed_24h: 0, latest: [] },
          heartbeat: {
            configured: false,
            last_ms: null,
            ok: null,
            failing_since_ms: null,
          },
          ...body,
        },
      },
      "GET /api/settings/presets": { body: { presets: PRESETS } },
      "GET /api/diagnostics/noise": { body: { days: 30, sources: [] } },
    }),
  );
  window.history.replaceState(null, "", "/settings/diagnostics");
  render(<App />);
  await screen.findByRole("heading", { level: 1, name: "Diagnostics" });
  await screen.findByRole("region", { name: "Recent runs" });
}

function panel(name: string) {
  return within(screen.getByRole("region", { name }));
}

test("lists recent runs with their counts", async () => {
  await openDiagnostics({});
  const table = panel("Recent runs").getByRole("table");
  const headers = within(table)
    .getAllByRole("columnheader")
    .map((h) => h.textContent);
  expect(headers).toEqual([
    "Started",
    "Took",
    "Lines read",
    "New issues",
    "Triaged",
    "Cost",
    "Digest items",
    "Alerts",
  ]);
  const cells = within(table)
    .getAllByRole("cell")
    .map((c) => c.textContent);
  expect(cells.slice(1)).toEqual([
    "42 s",
    "1,234",
    "2",
    "2",
    "$0.0042",
    "3",
    "1",
  ]);
});

test("draws how long each run took and how much it read beside the figures", async () => {
  await openDiagnostics({
    runs: [
      run({ id: 3, finished_ms: null }),
      run({ id: 2, events_read: 617 }),
      run({
        id: 1,
        finished_ms: Date.UTC(2026, 10, 12, 9, 0, 21),
        events_read: 0,
      }),
    ],
  });
  const table = panel("Recent runs").getByRole("table");
  const rows = within(table).getAllByRole("row").slice(1);
  const widths = rows.map((row) =>
    [...row.querySelectorAll<HTMLElement>(".set-bar i")].map(
      (bar) => bar.style.width,
    ),
  );
  // A run still going has no duration to draw; the rest are drawn against
  // the longest run and the most lines read.
  expect(widths).toEqual([["100%"], ["100%", "50%"], ["50%", "0%"]]);
  for (const bar of table.querySelectorAll(".set-bar")) {
    expect(bar).toHaveAttribute("aria-hidden", "true");
  }
});

test("diagnostics that cannot be read are asked for again", async () => {
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/diagnostics": [
        { status: 503, body: { detail: "The hub is busy." } },
        {
          body: {
            model: model(),
            runs: [],
            deliveries: { failed_24h: 0, latest: [] },
            heartbeat: {
              configured: false,
              last_ms: null,
              ok: null,
              failing_since_ms: null,
            },
          },
        },
      ],
      "GET /api/settings/presets": { body: { presets: PRESETS } },
      "GET /api/diagnostics/noise": { body: { days: 30, sources: [] } },
    }),
  );
  window.history.replaceState(null, "", "/settings/diagnostics");
  render(<App />);
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The hub is busy.",
  );
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await screen.findByText("No run has finished yet.");
  expect(fetched.to("GET /api/diagnostics")).toHaveLength(2);
});

test("renders run errors as text", async () => {
  await openDiagnostics({
    runs: [
      run({ errors: ["<b>web</b> could not be read", "Second sentence."] }),
    ],
  });
  const table = panel("Recent runs").getByRole("table");
  expect(
    within(table).getByText("<b>web</b> could not be read"),
  ).toBeInTheDocument();
  expect(within(table).getByText("Second sentence.")).toBeInTheDocument();
  expect(table.querySelector("b")).toBeNull();
});

test("says whether an unfinished run is running or did not finish", async () => {
  await openDiagnostics({
    runs: [
      run({ id: 3, finished_ms: null }),
      run({ id: 2, finished_ms: null }),
      run({ id: 1 }),
    ],
  });
  expect(screen.getAllByText("Running")).toHaveLength(1);
  expect(screen.getAllByText("Did not finish")).toHaveLength(1);
});

test("says when no run has finished", async () => {
  await openDiagnostics({ runs: [] });
  expect(screen.getByText("No run has finished yet.")).toBeInTheDocument();
  expect(panel("Recent runs").queryByRole("table")).toBeNull();
});

test("says the model is in use", async () => {
  await openDiagnostics({});
  expect(
    panel("Provider").getByText(
      "The model is in use: small-model through Anthropic.",
    ),
  ).toBeInTheDocument();
  expect(
    panel("Provider").getByText(
      "No provider error since the last run that reached the provider.",
    ),
  ).toBeInTheDocument();
});

test("shows why the model is not used", async () => {
  await openDiagnostics({
    model: model({
      state: "off",
      reason: "no_key",
      sentence:
        "The provider's key is not set, so Panoptes runs without the model.",
    }),
  });
  expect(
    panel("Provider").getByText(/The provider's key is not set/),
  ).toBeInTheDocument();
  expect(
    panel("Provider").getByRole("link", { name: "Model providers" }),
  ).toHaveAttribute("href", "/settings/model");
  expect(panel("Provider").queryByText(/The model is in use/)).toBeNull();
});

test("shows the provider's last error", async () => {
  await openDiagnostics({
    model: model({
      state: "failing",
      sentence:
        "The provider could not be reached. The last run went on without the model.",
      last_error: {
        kind: "unreachable",
        sentence: "The provider could not be reached.",
        at_ms: Date.UTC(2026, 10, 12, 9, 0, 0),
      },
    }),
  });
  expect(
    panel("Provider").getByText(
      /^Last provider error: The provider could not be reached\. \d/,
    ),
  ).toBeInTheDocument();
  expect(
    panel("Provider").queryByText(/No provider error since/),
  ).not.toBeInTheDocument();
});

test("writes an unknown cost as words, not a figure", async () => {
  await openDiagnostics({
    runs: [run({ cost_usd: "0.000000", cost_known: false })],
  });
  const table = panel("Recent runs").getByRole("table");
  expect(within(table).getByText("cost unknown")).toBeInTheDocument();
  expect(within(table).queryByText("$0.00")).toBeNull();
});

test("diagnostics shows failed deliveries and links to notifications", async () => {
  await openDiagnostics({
    deliveries: {
      failed_24h: 2,
      latest: [
        delivery({
          id: 2,
          title: "<b>web</b> is down",
          status: "failed",
          attempts: 6,
          sent_ms: null,
          error: "The channel did not answer in time.",
        }),
        delivery({ id: 1 }),
      ],
    },
  });
  const notifications = panel("Notifications");
  expect(
    notifications.getByText("2 deliveries failed in the last 24 hours."),
  ).toBeInTheDocument();
  expect(
    notifications.getByRole("link", { name: "Notifications" }),
  ).toHaveAttribute("href", "/settings/notifications");
  const table = notifications.getByRole("table");
  expect(within(table).getByText("Failed")).toHaveClass("state", "s-needs");
  expect(within(table).getByText("Sent")).toHaveClass("state", "s-ok");
  expect(
    within(table).getByText("The channel did not answer in time."),
  ).toBeInTheDocument();
  // Text from the hub is text, never markup.
  expect(within(table).getByText("<b>web</b> is down")).toBeInTheDocument();
  expect(table.querySelector("b")).toBeNull();
});

test("says when no delivery has failed and when nothing was sent", async () => {
  await openDiagnostics({});
  const notifications = panel("Notifications");
  expect(
    notifications.getByText("No delivery has failed in the last 24 hours."),
  ).toBeInTheDocument();
  expect(
    notifications.getByText("Nothing has been sent yet."),
  ).toBeInTheDocument();
  expect(notifications.queryByRole("table")).toBeNull();
});

test("one failed delivery is said in the singular", async () => {
  await openDiagnostics({
    deliveries: { failed_24h: 1, latest: [delivery({ status: "failed" })] },
  });
  expect(
    panel("Notifications").getByText("1 delivery failed in the last 24 hours."),
  ).toBeInTheDocument();
});

test("the heartbeat panel says when no address is set", async () => {
  await openDiagnostics({});
  const heartbeat = panel("Heartbeat");
  expect(heartbeat.getByText("Not set")).toBeInTheDocument();
  expect(heartbeat.getByRole("link", { name: "Heartbeat" })).toHaveAttribute(
    "href",
    "/settings/heartbeat",
  );
});

test("the heartbeat panel shows the last ping", async () => {
  const last = Date.UTC(2026, 10, 12, 9, 5, 0);
  await openDiagnostics({
    heartbeat: {
      configured: true,
      last_ms: last,
      ok: true,
      failing_since_ms: null,
    },
  });
  const heartbeat = panel("Heartbeat");
  expect(heartbeat.getByText(/Last ping/)).toBeInTheDocument();
  expect(heartbeat.getByText(clock(last))).toBeInTheDocument();
  expect(heartbeat.getByText("Answered")).toBeInTheDocument();
});

test("the heartbeat panel shows a failing heartbeat and when it began", async () => {
  const last = Date.UTC(2026, 10, 12, 9, 5, 0);
  const since = Date.UTC(2026, 10, 12, 8, 50, 0);
  await openDiagnostics({
    heartbeat: {
      configured: true,
      last_ms: last,
      ok: false,
      failing_since_ms: since,
    },
  });
  const heartbeat = panel("Heartbeat");
  expect(heartbeat.getByText("Failed")).toBeInTheDocument();
  expect(
    heartbeat.getByText(new RegExp(`since ${clock(since)}`)),
  ).toBeInTheDocument();
});

test("the heartbeat panel says when no ping has been sent", async () => {
  await openDiagnostics({
    heartbeat: {
      configured: true,
      last_ms: null,
      ok: null,
      failing_since_ms: null,
    },
  });
  expect(
    panel("Heartbeat").getByText("No ping has been sent yet."),
  ).toBeInTheDocument();
});

test("the noise panel follows the runs and shows what each source raised", async () => {
  stubApi(
    signedInRoutes({
      "GET /api/diagnostics": {
        body: {
          model: model(),
          runs: [run()],
          deliveries: { failed_24h: 0, latest: [] },
          heartbeat: {
            configured: false,
            last_ms: null,
            ok: null,
            failing_since_ms: null,
          },
        },
      },
      "GET /api/settings/presets": { body: { presets: PRESETS } },
      "GET /api/diagnostics/noise": {
        body: {
          days: 30,
          sources: [
            {
              source_id: 1,
              name: "nas",
              kind: "docker_local",
              raised: 7,
              alerted: 2,
              muted: 1,
              ignored: 0,
              pinned_down: 1,
              resolved_untouched: 3,
            },
          ],
        },
      },
    }),
  );
  window.history.replaceState(null, "", "/settings/diagnostics");
  render(<App />);
  const noise = await screen.findByRole("region", { name: "Noise" });
  // A table's own scrolling region has no heading and is passed over.
  const titles = screen
    .getAllByRole("region")
    .map((r) => r.querySelector("h2")?.textContent)
    .filter((title) => title !== undefined);
  expect(titles.indexOf("Noise")).toBe(titles.indexOf("Recent runs") + 1);
  const cells = await within(noise).findAllByRole("cell");
  expect(cells.map((c) => c.textContent)).toEqual([
    "docker · nas",
    "7",
    "2",
    "1",
    "0",
    "1",
    "3",
  ]);
});

test("draws the diagnostics this session last read while it reads again", async () => {
  keep("/api/diagnostics", {
    model: model(),
    runs: [run()],
    deliveries: { failed_24h: 0, latest: [] },
    heartbeat: {
      configured: false,
      last_ms: null,
      ok: null,
      failing_since_ms: null,
    },
  });
  stubApi(
    signedInRoutes({
      "GET /api/diagnostics": { hang: true },
      "GET /api/settings/presets": { hang: true },
      "GET /api/diagnostics/noise": { body: { days: 30, sources: [] } },
    }),
  );
  window.history.replaceState(null, "", "/settings/diagnostics");
  render(<App />);
  expect(
    await screen.findByRole("region", { name: "Recent runs" }),
  ).toBeInTheDocument();
});
