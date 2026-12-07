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
  pickerSources,
  stubApi,
  type Call,
  type Reply,
} from "../test-helpers";
import { followed, type Pattern, seenWords } from "./made";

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
      "GET /api/sources/streams": pickerSources(),
      "GET /api/streams/11/logs": Array.isArray(read) ? inTurn(read) : read,
      "GET /api/streams/12/logs": logs([]),
      "GET /api/streams/11/hours": hours(),
      "GET /api/streams/12/hours": hours(),
      "GET /api/ignore-rules": { body: { rules: [] } },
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
  expect(screen.getByText("3 lines").closest("p")).toHaveTextContent(
    /^3 lines in the last hour\.$/,
  );
  // What the page holds is said once, at its foot.
  expect(
    screen.getByText(
      "Showing all 3 lines, newest first. Read from nas just now and redacted; Panoptes stores none of it.",
    ),
  ).toBeVisible();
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
      "Showing 2 lines of 1,433: a sample of each pattern, newest first. Read from nas just now and redacted; Panoptes stores none of it.",
    ),
  ).toBeVisible();
  expect(screen.getByText("1,433 lines").closest("p")).toHaveTextContent(
    "1,433 lines in the last 24 hours.",
  );
  cleanupAndOpen(
    "/logs?stream=11&range=24h",
    logs([event(now - MIN)], { truncated: true, matched: 2_000, cut: true }),
  );
  expect(await screen.findByText("More than 2,000 lines")).toBeVisible();
  expect(
    screen.getByText(
      "Showing the newest 1 line. There are more than Panoptes reads at once: choose an hour, or search. Read from nas just now and redacted; Panoptes stores none of it.",
    ),
  ).toBeVisible();
});

test("the periods of older addresses open the nearest period that holds them", async () => {
  for (const old of ["6h", "1d"]) {
    const fetched = open(`/logs?stream=11&range=${old}`, logs([]));
    const read = await waitFor(() => {
      const [first] = fetched.to("GET /api/streams/11/logs");
      expect(first).toBeDefined();
      return first as Call;
    });
    const from = Number(query(read).from_ms);
    expect(Date.now() - from).toBeGreaterThanOrEqual(24 * H);
    expect(Date.now() - from).toBeLessThan(24 * H + MIN);
    expect(
      screen.getByRole("button", { name: "24 hours", pressed: true }),
    ).toBeInTheDocument();
    cleanup();
  }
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
  ).toHaveTextContent("1 line in the last 15 minutes that matches.");

  fireEvent.click(within(level).getByRole("button", { name: "Warning" }));
  expect(window.location.search).toBe(
    "?stream=11&range=15m&q=timeout&level=error",
  );

  fireEvent.change(screen.getByLabelText("Stream"), {
    target: { value: "12" },
  });
  expect(
    await screen.findByText(
      "No line matches. Clear a filter, or choose a longer period. Read from nas just now and redacted; Panoptes stores none of it.",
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
    // The hub's hours begin on UTC's, at :30 or :45 in some zones.
    expect.stringMatching(/^\d\d:\d\d to \d\d:\d\d, 2,100 lines$/),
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
    sample: "1",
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
  expect(screen.getByText(/^Only \d\d:\d\d to \d\d:\d\d\.$/)).toBeVisible();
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
      "GET /api/sources/streams": pickerSources(),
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
      "No lines in this period. Choose a longer one, or another hour. Read from nas just now and redacted; Panoptes stores none of it.",
    ),
  ).toBeVisible();
});

