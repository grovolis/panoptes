import { describe, expect, test } from "vitest";

import {
  inDoubt,
  type Judging,
  judgingWords,
  type Reaching,
  reachingWords,
  type Watching,
  watchingWords,
} from "./assurance";

const NOW = new Date(2026, 10, 11, 22, 50).getTime();
const MIN = 60_000;
const H = 60 * MIN;
const at = (hour: number, minute: number) =>
  new Date(2026, 10, 11, hour, minute).getTime();

function host(name: string, overrides: object = {}): Watching["hosts"][number] {
  return { id: 1, name, read_ms: at(22, 47), why: null, ...overrides };
}

function watching(overrides: Partial<Watching> = {}): Watching {
  return {
    state: "ok",
    why: null,
    read_ms: at(22, 47),
    hosts: [host("web-1"), host("db-1")],
    services: [],
    services_unread: 0,
    ignored: 0,
    ...overrides,
  };
}

function judging(overrides: Partial<Judging> = {}): Judging {
  return {
    state: "ok",
    why: null,
    waiting: 0,
    oldest_ms: null,
    answered_ms: at(14, 10),
    ...overrides,
  };
}

function reaching(overrides: Partial<Reaching> = {}): Reaching {
  return {
    state: "ok",
    why: null,
    sent_ms: at(9, 40),
    since_ms: null,
    channels: [],
    ...overrides,
  };
}

const service = (name: string) => ({ id: 1, name, source: "web-1" });
const out = { read_ms: at(14, 10), why: "host" };
const late = { read_ms: at(14, 10), why: "late" };

test.each([
  [{}, "All 2 hosts read at 22:47"],
  [{ hosts: [host("web-1")] }, "1 host read at 22:47"],
  [
    { read_ms: new Date(2026, 10, 10, 9, 5).getTime() },
    "All 2 hosts read 10 Nov 09:05",
  ],
  [
    { hosts: [host("a"), host("b"), host("c", { read_ms: null, why: "new" })] },
    "2 hosts read at 22:47, 1 not read yet",
  ],
  [
    { read_ms: null, hosts: [host("c", { read_ms: null, why: "new" })] },
    "No host read yet",
  ],
  [
    { why: "host", hosts: [host("web-1", out), host("db-1")] },
    "web-1 has not been read since 14:10",
  ],
  [
    { why: "host", hosts: [host("web-1", { read_ms: null, why: "host" })] },
    "web-1 has not been read yet",
  ],
  [
    { why: "host", hosts: [host("web-1", out), host("db-1", out)] },
    "2 hosts are out of reach",
  ],
  [
    { why: "late", read_ms: at(14, 10), hosts: [host("web-1", late)] },
    "The last read was at 14:10, more than two intervals ago",
  ],
  [
    { why: "late", hosts: [host("web-1", late), host("db-1")] },
    "web-1 has not been read since 14:10",
  ],
  [
    { why: "service", services_unread: 1, services: [service("caddy")] },
    "caddy on web-1 could not be read",
  ],
  [
    { why: "service", services_unread: 2, services: [service("caddy")] },
    "2 services could not be read",
  ],
  [
    { why: "checks", hosts: [host("web-1", { why: "checks" }), host("db-1")] },
    "web-1’s health checks could not be read",
  ],
] as [Partial<Watching>, string][])("watching %o: %s", (overrides, words) => {
  expect(watchingWords(watching(overrides), NOW)).toBe(words);
});

const MODEL = { sentence: null };
const CAPPED = { sentence: "This month's cap is reached." };

test.each([
  [{}, 357, MODEL, "357 patterns judged today, none waiting"],
  [{ waiting: 3 }, 1, MODEL, "1 pattern judged today, 3 waiting"],
  [{}, 0, MODEL, "Nothing new to judge today, none waiting"],
  [
    { why: "failing", waiting: 12 },
    0,
    MODEL,
    "The model has not answered since 14:10. 12 problems are waiting.",
  ],
  [
    { why: "failing", waiting: 1, answered_ms: null },
    0,
    MODEL,
    "The model is not answering. 1 problem is waiting.",
  ],
  [{ why: "off" }, 0, CAPPED, "This month's cap is reached."],
  [
    { why: "off", waiting: 2 },
    0,
    CAPPED,
    "This month's cap is reached. 2 problems are waiting.",
  ],
  [
    { why: "backlog", waiting: 120, oldest_ms: NOW - 7 * H },
    9,
    MODEL,
    "120 problems are waiting, the oldest for 7 hours",
  ],
  [{ why: "no_model" }, 0, MODEL, "No model is set up, so rules alone decide"],
  [{ why: "dry_run" }, 0, MODEL, "Dry run is on, so rules alone decide"],
] as [Partial<Judging>, number, { sentence: string | null }, string][])(
  "judging %o, %i judged: %o %s",
  (overrides, judged, model, words) => {
    expect(judgingWords(judging(overrides), judged, model, NOW)).toBe(words);
  },
);

const channel = (name: string, failing: number | null) => ({
  id: 1,
  name,
  sent_ms: null,
  failing_since_ms: failing,
  error: null,
});

test.each([
  [{}, "Last message sent at 09:40"],
  [{ sent_ms: null }, "No message sent lately"],
  [
    { why: "failing", since_ms: at(14, 10) },
    "No message has got through since 14:10",
  ],
  [
    { why: "partly", channels: [channel("Email", 1), channel("Phone", null)] },
    "Email is failing. One other still reaches you",
  ],
  [
    {
      why: "partly",
      channels: [
        channel("Email", 1),
        channel("Pager", 1),
        channel("Phone", null),
        channel("Tablet", null),
      ],
    },
    "2 channels are failing. 2 others still reach you",
  ],
  [
    { why: "no_channel" },
    "No channel takes alerts, so you would see problems only here",
  ],
  [{ why: "dry_run" }, "Dry run is on, so messages are logged and not sent"],
] as [Partial<Reaching>, string][])("reaching %o: %s", (overrides, words) => {
  expect(reachingWords(reaching(overrides), NOW)).toBe(words);
});

describe("what puts the sentence in doubt", () => {
  const all = {
    watching: watching(),
    judging: judging(),
    reaching: reaching(),
  };
  test("trouble does, and what the owner chose does not", () => {
    expect(inDoubt(all)).toBe(false);
    expect(inDoubt({ ...all, judging: judging({ state: "chosen" }) })).toBe(
      false,
    );
    expect(inDoubt({ ...all, reaching: reaching({ state: "trouble" }) })).toBe(
      true,
    );
  });
});
