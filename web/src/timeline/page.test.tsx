import { fireEvent, render, screen, within } from "@testing-library/preact";
import { expect, test } from "vitest";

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
const MIDNIGHT = new Date(2026, 11, 3).getTime();
const DB = { id: 1, name: "db-1" };
const PG = { id: 7, name: "postgres" };
const TODAY = `/api/events?since_ms=${String(MIDNIGHT)}`;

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
    at_ms: NOW - H,
    until_ms: null,
    source: DB,
    stream: PG,
    issue: null,
    service: null,
    host: null,
    window: null,
    alert: null,
    spike: null,
    ...overrides,
  };
}

function body(events: TimelineEvent[], next: string | null = null) {
  return {
    body: {
      now_ms: NOW,
      since_ms: MIDNIGHT,
      kept_since_ms: NOW - 90 * 24 * H,
      next,
      events,
    },
  };
}

const EVENING = [
  event({
    kind: "alert_sent",
    at_ms: NOW - 7 * MIN,
    issue: issue(4, "Disk nearly full", { bucket: "needs" }),
    alert: { id: 2, sent_ms: NOW - 7 * MIN, channels: ["Phone"], more: 0 },
  }),
  event({
    at_ms: NOW - 217 * MIN,
    issue: issue(4, "Disk nearly full", {
      bucket: "needs",
      story_id: 1,
      summary: "The data volume is at 94 %.",
    }),
  }),
  event({
    at_ms: NOW - 217 * MIN,
    stream: { id: 8, name: "backup" },
    issue: issue(5, "Backup running far longer than usual", { story_id: 1 }),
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

const HOSTS = {
  body: {
    sources: [
      { id: 1, name: "db-1", enabled: true },
      { id: 3, name: "Home Assistant", enabled: true },
      { id: 6, name: "old-1", enabled: false },
    ],
  },
};

function open(routes: Parameters<typeof stubApi>[0], address = "/timeline") {
  pinClock(NOW);
  const fetched = stubApi(
    signedInRoutes({ "GET /api/sources": HOSTS, ...routes }),
  );
  window.history.replaceState(null, "", address);
  render(<App />);
  return fetched;
}

test("today's events, grouped by part of the day, with what is known now", async () => {
  open({ [`GET ${TODAY}`]: body(EVENING) });
  await screen.findByRole("heading", { level: 1, name: "Thursday so far" });
  expect(document.title).toBe("Timeline · Panoptes");
  expect(
    await screen.findByText(
      "4 things happened since midnight. One still needs you.",
    ),
  ).toBeVisible();
  const evening = screen.getByRole("region", { name: "This evening" });
  const rows = within(evening).getAllByRole("button", { expanded: false });
  expect(rows.map((row) => row.textContent)).toEqual([
    "Alert sentDisk nearly fullpostgres on db-1Delivered to Phone",
    "NewDisk nearly fullpostgres on db-1Needs you. Began together",
    "NewBackup running far longer than usualbackup on db-1Last seen 22:42. Began together",
  ]);
  expect(within(evening).getByText("Needs you. Began together")).toHaveClass(
    "evt-now",
    "needs",
  );
  const afternoon = screen.getByRole("region", { name: "This afternoon" });
  expect(afternoon).toHaveTextContent(
    "Home Assistant Core updated 2026.11.0 → 2026.12.0123 issues came and went with it",
  );
  expect(
    screen.getByRole("link", { name: "Timeline", current: "page" }),
  ).toBeInTheDocument();
  expect(deletedClassesIn()).toEqual([]);
});

test("a row opens in place to say more and lead on", async () => {
  open({ [`GET ${TODAY}`]: body(EVENING) });
  const row = await screen.findByRole("button", {
    name: /^NewDisk nearly full/,
  });
  fireEvent.click(row);
  expect(row).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByText("The data volume is at 94 %.")).toBeVisible();
  expect(screen.getByRole("link", { name: "Open the issue" })).toHaveAttribute(
    "href",
    "/issues/4",
  );
  expect(
    screen.getByRole("link", { name: "Read the logs from 19:05" }),
  ).toBeVisible();
});

test("the range, kind and host are chosen in the address, and the read follows", async () => {
  const fetched = open({
    [`GET ${TODAY}`]: body(EVENING),
    "GET /api/events": body([]),
  });
  await screen.findByRole("heading", { level: 1, name: "Thursday so far" });
  fireEvent.click(screen.getByRole("button", { name: "7 days" }));
  await screen.findByRole("heading", { level: 1, name: "The last 7 days" });
  fireEvent.click(screen.getByRole("button", { name: "Alerts" }));
  await screen.findByRole("option", { name: "db-1" });
  fireEvent.change(screen.getByLabelText("Host"), { target: { value: "1" } });
  expect(window.location.pathname + window.location.search).toBe(
    "/timeline?range=7d&kind=alerts&host=1",
  );
  await screen.findByText("Nothing of that kind happened there in this time.");
  const last = fetched.to("GET /api/events").at(-1)?.path ?? "";
  expect(last).toContain("kind=alerts");
  expect(last).toContain("source_id=1");
  // A host no longer watched is not offered.
  expect(
    within(screen.getByLabelText("Host"))
      .getAllByRole("option")
      .map((o) => o.textContent),
  ).toEqual(["All hosts", "db-1", "Home Assistant"]);
});

test("earlier rows are read on the owner's ask, from where the page ended", async () => {
  const fetched = open({
    [`GET ${TODAY}`]: body(EVENING.slice(0, 1), "1799.1"),
    [`GET ${TODAY}&cursor=1799.1`]: body(EVENING.slice(3)),
  });
  fireEvent.click(await screen.findByRole("button", { name: "Earlier" }));
  await screen.findByText(/Home Assistant Core updated/);
  expect(screen.getByText(/Disk nearly full/)).toBeVisible();
  expect(fetched.to(`GET ${TODAY}&cursor=1799.1`)).toHaveLength(1);
  expect(screen.queryByRole("button", { name: "Earlier" })).toBeNull();
});

test("text from a log is shown as text", async () => {
  open({
    [`GET ${TODAY}`]: body([
      event({ issue: issue(4, "<img src=x onerror=alert(1)>") }),
    ]),
  });
  await screen.findByText("<img src=x onerror=alert(1)>");
  expect(document.querySelector("img[src='x']")).toBeNull();
});

test("a day with nothing says so", async () => {
  open({ [`GET ${TODAY}`]: body([]) });
  await screen.findByText("Nothing has happened today.");
});

test("a service is shown within its host, with the way back to the whole host", async () => {
  open(
    {
      "GET /api/events": body([event({ issue: issue(4, "Disk nearly full") })]),
    },
    "/timeline?range=30d&host=1&service=7",
  );
  await screen.findByText(/Only postgres\./);
  expect(
    screen.getByRole("link", { name: "Show the whole host" }),
  ).toHaveAttribute("href", "/timeline?range=30d&host=1");
});
