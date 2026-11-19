import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/preact";
import { afterEach, expect, test, vi } from "vitest";

import { App } from "../app";
import {
  deletedClassesIn,
  fill,
  selectsOutOfSystem,
  press,
  signedInRoutes,
  streamsDashboard,
  stubApi,
  type Call,
  type Reply,
} from "../test-helpers";

const MIN = 60_000;
const MS = 1_000_000n;

type Body = Record<string, unknown>;

function ns(ms: number): string {
  return String(BigInt(ms) * MS);
}

function event(ms: number, overrides: Body = {}): Body {
  return {
    ts_ns: ns(ms),
    stderr: false,
    level: 20,
    text: `line at ${String(ms)}`,
    ...overrides,
  };
}

function logs(events: Body[], overrides: Body = {}): Reply {
  const last = events.at(-1);
  return {
    body: {
      events,
      truncated: false,
      until_ns: last === undefined ? ns(Date.now()) : last.ts_ns,
      ...overrides,
    },
  };
}

function query(call: Call): Record<string, string> {
  return Object.fromEntries(
    new URL(call.path, "http://hub").searchParams.entries(),
  );
}

// Each read has a query of its own, so the replies are given in turn
// whatever the query, the last one repeating.
function inTurn(replies: Reply[]): () => Reply {
  let turn = 0;
  return () => {
    const reply = replies[Math.min(turn, replies.length - 1)] ?? {};
    turn += 1;
    return reply;
  };
}

function open(path: string, read: Reply | Reply[]) {
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/dashboard": streamsDashboard(),
      "GET /api/streams/11/logs": Array.isArray(read) ? inTurn(read) : read,
      "GET /api/streams/12/logs": logs([]),
    }),
  );
  window.history.replaceState(null, "", path);
  render(<App />);
  return fetched;
}

function setHidden(hidden: boolean) {
  Object.defineProperty(document, "hidden", {
    configurable: true,
    get: () => hidden,
  });
  document.dispatchEvent(new Event("visibilitychange"));
}

afterEach(() => {
  vi.useRealTimers();
  setHidden(false);
});

test("logs show events as text, in order, with stderr and level in words", async () => {
  const now = Date.now();
  const hostile = '<script>alert("x")</script><img src=x onerror=alert(1)>';
  const fetched = open(
    "/logs?stream=11",
    logs(
      [
        event(now - 2 * MIN, { text: "token [redacted] sent" }),
        event(now - MIN, { stderr: true, level: 40, text: hostile }),
        event(now - 30_000, { level: null, text: "a\n  b" }),
      ],
      { truncated: true },
    ),
  );
  const list = await screen.findByRole("list", { name: "Events" });
  expect(
    screen.getByText("Read from the source just now. Nothing here is stored."),
  ).toBeInTheDocument();
  expect(screen.getByRole("heading", { level: 1, name: "Logs" })).toBeVisible();
  expect(screen.getByLabelText("Stream")).toHaveValue("11");
  const call = fetched.to("GET /api/streams/11/logs")[0] as Call;
  const q = query(call);
  expect(q.limit).toBe("500");
  expect(Number(q.from_ms)).toBeGreaterThanOrEqual(now - 15 * MIN - 1_000);
  expect(Number(q.from_ms)).toBeLessThanOrEqual(Date.now() - 15 * MIN);
  expect(q.to_ms).toBeUndefined();

  // Log text is text: nothing in it becomes an element.
  expect(document.querySelector("script")).toBeNull();
  expect(document.querySelector("main img")).toBeNull();
  const items = within(list).getAllByRole("listitem");
  expect(items).toHaveLength(3);
  expect(items[1]).toHaveTextContent(hostile);
  expect(within(items[1] as HTMLElement).getByText("stderr")).toBeVisible();
  expect(within(items[1] as HTMLElement).getByText("Error")).toBeVisible();
  expect(within(items[0] as HTMLElement).getByText("[redacted]")).toHaveClass(
    "redacted",
  );
  expect(
    screen.getByText(/Some lines are not shown/, { exact: false }),
  ).toBeInTheDocument();
});

