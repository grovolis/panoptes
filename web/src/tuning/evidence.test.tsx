import { render, screen, within } from "@testing-library/preact";
import { expect, test } from "vitest";

import { AFTERNOON, amberOrRedIn, pinClock } from "../test-helpers";
import { Evidence, type Suggestion } from "./evidence";
import type { Rule } from "./rule";

const DAY = 86_400_000;

function view(overrides: Partial<Suggestion> = {}): Suggestion {
  return {
    id: 1,
    kind: "test",
    status: "open",
    title: "A suggestion",
    why: "Because.",
    created_ms: AFTERNOON - 3_600_000,
    decided_ms: null,
    revision: 0,
    undoable: false,
    proposal: {},
    evidence: {},
    source: { id: 1, name: "web-1" },
    stream: { id: 11, name: "caddy" },
    ...overrides,
  };
}

function draw(
  overrides: Partial<Suggestion>,
  rules: Rule[] | null = null,
): HTMLElement {
  pinClock();
  const { container } = render(
    <Evidence view={view(overrides)} rules={rules} />,
  );
  return container as HTMLElement;
}

function dots(container: HTMLElement): { all: number; marked: number } {
  const drawn = container.querySelector(".tu-dots");
  return {
    all: drawn?.querySelectorAll("i").length ?? 0,
    marked: drawn?.querySelectorAll("i.dark, i.miss").length ?? 0,
  };
}

test("quiet hours are drawn as the week they would hold, with what was seen in words", () => {
  const container = draw({
    kind: "quiet_hours",
    proposal: { weekdays: 127, start_minute: 175, minutes: 15 },
    evidence: {
      rhythm: "daily",
      slot_start_minute: 180,
      slot_hours: 1,
      days: 6,
      outside_share: 0.08,
    },
  });
  expect(
    screen.getByRole("heading", { name: "The hours it would hold" }),
  ).toBeVisible();
  const grid = screen.getByRole("img", { name: "Every day 02:55–03:10" });
  // Seven days of 24 hours, with the two hours the quarter of an hour touches.
  expect(grid.querySelectorAll("i")).toHaveLength(7 * 24);
  expect(grid.querySelectorAll("i.on")).toHaveLength(7 * 2);
  expect(within(grid).getByText("Mon")).toBeInTheDocument();
  expect(container).toHaveTextContent(
    "Its problems came in bursts between 03:00 and 04:00 on 6 of the last 7 days. 8 % of them came at other times.",
  );
  expect(container).toHaveTextContent("Suggested 14:30.");
});

test("a weekly rhythm names its day, and an assistant's hours are drawn without one", () => {
  const container = draw({
    kind: "quiet_hours",
    proposal: { weekdays: 0b0000100, start_minute: 60, minutes: 60 },
    evidence: {
      rhythm: "weekly",
      slot_start_minute: 60,
      slot_hours: 1,
      weekday: 2,
      weeks: 3,
    },
  });
  expect(
    screen.getByRole("img", { name: "Wednesdays 01:00–02:00" }),
  ).toBeVisible();
  expect(container).toHaveTextContent(
    "Its problems came in bursts between 01:00 and 02:00 on 3 of the last 4 Wednesdays.",
  );
  const proposed = draw({
    kind: "mcp_quiet_hours",
    proposal: { weekdays: 1, start_minute: 0, minutes: 30 },
    evidence: { by: "assistant", name: "Laptop", reason: "Backups." },
  });
  expect(
    within(proposed).getByRole("img", { name: "Mondays 00:00–00:30" }),
  ).toBeVisible();
  expect(proposed).not.toHaveTextContent("came in bursts");
});

test("a calibration draws its alerts and those the owner quietened afterwards", () => {
  const container = draw({
    kind: "calibration",
    proposal: { pin: "digest" },
    evidence: { alerts: 6, muted: 4, ignored: 1, lowered: 0 },
  });
  expect(
    screen.getByRole("heading", { name: "Alerts in 30 days" }),
  ).toBeVisible();
  expect(dots(container)).toEqual({ all: 6, marked: 5 });
  expect(container.querySelector(".tu-dots")).toHaveAttribute(
    "aria-hidden",
    "true",
  );
  expect(screen.getByRole("figure")).toHaveTextContent(
    "After 5 of 6 alerts you quietened the issue: 4 muted and 1 ignored.",
  );
  // What was quietened is told apart by shade: none of it needs the owner.
  expect(container.querySelectorAll(".tu-dots i.dark")).toHaveLength(5);
  expect(amberOrRedIn(container)).toEqual([]);
});

