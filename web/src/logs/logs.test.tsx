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
  amberOrRedIn,
  deletedClassesIn,
  selectsOutOfSystem,
  press,
  ruleFor,
  rulesMatching,
  signedInRoutes,
  pickerSources,
  stubApi,
  type Call,
  type Reply,
} from "../test-helpers";
import { followed, type Pattern, seenWords } from "./made";
import style from "../style.css?raw";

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
  // One reading of the clock: two could fall either side of a millisecond.
  const now = Date.now();
  const current = now - (now % H);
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

// The button of a line, which opens it; an opened line has more buttons.
function opener(line: HTMLElement | undefined): HTMLElement {
  const found = line?.querySelector<HTMLElement>(":scope > button");
  if (found === null || found === undefined)
    throw new Error("the line has no button");
  return found;
}

function live(): HTMLElement {
  return screen.getByRole("button", { name: "Follow live" });
}

function tree(): HTMLElement {
  return screen.getByRole("navigation", { name: "Services" });
}

// A window too narrow for the list of services or, with `phone`, for a
// line's level and margin as well.
function stubNarrow(phone = false) {
  vi.stubGlobal(
    "matchMedia",
    vi.fn((query: string) => ({
      matches:
        query === "(max-width: 1080px)" ||
        (phone && query === "(max-width: 820px)"),
      media: query,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    })),
  );
}