test("logs from a surrounding-logs link open on that window", async () => {
  const sample = new Date(2026, 10, 11, 14, 2, 17).getTime();
  const from = sample - 5 * MIN;
  const to = sample + 5 * MIN;
  const fetched = open(
    `/logs?stream=11&from=${String(from)}&to=${String(to)}`,
    logs([event(sample, { text: "the sample line" })]),
  );
  expect(await screen.findByText("the sample line")).toBeInTheDocument();
  expect(query(fetched.to("GET /api/streams/11/logs")[0] as Call)).toEqual({
    from_ms: String(from),
    to_ms: String(to),
    limit: "500",
  });
  expect(screen.getByLabelText("Range")).toHaveValue("custom");
  expect(screen.getByLabelText("From")).toHaveValue("2026-11-11T13:57:17");
  expect(screen.getByLabelText("To")).toHaveValue("2026-11-11T14:07:17");
  // A window in the past cannot be followed live.
  expect(screen.getByRole("button", { name: "Live" })).toHaveAttribute(
    "aria-disabled",
    "true",
  );
});

test("choices go into the address and a filter is sent as q", async () => {
  const fetched = open("/logs?stream=11", logs([event(Date.now())]));
  await screen.findByRole("list", { name: "Events" });
  fireEvent.change(screen.getByLabelText("Range"), {
    target: { value: "1h" },
  });
  expect(window.location.search).toBe("?stream=11&range=1h");
  fill("Filter", "timeout");
  press("Show");
  expect(window.location.search).toBe("?stream=11&range=1h&q=timeout");
  await waitFor(() => {
    expect(fetched.to("GET /api/streams/11/logs")).toHaveLength(3);
  });
  const q = query(fetched.to("GET /api/streams/11/logs")[2] as Call);
  expect(q.q).toBe("timeout");
  expect(Number(q.from_ms)).toBeLessThanOrEqual(Date.now() - 60 * MIN);

  fireEvent.change(screen.getByLabelText("Stream"), {
    target: { value: "12" },
  });
  expect(
    await screen.findByText("No events in this range match the filter."),
  ).toBeInTheDocument();
  expect(fetched.to("GET /api/streams/12/logs")).toHaveLength(1);
});

test("an empty range in the past says the logs may be gone", async () => {
  const to = Date.now() - 30 * 24 * 60 * MIN;
  open(
    `/logs?stream=11&from=${String(to - 10 * MIN)}&to=${String(to)}`,
    logs([]),
  );
  expect(
    await screen.findByText(
      "No events in this range. The source may no longer keep logs this old.",
    ),
  ).toBeInTheDocument();
});

test("with no stream chosen the page asks for one", async () => {
  const fetched = open("/logs", logs([]));
  expect(
    await screen.findByText("Choose a stream to read its logs."),
  ).toBeInTheDocument();
  await screen.findByRole("option", { name: "app" });
  expect(fetched.to("GET /api/streams/11/logs")).toHaveLength(0);
  expect(
    screen.getByText("Choose a stream to read its logs.").closest(".panel"),
  ).toHaveClass("headless");
  expect(screen.getByText("Choose a stream to read its logs.")).toHaveClass(
    "empty",
  );
  expect(deletedClassesIn()).toEqual([]);
});

test("the choices are one row of controls and stderr and the level are facts", async () => {
  const now = Date.now();
  open(
    "/logs?stream=11",
    logs([event(now - MIN, { stderr: true, level: 40, text: "failed" })]),
  );
  const list = await screen.findByRole("list", { name: "Events" });
  const form = screen.getByRole("form", { name: "Choose the logs" });
  expect(form).toHaveClass("log-tools");
  // Every control of the toolbar is inside it, and the selects are the system's.
  for (const name of ["Stream", "Range", "Filter"]) {
    expect(form).toContainElement(screen.getByLabelText(name));
  }
  expect(form).toContainElement(screen.getByRole("button", { name: "Live" }));
  expect(screen.getByLabelText("Stream")).toHaveClass("select");
  expect(screen.getByLabelText("Range")).toHaveClass("select");
  expect(selectsOutOfSystem()).toEqual([]);
  expect(within(form).getByRole("button", { name: "Show" })).toHaveClass(
    "primary",
  );
  expect(within(list).getByText("stderr")).toHaveClass("fact");
  expect(within(list).getByText("Error")).toHaveClass("fact");
  expect(deletedClassesIn()).toEqual([]);
});

test("the hub's refusal is shown as it gave it", async () => {
  open("/logs?stream=11", {
    status: 503,
    body: { detail: "Panoptes is not reading this stream's source now." },
  });
  expect(
    await screen.findByText(
      "Panoptes is not reading this stream's source now.",
    ),
  ).toBeInTheDocument();
});

