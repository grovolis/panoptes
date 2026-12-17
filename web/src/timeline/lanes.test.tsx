import { fireEvent, render, screen, within } from "@testing-library/preact";
import { afterEach, expect, test, vi } from "vitest";

import { App } from "../app";
import {
  deletedClassesIn,
  pinClock,
  signedInRoutes,
  stubApi,
} from "../test-helpers";
import type { TimelineEvent } from "./model";

const MIN = 60_000;
const H = 60 * MIN;
const NOW = new Date(2026, 11, 3, 22, 47).getTime();
const DB = { id: 1, name: "db-1" };
const PG = { id: 7, name: "postgres" };
const WINDOW = `/api/events/window?from_ms=${String(NOW - 24 * H)}&to_ms=${String(NOW)}`;

afterEach(() => {
  window.localStorage.clear();
  vi.unstubAllGlobals();
});

// A window as narrow as a phone's.
function stubPhone() {
  vi.stubGlobal(
    "matchMedia",
    vi.fn((query: string) => ({
      matches: query === "(max-width: 820px)",
      media: query,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    })),
  );
}

function issue(id: number, topic: string, overrides: object = {}) {
  return {
    id,
    title: `ERROR ${topic}`,
    topic,
    bucket: null,
    reason: null,
    summary: null,
    last_seen_ms: NOW - 5 * MIN,
    resolved_ms: null,
    resolved_by: null,
    count: 1,
    story_id: null,
    ...overrides,
  };
}

function event(overrides: Partial<TimelineEvent>): TimelineEvent {
  return {
    kind: "issue_new",
    at_ms: NOW - 217 * MIN,
    until_ms: null,
    source: DB,
    stream: PG,
    issue: null,
    service: null,
    host: null,
    window: null,
    alert: null,
    spike: null,
    spell: null,
    ...overrides,
  };
}

const SPELL = {
  end_ms: NOW - 5 * MIN,
  exact: true,
  latest: true,
  worse_ms: [],
};

const EVENING = [
  event({
    kind: "alert_sent",
    at_ms: NOW - 7 * MIN,
    issue: issue(4, "Disk nearly full", { bucket: "needs" }),
    alert: { id: 2, sent_ms: NOW - 7 * MIN, channels: ["Phone"], more: 0 },
  }),
  event({
    issue: issue(4, "Disk nearly full", {
      bucket: "needs",
      summary: "The data volume is at 94 %.",
    }),
    spell: SPELL,
  }),
  event({
    stream: { id: 8, name: "backup" },
    issue: issue(5, "Backup running far longer than usual", { bucket: "wait" }),
    spell: SPELL,
  }),
  event({
    kind: "maintenance",
    at_ms: new Date(2026, 11, 3, 12, 8).getTime(),
    until_ms: new Date(2026, 11, 3, 12, 26).getTime(),
    source: { id: 3, name: "Home Assistant" },
    stream: null,
    window: {
      id: 9,
      words: "Home Assistant Core updated 2026.11.0 → 2026.12.0",
      began: 123,
      stopped: 123,
      still: 0,
      events: [],
      more_events: 0,
    },
  }),
];

const HOSTS = [
  { id: 1, name: "db-1", network: "Office" },
  { id: 3, name: "Home Assistant", network: "Office" },
  { id: 5, name: "files-1", network: "Warehouse" },
];

function body(
  events: TimelineEvent[],
  cut = false,
  from = NOW - 24 * H,
  to = NOW,
) {
  return {
    body: {
      now_ms: NOW,
      from_ms: from,
      to_ms: to,
      kept_since_ms: NOW - 90 * 24 * H,
      cut,
      hosts: HOSTS,
      events,
    },
  };
}

function open(
  routes: Parameters<typeof stubApi>[0],
  address = "/timeline?view=lanes",
) {
  pinClock(NOW);
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/sources": { body: { sources: [] } },
      "GET /api/events": {
        body: {
          now_ms: NOW,
          since_ms: 0,
          kept_since_ms: 0,
          next: null,
          events: [],
        },
      },
      ...routes,
    }),
  );
  window.history.replaceState(null, "", address);
  render(<App />);
  return fetched;
}