const FOOT =
  "Read from nas just now and redacted on the hub. Panoptes stores none of it.";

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
  vi.unstubAllGlobals();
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
  // The chosen service is marked in the list, which stands in for a picker.
  expect(within(tree()).getByRole("link", { name: /^app/ })).toHaveAttribute(
    "aria-current",
    "true",
  );
  expect(screen.queryByLabelText("Service")).toBeNull();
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
  expect(within(items[0] as HTMLElement).queryByText(/info|error/)).toBeNull();
  expect(items[1]).toHaveTextContent(hostile);
  // The level is a word in the ink, never a colour.
  expect(within(items[1] as HTMLElement).getByText("error")).toHaveClass(
    "level",
  );
  // What the hub redacted is a token, never a value.
  expect(within(items[2] as HTMLElement).getByText("redacted")).toHaveClass(
    "logs-tok",
  );
  const time = within(items[2] as HTMLElement).getByText(/^\d\d:\d\d:\d\d$/);
  expect(time).toHaveAttribute(
    "dateTime",
    new Date(now - 2 * MIN).toISOString(),
  );
  expect(screen.getByText("3 lines in the last hour.")).toHaveClass(
    "logs-lede",
  );
  // What the page holds is said once, at its foot.
  expect(
    screen.getByText(`Showing all 3 lines, newest first. ${FOOT}`),
  ).toBeVisible();
  expect(deletedClassesIn()).toEqual([]);
  expect(selectsOutOfSystem()).toEqual([]);
  // Nothing of the page before this one is left in it.
  expect(document.querySelector('[class*="lg-"]')).toBeNull();
  // The reader is the page: no box of the old pages is put round it.
  expect(document.querySelector(".logs")?.parentElement).toHaveAttribute(
    "id",
    "main",
  );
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
      `Showing 2 lines of 1,433: a sample of each pattern, newest first. ${FOOT}`,
    ),
  ).toBeVisible();
  expect(screen.getByText("1,433 lines in the last 24 hours.")).toBeVisible();
  cleanupAndOpen(
    "/logs?stream=11&range=24h",
    logs([event(now - MIN)], { truncated: true, matched: 2_000, cut: true }),
  );
  expect(
    await screen.findByText("More than 2,000 lines in the last 24 hours."),
  ).toBeVisible();
  expect(
    screen.getByText(
      `Showing the newest 1 line. There are more than Panoptes reads at once: choose an hour, or search. ${FOOT}`,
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
    await screen.findByText("1 line in the last 15 minutes that matches."),
  ).toBeVisible();

  fireEvent.click(within(level).getByRole("button", { name: "Warning" }));
  expect(window.location.search).toBe(
    "?stream=11&range=15m&q=timeout&level=error",
  );

  // Another service keeps the period and what narrows the lines.
  const other = within(tree()).getByRole("link", { name: /^db/ });
  expect(other).toHaveAttribute(
    "href",
    "/logs?stream=12&range=15m&q=timeout&level=error",
  );
  fireEvent.click(other);
  expect(
    await screen.findByText(
      `No line matches. Clear a filter, or choose a longer period. ${FOOT}`,
    ),
  ).toBeInTheDocument();
  expect(fetched.to("GET /api/streams/12/logs")).toHaveLength(1);
  expect(
    screen.getByRole("heading", { level: 1, name: "db on nas" }),
  ).toBeVisible();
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

test("a finger chooses the hour from a list, since a bar is narrower than a fingertip", async () => {
  open("/logs?stream=11", logs([event(Date.now())]));
  const strip = await screen.findByRole("group", { name: "Lines each hour" });
  const pick = screen.getByRole("combobox", { name: "Read only one hour" });
  const options = within(pick).getAllByRole("option");
  expect(options[0]).toHaveTextContent("Every hour");
  // The hours the bars are of, newest first, each said as its bar says it.
  const bars = within(strip).getAllByRole("button");
  expect(options.slice(1).map((option) => option.textContent)).toEqual(
    bars.map((bar) => bar.getAttribute("aria-label")).reverse(),
  );
  // One reading of the clock: two could fall either side of a millisecond.
  const now = Date.now();
  const current = now - (now % H);
  const chosen = current - 3 * H;
  fireEvent.change(pick, { target: { value: String(chosen) } });
  expect(window.location.search).toBe(
    `?stream=11&from=${String(chosen)}&to=${String(chosen + H - 1)}`,
  );
  await waitFor(() => {
    expect(bars[20]).toHaveAttribute("aria-pressed", "true");
  });
  expect(pick).toHaveValue(String(chosen));
  fireEvent.change(pick, { target: { value: "" } });
  expect(window.location.search).toBe("?stream=11");
  // Shown only where the pointer is a finger, and then a 44 px target as
  // every select is.
  const css = style.replace(/\/\*[\s\S]*?\*\//g, "").replace(/\s+/g, " ");
  expect(css).toMatch(/\.logs-hour \{ display: none; \}/);
  expect(css).toMatch(
    /@media \(pointer: coarse\) \{[^@]*\.logs-hour \{ display: grid;/,
  );
});

test("a bar of the chart reads only its hour, and a second press shows everything", async () => {
  const fetched = open("/logs?stream=11", logs([event(Date.now())]));
  await screen.findByRole("list", { name: "Lines, newest first" });
  const strip = await screen.findByRole("group", { name: "Lines each hour" });
  const bars = within(strip).getAllByRole("button");
  expect(bars).toHaveLength(24);
  // One reading of the clock: two could fall either side of a millisecond.
  const now = Date.now();
  const current = now - (now % H);
  const chosen = current - 3 * H;
  const bar = bars[20] as HTMLElement;
  expect(bar).toHaveAccessibleName(
    // The hub's hours begin on UTC's, at :30 or :45 in some zones.
    expect.stringMatching(/^\d\d:\d\d to \d\d:\d\d, 2,100 lines$/),
  );
  // The pointer is shown what a screen reader is told.
  expect(bar.dataset.tip).toBe(bar.getAttribute("aria-label"));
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
  expect(live()).toHaveAttribute("aria-disabled", "true");
  expect(screen.getByText(/^Only \d\d:\d\d to \d\d:\d\d\.$/)).toBeVisible();
  fireEvent.click(
    within(screen.getByRole("group", { name: "Lines each hour" })).getAllByRole(
      "button",
    )[20] as HTMLElement,
  );
  expect(window.location.search).toBe("?stream=11");
});

test("an hour not read has no bar, and a quiet one a hairline", async () => {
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
  expect(bars[1]?.querySelector("i")).toHaveStyle({ height: "2%" });
  expect(bars[23]?.querySelector("i")).toHaveStyle({ height: "100%" });
  expect(
    await screen.findByText(
      `No lines in this period. Choose a longer one, or another hour. ${FOOT}`,
    ),
  ).toBeVisible();
});

test("a chart that cannot be read is left out and the lines are still shown", async () => {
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
  expect(screen.getByText("1 line from 13:57:17 to 14:07:17.")).toBeVisible();
  // A window in the past cannot be followed live, and pressing does nothing.
  expect(live()).toHaveAttribute("aria-disabled", "true");
  expect(live()).toHaveAccessibleDescription(/waits until the whole period/);
  fireEvent.click(live());
  expect(window.location.search).toBe(
    `?stream=11&from=${String(from)}&to=${String(to)}`,
  );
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
      `No lines in this period. Choose a longer one, or another hour. The source may no longer keep lines this old. ${FOOT}`,
    ),
  ).toBeInTheDocument();
});

test("with no service chosen the page asks for one", async () => {
  const fetched = open("/logs", logs([]));
  expect(
    await screen.findByText("Choose a service to read its lines."),
  ).toBeInTheDocument();
  expect(screen.getByRole("heading", { level: 1, name: "Logs" })).toBeVisible();
  await within(tree()).findByRole("link", { name: /^app/ });
  expect(fetched.to("GET /api/streams/11/logs")).toHaveLength(0);
  expect(fetched.to("GET /api/streams/11/hours")).toHaveLength(0);
  expect(screen.queryByRole("region", { name: "Log lines" })).toBeNull();
  // Nothing to set a period, a view or a search for yet.
  expect(screen.queryByRole("group", { name: "Period" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Follow live" })).toBeNull();
  expect(
    screen.queryByRole("searchbox", { name: "Search these lines" }),
  ).toBeNull();
  expect(deletedClassesIn()).toEqual([]);
});

test("with no services at all it says so, and where to add one", async () => {
  stubApi(
    signedInRoutes({
      "GET /api/sources/streams": pickerSources([]),
    }),
  );
  window.history.replaceState(null, "", "/logs");
  render(<App />);
  expect(
    await screen.findByText("There are no services to read yet."),
  ).toBeVisible();
  expect(tree()).toHaveTextContent(
    "No services yet. Add a host to read its logs.",
  );
  expect(
    within(tree()).getByRole("link", { name: "Add a host" }),
  ).toHaveAttribute("href", "/hosts");
});

// The hosts as the list of services reads them, with each service's lines in
// the last hour.
function rated(): Reply {
  return {
    body: {
      sources: [
        {
          id: 1,
          name: "web-1",
          kind: "docker_agent",
          enabled: true,
          learning_until_ms: 0,
          streams: [
            { id: 11, name: "app", gone: false, events_per_hour: 1480 },
            { id: 12, name: "caddy", gone: false, events_per_hour: 1 },
            { id: 13, name: "old-scanner", gone: true, events_per_hour: 0 },
          ],
        },
        {
          id: 2,
          name: "db-1",
          kind: "docker_agent",
          enabled: true,
          learning_until_ms: 0,
          streams: [
            { id: 21, name: "postgres", gone: false, events_per_hour: 96 },
          ],
        },
        // A host with nothing on it has no place in the list, nor has one
        // whose services are all gone.
        {
          id: 3,
          name: "empty-1",
          kind: "docker_agent",
          enabled: true,
          learning_until_ms: 0,
          streams: [],
        },
        {
          id: 4,
          name: "retired-1",
          kind: "docker_agent",
          enabled: true,
          learning_until_ms: 0,
          streams: [
            { id: 41, name: "one-off", gone: true, events_per_hour: 0 },
          ],
        },
      ],
    },
  };
}

test("opened again, the services are the last list at once, and stay if the read fails", async () => {
  const routes = (list: Reply) =>
    signedInRoutes({
      "GET /api/sources/streams": list,
      "GET /api/streams/21/logs": logs([]),
      "GET /api/streams/21/hours": hours(),
    });
  stubApi(routes(rated()));
  window.history.replaceState(null, "", "/logs?stream=21&range=24h");
  render(<App />);
  await screen.findByRole("navigation", { name: "Services" });
  await within(tree()).findByRole("list", { name: "web-1" });
  cleanup();

  stubApi(routes({ status: 500, body: { detail: "Busy." } }));
  window.history.replaceState(null, "", "/logs?stream=21&range=24h");
  render(<App />);
  await screen.findByRole("navigation", { name: "Services" });
  expect(within(tree()).getByRole("list", { name: "web-1" })).toBeVisible();
  expect(within(tree()).queryByText("Reading the services.")).toBeNull();
  await waitFor(() => {
    expect(within(tree()).queryByRole("alert")).toBeNull();
  });
});

test("the services are listed under their hosts, each with its lines an hour", async () => {
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/sources/streams": rated(),
      "GET /api/streams/21/logs": logs([]),
      "GET /api/streams/21/hours": hours(),
    }),
  );
  window.history.replaceState(
    null,
    "",
    "/logs?stream=21&range=24h&view=patterns",
  );
  render(<App />);
  await screen.findByRole("navigation", { name: "Services" });
  const web = await within(tree()).findByRole("list", { name: "web-1" });
  // Asked of the hub with the rates, which the other pickers do without.
  expect(fetched.calls.map((c) => c.path)).toContain(
    "/api/sources/streams?rates=1",
  );
  const links = within(web).getAllByRole("link");
  expect(links.map((a) => a.textContent)).toEqual([
    "app1,480 lines an hour",
    "caddy1 line an hour",
  ]);
  // A gone container's logs cannot be read, so it is not offered.
  expect(within(tree()).queryByText("old-scanner")).toBeNull();
  expect(within(tree()).queryByText("retired-1")).toBeNull();
  // The words that say what the figure counts are for a screen reader.
  expect(
    within(links[0] as HTMLElement).getByText("lines an hour"),
  ).toHaveClass("sr");
  const db = within(tree()).getByRole("list", { name: "db-1" });
  const chosen = within(db).getByRole("link", { name: /^postgres/ });
  expect(chosen).toHaveAttribute("aria-current", "true");
  expect(links[0]).not.toHaveAttribute("aria-current");
  // A link keeps the period and the view.
  expect(links[0]).toHaveAttribute(
    "href",
    "/logs?stream=11&range=24h&view=patterns",
  );
  expect(within(tree()).queryByText("empty-1")).toBeNull();
  expect(
    screen.getByRole("heading", { level: 1, name: "postgres on db-1" }),
  ).toBeVisible();

  // The box narrows the list by a service's name, or by a host's.
  const find = within(tree()).getByRole("searchbox", {
    name: "Find a service",
  });
  fireEvent.input(find, { target: { value: " CAD" } });
  expect(
    within(tree())
      .getAllByRole("link")
      .map((a) => a.textContent),
  ).toEqual(["caddy1 line an hour"]);
  expect(within(tree()).queryByText("db-1")).toBeNull();
  fireEvent.input(find, { target: { value: "db-" } });
  expect(
    within(tree())
      .getAllByRole("link")
      .map((a) => a.textContent),
  ).toEqual(["postgres96 lines an hour"]);
  fireEvent.input(find, { target: { value: "nothing like it" } });
  expect(within(tree()).queryAllByRole("link")).toHaveLength(0);
  expect(
    within(tree()).getByText("No service or host by that name."),
  ).toBeVisible();
});

test("an address that names a gone service says so, reads nothing and offers the others", async () => {
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/sources/streams": rated(),
    }),
  );
  window.history.replaceState(null, "", "/logs?stream=13&range=24h");
  render(<App />);
  expect(
    await screen.findByRole("heading", {
      level: 1,
      name: "old-scanner on web-1",
    }),
  ).toBeVisible();
  const said = screen.getByText(
    /^Its container is gone, and its logs can no longer be read\./,
  );
  expect(said).toHaveTextContent(
    "Its container is gone, and its logs can no longer be read. Choose another service, or see what Panoptes knows of it.",
  );
  expect(
    within(said).getByRole("link", { name: "Choose another service" }),
  ).toHaveAttribute("href", "/logs");
  expect(
    within(said).getByRole("link", { name: "what Panoptes knows of it" }),
  ).toHaveAttribute("href", "/hosts/1/services/13");
  expect(document.title).toContain("Logs of old-scanner on web-1");
  // Nothing to read, and so nothing to set a period or a search for.
  expect(screen.queryByRole("region", { name: "Log lines" })).toBeNull();
  expect(screen.queryByRole("group", { name: "Period" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Follow live" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
  // The list beside it holds the others, and none is marked as chosen.
  expect(
    within(tree())
      .getAllByRole("link")
      .map((a) => a.textContent),
  ).toEqual([
    "app1,480 lines an hour",
    "caddy1 line an hour",
    "postgres96 lines an hour",
  ]);
  expect(tree().querySelector('[aria-current="true"]')).toBeNull();
  fireEvent.click(
    within(said).getByRole("link", { name: "Choose another service" }),
  );
  expect(
    await screen.findByText("Choose a service to read its lines."),
  ).toBeVisible();
  // The hub was asked nothing of it: the read waits for the services, which
  // say that it is gone.
  expect(
    fetched.calls.filter((c) => c.path.startsWith("/api/streams/13/")),
  ).toHaveLength(0);
});

test("a phone's picker leaves gone services out, but names the one the address chose", async () => {
  stubNarrow();
  stubApi(
    signedInRoutes({
      "GET /api/sources/streams": rated(),
    }),
  );
  window.history.replaceState(null, "", "/logs?stream=13");
  render(<App />);
  const chosen = await screen.findByRole("option", {
    name: "old-scanner (gone)",
  });
  const picker = screen.getByLabelText("Service");
  expect(picker).toHaveValue("13");
  expect(chosen.parentElement).toBe(picker);
  expect(
    within(picker)
      .getAllByRole("group")
      .map((g) => [
        g.getAttribute("label"),
        ...within(g)
          .getAllByRole("option")
          .map((o) => o.textContent),
      ]),
  ).toEqual([
    ["web-1", "app", "caddy"],
    ["db-1", "postgres"],
  ]);
  expect(
    screen.getByText(/^Its container is gone, and its logs can no longer/),
  ).toBeVisible();
});

test("a hub whose services are all gone has none to read", async () => {
  stubApi(
    signedInRoutes({
      "GET /api/sources/streams": pickerSources([
        {
          id: 1,
          name: "nas",
          kind: "docker_local",
          streams: [{ id: 11, name: "one-off", gone: true }],
        },
      ]),
    }),
  );
  window.history.replaceState(null, "", "/logs");
  render(<App />);
  expect(
    await screen.findByText("There are no services to read yet."),
  ).toBeVisible();
  expect(tree()).toHaveTextContent(
    "No services yet. Add a host to read its logs.",
  );
});

test("the lines are asked for once the services are known, and the reader stands meanwhile", async () => {
  let answer: () => void = () => undefined;
  const known = new Promise<void>((resolve) => {
    answer = resolve;
  });
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/sources/streams": { ...pickerSources(), after: known },
      "GET /api/streams/11/logs": logs([event(Date.now(), { text: "shown" })]),
      "GET /api/streams/11/hours": hours(),
    }),
  );
  window.history.replaceState(null, "", "/logs?stream=11");
  render(<App />);
  expect(await screen.findByText("Reading the lines.")).toBeVisible();
  expect(screen.getByRole("group", { name: "Period" })).toBeVisible();
  expect(fetched.to("GET /api/streams/11/logs")).toHaveLength(0);
  expect(fetched.to("GET /api/streams/11/hours")).toHaveLength(0);
  answer();
  expect(await screen.findByText("shown")).toBeVisible();
  expect(fetched.to("GET /api/streams/11/logs")).toHaveLength(1);
});

