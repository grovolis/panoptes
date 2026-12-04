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
import {
  deletedClassesIn,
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
      matched: events.length,
      cut: false,
      ...overrides,
    },
  };
}

const H = 3_600_000;

// The 24 clock hours to now, with what each held, oldest first.
function hours(events: (k: number) => number = (k) => 100 * (k + 1)): Reply {
  const current = Date.now() - (Date.now() % H);
  return {
    body: {
      hours: Array.from({ length: 24 }, (_, k) => ({
        hour_ms: current - (23 - k) * H,
        events: events(k),
        read: true,
      })),
    },
  };
}

function lines(): HTMLElement[] {
  return within(
    screen.getByRole("list", { name: "Lines, newest first" }),
  ).getAllByRole("listitem");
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
      "GET /api/streams/11/hours": hours(),
      "GET /api/streams/12/hours": hours(),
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

test("lines are text, newest first, with their time and level in words", async () => {
  const now = Date.now();
  const hostile = '<script>alert("x")</script><img src=x onerror=alert(1)>';
  const fetched = open(
    "/logs?stream=11",
    logs([
      event(now - 2 * MIN, { text: "token [redacted] sent" }),
      event(now - MIN, { stderr: true, level: 40, text: hostile }),
      event(now - 30_000, { level: null, text: "a\n  b" }),
    ]),
  );
  await screen.findByRole("list", { name: "Lines, newest first" });
  expect(
    screen.getByRole("heading", { level: 1, name: "app on nas" }),
  ).toBeVisible();
  expect(screen.getByLabelText("Stream")).toHaveValue("11");
  expect(document.title).toBe("Logs of app on nas · Panoptes");
  const call = fetched.to("GET /api/streams/11/logs")[0] as Call;
  const q = query(call);
  expect(q.limit).toBe("170");
  // The last hour by default.
  expect(Number(q.from_ms)).toBeGreaterThanOrEqual(now - 60 * MIN - 1_000);
  expect(Number(q.from_ms)).toBeLessThanOrEqual(Date.now() - 60 * MIN);
  expect(q.to_ms).toBeUndefined();

  // Log text is text: nothing in it becomes an element.
  expect(document.querySelector("script")).toBeNull();
  expect(document.querySelector("main img")).toBeNull();
  const items = lines();
  expect(items).toHaveLength(3);
  expect(items[0]).toHaveTextContent("a b");
  expect(within(items[0] as HTMLElement).queryByText(/Info|Error/)).toBeNull();
  expect(items[1]).toHaveTextContent(hostile);
  expect(within(items[1] as HTMLElement).getByText("Error")).toHaveClass(
    "lg-lv",
    "lv-error",
  );
  // What the hub redacted is a token, never a value.
  expect(within(items[2] as HTMLElement).getByText("redacted")).toHaveClass(
    "lg-tok",
  );
  const time = within(items[2] as HTMLElement).getByText(/^\d\d:\d\d:\d\d$/);
  expect(time).toHaveAttribute(
    "dateTime",
    new Date(now - 2 * MIN).toISOString(),
  );
  expect(
    screen.getByText(
      /, read from nas just now and redacted\. Panoptes stores none of them; the host keeps the only copy\./,
    ),
  ).toBeVisible();
  expect(screen.getByText("3 lines").closest("p")).toHaveTextContent(
    "3 lines in the last hour, read from nas",
  );
  expect(screen.getByText("Showing all 3 lines, newest first.")).toBeVisible();
  expect(deletedClassesIn()).toEqual([]);
  expect(selectsOutOfSystem()).toEqual([]);
});

test("says how many lines it does not show, and when there are more than it read", async () => {
  const now = Date.now();
  open(
    "/logs?stream=11&range=24h",
    logs([event(now - MIN), event(now - 30_000)], {
      truncated: true,
      matched: 1_433,
    }),
  );
  expect(
    await screen.findByText(
      "Showing the newest 2 of 1,433 lines. Choose an hour, or search, to see older ones.",
    ),
  ).toBeVisible();
  expect(screen.getByText("1,433 lines").closest("p")).toHaveTextContent(
    "1,433 lines in the last 24 hours, read",
  );
  cleanupAndOpen(
    "/logs?stream=11&range=24h",
    logs([event(now - MIN)], { truncated: true, matched: 2_000, cut: true }),
  );
  expect(await screen.findByText("More than 2,000 lines")).toBeVisible();
  expect(
    screen.getByText(
      "Showing the newest 1 line. There are more than Panoptes reads at once: choose an hour, or search.",
    ),
  ).toBeVisible();
});

function cleanupAndOpen(path: string, read: Reply) {
  cleanup();
  open(path, read);
}

test("the period, the search and the levels go into the address and the read", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const fetched = open("/logs?stream=11", logs([event(Date.now())]));
  await screen.findByRole("list", { name: "Lines, newest first" });
  const period = screen.getByRole("group", { name: "Period" });
  expect(
    within(period).getByRole("button", { name: "1 hour" }),
  ).toHaveAttribute("aria-pressed", "true");
  fireEvent.click(within(period).getByRole("button", { name: "15 minutes" }));
  expect(window.location.search).toBe("?stream=11&range=15m");

  fireEvent.input(
    screen.getByRole("searchbox", { name: "Search these lines" }),
    {
      target: { value: "timeout " },
    },
  );
  await act(async () => {
    await vi.advanceTimersByTimeAsync(400);
  });
  expect(window.location.search).toBe("?stream=11&range=15m&q=timeout");

  const level = screen.getByRole("group", { name: "Level" });
  fireEvent.click(within(level).getByRole("button", { name: "Error" }));
  fireEvent.click(within(level).getByRole("button", { name: "Warning" }));
  expect(window.location.search).toBe(
    "?stream=11&range=15m&q=timeout&level=warning%2Cerror",
  );
  expect(
    within(level).getByRole("button", { name: "Warning" }),
  ).toHaveAttribute("aria-pressed", "true");
  await waitFor(() => {
    expect(fetched.to("GET /api/streams/11/logs")).toHaveLength(5);
  });
  const q = query(fetched.to("GET /api/streams/11/logs")[4] as Call);
  expect(q.q).toBe("timeout");
  expect(q.level).toBe("warning,error");
  expect(Number(q.from_ms)).toBeGreaterThanOrEqual(Date.now() - 16 * MIN);
  expect(
    await screen.findByText("1 line").then((b) => b.closest("p")),
  ).toHaveTextContent("1 line in the last 15 minutes matches, read");

  fireEvent.click(within(level).getByRole("button", { name: "Warning" }));
  expect(window.location.search).toBe(
    "?stream=11&range=15m&q=timeout&level=error",
  );

  fireEvent.change(screen.getByLabelText("Stream"), {
    target: { value: "12" },
  });
  expect(
    await screen.findByText(
      "No line matches. Clear a filter, or choose a longer period.",
    ),
  ).toBeInTheDocument();
  expect(fetched.to("GET /api/streams/12/logs")).toHaveLength(1);
});