test("a strip that cannot be read is left out and the lines are still shown", async () => {
  stubApi(
    signedInRoutes({
      "GET /api/sources/streams": pickerSources(),
      "GET /api/streams/11/logs": logs([event(Date.now(), { text: "shown" })]),
      "GET /api/streams/11/hours": { status: 500, body: { detail: "no" } },
    }),
  );
  window.history.replaceState(null, "", "/logs?stream=11");
  render(<App />);
  expect(await screen.findByText("shown")).toBeVisible();
  expect(screen.queryByRole("group", { name: "Lines each hour" })).toBeNull();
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
    sample: "1",
  });
  expect(screen.getByText("Only 13:57:17 to 14:07:17.")).toBeVisible();
  expect(screen.getByText("1 line").closest("p")).toHaveTextContent(
    "1 line from 13:57:17 to 14:07:17.",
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
      "No lines in this period. Choose a longer one, or another hour. The source may no longer keep lines this old. Read from nas just now and redacted; Panoptes stores none of it.",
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
      "GET /api/sources/streams": pickerSources([]),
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
      "GET /api/sources/streams": pickerSources(),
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
  // With the period's start, which tells the hub what is new.
  const period = Number(query(reads()[0] as Call).from_ms);
  expect(query(reads()[1] as Call)).toEqual({
    after_ns: ns(start),
    from_ms: String(period),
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

test("following live keeps the patterns and the summary up to date", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const start = Date.now() - MIN;
  open("/logs?stream=11&live=1&view=patterns", [
    logs(
      [
        event(start, {
          text: "WARNING: disk at 94%",
          pattern: DISK,
          made: { kind: "issue", issue: 7 },
        }),
      ],
      {
        patterns: [
          pattern(DISK, {
            text: "WARNING: disk at <n>",
            level: 30,
            last_ms: start,
            made: { kind: "issue", issue: 7 },
          }),
        ],
        fold: { lines: 1, patterns: 1, in_issue: 1, ignored: 0 },
        issues: { "7": { name: "Disk nearly full", level: 30, needs: true } },
      },
    ),
    logs(
      [
        event(start + 1, {
          text: "WARNING: disk at 95%",
          level: 40,
          pattern: DISK,
          made: { kind: "issue", issue: 7 },
        }),
        event(start + 2, {
          text: "vacuum began",
          pattern: VAC,
          made: { kind: "new" },
        }),
      ],
      {
        patterns: [
          pattern(DISK, {
            text: "WARNING: disk at <n>",
            level: 40,
            first_seen_ms: null,
            last_ms: start + 1,
            made: { kind: "issue", issue: 7 },
          }),
          pattern(VAC, {
            text: "vacuum began",
            first_seen_ms: null,
            last_ms: start + 2,
            made: { kind: "new" },
          }),
        ],
        fold: { lines: 2, patterns: 2, in_issue: 1, ignored: 0 },
      },
    ),
    { hang: true },
  ]);
  const summary = await screen.findByText(/come down to|comes down to/);
  expect(summary).toHaveTextContent("comes down to 1 pattern");
  await act(async () => {
    await vi.advanceTimersByTimeAsync(3_000);
  });
  await screen.findByText("vacuum began");
  expect(screen.getByText(/come down to/).closest("p")).toHaveTextContent(
    "3 lines in the last hour come down to 2 patterns. 1 of them belongs to an open issue.",
  );
  const rows = screen.getAllByRole("row").slice(1);
  const cell = (row: Element | undefined, name: string) =>
    row?.querySelector(`td.${name}`)?.textContent;
  expect(rows.map((r) => cell(r, "lg-pat"))).toEqual([
    "WARNING: disk at n",
    "vacuum began",
  ]);
  // The disk pattern counts both its lines, keeps when it was first seen, and
  // takes the higher level.
  expect(cell(rows[0], "num")).toBe("2");
  expect(cell(rows[0], "lg-seen")).toBe(
    seenWords(Date.now() - 40 * 24 * H, Date.now()),
  );
  expect(cell(rows[0], "lg-plv")).toBe("Error");
  expect(cell(rows[1], "num")).toBe("1");
});

test("a pattern that joins an issue while following is counted in it once", () => {
  const was = {
    patterns: [pattern(VAC, { made: { kind: "new" } })] as Pattern[],
    fold: { lines: 4, patterns: 3, in_issue: 1, ignored: 2 },
  };
  expect(followed(was, { patterns: [] })).toBe(was);
  const joined = followed(was, {
    patterns: [
      pattern(VAC, { made: { kind: "issue", issue: 9 } }),
    ] as Pattern[],
    fold: { lines: 1, patterns: 1, in_issue: 1, ignored: 0 },
  });
  expect(joined.fold).toEqual({
    lines: 5,
    patterns: 3,
    in_issue: 2,
    ignored: 2,
  });
  expect(joined.patterns.map((p) => [p.lines, p.made.kind])).toEqual([
    [2, "issue"],
  ]);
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
      "Showing the newest 2,000 lines; older ones were dropped from this page. Read from nas just now and redacted; Panoptes stores none of it.",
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
  const sources = (pickerSources().body as { sources: unknown[] }).sources;
  return [...sources, home];
}

test("Live is off for a Home Assistant stream, even from the address", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/sources/streams": pickerSources(homeAssistantSources()),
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
      "GET /api/sources/streams": pickerSources(homeAssistantSources()),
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

// --- what became of each line ----------------------------------------------

const DISK = "d".repeat(32);
const CONN = "c".repeat(32);
const TEMP = "e".repeat(32);
const VAC = "f".repeat(32);

function pattern(fingerprint: string, overrides: Body = {}): Body {
  return {
    fingerprint,
    text: "a pattern",
    level: null,
    lines: 1,
    first_seen_ms: Date.now() - 40 * 24 * H,
    last_ms: Date.now() - MIN,
    made: { kind: "known" },
    ...overrides,
  };
}

function judged(): Reply {
  const now = Date.now();
  return logs(
    [
      event(now - 9 * MIN, {
        level: null,
        text: "connection authorized: user=app",
        pattern: CONN,
        made: { kind: "ignored", rule: 3 },
      }),
      event(now - 8 * MIN, {
        level: 30,
        text: "WARNING: disk at 94%",
        pattern: DISK,
        made: { kind: "issue", issue: 7 },
      }),
      event(now - 7 * MIN, {
        level: null,
        text: "temporary file of size 77",
        pattern: TEMP,
        made: { kind: "harmless", issue: 8 },
      }),
      event(now - 6 * MIN, {
        level: null,
        text: "vacuum began",
        pattern: VAC,
        made: { kind: "known" },
      }),
      event(now - 5 * MIN, {
        level: null,
        text: "never seen",
        made: { kind: "new" },
      }),
    ],
    {
      matched: 1_433,
      truncated: true,
      patterns: [
        pattern(DISK, {
          text: "WARNING: disk at <n>",
          level: 30,
          lines: 1,
          first_seen_ms: new Date().setHours(0, 5, 0, 0),
          made: { kind: "issue", issue: 7 },
        }),
        pattern(TEMP, {
          text: "temporary file of size <n>",
          lines: 9,
          made: { kind: "harmless", issue: 8 },
        }),
        pattern(CONN, {
          text: "connection authorized: user=app",
          lines: 1_391,
          made: { kind: "ignored", rule: 3 },
        }),
        pattern(VAC, { text: "vacuum began [redacted]", lines: 32 }),
      ],
      fold: { lines: 1_433, patterns: 4, in_issue: 1, ignored: 1_391 },
      rules: { "3": { note: "Routine connections" } },
      issues: {
        "7": { name: "Disk nearly full", level: 30, needs: true },
        "8": { name: "temporary file of size <n>", level: null, needs: false },
      },
    },
  );
}

test("each line says what became of it at its right edge", async () => {
  open("/logs?stream=11", judged());
  await screen.findByRole("list", { name: "Lines, newest first" });
  const [fresh, known, harmless, disk, ignored] = lines();
  expect(fresh).toHaveTextContent("New, not yet judged");
  expect(known).toHaveTextContent("Seen before, nothing new");
  expect(within(known as HTMLElement).getByRole("button")).toHaveClass("dim");
  expect(harmless).toHaveTextContent("New, sent to the model, judged harmless");
  expect(disk).toHaveTextContent("Part of: Disk nearly full");
  // Amber only for the issue that needs the owner.
  expect(within(disk as HTMLElement).getByRole("button")).toHaveClass(
    "issue",
    "need",
  );
  expect(ignored).toHaveTextContent(
    "Ignored by your rule: Routine connections",
  );
  expect(within(ignored as HTMLElement).getByRole("button")).toHaveClass("dim");
  // The sentence counts the patterns from the whole read, not the sample.
  expect(screen.getByText("1,433 lines").closest("p")).toHaveTextContent(
    "1,433 lines in the last hour come down to 4 patterns. 1 of them belongs to an open issue, and your rules ignore 97 % of the lines.",
  );
  expect(
    screen.getByText(/^Showing 5 lines of 1,433: a sample of each pattern/),
  ).toBeVisible();
  expect(deletedClassesIn()).toEqual([]);
});

test("a line opens in place with its pattern and what to do", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const fetched = open("/logs?stream=11", judged());
  await screen.findByRole("list", { name: "Lines, newest first" });
  const disk = within(lines()[3] as HTMLElement).getByRole("button");
  expect(disk).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(disk);
  expect(disk).toHaveAttribute("aria-expanded", "true");
  const opened = document.querySelector(".lg-more") as HTMLElement;
  expect(within(opened).getByText("n")).toHaveClass("lg-tok");
  expect(opened).toHaveTextContent(
    "This is the only line with this pattern in the last hour. The pattern was first seen today at 00:05.",
  );
  expect(
    within(opened).getByRole("link", { name: "Open the issue" }),
  ).toHaveAttribute("href", "/issues/7");
  expect(
    within(opened).getByRole("link", { name: "Add an ignore rule" }),
  ).toHaveAttribute("href", "/tuning/rules");
  fireEvent.click(
    within(opened).getByRole("button", { name: "Show only this pattern" }),
  );
  expect(window.location.search).toBe(`?stream=11&pattern=${DISK}`);
  await waitFor(() => {
    expect(fetched.to("GET /api/streams/11/logs")).toHaveLength(2);
  });
  expect(query(fetched.to("GET /api/streams/11/logs")[1] as Call).pattern).toBe(
    DISK,
  );
  const scope = await screen.findByText(/Only the pattern/);
  expect(scope).toHaveTextContent("Only the pattern WARNING: disk at n");
  press("Show everything again");
  expect(window.location.search).toBe("?stream=11");
  // An ignored line leads to its rule.
  await screen.findByRole("list", { name: "Lines, newest first" });
  fireEvent.click(within(lines()[4] as HTMLElement).getByRole("button"));
  expect(screen.getByRole("link", { name: "Open the rule" })).toHaveAttribute(
    "href",
    "/tuning/rules",
  );
});

test("the rule a line leads to opens a page the app knows", async () => {
  open("/logs?stream=11", judged());
  await screen.findByRole("list", { name: "Lines, newest first" });
  fireEvent.click(within(lines()[4] as HTMLElement).getByRole("button"));
  fireEvent.click(screen.getByRole("link", { name: "Open the rule" }));
  expect(
    await screen.findByRole("region", { name: "Ignore rules" }),
  ).toBeInTheDocument();
  expect(window.location.pathname).toBe("/tuning/rules");
  expect(screen.queryByText("No such page")).toBeNull();
});

test("the foot says when the pattern rules ran out of time, and only then", async () => {
  const cut = judged();
  open("/logs?stream=11", {
    body: { ...(cut.body as Body), rules_cut_short: true },
  });
  await screen.findByRole("list", { name: "Lines, newest first" });
  const RAN_OUT =
    "Your pattern rules took too long on these lines, so some were judged without them.";
  expect(screen.getByText(RAN_OUT)).toHaveClass("lg-foot");
  cleanup();
  open("/logs?stream=11", judged());
  await screen.findByRole("list", { name: "Lines, newest first" });
  expect(screen.queryByText(RAN_OUT)).toBeNull();
});

test("only what is new or part of an issue is asked of the hub", async () => {
  const fetched = open("/logs?stream=11", judged());
  await screen.findByRole("list", { name: "Lines, newest first" });
  const only = screen.getByRole("checkbox", {
    name: "Only what is new or part of an issue",
  });
  expect(only).not.toBeChecked();
  fireEvent.click(only);
  expect(window.location.search).toBe("?stream=11&only=1");
  await waitFor(() => {
    expect(fetched.to("GET /api/streams/11/logs")).toHaveLength(2);
  });
  expect(query(fetched.to("GET /api/streams/11/logs")[1] as Call).only).toBe(
    "1",
  );
  expect(
    screen.getByRole("checkbox", {
      name: "Only what is new or part of an issue",
    }),
  ).toBeChecked();
});

test("the patterns view folds the lines into their patterns", async () => {
  open("/logs?stream=11", judged());
  await screen.findByRole("list", { name: "Lines, newest first" });
  press("Patterns");
  expect(window.location.search).toBe("?stream=11&view=patterns");
  const view = screen.getByRole("group", { name: "View" });
  expect(
    within(view).getByRole("button", { name: "Patterns" }),
  ).toHaveAttribute("aria-pressed", "true");
  const table = screen.getByRole("table");
  const rows = within(table).getAllByRole("row").slice(1);
  expect(rows).toHaveLength(4);
  expect(rows[0]).toHaveTextContent("WARNING: disk at n");
  expect(rows[0]).toHaveTextContent("Warning");
  expect(rows[0]).toHaveTextContent("today at 00:05");
  expect(rows[0]).toHaveTextContent("Part of: Disk nearly full");
  expect(rows[0]).toHaveClass("issue", "need");
  expect(rows[2]).toHaveTextContent("1,391");
  expect(rows[2]).toHaveClass("dim");
  expect(within(rows[3] as HTMLElement).getByText("redacted")).toHaveClass(
    "lg-tok",
  );
  fireEvent.click(
    within(rows[1] as HTMLElement).getByRole("button", {
      name: "Show its lines",
    }),
  );
  expect(window.location.search).toBe(`?stream=11&pattern=${TEMP}`);
});

test("the patterns view keeps only what is worth a look when asked", async () => {
  open("/logs?stream=11&view=patterns&only=1", judged());
  const table = await screen.findByRole("table");
  const rows = within(table).getAllByRole("row").slice(1);
  expect(rows.map((r) => r.textContent)).toEqual([
    expect.stringContaining("disk"),
    expect.stringContaining("temporary"),
  ]);
});

test("the strip caps an hour by the worst issue seen in it", async () => {
  const current = Date.now() - (Date.now() % H);
  stubApi(
    signedInRoutes({
      "GET /api/sources/streams": pickerSources(),
      "GET /api/streams/11/logs": logs([event(Date.now())]),
      "GET /api/streams/11/hours": {
        body: {
          hours: Array.from({ length: 24 }, (_, k) => ({
            hour_ms: current - (23 - k) * H,
            events: 100,
            read: true,
            cap:
              k === 23
                ? "needs"
                : k === 22
                  ? "error"
                  : k === 21
                    ? "warning"
                    : null,
          })),
        },
      },
    }),
  );
  window.history.replaceState(null, "", "/logs?stream=11");
  render(<App />);
  const strip = await screen.findByRole("group", { name: "Lines each hour" });
  const bars = within(strip).getAllByRole("button");
  expect(bars[23]?.querySelector(".lg-cap")).toHaveClass("cap-needs");
  expect(bars[23]).toHaveAccessibleName(/, the issue that needs you$/);
  expect(bars[22]?.querySelector(".lg-cap")).toHaveClass("cap-error");
  expect(bars[22]).toHaveAccessibleName(/, an error$/);
  expect(bars[21]).toHaveAccessibleName(/, a warning$/);
  expect(bars[20]?.querySelector(".lg-cap")).toBeNull();
  expect(
    screen.getByText(
      /A coloured cap marks a warning or an error; amber is the issue that needs you\./,
    ),
  ).toBeVisible();
});