test("a service chosen far down the list is brought into view", async () => {
  const shown: Element[] = [];
  Element.prototype.scrollIntoView = function (this: Element) {
    shown.push(this);
  };
  try {
    open("/logs?stream=12", logs([]));
    await screen.findByRole("navigation", { name: "Services" });
    await waitFor(() => {
      expect(shown.at(-1)).toBe(
        within(tree()).getByRole("link", { name: /^db/ }),
      );
    });
  } finally {
    Reflect.deleteProperty(Element.prototype, "scrollIntoView");
  }
});

test("another service lets go of the hour and the pattern, which were the last one's", async () => {
  const now = Date.now();
  const hour = now - (now % H) - 2 * H;
  open(
    `/logs?stream=11&from=${String(hour)}&to=${String(hour + H - 1)}&only=1&pattern=${"d".repeat(32)}`,
    logs([]),
  );
  await screen.findByRole("navigation", { name: "Services" });
  const other = await within(tree()).findByRole("link", { name: /^db/ });
  expect(other).toHaveAttribute("href", "/logs?stream=12&only=1");
  // A step in the history, so that Back returns to the service before.
  const before = window.history.length;
  fireEvent.click(other);
  expect(window.location.search).toBe("?stream=12&only=1");
  expect(window.history.length).toBe(before + 1);
});