test("the pressed period reads again from now", async () => {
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
  press("1 hour");
  expect(await screen.findByText("again")).toBeInTheDocument();
  const reads = fetched.to("GET /api/streams/11/logs");
  expect(reads).toHaveLength(2);
  expect(Number(query(reads[1] as Call).from_ms)).toBeGreaterThanOrEqual(
    before + 60_000,
  );
  expect(window.location.search).toBe("?stream=11");
});

test("a bar of the strip reads only its hour, and a second press shows everything", async () => {
  const fetched = open("/logs?stream=11", logs([event(Date.now())]));
  await screen.findByRole("list", { name: "Lines, newest first" });
  const strip = await screen.findByRole("group", { name: "Lines each hour" });
  const bars = within(strip).getAllByRole("button");
  expect(bars).toHaveLength(24);
  const current = Date.now() - (Date.now() % H);
  const chosen = current - 3 * H;
  const bar = bars[20] as HTMLElement;
  expect(bar).toHaveAccessibleName(
    expect.stringMatching(/^\d\d:00 to \d\d:00, 2,100 lines$/),
  );
  fireEvent.click(bar);
  expect(window.location.search).toBe(
    `?stream=11&from=${String(chosen)}&to=${String(chosen + H - 1)}`,
  );
  await waitFor(() => {
    expect(fetched.to("GET /api/streams/11/logs")).toHaveLength(2);
  });
  expect(query(fetched.to("GET /api/streams/11/logs")[1] as Call)).toEqual({
    from_ms: String(chosen),
    to_ms: String(chosen + H - 1),
    limit: "170",
  });
  expect(
    within(screen.getByRole("group", { name: "Lines each hour" })).getAllByRole(
      "button",
    )[20],
  ).toHaveAttribute("aria-pressed", "true");
  // No period is pressed while an hour is chosen, and live waits for one.
  for (const button of within(
    screen.getByRole("group", { name: "Period" }),
  ).getAllByRole("button")) {
    expect(button).toHaveAttribute("aria-pressed", "false");
  }
  expect(screen.getByRole("checkbox", { name: "Follow live" })).toBeDisabled();
  expect(screen.getByText(/^Only \d\d:00 to \d\d:00\.$/)).toBeVisible();
  fireEvent.click(
    within(screen.getByRole("group", { name: "Lines each hour" })).getAllByRole(
      "button",
    )[20] as HTMLElement,
  );
  expect(window.location.search).toBe("?stream=11");
});

