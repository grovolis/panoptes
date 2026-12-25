import { expect, test } from "vitest";

import { type Rule, ruleWords, storyWhy } from "./stories";

const MIN = 60_000;
const H = 60 * MIN;
// 22:47 local time on Thursday 3 December, as the reference stands.
const NOW = new Date(2026, 11, 3, 22, 47).getTime();

function rule(overrides: Partial<Rule> = {}): Rule {
  return {
    together: 3,
    together_ids: [1, 2, 3],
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

test("one shown that began it is named, and the late are said after it", () => {
  const r = rule({
    together: 1,
    together_ids: [4],
    within_ms: 0,
    began_ms: NOW - 3 * H - 37 * MIN,
    hosts: ["db-1"],
    named: null,
    late: [{ issue_id: 9, title: "lag", after_ms: 55 * MIN }],
  });
  expect(ruleWords(r, { 4: "Disk nearly full" }, NOW)).toBe(
    "Disk nearly full began today at 19:10, on db-1. lag began 55 minutes later.",
  );
  expect(ruleWords({ ...r, hosts: ["web-1"], named: "db-1" }, {}, NOW)).toBe(
    "One began today at 19:10, on web-1, and names db-1. lag began 55 minutes later.",
  );
});

test("with none shown that began it, the late are said after the story began", () => {
  const r = rule({
    together: 0,
    together_ids: [],
    within_ms: 0,
    began_ms: NOW - 3 * H - 37 * MIN,
    hosts: [],
    named: null,
    late: [
      { issue_id: 9, title: "lag", after_ms: 55 * MIN },
      { issue_id: 10, title: "slow", after_ms: H },
    ],
  });
  expect(ruleWords(r, { 9: "Replication lag" }, NOW)).toBe(
    "The issues that began this story today at 19:10 are no longer shown. Replication lag began 55 minutes after them. slow began 1 hour after them.",
  );
});

test("a story with evidence follows the rule's words with the model's cause", () => {
  expect(
    storyWhy(
      { rule: rule(), cause: "Postgres was restarting.", link: "caused" },
      {},
      NOW,
    ),
  ).toBe(
    "These three began within 1 minute of each other on Tuesday at 02:10, on web-1, and each names db-1. Postgres was restarting.",
  );
});

test("a story with no evidence says nothing shows a cause, and shows none", () => {
  expect(
    storyWhy(
      { rule: rule({ named: null }), cause: "Ignored.", link: "related" },
      {},
      NOW,
    ),
  ).toBe(
    "These three began within 1 minute of each other on Tuesday at 02:10, on web-1. Nothing shows that one caused another.",
  );
});

test("a story from a hub that does not tell evidence is said as before", () => {
  expect(
    storyWhy({ rule: rule({ named: null }), cause: "A cause." }, {}, NOW),
  ).toBe(
    "These three began within 1 minute of each other on Tuesday at 02:10, on web-1. A cause.",
  );
});

test("hosts lost together are said in the hub's own words alone", () => {
  expect(
    storyWhy(
      {
        rule: rule({}),
        cause: null,
        link: "related",
        drop: ["hub lost sight of nas and attic.", "Look at the switch."],
      },
      {},
      NOW,
    ),
  ).toBe("hub lost sight of nas and attic. Look at the switch.");
});