test("a list of services that cannot be read says so, with a way to try again", async () => {
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/sources/streams": [
        {
          status: 500,
          body: { detail: "The hub could not read its database." },
        },
        pickerSources(),
      ],
      "GET /api/streams/11/logs": logs([event(Date.now(), { text: "shown" })]),
      "GET /api/streams/11/hours": hours(),
    }),
  );
  window.history.replaceState(null, "", "/logs?stream=11");
  render(<App />);
  await screen.findByRole("navigation", { name: "Services" });
  expect(
    await within(tree()).findByText("The hub could not read its database."),
  ).toHaveAttribute("role", "alert");
  // The lines are read whatever became of the list.
  expect(await screen.findByText("shown")).toBeVisible();
  expect(screen.getByRole("heading", { level: 1, name: "Logs" })).toBeVisible();
  fireEvent.click(within(tree()).getByRole("button", { name: "Try again" }));
  expect(
    await screen.findByRole("heading", { level: 1, name: "app on nas" }),
  ).toBeVisible();
  expect(fetched.to("GET /api/sources/streams")).toHaveLength(2);
});

test("where there is no room for the list the services are a picker", async () => {
  stubNarrow();
  const fetched = open("/logs", logs([event(Date.now(), { text: "shown" })]));
  const picker = await screen.findByLabelText("Service");
  expect(screen.queryByRole("navigation", { name: "Services" })).toBeNull();
  expect(picker).toHaveValue("");
  expect(
    within(picker).getByRole("option", { name: "Choose a service" }),
  ).toBeInTheDocument();
  const group = await within(picker).findByRole("group", { name: "nas" });
  expect(
    within(group)
      .getAllByRole("option")
      .map((o) => o.textContent),
  ).toEqual(["app", "db"]);
  expect(selectsOutOfSystem()).toEqual([]);
  fireEvent.change(picker, { target: { value: "11" } });
  expect(window.location.search).toBe("?stream=11");
  expect(await screen.findByText("shown")).toBeVisible();
  expect(screen.getByLabelText("Service")).toHaveValue("11");
  expect(
    within(screen.getByLabelText("Service")).queryByRole("option", {
      name: "Choose a service",
    }),
  ).toBeNull();
  expect(fetched.to("GET /api/streams/11/logs")).toHaveLength(1);
});