test("an hour not read has no bar, and a quiet one a sliver", async () => {
  stubApi(
    signedInRoutes({
      "GET /api/dashboard": streamsDashboard(),
      "GET /api/streams/11/logs": logs([]),
      "GET /api/streams/11/hours": {
        body: {
          hours: Array.from({ length: 24 }, (_, k) => ({
            hour_ms: k * H,
            events: k === 23 ? 50 : 0,
            read: k !== 0,
          })),
        },
      },
    }),
  );
  window.history.replaceState(null, "", "/logs?stream=11");
  render(<App />);
  const strip = await screen.findByRole("group", { name: "Lines each hour" });
  const bars = within(strip).getAllByRole("button");
  expect(bars[0]).toHaveAccessibleName(expect.stringMatching(/, not read$/));
  expect(bars[0]?.querySelector("i")).toBeNull();
  expect(bars[1]?.querySelector("i")).toHaveStyle({ height: "1px" });
  expect(bars[23]?.querySelector("i")).toHaveStyle({ height: "60px" });
  expect(
    await screen.findByText(
      "No lines in this period. Choose a longer one, or another hour.",
    ),
  ).toBeVisible();
});

test("a strip that cannot be read is left out and the lines are still shown", async () => {
  stubApi(
    signedInRoutes({
      "GET /api/dashboard": streamsDashboard(),
      "GET /api/streams/11/logs": logs([event(Date.now(), { text: "shown" })]),
      "GET /api/streams/11/hours": { status: 500, body: { detail: "no" } },
    }),
  );
  window.history.replaceState(null, "", "/logs?stream=11");
  render(<App />);
  expect(await screen.findByText("shown")).toBeVisible();
  expect(screen.queryByRole("group", { name: "Lines each hour" })).toBeNull();
});