test("every host on one clock, quiet ones too, grouped by network", async () => {
  open({ [`GET ${WINDOW}`]: body(EVENING) });
  await screen.findByRole("heading", {
    level: 1,
    name: "Every host on one clock",
  });
  expect(screen.getByText("Yesterday 22:47 to today 22:47")).toBeVisible();
  expect(await screen.findByText("Warehouse")).toBeVisible();
  for (const name of ["db-1", "Home Assistant", "files-1"]) {
    expect(screen.getByRole("group", { name })).toBeInTheDocument();
  }
  expect(
    within(screen.getByRole("group", { name: "db-1" })).getAllByRole("button"),
  ).toHaveLength(3);
  expect(screen.getByText("123 issues")).toBeInTheDocument();
  expect(deletedClassesIn()).toEqual([]);
});

test("the page opens on what needs you, and says what was going on around it", async () => {
  open({ [`GET ${WINDOW}`]: body(EVENING) });
  const panel = await screen.findByRole("region", { name: "Chosen" });
  expect(
    within(panel).getByRole("heading", { level: 2, name: "Disk nearly full" }),
  ).toBeVisible();
  // The same words, summary and links as the list's opened row.
  expect(within(panel).getByText("The data volume is at 94 %.")).toBeVisible();
  expect(
    within(panel).getByRole("link", { name: "Open the issue" }),
  ).toHaveAttribute("href", "/issues/4");
  expect(
    within(panel).getByText("Since today 19:10, 3 h so far."),
  ).toBeVisible();
  expect(
    within(panel).getByRole("heading", {
      level: 3,
      name: "Going on around 19:10",
    }),
  ).toBeVisible();
  const around = within(panel).getByRole("button", {
    name: /^Same minute.*Backup running far longer than usual/,
  });
  fireEvent.click(around);
  expect(
    within(panel).getByRole("heading", {
      level: 2,
      name: "Backup running far longer than usual",
    }),
  ).toBeVisible();
});

test("a host opens to its services", async () => {
  open({ [`GET ${WINDOW}`]: body(EVENING) });
  const host = await screen.findByRole("button", { name: /^db-1/ });
  expect(host).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(host);
  expect(host).toHaveAttribute("aria-expanded", "true");
  expect(
    screen.getByRole("group", { name: "backup on db-1" }),
  ).toBeInTheDocument();
  expect(
    screen.getByRole("group", { name: "postgres on db-1" }),
  ).toBeInTheDocument();
});

test("the arrow keys move between marks and lanes", async () => {
  open({ [`GET ${WINDOW}`]: body(EVENING) });
  const db = await screen.findByRole("group", { name: "db-1" });
  const marks = within(db).getAllByRole("button");
  // One mark of a lane is in the tab order: the chosen one.
  expect(marks.filter((m) => m.tabIndex === 0)).toHaveLength(1);
  const chosen = marks.find((m) => m.tabIndex === 0);
  if (chosen === undefined) throw new Error("none in the tab order");
  chosen.focus();
  fireEvent.keyDown(chosen, { key: "ArrowRight" });
  expect(document.activeElement?.getAttribute("aria-label")).toBe(
    "Disk nearly full, postgres on db-1, 22:40",
  );
  fireEvent.keyDown(document.activeElement as Element, { key: "ArrowDown" });
  expect(document.activeElement?.getAttribute("aria-label")).toMatch(
    /Home Assistant Core updated/,
  );
});