test("a service the list does not hold is still chosen by its number", async () => {
  stubNarrow();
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
    await screen.findByRole("option", { name: "Service 77" }),
  ).toBeInTheDocument();
  expect(screen.getByLabelText("Service")).toHaveValue("77");
  expect(screen.getByRole("heading", { level: 1, name: "Logs" })).toBeVisible();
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
  const fetched = open("/logs?stream=11", { hang: true });
  await screen.findByText("Reading the lines.");
  // The lines are asked for once the services are known.
  await waitFor(() => {
    expect(fetched.to("GET /api/streams/11/logs")).toHaveLength(1);
  });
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
  const find = screen.getByRole("searchbox", { name: "Find a service" });
  find.focus();
  fireEvent.keyDown(find, { key: "/" });
  expect(find).toHaveFocus();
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
  expect(live()).toHaveAttribute("aria-pressed", "false");
  expect(live()).not.toHaveAttribute("aria-disabled");
  fireEvent.click(live());
  expect(window.location.search).toBe("?stream=11&live=1");
  expect(live()).toHaveAttribute("aria-pressed", "true");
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
  expect(screen.getByText("2 lines in the last hour.")).toBeVisible();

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

  fireEvent.click(live());
  expect(window.location.search).toBe("?stream=11");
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
  expect(
    screen.getByText(
      "3 lines in the last hour come down to 2 patterns. 1 of them belongs to an open issue.",
    ),
  ).toBeVisible();
  const rows = screen.getAllByRole("row").slice(1);
  const cell = (row: Element | undefined, name: string) =>
    row?.querySelector(`td.${name}`)?.textContent;
  expect(rows.map((r) => cell(r, "pattern"))).toEqual([
    "WARNING: disk at n",
    "vacuum began",
  ]);
  // The disk pattern counts both its lines, keeps when it was first seen, and
  // takes the higher level.
  expect(cell(rows[0], "lines")).toBe("2");
  expect(cell(rows[0], "seen")).toBe(
    seenWords(Date.now() - 40 * 24 * H, Date.now()),
  );
  expect(cell(rows[0], "level")).toBe("error");
  expect(cell(rows[1], "lines")).toBe("1");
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
      `Showing the newest 2,000 lines; older ones were dropped from this page. ${FOOT}`,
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
  await waitFor(() => {
    expect(live()).toHaveAttribute("aria-disabled", "true");
  });
  expect(live()).toHaveAttribute("aria-pressed", "false");
  expect(live()).toHaveAccessibleDescription(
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
  stubNarrow();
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
  const picker = await screen.findByLabelText("Service");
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

test("each line says what became of it in its margin and by its edge", async () => {
  open("/logs?stream=11", judged());
  await screen.findByRole("list", { name: "Lines, newest first" });
  const [fresh, known, harmless, disk, ignored] = lines();
  const margin = (line: HTMLElement | undefined) =>
    line?.querySelector(":scope > .made")?.textContent;
  expect(margin(fresh)).toBe("New, not yet judged");
  expect(fresh).toHaveClass("logline", "m-new");
  expect(margin(known)).toBe("Seen before, nothing new");
  expect(known).toHaveClass("m-known");
  expect(margin(harmless)).toBe("New, sent to the model, judged harmless");
  expect(harmless).toHaveClass("m-new");
  expect(margin(disk)).toBe("Part of: Disk nearly full");
  // Amber only for the issue that needs the owner.
  expect(disk).toHaveClass("m-needs");
  expect(disk).not.toHaveClass("m-issue");
  // An issue's margin is the way to it, outside the button that opens the
  // line.
  const link = within(disk as HTMLElement).getByRole("link", {
    name: "Part of: Disk nearly full",
  });
  expect(link).toHaveAttribute("href", "/issues/7");
  expect(opener(disk)).not.toContainElement(link);
  expect(margin(ignored)).toBe("Ignored by your rule: Routine connections");
  expect(ignored).toHaveClass("m-ignored");
  // Each has an edge, which its class colours.
  for (const line of lines()) {
    expect(line.querySelector(":scope > i")).toHaveAttribute(
      "aria-hidden",
      "true",
    );
  }
  // The sentence counts the patterns from the whole read, not the sample.
  expect(
    screen.getByText(
      "1,433 lines in the last hour come down to 4 patterns. 1 of them belongs to an open issue, and your rules ignore 97 % of the lines.",
    ),
  ).toHaveClass("logs-lede");
  expect(
    screen.getByText(/^Showing 5 lines of 1,433: a sample of each pattern/),
  ).toBeVisible();
  expect(deletedClassesIn()).toEqual([]);
});

test("a line opens in place with its pattern and what to do", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const fetched = open("/logs?stream=11", judged());
  await screen.findByRole("list", { name: "Lines, newest first" });
  const disk = opener(lines()[3]);
  expect(disk).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(disk);
  expect(disk).toHaveAttribute("aria-expanded", "true");
  expect(lines()[3]).toHaveClass("open");
  const opened = document.querySelector(".logs-detail") as HTMLElement;
  expect(within(opened).getByText("n")).toHaveClass("logs-tok");
  // With room for the margin, the opened line does not say it twice.
  expect(opened.querySelector(".logs-what")).toBeNull();
  expect(opened).toHaveTextContent(
    "This is the only line with this pattern in the last hour. The pattern was first seen today at 00:05.",
  );
  expect(
    within(opened).getByRole("link", { name: "Open the issue" }),
  ).toHaveAttribute("href", "/issues/7");
  expect(
    within(opened).getByRole("link", { name: "Add an ignore rule" }),
  ).toHaveAttribute("href", "/tuning/rules");
  expect(
    within(opened).getByRole("button", { name: "Copy the line" }),
  ).toBeInTheDocument();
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
  fireEvent.click(opener(lines()[4]));
  expect(screen.getByRole("link", { name: "Open the rule" })).toHaveAttribute(
    "href",
    "/tuning/rules",
  );
  // A second press closes the line again.
  fireEvent.click(opener(lines()[4]));
  expect(document.querySelector(".logs-detail")).toBeNull();
});

test("an opened line copies its text, as the hub redacted it", async () => {
  const written: string[] = [];
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: {
      writeText: (text: string) => {
        written.push(text);
        return Promise.resolve();
      },
    },
  });
  try {
    open("/logs?stream=11", judged());
    await screen.findByRole("list", { name: "Lines, newest first" });
    fireEvent.click(opener(lines()[3]));
    press("Copy the line");
    expect(await screen.findByText("Copied the line.")).toBeVisible();
    expect(written).toEqual(["WARNING: disk at 94%"]);
  } finally {
    Reflect.deleteProperty(navigator, "clipboard");
  }
});

test("on a phone a line is its time and text, and says the rest when opened", async () => {
  stubNarrow(true);
  open("/logs?stream=11", judged());
  await screen.findByRole("list", { name: "Lines, newest first" });
  const disk = lines()[3] as HTMLElement;
  expect(disk).toHaveClass("m-needs");
  expect(disk.querySelector(".level")).toBeNull();
  expect(disk.querySelector(".made")).toBeNull();
  expect(opener(disk)).toHaveTextContent(
    /^\d\d:\d\d:\d\dWARNING: disk at 94%$/,
  );
  fireEvent.click(opener(disk));
  const what = disk.querySelector(".logs-what") as HTMLElement;
  expect(what).toHaveTextContent("warningPart of: Disk nearly full");
  expect(
    within(what).getByRole("link", { name: "Part of: Disk nearly full" }),
  ).toHaveAttribute("href", "/issues/7");
});

test("the rule a line leads to opens a page the app knows", async () => {
  open("/logs?stream=11", judged());
  await screen.findByRole("list", { name: "Lines, newest first" });
  fireEvent.click(opener(lines()[4]));
  fireEvent.click(screen.getByRole("link", { name: "Open the rule" }));
  expect(window.location.pathname).toBe("/tuning/rules");
  expect(
    await screen.findByRole("region", { name: "Ignore rules" }),
  ).toBeInTheDocument();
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
  expect(screen.getByText(RAN_OUT)).toHaveClass("logs-foot");
  cleanup();
  open("/logs?stream=11", judged());
  await screen.findByRole("list", { name: "Lines, newest first" });
  expect(screen.queryByText(RAN_OUT)).toBeNull();
});

test("only what is new or part of an issue is asked of the hub", async () => {
  const fetched = open("/logs?stream=11", judged());
  await screen.findByRole("list", { name: "Lines, newest first" });
  const only = () =>
    screen.getByRole("button", {
      name: "Only what is new or part of an issue",
    });
  expect(only()).toHaveAttribute("aria-pressed", "false");
  fireEvent.click(only());
  expect(window.location.search).toBe("?stream=11&only=1");
  await waitFor(() => {
    expect(fetched.to("GET /api/streams/11/logs")).toHaveLength(2);
  });
  expect(query(fetched.to("GET /api/streams/11/logs")[1] as Call).only).toBe(
    "1",
  );
  expect(only()).toHaveAttribute("aria-pressed", "true");
  fireEvent.click(only());
  expect(window.location.search).toBe("?stream=11");
});