test("what ships later is drawn and cannot be pressed", async () => {
  open("/logs?stream=11", logs([event(Date.now())]));
  await screen.findByRole("list", { name: "Lines, newest first" });
  const view = screen.getByRole("group", { name: "View" });
  expect(within(view).getByRole("button", { name: "Lines" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  expect(within(view).getByRole("button", { name: "Patterns" })).toBeDisabled();
  expect(
    screen.getByRole("checkbox", {
      name: "Only what is new or part of an issue",
    }),
  ).toBeDisabled();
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
    limit: "170",
  });
  expect(screen.getByText("Only 13:57:17 to 14:07:17.")).toBeVisible();
  expect(screen.getByText("1 line").closest("p")).toHaveTextContent(
    "1 line from 13:57:17 to 14:07:17, read",
  );
  // A window in the past cannot be followed live.
  const live = screen.getByRole("checkbox", { name: "Follow live" });
  expect(live).toBeDisabled();
  expect(live).toHaveAccessibleDescription(/waits until the whole period/);
  press("Show everything again");
  expect(window.location.search).toBe("?stream=11");
});

test("an empty window in the past says the logs may be gone", async () => {
  const to = Date.now() - 30 * 24 * 60 * MIN;
  open(
    `/logs?stream=11&from=${String(to - 10 * MIN)}&to=${String(to)}`,
    logs([]),
  );
  expect(
    await screen.findByText(
      "No lines in this period. Choose a longer one, or another hour. The source may no longer keep lines this old.",
    ),
  ).toBeInTheDocument();
});

test("with no stream chosen the page asks for one", async () => {
  const fetched = open("/logs", logs([]));
  expect(
    await screen.findByText("Choose a stream to read its lines."),
  ).toBeInTheDocument();
  expect(screen.getByRole("heading", { level: 1, name: "Logs" })).toBeVisible();
  await screen.findByRole("option", { name: "app on nas" });
  expect(fetched.to("GET /api/streams/11/logs")).toHaveLength(0);
  expect(fetched.to("GET /api/streams/11/hours")).toHaveLength(0);
  expect(screen.queryByRole("region", { name: "Log lines" })).toBeNull();
  expect(screen.getByRole("checkbox", { name: "Follow live" })).toBeDisabled();
  expect(deletedClassesIn()).toEqual([]);
});

test("with no streams at all it says so", async () => {
  stubApi(
    signedInRoutes({
      "GET /api/dashboard": streamsDashboard([]),
    }),
  );
  window.history.replaceState(null, "", "/logs");
  render(<App />);
  expect(
    await screen.findByText("There are no streams to read yet."),
  ).toBeVisible();
});

test("a stream the list does not hold is still chosen by its number", async () => {
  stubApi(
    signedInRoutes({
      "GET /api/dashboard": streamsDashboard(),
      "GET /api/streams/77/logs": logs([]),
      "GET /api/streams/77/hours": hours(),
    }),
  );
  window.history.replaceState(null, "", "/logs?stream=77");
  render(<App />);
  expect(
    await screen.findByRole("option", { name: "Stream 77" }),
  ).toBeInTheDocument();
  expect(screen.getByLabelText("Stream")).toHaveValue("77");
});

test("the hub's refusal is shown as it gave it, with a way to try again", async () => {
  const fetched = open("/logs?stream=11", [
    {
      status: 503,
      body: { detail: "Panoptes is not reading this stream's source now." },
    },
    logs([event(Date.now(), { text: "read at last" })]),
  ]);
  expect(
    await screen.findByText(
      "Panoptes is not reading this stream's source now.",
    ),
  ).toHaveAttribute("role", "alert");
  press("Try again");
  expect(await screen.findByText("read at last")).toBeVisible();
  expect(fetched.to("GET /api/streams/11/logs")).toHaveLength(2);
});

test("a read that never answers is given up", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  open("/logs?stream=11", { hang: true });
  await screen.findByText("Reading the lines.");
  await act(async () => {
    await vi.advanceTimersByTimeAsync(16_000);
  });
  expect(
    await screen.findByText("The hub did not answer in time."),
  ).toBeVisible();
});

test("the slash key goes to the search unless the keys are off", async () => {
  open("/logs?stream=11", logs([event(Date.now())]));
  await screen.findByRole("list", { name: "Lines, newest first" });
  const field = screen.getByRole("searchbox", { name: "Search these lines" });
  expect(field).toHaveAttribute("aria-keyshortcuts", "/");
  fireEvent.keyDown(document.body, { key: "/" });
  expect(field).toHaveFocus();
  fireEvent.keyDown(field, { key: "Escape" });
  expect(field).not.toHaveFocus();
  // Typed into a field, the key is the field's.
  const picker = screen.getByLabelText("Stream");
  picker.focus();
  fireEvent.keyDown(picker, { key: "/" });
  expect(picker).toHaveFocus();
});

test("with the keys off the slash key is left alone", async () => {
  window.localStorage.setItem("panoptes.keys", "off");
  try {
    open("/logs?stream=11", logs([event(Date.now())]));
    await screen.findByRole("list", { name: "Lines, newest first" });
    const field = screen.getByRole("searchbox", { name: "Search these lines" });
    expect(field).not.toHaveAttribute("aria-keyshortcuts");
    fireEvent.keyDown(document.body, { key: "/" });
    expect(field).not.toHaveFocus();
  } finally {
    window.localStorage.removeItem("panoptes.keys");
  }
});