test("logs live tail asks with after_ns and stops when hidden", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const start = Date.now() - MIN;
  const fetched = open("/logs?stream=11", [
    logs([event(start, { text: "first" })]),
    logs([event(start + 1, { text: "second" })]),
    logs([], { until_ns: ns(start + 2) }),
  ]);
  await screen.findByText("first");
  const live = screen.getByRole("button", { name: "Live" });
  expect(live).toHaveAttribute("aria-pressed", "false");
  fireEvent.click(live);
  expect(live).toHaveAttribute("aria-pressed", "true");
  expect(window.location.search).toBe("?stream=11&live=1");
  expect(screen.getByText("Reading every 3 s · oldest first")).toBeVisible();

  await act(async () => {
    await vi.advanceTimersByTimeAsync(3_000);
  });
  const reads = () => fetched.to("GET /api/streams/11/logs");
  expect(reads()).toHaveLength(2);
  expect(query(reads()[1] as Call)).toEqual({
    after_ns: ns(start),
    limit: "500",
  });
  expect(await screen.findByText("second")).toBeInTheDocument();
  // Appended after what was there.
  const items = within(screen.getByRole("list", { name: "Events" }))
    .getAllByRole("listitem")
    .map((li) => li.textContent);
  expect(items[0]).toContain("first");
  expect(items[1]).toContain("second");

  await act(async () => {
    await vi.advanceTimersByTimeAsync(3_000);
  });
  expect(reads()).toHaveLength(3);
  expect(query(reads()[2] as Call).after_ns).toBe(ns(start + 1));

  await act(() => {
    setHidden(true);
  });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(12_000);
  });
  expect(reads()).toHaveLength(3);
  expect(screen.getByText("Paused while this page is hidden.")).toBeVisible();

  await act(() => {
    setHidden(false);
  });
  await act(async () => {
    await vi.advanceTimersByTimeAsync(3_000);
  });
  expect(reads()).toHaveLength(4);
  expect(query(reads()[3] as Call).after_ns).toBe(ns(start + 2));

  fireEvent.click(live);
  await act(async () => {
    await vi.advanceTimersByTimeAsync(9_000);
  });
  expect(reads()).toHaveLength(4);
});

test("a live read in flight is never doubled, and its error is shown", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const start = Date.now() - MIN;
  const fetched = open("/logs?stream=11&live=1", [
    logs([event(start, { text: "first" })]),
    { hang: true },
  ]);
  await screen.findByText("first");
  await act(async () => {
    await vi.advanceTimersByTimeAsync(9_000);
  });
  expect(fetched.to("GET /api/streams/11/logs")).toHaveLength(2);
});

test("a live error is shown as given and the tail carries on", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const start = Date.now() - MIN;
  const fetched = open("/logs?stream=11&live=1", [
    logs([event(start, { text: "first" })]),
    {
      status: 503,
      body: { detail: "Too many log reads at once. Try again in a moment." },
    },
    logs([event(start + 1, { text: "second" })]),
  ]);
  await screen.findByText("first");
  await act(async () => {
    await vi.advanceTimersByTimeAsync(3_000);
  });
  expect(
    await screen.findByText(
      "Too many log reads at once. Try again in a moment.",
    ),
  ).toBeInTheDocument();
  await act(async () => {
    await vi.advanceTimersByTimeAsync(3_000);
  });
  expect(await screen.findByText("second")).toBeInTheDocument();
  expect(
    screen.queryByText("Too many log reads at once. Try again in a moment."),
  ).toBeNull();
  expect(fetched.to("GET /api/streams/11/logs")).toHaveLength(3);
});

test("the panel head says how many events there are and that the oldest is first", async () => {
  const now = Date.now();
  open(
    "/logs?stream=11",
    logs(Array.from({ length: 7 }, (_, i) => event(now - (8 - i) * MIN))),
  );
  expect(await screen.findByText("7 events · oldest first")).toBeVisible();
});

test("a single event is counted in the singular", async () => {
  open("/logs?stream=11", logs([event(Date.now() - MIN)]));
  expect(await screen.findByText("1 event · oldest first")).toBeVisible();
});

test("the live list keeps the newest 2,000 events and says so", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const start = Date.now() - 10 * MIN;
  const many = Array.from({ length: 1_998 }, (_, i) => event(start + i));
  open("/logs?stream=11&live=1", [
    logs(many),
    logs([
      event(start + 5_000, { text: "new one" }),
      event(start + 5_001, { text: "new two" }),
      event(start + 5_002, { text: "new three" }),
    ]),
  ]);
  await screen.findByText(`line at ${String(start)}`);
  await act(async () => {
    await vi.advanceTimersByTimeAsync(3_000);
  });
  await screen.findByText("new three");
  const list = screen.getByRole("list", { name: "Events" });
  expect(within(list).getAllByRole("listitem")).toHaveLength(2_000);
  expect(screen.queryByText(`line at ${String(start)}`)).toBeNull();
  expect(
    screen.getByText(
      "Only the newest 2,000 events are shown. Older ones were dropped from this page.",
    ),
  ).toBeInTheDocument();
});

