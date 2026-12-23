import { expect, test } from "vitest";

import { holdWords } from "./hold";
import type { Hold } from "./issue";

const NOW = new Date(2026, 10, 11, 22, 0).getTime();
const H = 60 * 60_000;
const ISSUE = {
  source: { id: 1, name: "web-1" },
  stream: { id: 11, name: "caddy" },
};

function hold(overrides: Partial<Hold>): Hold {
  return {
    state: "holding",
    on: "logged",
    since_ms: NOW - 12 * H,
    read_ms: NOW - 7 * H - 50 * 60_000,
    routine: null,
    runs: 0,
    ...overrides,
  };
}

test.each([
  [{ on: "logged" }, "Not seen for 12 hours, and caddy has logged since."],
  [
    { on: "ran", routine: "Backup", runs: 1 },
    "Not seen for 12 hours, and Backup has run once since.",
  ],
  [
    { on: "ran", routine: "Backup", runs: 2 },
    "Not seen for 12 hours, and Backup has run twice since.",
  ],
  [
    { on: "ran", routine: "Backup", runs: 3 },
    "Not seen for 12 hours, and Backup has run 3 times since.",
  ],
  [{ on: "checked" }, "Clear at every check for 12 hours."],
  [{ on: "silent" }, "caddy has logged nothing since you resolved it."],
  [
    { on: "not_run", routine: "Backup" },
    "Backup has not run since you resolved it.",
  ],
  [{ on: "not_checked" }, "caddy has not been checked since you resolved it."],
  [{ on: "off" }, "Panoptes is set not to read web-1."],
  [{ on: "host" }, "web-1 has not been read since 14:10."],
  [{ on: "host", read_ms: null }, "web-1 has not been read yet."],
  [{ on: "checks" }, "web-1’s health checks have not been read since 14:10."],
  [{ on: "gone" }, "caddy is no longer on web-1."],
  [{ on: "skipped" }, "Panoptes does not read caddy."],
  [{ on: "service" }, "caddy could not be read the last time."],
  [{ on: "ignored" }, "A rule of yours ignores this pattern."],
] as [Partial<Hold>, string][])("%o says: %s", (overrides, words) => {
  expect(holdWords(hold(overrides), ISSUE, NOW)).toBe(words);
});

test("a host's own problem is told by the host's name", () => {
  expect(
    holdWords(hold({ on: "not_checked" }), { ...ISSUE, stream: null }, NOW),
  ).toBe("web-1 has not been checked since you resolved it.");
});