test("a calibration towards alerting draws the issues the owner pinned", () => {
  const container = draw({
    kind: "calibration",
    proposal: { pin: "alert" },
    evidence: { pinned: 3 },
  });
  expect(
    screen.getByRole("heading", {
      name: "Issues you pinned to alert in 30 days",
    }),
  ).toBeVisible();
  expect(dots(container)).toEqual({ all: 3, marked: 0 });
  expect(container).toHaveTextContent("3 issues of this stream.");
});

test("a reflection's pin draws the week's alerts and those quietened", () => {
  const container = draw({
    kind: "reflection",
    proposal: { action: "pin", pin: "digest" },
    evidence: {
      alerts: 4,
      quieted: 3,
      pinned: 0,
      from_ms: new Date(2026, 10, 23).getTime(),
      to_ms: new Date(2026, 10, 30).getTime(),
    },
  });
  expect(
    screen.getByRole("heading", { name: "Alerts in the week from 23 Nov" }),
  ).toBeVisible();
  expect(dots(container)).toEqual({ all: 4, marked: 3 });
  expect(container).toHaveTextContent(
    "After 3 of 4 alerts you quietened the issue.",
  );
});

test("a routine draws the runs it was judged on, the missed ones told apart", () => {
  const container = draw({
    kind: "routine",
    evidence: { hits: 13, judged: 14, usual_minutes: 4, long_minutes: 12 },
  });
  expect(dots(container)).toEqual({ all: 14, marked: 1 });
  expect(container.querySelectorAll(".tu-dots i.miss")).toHaveLength(1);
  // A run that did not come while the routine was only being learned.
  expect(amberOrRedIn(container)).toEqual([]);
  expect(screen.getByRole("figure")).toHaveTextContent(
    "13 of 14 came on time. A run usually takes 4 minutes.",
  );
});

test("more runs than there is room for are drawn several to a dot, and say so", () => {
  const container = draw({
    kind: "routine",
    evidence: { hits: 300, judged: 336, usual_minutes: 1 },
  });
  // Six runs to a dot: 56 dots, six of them for the 36 missed.
  expect(dots(container)).toEqual({ all: 56, marked: 6 });
  expect(screen.getByRole("figure")).toHaveTextContent(
    "300 of 336 came on time. A run usually takes 1 minute. Each dot is 6 runs.",
  );
});

test("a fact says how many reasons it was drawn from and what it would be about", () => {
  const container = draw({
    kind: "fact",
    proposal: { text: "Restarts nightly." },
    evidence: { event_ids: [4, 9, 12] },
  });
  expect(
    screen.getByRole("heading", { name: "From what you wrote" }),
  ).toBeVisible();
  expect(container).toHaveTextContent(
    "3 reasons you gave when you resolved, muted or ignored an issue on web-1.",
  );
  expect(container).toHaveTextContent("It would be about caddy on web-1.");
});

test("an upgrade says when it was and what came and went", () => {
  const container = draw({
    kind: "upgrade",
    evidence: { last_ms: AFTERNOON - 2 * DAY, new: 2, gone: 1 },
  });
  const facts = container.querySelector("dl");
  expect(facts).toHaveTextContent("Upgraded1 Dec 15:30");
  expect(facts).toHaveTextContent("New log patterns2");
  expect(facts).toHaveTextContent("Gone1");
});

test("a reflection's fact says which week it was drawn from", () => {
  const container = draw({
    kind: "reflection",
    proposal: { action: "add", text: "Restarts nightly." },
    evidence: {
      from_ms: new Date(2026, 10, 23).getTime(),
      to_ms: new Date(2026, 10, 30).getTime(),
      issue_ids: [3, 4],
    },
  });
  expect(container).toHaveTextContent("The week from 23 Nov to 29 Nov.");
  expect(container).toHaveTextContent(
    "2 issues of it and what you did with them.",
  );
});