test("the switch and the window are kept in the address, and the read follows", async () => {
  const fetched = open(
    {
      [`GET ${WINDOW}`]: body(EVENING),
      "GET /api/events/window": body([]),
    },
    "/timeline",
  );
  await screen.findByRole("heading", { level: 1, name: "Thursday so far" });
  fireEvent.click(screen.getByRole("button", { name: "Lanes" }));
  await screen.findByRole("heading", {
    level: 1,
    name: "Every host on one clock",
  });
  expect(window.location.search).toBe("?view=lanes");
  fireEvent.click(screen.getByRole("button", { name: "7 days" }));
  expect(window.location.search).toBe("?view=lanes&span=168");
  // With nothing chosen, zooming keeps the middle of the window.
  fireEvent.click(screen.getByRole("button", { name: "Zoom in" }));
  expect(window.location.search).toBe(
    `?view=lanes&span=72&to=${String(NOW - 48 * H)}`,
  );
  fireEvent.click(screen.getByRole("button", { name: "Earlier" }));
  expect(window.location.search).toBe(
    `?view=lanes&span=72&to=${String(NOW - 84 * H)}`,
  );
  await screen.findByText(/to Monday 10:47$/);
  const last = fetched.to("GET /api/events/window").at(-1)?.path ?? "";
  expect(last).toContain(`to_ms=${String(NOW - 84 * H)}`);
  // The choice is kept on this device, until the list is chosen again.
  expect(window.localStorage.getItem("panoptes.timeline")).toBe("lanes");
  fireEvent.click(screen.getByRole("button", { name: "List" }));
  await screen.findByRole("heading", { level: 1, name: "Thursday so far" });
  expect(window.location.search).toBe("");
  expect(window.localStorage.getItem("panoptes.timeline")).toBeNull();
});

test("an empty window and a cut one say so", async () => {
  open({ [`GET ${WINDOW}`]: body([], true) });
  await screen.findByText("Nothing happened on any host in this window.");
  expect(
    screen.getByText(
      "Not everything is drawn in this window. Zoom in, or open the list.",
    ),
  ).toBeVisible();
  expect(
    screen.getByText("Choose anything to see what else was going on."),
  ).toBeVisible();
});

test("text from a log is shown as text", async () => {
  open({
    [`GET ${WINDOW}`]: body([
      event({
        issue: issue(4, "<img src=x onerror=alert(1)>", { bucket: "needs" }),
        spell: SPELL,
      }),
    ]),
  });
  await screen.findByRole("heading", {
    level: 2,
    name: "<img src=x onerror=alert(1)>",
  });
  expect(document.querySelector("img[src='x']")).toBeNull();
});

test("on a phone the lanes run down the page, a column for each host", async () => {
  stubPhone();
  // A week asked for on a wide window is a day on a phone.
  const fetched = open(
    { [`GET ${WINDOW}`]: body(EVENING) },
    "/timeline?view=lanes&span=168",
  );
  await screen.findByText(
    "Newest at the top. Tap anything to see what else was going on.",
  );
  expect(
    await screen.findByRole("group", { name: "files-1" }),
  ).toBeInTheDocument();
  expect(fetched.to(`GET ${WINDOW}`)).toHaveLength(1);
  expect(screen.queryByRole("button", { name: "Zoom in" })).toBeNull();
  expect(screen.queryByRole("button", { name: "7 days" })).toBeNull();
  // The disk is chosen, and its card is under the columns.
  const panel = screen.getByRole("region", { name: "Chosen" });
  expect(
    within(panel).getByRole("heading", { level: 2, name: "Disk nearly full" }),
  ).toBeVisible();
  // A host's name opens it: its services become the columns.
  fireEvent.click(
    screen.getByRole("button", { name: "db-1: show its services" }),
  );
  expect(
    screen.getByRole("group", { name: "backup on db-1" }),
  ).toBeInTheDocument();
  expect(screen.queryByRole("group", { name: "files-1" })).toBeNull();
  fireEvent.click(
    within(screen.getByRole("group", { name: "backup on db-1" })).getByRole(
      "button",
    ),
  );
  expect(
    within(panel).getByRole("heading", {
      level: 2,
      name: "Backup running far longer than usual",
    }),
  ).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "All hosts" }));
  expect(screen.getByRole("group", { name: "files-1" })).toBeInTheDocument();
});