test("the filters are chips that say whether they are on", async () => {
  open("/logs?stream=11", judged());
  await screen.findByRole("list", { name: "Lines, newest first" });
  const fold = screen.getByRole("button", { name: "Fold repeats" });
  expect(fold).toHaveAttribute("aria-pressed", "true");
  expect(fold).toHaveClass("chip", "on");
  const warning = screen.getByRole("button", { name: "Warning" });
  expect(warning).toHaveAttribute("aria-pressed", "false");
  expect(warning).toHaveClass("chip");
  expect(warning).not.toHaveClass("on");
});

test("the line of an issue leads to it from an amber chip", async () => {
  open("/logs?stream=11", judged());
  await screen.findByRole("list", { name: "Lines, newest first" });
  const link = screen.getByRole("link", { name: "Part of: Disk nearly full" });
  expect(link).toHaveClass("chip", "amber");
  expect(link.closest(".logline")).toHaveClass("m-needs");
  expect(ruleFor(".m-needs")).toMatch(/background: var\(--amber-wash-2\);/);
});

test("the line of an issue that does not need the owner leads to it from a plain chip", async () => {
  const reply = judged();
  open("/logs?stream=11", {
    body: {
      ...(reply.body as Body),
      issues: { "7": { name: "Slow query", level: 30, needs: false } },
    },
  });
  await screen.findByRole("list", { name: "Lines, newest first" });
  const link = screen.getByRole("link", { name: "Part of: Slow query" });
  expect(link).toHaveClass("chip");
  expect(link).not.toHaveClass("amber");
  expect(link.closest(".logline")).toHaveClass("m-issue");
});