const RULE: Rule = {
  id: 7,
  kind: "regex",
  value: "deprecated.*<b>removed</b>",
  stream: null,
  host: null,
  note: null,
  created_ms: AFTERNOON - 90 * DAY,
  problem: null,
  issue: null,
  matches: 412,
  last_matched_ms: AFTERNOON - 31 * DAY,
  counted_from_ms: AFTERNOON - 90 * DAY,
};

test("a rule gone quiet is shown as it is kept, as text, with what it took", () => {
  const container = draw(
    {
      kind: "stale_rule",
      proposal: { delete_rules: [7] },
      evidence: { rule_id: 7, days: 31, matches: 412 },
    },
    [RULE, { ...RULE, id: 8, value: "another" }],
  );
  expect(screen.getByRole("heading", { name: "The rule" })).toBeVisible();
  expect(container).toHaveTextContent("Pattern, Every stream");
  expect(screen.getByText("deprecated.*<b>removed</b>").tagName).toBe("CODE");
  expect(container).not.toHaveTextContent("another");
  expect(container).toHaveTextContent(
    "It has ignored 412 lines, and none for 31 days.",
  );
});

test("the rules of a stream that has gone say when it was last listed", () => {
  const container = draw(
    {
      kind: "stale_rule",
      proposal: { delete_rules: [7, 8] },
      evidence: {
        stream_id: 11,
        last_listed_ms: AFTERNOON - 40 * DAY,
        days: 40,
        rule_ids: [7, 8],
      },
    },
    // Not read yet: the words still say what is known.
    null,
  );
  expect(screen.getByRole("heading", { name: "The rules" })).toBeVisible();
  expect(container).toHaveTextContent(
    "Its stream was last listed 40 days ago.",
  );
});

test("a fact gone unused quotes its text, as text", () => {
  const container = draw({
    kind: "stale_fact",
    proposal: {
      delete_facts: [4],
      texts: { 4: "Runs on the <i>old</i> disk." },
    },
    evidence: { fact_id: 4, days: 45 },
  });
  expect(screen.getByRole("heading", { name: "The fact" })).toBeVisible();
  expect(screen.getByText("Runs on the <i>old</i> disk.")).toBeVisible();
  expect(container.querySelector("p i")).toBeNull();
  expect(container).toHaveTextContent("Not given to triage for 45 days.");
});

test("an assistant's rule shows the pattern it would match, or the stream it would ignore", () => {
  draw({
    kind: "mcp_ignore_rule",
    proposal: { kind: "regex", stream_id: 11, pattern: "WARN <overcommit>" },
  });
  expect(
    screen.getByRole("heading", { name: "The pattern it would match" }),
  ).toBeVisible();
  expect(screen.getByText("WARN <overcommit>").tagName).toBe("CODE");
  const whole = draw({
    kind: "mcp_ignore_rule",
    proposal: { kind: "stream", stream_id: 11, pattern: null },
  });
  expect(whole).toHaveTextContent("Every line of caddy on web-1.");
});

test("an assistant's mute links the issue and says for how long", () => {
  const container = draw({
    kind: "mcp_snooze",
    proposal: { issue_id: 4, minutes: 120, title: "ERROR <n> retries" },
  });
  expect(screen.getByRole("link", { name: "ERROR n retries" })).toHaveAttribute(
    "href",
    "/issues/4",
  );
  expect(container).toHaveTextContent("It would be muted for 2 hours.");
});

test("an assistant's fact says what it would be about, the whole hub when nothing is named", () => {
  const container = draw({
    kind: "mcp_fact",
    proposal: { text: "The NAS sleeps at night." },
    source: null,
    stream: null,
  });
  expect(container).toHaveTextContent("What it would be aboutThe whole hub");
});

test("a kind with nothing kept to draw says only when it was suggested", () => {
  const container = draw({ kind: "calibration", proposal: { pin: "digest" } });
  expect(container.querySelector("h3, figure, .tu-week")).toBeNull();
  expect(container).toHaveTextContent("Suggested 14:30.");
});