test("enter in the search applies it at once", async () => {
  open("/logs?stream=11", logs([event(Date.now())]));
  await screen.findByRole("list", { name: "Lines, newest first" });
  const field = screen.getByRole("searchbox", { name: "Search these lines" });
  fireEvent.input(field, { target: { value: "refused" } });
  fireEvent.keyDown(field, { key: "Enter" });
  expect(window.location.search).toBe("?stream=11&q=refused");
});

test("logs live tail asks with after_ns, puts new lines on top and stops when hidden", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const start = Date.now() - MIN;
  const fetched = open("/logs?stream=11", [
    logs([event(start, { text: "first" })]),
    logs([event(start + 1, { text: "second" })]),
    logs([], { until_ns: ns(start + 2) }),
  ]);
  await screen.findByText("first");
  const live = screen.getByRole("checkbox", { name: "Follow live" });
  expect(live).not.toBeChecked();
  fireEvent.click(live);
  expect(window.location.search).toBe("?stream=11&live=1");
  expect(screen.getByRole("checkbox", { name: "Follow live" })).toBeChecked();
  expect(
    screen.getByText(
      "Following live: new lines are read every 3 s and shown at the top.",
    ),
  ).toBeVisible();

  await act(async () => {
    await vi.advanceTimersByTimeAsync(3_000);
  });
  const reads = () => fetched.to("GET /api/streams/11/logs");
  expect(reads()).toHaveLength(2);
  expect(query(reads()[1] as Call)).toEqual({
    after_ns: ns(start),
    limit: "170",
  });
  expect(await screen.findByText("second")).toBeInTheDocument();
  const items = lines().map((li) => li.textContent);
  expect(items[0]).toContain("second");
  expect(items[1]).toContain("first");
  expect(screen.getByText("2 lines")).toBeVisible();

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

  fireEvent.click(screen.getByRole("checkbox", { name: "Follow live" }));
  await act(async () => {
    await vi.advanceTimersByTimeAsync(9_000);
  });
  expect(reads()).toHaveLength(4);
});

test("a live read in flight is never doubled", async () => {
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

test("the live list keeps the newest 2,000 lines and says so", async () => {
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
  expect(lines()).toHaveLength(2_000);
  expect(screen.queryByText(`line at ${String(start)}`)).toBeNull();
  expect(
    screen.getByText(
      "Showing the newest 2,000 lines; older ones were dropped from this page.",
    ),
  ).toBeInTheDocument();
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
      "GET /api/streams/21/hours": hours(),
    }),
  );
  window.history.replaceState(null, "", "/logs?stream=21&live=1");
  render(<App />);
  await screen.findByRole("list", { name: "Lines, newest first" });
  const live = screen.getByRole("checkbox", { name: "Follow live" });
  await waitFor(() => {
    expect(live).toBeDisabled();
  });
  expect(live).not.toBeChecked();
  expect(live).toHaveAccessibleDescription(
    expect.stringContaining("Choose the period again to see newer entries."),
  );
  expect(screen.queryByText(/Following live/)).toBeNull();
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
      "GET /api/streams/11/hours": hours(),
      "GET /api/streams/21/hours": hours(),
    }),
  );
  window.history.replaceState(null, "", "/logs?stream=21");
  render(<App />);
  const picker = await screen.findByLabelText("Stream");
  const note = await screen.findByText(/latest 500 entries/);
  expect(note).toHaveTextContent(
    "Home Assistant's logs show their latest 500 entries, and a line without a time of its own takes the time of the line before it, so they cannot be followed live. Choose the period again to see newer entries.",
  );
  expect(picker).toHaveAccessibleDescription(note.textContent);
  expect(
    screen.getByRole("heading", {
      level: 1,
      name: "Home Assistant Core on Home Assistant",
    }),
  ).toBeVisible();
  expect(
    within(picker).getByRole("group", { name: "Home Assistant" }),
  ).toBeInTheDocument();
  // A Docker stream needs no such note.
  fireEvent.change(picker, { target: { value: "11" } });
  await waitFor(() => {
    expect(screen.queryByText(/latest 500 entries/)).toBeNull();
  });
});
