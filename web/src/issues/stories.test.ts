import { expect, test } from "vitest";

import { type Rule, ruleWords, storyHosts } from "./stories";

const MIN = 60_000;
const H = 60 * MIN;
// 22:47 local time on Thursday 3 December, as the reference stands.
const NOW = new Date(2026, 11, 3, 22, 47).getTime();

function rule(overrides: Partial<Rule> = {}): Rule {
  return {
    together: 3,
    within_ms: 29_000,
    began_ms: new Date(2026, 11, 1, 2, 10, 31).getTime(),
    hosts: ["web-1"],
    named: "db-1",
    late: [],
    ...overrides,
  };
}

test("the rule's words say how many began, how close, when, where and what they name", () => {
  expect(ruleWords(rule(), {}, NOW)).toBe(
    "These three began within 1 minute of each other on Tuesday at 02:10, on web-1, and each names db-1.",
  );
});

test("two in the same minute today, on two hosts, naming nothing", () => {
  expect(
    ruleWords(
      rule({
        together: 2,
        within_ms: 20_000,
        began_ms: NOW - 3 * H - 37 * MIN,
        hosts: ["web-1", "db-1"],
        named: null,
      }),
      {},
      NOW,
    ),
  ).toBe(
    "These two began in the same minute today at 19:10, on web-1 and db-1.",
  );
});

test("both name a host, and one named by the hosts it is on is not said again", () => {
  expect(ruleWords(rule({ together: 2, within_ms: 4 * MIN }), {}, NOW)).toBe(
    "These two began within 4 minutes of each other on Tuesday at 02:10, on web-1, and both name db-1.",
  );
  expect(ruleWords(rule({ named: "web-1" }), {}, NOW)).toBe(
    "These three began within 1 minute of each other on Tuesday at 02:10, on web-1.",
  );
});

test("a late member is said after, by its name, how long after and while what went on", () => {
  const r = rule({
    together: 2,
    within_ms: 20_000,
    began_ms: NOW - 3 * H - 37 * MIN,
    hosts: ["db-1"],
    named: null,
    late: [{ issue_id: 9, title: "replication lag <n> s", after_ms: 55 * MIN }],
  });
  expect(ruleWords(r, { 9: "Replication lag over 30 seconds" }, NOW)).toBe(
    "These two began in the same minute today at 19:10, on db-1. Replication lag over 30 seconds began 55 minutes later, while both were still going.",
  );
  expect(
    ruleWords(
      { ...r, together: 3, late: [{ issue_id: 9, title: "lag", after_ms: H }] },
      {},
      NOW,
    ),
  ).toContain("lag began 1 hour later, while they were still going.");
});

test("a story's hosts are said as the page says places", () => {
  expect(storyHosts(["db-1"])).toBe("On db-1");
  expect(storyHosts(["web-1", "db-1"])).toBe("On web-1 and db-1");
  expect(storyHosts(["a-1", "b-1", "c-1"])).toBe("On a-1, b-1 and c-1");
});