test("a log line is never coloured by its level", () => {
  const found = rulesMatching(/\.logline/);
  expect(found.length).toBeGreaterThan(0);
  for (const { body } of found) expect(body).not.toMatch(/var\(--red/);
});

test("the services and the reader are two panels, with the chart and the lines set in", async () => {
  open("/logs?stream=11", judged());
  const list = await screen.findByRole("list", { name: "Lines, newest first" });
  const strip = await screen.findByRole("group", { name: "Lines each hour" });
  expect(tree()).toHaveClass("panel");
  const reader = list.closest(".panel");
  expect(reader).toContainElement(screen.getByRole("heading", { level: 1 }));
  expect(reader).not.toContainElement(tree());
  expect(list).toHaveClass("inset");
  expect(strip.closest(".inset")).toContainElement(
    screen.getByText("Nothing of note"),
  );
  // Its hosts are small headings, and the chosen service is on the ink.
  expect(within(tree()).getByText("nas")).toHaveClass("label");
  const chosen = ruleFor('.logs-tree li a[aria-current="true"]');
  expect(chosen).toMatch(/background: var\(--ink\);/);
  expect(chosen).toMatch(/color: var\(--on-ink\);/);
  press("Patterns");
  expect(screen.getByRole("table").closest(".inset")).not.toBeNull();
});

test("a line's edge says what became of it, and an ignored line has none", () => {
  const edge = (kind: string) => ruleFor(`.${kind} > i`);
  expect(edge("m-ignored")).toBe("");
  expect(edge("m-known")).toMatch(/background: var\(--d1\);/);
  expect(edge("m-new")).toMatch(/background: var\(--ink\);/);
  expect(edge("m-needs")).toMatch(/background: var\(--amber\);/);
});

// --- runs of the same line ---------------------------------------------------

// Five routine connections around a line that belongs to an issue, then two
// more, oldest first.
function repeated(at: number): Body[] {
  const conn = (ms: number) =>
    event(ms, {
      text: `connection authorized: user=app at ${String(ms)}`,
      pattern: CONN,
      made: { kind: "ignored", rule: 3 },
    });
  return [
    conn(at),
    conn(at + 20_000),
    conn(at + 40_000),
    conn(at + 60_000),
    conn(at + 80_000),
    event(at + 90_000, {
      level: 30,
      text: "WARNING: disk at 94%",
      pattern: DISK,
      made: { kind: "issue", issue: 7 },
    }),
    conn(at + 100_000),
    conn(at + 120_000),
  ];
}

function foldedReply(at: number): Reply {
  return logs(repeated(at), {
    rules: { "3": { note: "Routine connections" } },
    issues: { "7": { name: "Disk nearly full", level: 30, needs: true } },
  });
}

function run(): HTMLElement {
  return screen.getByRole("button", { name: /^5 lines from / });
}

test("a run of one pattern with one outcome folds into one row, which opens in place", async () => {
  const at = new Date().setHours(0, 0, 0, 0) + 22 * H + 38 * MIN;
  vi.useFakeTimers({ shouldAdvanceTime: true, now: at + 10 * MIN });
  open("/logs?stream=11", foldedReply(at));
  await screen.findByRole("list", { name: "Lines, newest first" });
  // Two connections, the issue's line, then the five folded into one row.
  const rows = lines();
  expect(rows).toHaveLength(4);
  expect(rows[2]).toHaveTextContent("WARNING: disk at 94%");
  const folded = rows[3] as HTMLElement;
  expect(folded).toHaveClass("logline", "logs-run", "m-ignored");
  // The newest line's time and text, then how many and when, read as words.
  const button = opener(folded);
  expect(button).toBe(run());
  expect(button).toHaveAttribute("aria-expanded", "false");
  expect(button).toHaveAccessibleName(
    "5 lines from 22:38 to 22:39, the newest: connection authorized: user=app at " +
      String(at + 80_000),
  );
  const many = within(button).getByText("×5, 22:38 to 22:39");
  expect(many).toHaveAttribute("aria-hidden", "true");
  expect(many).toHaveClass("chip");
  expect(folded.querySelector(":scope > .made")?.textContent).toBe(
    "Ignored by your rule: Routine connections",
  );
  // A line that belongs to an issue is never folded away.
  expect(opener(rows[2])).not.toHaveAttribute("aria-label");

  fireEvent.click(button);
  expect(run()).toHaveAttribute("aria-expanded", "true");
  const shown = lines();
  expect(shown).toHaveLength(9);
  // Its lines follow it in place, newest first, each one opening as any line.
  const inRun = shown.slice(4);
  inRun.forEach((li, k) => {
    expect(li).toHaveTextContent(
      `user=app at ${String(at + 80_000 - k * 20_000)}`,
    );
  });
  for (const li of inRun) expect(li).toHaveClass("logline", "in-run");
  fireEvent.click(opener(inRun[0]));
  expect(opener(lines()[4])).toHaveAttribute("aria-expanded", "true");

  fireEvent.click(run());
  expect(lines()).toHaveLength(4);
});

test("Fold repeats is on by default, goes into the address when off, and reads nothing again", async () => {
  const at = Date.now() - 10 * MIN;
  const fetched = open("/logs?stream=11", foldedReply(at));
  await screen.findByRole("list", { name: "Lines, newest first" });
  const chip = () => screen.getByRole("button", { name: "Fold repeats" });
  expect(chip()).toHaveAttribute("aria-pressed", "true");
  expect(chip()).toHaveClass("chip", "on");
  expect(lines()).toHaveLength(4);
  fireEvent.click(chip());
  expect(window.location.search).toBe("?stream=11&fold=0");
  expect(chip()).toHaveAttribute("aria-pressed", "false");
  expect(lines()).toHaveLength(8);
  expect(screen.queryByRole("button", { name: /^5 lines from / })).toBeNull();
  fireEvent.click(chip());
  expect(window.location.search).toBe("?stream=11");
  expect(lines()).toHaveLength(4);
  // Folding is the page's own: the hub is not asked again.
  expect(fetched.to("GET /api/streams/11/logs")).toHaveLength(1);
  // The patterns view has nothing to fold.
  press("Patterns");
  expect(screen.queryByRole("button", { name: "Fold repeats" })).toBeNull();
});

test("an address with fold=0 opens unfolded, and another service keeps it", async () => {
  open("/logs?stream=11&fold=0", foldedReply(Date.now() - 10 * MIN));
  await screen.findByRole("list", { name: "Lines, newest first" });
  expect(lines()).toHaveLength(8);
  expect(
    within(tree()).getByRole("link", { name: /^db/ }).getAttribute("href"),
  ).toBe("/logs?stream=12&fold=0");
});

test("a search folds what it finds, and lines read live join the run they continue", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const at = Date.now() - 10 * MIN;
  const conn = (ms: number) =>
    event(ms, {
      text: `connection authorized at ${String(ms)}`,
      pattern: CONN,
      made: { kind: "ignored", rule: 3 },
    });
  const fetched = open("/logs?stream=11&q=connection&live=1", [
    logs([conn(at), conn(at + 1_000), conn(at + 2_000)]),
    logs([conn(at + 3_000), conn(at + 4_000)]),
    logs([], { until_ns: ns(at + 4_000) }),
  ]);
  await screen.findByRole("list", { name: "Lines, newest first" });
  expect(query(fetched.to("GET /api/streams/11/logs")[0] as Call).q).toBe(
    "connection",
  );
  expect(lines()).toHaveLength(1);
  fireEvent.click(screen.getByRole("button", { name: /^3 lines from / }));
  await act(async () => {
    await vi.advanceTimersByTimeAsync(3_000);
  });
  // Still one row, now of five, and still open.
  const grown = await screen.findByRole("button", { name: /^5 lines from / });
  expect(grown).toHaveAttribute("aria-expanded", "true");
  expect(lines()).toHaveLength(6);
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
  expect(
    within(table)
      .getAllByRole("columnheader")
      .map((th) => th.textContent),
  ).toEqual([
    "Pattern",
    "Level",
    "Lines",
    "Share of the lines",
    "First seen",
    "What Panoptes made of it",
    "Its lines",
  ]);
  expect(rows[0]).toHaveTextContent("WARNING: disk at n");
  expect(rows[0]).toHaveTextContent("warning");
  expect(rows[0]).toHaveTextContent("today at 00:05");
  expect(
    within(rows[0] as HTMLElement).getByRole("link", {
      name: "Part of: Disk nearly full",
    }),
  ).toHaveAttribute("href", "/issues/7");
  expect(rows[0]).toHaveClass("m-needs");
  expect(rows[2]).toHaveTextContent("1,391");
  expect(rows[2]).toHaveClass("m-ignored");
  // The share is of every line read: 1,391 of 1,433.
  expect(rows[2]?.querySelector(".share i")).toHaveStyle({ width: "97.1%" });
  expect(within(rows[3] as HTMLElement).getByText("redacted")).toHaveClass(
    "logs-tok",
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

test("a day on which no hour held an issue that needs the owner has no amber, in the bars or under them", async () => {
  open("/logs?stream=11", logs([event(Date.now())]));
  await screen.findByRole("group", { name: "Lines each hour" });
  const legend = document.querySelector(".logs-legend") as HTMLElement;
  expect(
    [...legend.querySelectorAll("span")].map((s) => [
      s.querySelector("i")?.className ?? null,
      s.textContent,
    ]),
  ).toEqual([
    ["cap-error", "An error"],
    ["cap-warning", "A warning"],
    ["", "Nothing of note"],
    [null, "Choose a bar to read only that hour."],
  ]);
  expect(amberOrRedIn()).toEqual([]);
});

test("the strip caps an hour by the worst issue seen in it", async () => {
  // One reading of the clock: two could fall either side of a millisecond.
  const now = Date.now();
  const current = now - (now % H);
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
  expect(bars[23]).toHaveClass("cap-needs");
  expect(bars[23]).toHaveAccessibleName(/, the issue that needs you$/);
  expect(bars[22]).toHaveClass("cap-error");
  expect(bars[22]).toHaveAccessibleName(/, an error$/);
  expect(bars[21]).toHaveClass("cap-warning");
  expect(bars[21]).toHaveAccessibleName(/, a warning$/);
  expect(bars[20]?.className).toBe("");
  // The legend says what each colour is, and how to read an hour.
  const legend = document.querySelector(".logs-legend") as HTMLElement;
  expect(
    [...legend.querySelectorAll("span")].map((s) => [
      s.querySelector("i")?.className ?? null,
      s.textContent,
    ]),
  ).toEqual([
    ["cap-needs", "An issue that needs you"],
    ["cap-error", "An error"],
    ["cap-warning", "A warning"],
    ["", "Nothing of note"],
    [null, "Choose a bar to read only that hour."],
  ]);
  // A time under every third bar, for the eye; the bars name their own.
  const axis = document.querySelector(".logs-axis") as HTMLElement;
  expect(axis).toHaveAttribute("aria-hidden", "true");
  expect(axis.querySelectorAll("span")).toHaveLength(8);
});

// --- the page's styles --------------------------------------------------------

const OPEN = "/* Logs.";
const CLOSE = "/* Tuning.";
const own = style
  .slice(style.indexOf(OPEN), style.indexOf(CLOSE))
  .replace(/\/\*[\s\S]*?\*\//g, "")
  .replace(/\s+/g, " ");

// The body of the rule with exactly this selector list, outside any at-rule
// or inside one: the first found.
function rule(selectors: string): string {
  const at = own.indexOf(`${selectors} {`);
  if (at < 0) throw new Error(`no rule for ${selectors}`);
  return own.slice(at + selectors.length + 2, own.indexOf("}", at));
}

test("the page's styles are its own, in the section kept for them", () => {
  expect(style.indexOf(OPEN)).toBeGreaterThan(0);
  expect(own.length).toBeGreaterThan(1_000);
  // Nothing of the page before it.
  expect(style).not.toMatch(/\.lg-/);
});

test("a line keeps to one line until it is opened, and then wraps within its column", () => {
  expect(rule(".logline .text")).toMatch(/white-space: pre;/);
  expect(rule(".logline .text")).toMatch(/text-overflow: ellipsis;/);
  expect(rule(".logline.open .text")).toMatch(/white-space: pre-wrap;/);
  expect(rule(".logline.open .text")).toMatch(/overflow-wrap: anywhere;/);
  expect(rule(".logline")).toMatch(/minmax\(0, 1fr\)/);
  expect(rule(".logline > button")).toMatch(/font-family: var\(--mono\);/);
});

test("a folded run keeps its count beside its text, and its opened lines sit under it", () => {
  expect(rule(".logs-run > button")).toMatch(
    /grid-template-columns: 62px 54px minmax\(0, 1fr\) auto;/,
  );
  expect(rule(".logline .count")).toMatch(/white-space: nowrap;/);
  expect(rule(".logline.in-run > button")).toMatch(/padding-left: 16px;/);
  // Where what became of a line is under its text, it is set in with it.
  const narrow = own.slice(own.indexOf("@media (max-width: 1279px)"));
  expect(narrow).toMatch(/\.logline > \.made \{[^}]*padding: 0 0 9px 140px;/);
  expect(narrow).toMatch(
    /\.logline\.in-run > \.made \{ padding-left: 156px; \}/,
  );
  // On a phone the count goes under the text, which keeps the width.
  const phone = own.slice(own.indexOf("@media (max-width: 820px)"));
  expect(phone).toMatch(
    /\.logs-run > button \{ grid-template-columns: 62px minmax\(0, 1fr\); \}/,
  );
  expect(phone).toMatch(
    /\.logline \.count \{ grid-column: 2; justify-self: start;/,
  );
});

test("amber is only for what needs the owner, and a level has no colour", () => {
  expect(rule(".m-needs > i, .m-needs .pattern i")).toMatch(
    /background: var\(--amber\);/,
  );
  // The edge and the hour's bar; the way to the issue is the shared chip.
  expect(own.match(/var\(--amber(-ink)?\)/g)).toHaveLength(2);
  expect(own).not.toMatch(/var\(--red/);
  expect(rule(".logline time, .logline .level, .logs-patterns .level")).toMatch(
    /color: var\(--ink-3\);/,
  );
});

test("a long issue name is read whole in its chip wherever the line has room to grow", () => {
  // The shared chip cuts its words, so each of these undoes it.
  const wraps = /white-space: normal; overflow-wrap: anywhere;/;
  expect(
    rule(
      ".logs-what .made > .chip > span, .logline.open > .made > .chip > span, .logs-patterns .made > .chip > span",
    ),
  ).toMatch(wraps);
  // On two lines a pill's ends would cut into the words.
  expect(
    rule(
      ".logs-what .made > .chip, .logline.open > .made > .chip, .logs-patterns .made > .chip",
    ),
  ).toMatch(/border-radius: 14px;/);
  const narrow = own.slice(
    own.indexOf("@media (max-width: 1279px)"),
    own.indexOf("@media (max-width: 1080px)"),
  );
  expect(narrow).toMatch(
    /\.logline > \.made > \.chip \{ border-radius: 14px; \}/,
  );
  expect(narrow).toMatch(
    /\.logline > \.made > \.chip > span \{ white-space: normal; overflow-wrap: anywhere; \}/,
  );
});

test("the two search boxes have an edge that can be told from the page", () => {
  // They are fields as any other: the page sets their widths and no more.
  expect(style).toMatch(/\n\.input \{[^}]*border: 1px solid var\(--rim\);/);
  expect(own).not.toMatch(/\.logs-(find|search)[^{]*\{[^}]*border/);
  // The glass in the field is the shared search field's.
  expect(ruleFor(".search-field > .icon")).toMatch(/position: absolute;/);
  expect(ruleFor(".search-field > .input")).toMatch(/padding-left: 38px;/);
  expect(own).not.toMatch(/\.icon/);
});

test("the page's toggles keep their state under a forced palette and are touch-sized", () => {
  const forced = own.slice(own.indexOf("@media (forced-colors: active)"));
  expect(forced).toMatch(
    /\.logs-tree li a\[aria-current="true"\], \.logs \.btn\[aria-pressed="true"\], \.logs-hours button\[aria-pressed="true"\] \{ forced-color-adjust: none; background: Highlight; color: HighlightText; \}/,
  );
  const coarse = own.slice(
    own.indexOf("@media (pointer: coarse)"),
    own.indexOf("@media (forced-colors: active)"),
  );
  expect(coarse).toMatch(/\.logs-tree li a \{ min-height: 44px; \}/);
  expect(coarse).toMatch(/\.logline > button \{ min-height: 44px; \}/);
  // The chart's colours say what an hour held, so they are kept.
  expect(rule(".logs-hours i, .logs-legend i")).toMatch(
    /forced-color-adjust: none;/,
  );
});

test("under 1080 px the list gives way and the page scrolls as one", () => {
  const narrow = own.slice(own.indexOf("@media (max-width: 1080px)"));
  expect(narrow).toMatch(
    /\.logs \{ grid-template-columns: minmax\(0, 1fr\); height: auto; \}/,
  );
  expect(narrow).toMatch(
    /\.logs-reader \{ max-height: none; overflow: visible; \}/,
  );
  // The patterns keep their columns and scroll within their own box.
  expect(rule(".logs-scroll")).toMatch(/overflow-x: auto;/);
});
