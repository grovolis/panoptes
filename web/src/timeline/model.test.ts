import { expect, test } from "vitest";

import {
  addressOf,
  choiceOf,
  eventRow,
  eventsPath,
  groupOf,
  headingOf,
  ledeOf,
  type TimelineEvent,
} from "./model";

const MIN = 60_000;
const H = 60 * MIN;
// A Thursday evening in the browser's own zone.
const NOW = new Date(2026, 11, 3, 22, 47).getTime();
const DB = { id: 1, name: "db-1" };
const PG = { id: 7, name: "postgres" };

function issue(overrides: Partial<TimelineEvent["issue"] & object> = {}) {
  return {
    id: 4,
    title: "WARNING disk usage at <n>%",
    topic: "Disk nearly full",
    bucket: null,
    reason: null,
    summary: "The data volume is at 94 %.",
    last_seen_ms: NOW - 5 * MIN,
    resolved_ms: null,
    resolved_by: null,
    count: 44,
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

test("an issue that needs the owner is amber, and leads to it and its logs", () => {
  const row = eventRow(
    event({ issue: issue({ bucket: "needs", reason: "new" }) }),
    0,
  );
  expect(row).toMatchObject({
    kind: "needs",
    word: "New",
    name: "Disk nearly full",
    where: "postgres on db-1",
    now: "Needs you",
    nowNeeds: true,
    detail: "The data volume is at 94 %.",
  });
  expect(row?.links.map((link) => link.words)).toEqual([
    "Open the issue",
    "Read the logs from 21:42",
  ]);
  expect(row?.links[1]?.href).toBe(
    `/logs?stream=7&from=${String(NOW - H - 5 * MIN)}&to=${String(NOW - H + 5 * MIN)}`,
  );
});

test("what is known of an issue now", () => {
  const words = (e: Partial<TimelineEvent>) => eventRow(event(e), 0)?.now;
  expect(words({ issue: issue() })).toBe("Last seen 22:42");
  expect(words({ issue: issue(), until_ms: NOW - 25 * MIN })).toBe(
    "Resolved after 35 min",
  );
  expect(
    words({ kind: "issue_resolved", issue: issue({ resolved_by: "owner" }) }),
  ).toBe("Resolved by you");
  expect(
    words({
      kind: "issue_resolved",
      issue: issue({ resolved_by: "assistant" }),
    }),
  ).toBe("Resolved by an assistant");
  expect(words({ kind: "issue_resolved", issue: issue() })).toBe(
    "Stopped by itself",
  );
});

test("every other kind in Today's words", () => {
  const named = (e: Partial<TimelineEvent>) => {
    const row = eventRow(event({ ...e }), 0);
    return row === null ? null : [row.word, row.name, row.now];
  };
  expect(
    named({
      kind: "service_updated",
      service: { image: "x", from: "2026.11.0", to: "2026.12.0" },
    }),
  ).toEqual([
    "Updated",
    "postgres on db-1 moved to 2026.12.0",
    "From 2026.11.0",
  ]);
  expect(
    named({
      kind: "service_new",
      service: { image: "x", from: null, to: null },
    }),
  ).toEqual(["New service", "postgres appeared on db-1", null]);
  expect(
    named({
      kind: "host_back",
      stream: null,
      host: { issue_id: null, since_ms: NOW - 2 * H },
    }),
  ).toEqual(["Back", "db-1 answers again", "After 1 h"]);
  expect(
    named({
      kind: "alert_sent",
      issue: issue(),
      alert: { id: 3, sent_ms: NOW - H, channels: ["Phone"], more: 2 },
    }),
  ).toEqual([
    "Alert sent",
    "Disk nearly full and 2 others",
    "Delivered to Phone",
  ]);
  expect(
    named({
      kind: "maintenance",
      stream: null,
      window: {
        id: 8,
        words: "Home Assistant Core updated",
        began: 123,
        stopped: 123,
        still: 0,
        events: [],
        more_events: 0,
      },
    }),
  ).toEqual([
    "Maintenance",
    "Home Assistant Core updated",
    "123 issues came and went with it",
  ]);
  expect(
    named({
      kind: "spike",
      spike: { lines: 5900, usual: 1480, times_usual: 4 },
      until_ms: NOW,
    }),
  ).toEqual(["Busier", "postgres on db-1 logged 4 times its usual", "For 1 h"]);
  // A kind the hub added later is left out.
  expect(named({ kind: "something_new" })).toBeNull();
});

test("rows are grouped by part of today, then by day", () => {
  const at = (day: number, hour: number) =>
    new Date(2026, 11, day, hour, 5).getTime();
  expect(groupOf(at(3, 19), NOW)).toBe("This evening");
  expect(groupOf(at(3, 13), NOW)).toBe("This afternoon");
  expect(groupOf(at(3, 9), NOW)).toBe("This morning");
  expect(groupOf(at(3, 2), NOW)).toBe("In the night");
  expect(groupOf(at(2, 23), NOW)).toBe("Yesterday, Wednesday 2 December");
  expect(groupOf(at(30 - 30 + 1, 8), NOW)).toBe("Tuesday 1 December");
  expect(headingOf("today", NOW)).toBe("Thursday so far");
  expect(headingOf("7d", NOW)).toBe("The last 7 days");
});

test("the address holds the choice, and the read follows it", () => {
  const choice = choiceOf(
    new URLSearchParams("range=30d&kind=issues&host=3&service=9"),
  );
  expect(choice).toEqual({ range: "30d", kind: "issues", host: 3, service: 9 });
  expect(addressOf(choice)).toBe(
    "/timeline?range=30d&kind=issues&host=3&service=9",
  );
  expect(addressOf(choiceOf(new URLSearchParams("range=week&kind=x")))).toBe(
    "/timeline",
  );
  // A service is chosen only with its host.
  expect(choiceOf(new URLSearchParams("service=9")).service).toBeNull();
  const midnight = new Date(2026, 11, 3).getTime();
  expect(eventsPath(choiceOf(new URLSearchParams()), NOW)).toBe(
    `/api/events?since_ms=${String(midnight)}`,
  );
  expect(
    eventsPath(choiceOf(new URLSearchParams("range=all&host=3")), NOW, "17.2"),
  ).toBe("/api/events?source_id=3&cursor=17.2");
});

test("the lede counts what is listed and what still needs the owner", () => {
  const rows = [
    eventRow(event({ issue: issue({ bucket: "needs" }) }), 0),
    eventRow(
      event({ kind: "issue_worse", issue: issue({ bucket: "needs" }) }),
      1,
    ),
    eventRow(event({ issue: issue({ id: 5, topic: "Backup" }) }), 2),
  ].flatMap((row) => (row === null ? [] : [row]));
  expect(ledeOf(rows, false, "today")).toBe(
    "3 things happened since midnight. One still needs you.",
  );
  expect(ledeOf(rows.slice(2), true, "7d")).toBe(
    "The newest 1 things that happened. Nothing in them needs you now.",
  );
});