test("Show reads again with unchanged choices, from now", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const fetched = open("/logs?stream=11", [
    logs([event(Date.now(), { text: "first" })]),
    logs([event(Date.now(), { text: "again" })]),
  ]);
  await screen.findByText("first");
  const before = Number(
    query(fetched.to("GET /api/streams/11/logs")[0] as Call).from_ms,
  );
  await act(async () => {
    await vi.advanceTimersByTimeAsync(60_000);
  });
  press("Show");
  expect(await screen.findByText("again")).toBeInTheDocument();
  const reads = fetched.to("GET /api/streams/11/logs");
  expect(reads).toHaveLength(2);
  expect(Number(query(reads[1] as Call).from_ms)).toBeGreaterThanOrEqual(
    before + 60_000,
  );
  expect(window.location.search).toBe("?stream=11");
});

test("a live read that skipped lines says so in its own words", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const start = Date.now() - MIN;
  open("/logs?stream=11&live=1", [
    logs([event(start, { text: "first" })]),
    logs([event(start + 1, { text: "second" })], { truncated: true }),
  ]);
  await screen.findByText("first");
  await act(async () => {
    await vi.advanceTimersByTimeAsync(3_000);
  });
  expect(
    await screen.findByText(
      "Lines came faster than Panoptes reads them; some were skipped.",
    ),
  ).toBeInTheDocument();
  expect(screen.queryByText(/Choose a shorter range/)).toBeNull();
});

function homeAssistantSources() {
  const home = {
    id: 2,
    name: "Home Assistant",
    kind: "home_assistant",
    enabled: true,
    state: "healthy",
    error: null,
    events_per_hour: 0,
    last_read_ms: null,
    open_issues: 0,
    learning_until_ms: 0,
    streams: [
      {
        id: 21,
        name: "Home Assistant Core",
        key: "core",
        state: "reading",
        events_per_hour: 0,
        last_event_ms: null,
        open_issues: 0,
        no_logs: null,
      },
    ],
  };
  const sources = (streamsDashboard().body as { sources: unknown[] }).sources;
  return [...sources, home];
}

test("Live is off for a Home Assistant stream, even from the address", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/dashboard": { body: { sources: homeAssistantSources() } },
      "GET /api/streams/21/logs": logs([event(Date.now() - MIN)]),
    }),
  );
  window.history.replaceState(null, "", "/logs?stream=21&live=1");
  render(<App />);
  await screen.findByRole("list", { name: "Events" });
  const live = screen.getByRole("button", { name: "Live" });
  await waitFor(() => {
    expect(live).toHaveAttribute("aria-disabled", "true");
  });
  expect(live).toHaveAttribute("aria-pressed", "false");
  expect(live).toHaveAccessibleDescription(
    expect.stringContaining("Refresh to see newer entries."),
  );
  expect(screen.queryByText(/Reading every 3 s/)).toBeNull();
  fireEvent.click(live);
  await act(async () => {
    await vi.advanceTimersByTimeAsync(10_000);
  });
  const reads = fetched.to("GET /api/streams/21/logs");
  expect(reads.every((call) => query(call).after_ns === undefined)).toBe(true);
});

test("says that Home Assistant's view shows its latest entries", async () => {
  stubApi(
    signedInRoutes({
      "GET /api/dashboard": { body: { sources: homeAssistantSources() } },
      "GET /api/streams/11/logs": logs([]),
      "GET /api/streams/21/logs": logs([]),
    }),
  );
  window.history.replaceState(null, "", "/logs?stream=21");
  render(<App />);
  const picker = await screen.findByLabelText("Stream");
  const note = await screen.findByText(/latest 500 entries/);
  expect(note).toHaveTextContent(
    "Home Assistant's logs show their latest 500 entries, and a line without a time of its own takes the time of the line before it, so Live cannot follow them. Refresh to see newer entries.",
  );
  expect(picker).toHaveAccessibleDescription(note.textContent);
  expect(
    within(picker).getByRole("group", { name: "Home Assistant" }),
  ).toBeInTheDocument();
  // A Docker stream needs no such note.
  fireEvent.change(picker, { target: { value: "11" } });
  await waitFor(() => {
    expect(screen.queryByText(/latest 500 entries/)).toBeNull();
  });
});
