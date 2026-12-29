import { render } from "@testing-library/preact";
import { vi } from "vitest";

import { App } from "../app";
import { pinClock, signedInRoutes, stubApi } from "../test-helpers";
import type { TimelineEvent } from "./model";

export const MIN = 60_000;
export const H = 60 * MIN;
export const NOW = new Date(2026, 11, 3, 22, 47).getTime();
export const MIDNIGHT = new Date(2026, 11, 3).getTime();
export const TODAY = `/api/events?since_ms=${String(MIDNIGHT)}`;
export const WINDOW = "/api/events/window";

const DB = { id: 1, name: "db-1" };
const PG = { id: 7, name: "postgres" };

export function issue(id: number, topic: string, overrides: object = {}) {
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

export const SPELL = {
  end_ms: NOW - 5 * MIN,
  exact: true,
  latest: true,
  worse_ms: [] as number[],
};

export function event(overrides: Partial<TimelineEvent>): TimelineEvent {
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

export const ALERT = event({
  kind: "alert_sent",
  at_ms: NOW - 7 * MIN,
  issue: issue(4, "Disk nearly full", { bucket: "needs" }),
  alert: { id: 2, sent_ms: NOW - 7 * MIN, channels: ["Phone"], more: 0 },
});
export const DISK = event({
  issue: issue(4, "Disk nearly full", {
    bucket: "needs",
    story_id: 1,
    summary: "The data volume is at 94 %.",
  }),
  spell: SPELL,
});
export const BACKUP = event({
  stream: { id: 8, name: "backup" },
  issue: issue(5, "Backup running far longer than usual", {
    bucket: "wait",
    story_id: 1,
  }),
  spell: SPELL,
});
export const UPDATE = event({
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
});
export const EVENING = [ALERT, DISK, BACKUP, UPDATE];

const SOURCES = {
  body: {
    sources: [
      { id: 1, name: "db-1", enabled: true },
      { id: 3, name: "Home Assistant", enabled: true },
      { id: 6, name: "old-1", enabled: false },
    ],
  },
};

// The list's answer, whose rows carry no spell.
export function listBody(events: TimelineEvent[], next: string | null = null) {
  return {
    body: {
      now_ms: NOW,
      since_ms: MIDNIGHT,
      kept_since_ms: NOW - 90 * 24 * H,
      next,
      events: events.map((e) => ({ ...e, spell: null })),
    },
  };
}

export function windowBody(
  events: TimelineEvent[],
  { cut = false, from = NOW - 24 * H, to = NOW } = {},
) {
  return {
    body: {
      now_ms: NOW,
      from_ms: from,
      to_ms: to,
      kept_since_ms: NOW - 90 * 24 * H,
      cut,
      hosts: [
        { id: 1, name: "db-1", network: "Office" },
        { id: 3, name: "Home Assistant", network: "Office" },
        { id: 5, name: "files-1", network: "Warehouse" },
      ],
      events,
    },
  };
}

// The window asked for, answered with the events of it: the hub gives back the
// two ends it was asked for.
export function windowOf(events: TimelineEvent[]) {
  return ({ path }: { path: string }) => {
    const query = new URLSearchParams(path.split("?")[1]);
    return windowBody(events, {
      from: Number(query.get("from_ms")),
      to: Number(query.get("to_ms")),
    });
  };
}

// A window of the browser this wide, for the media queries on its width.
export function stubWidth(px: number) {
  vi.stubGlobal(
    "matchMedia",
    vi.fn((query: string) => {
      const most = /max-width:\s*(\d+)px/.exec(query)?.[1];
      return {
        matches: most !== undefined && px <= Number(most),
        media: query,
        addEventListener: () => undefined,
        removeEventListener: () => undefined,
      };
    }),
  );
}

export function openTimeline(
  routes: Parameters<typeof stubApi>[0] = {},
  address = "/timeline",
) {
  pinClock(NOW);
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/sources": SOURCES,
      "GET /api/events": listBody(EVENING),
      [`GET ${WINDOW}`]: windowOf(EVENING),
      ...routes,
    }),
  );
  window.history.replaceState(null, "", address);
  render(<App />);
  return fetched;
}
