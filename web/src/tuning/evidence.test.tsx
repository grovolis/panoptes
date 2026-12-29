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

test("quiet hours are drawn as the week they would hold, with the share outside them", () => {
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
    "8 % of its problems came at other times.",
  );
  // The card's own sentence says when the bursts came, and the card when it was suggested.
  expect(container).not.toHaveTextContent("came in bursts");
  expect(container).not.toHaveTextContent("Suggested");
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
  expect(container).not.toHaveTextContent("came in bursts");
  const proposed = draw({
    kind: "mcp_quiet_hours",
    proposal: { weekdays: 1, start_minute: 0, minutes: 30 },
    evidence: { by: "assistant", name: "Laptop", reason: "Backups." },
  });
  expect(
    within(proposed).getByRole("img", { name: "Mondays 00:00–00:30" }),
  ).toBeVisible();
  expect(proposed).not.toHaveTextContent("other times");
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
  const figure = screen.getByRole("figure");
  expect(figure).toHaveTextContent("13 of 14 came on time.");
  // How long a run takes is in the card's own sentence.
  expect(figure).not.toHaveTextContent("usually takes");
});

test("more runs than there is room for are drawn several to a dot, and say so", () => {
  const container = draw({
    kind: "routine",
    evidence: { hits: 300, judged: 336, usual_minutes: 1 },
  });
  // Six runs to a dot: 56 dots, six of them for the 36 missed.
  expect(dots(container)).toEqual({ all: 56, marked: 6 });
  expect(screen.getByRole("figure")).toHaveTextContent(
    "300 of 336 came on time. Each dot is 6 runs.",
  );
});

test("a fact from the owner's reasons has nothing to draw that its card does not say", () => {
  // The count of reasons is in the hub's sentence, and the scope in the card's tag.
  const container = draw({
    kind: "fact",
    proposal: { text: "Restarts nightly." },
    evidence: { event_ids: [4, 9, 12] },
  });
  expect(container).toBeEmptyDOMElement();
});

test("an upgrade says when it was, the patterns that came and went being in its sentence", () => {
  const container = draw({
    kind: "upgrade",
    evidence: { last_ms: AFTERNOON - 2 * DAY, new: 2, gone: 1 },
  });
  const facts = container.querySelector(".chip");
  expect(facts).toHaveTextContent("Upgraded 1 Dec 15:30");
  expect(facts).not.toHaveTextContent("New log patterns");
  expect(facts).not.toHaveTextContent("Gone");
  expect(
    draw({ kind: "upgrade", evidence: { new: 2, gone: 1 } }),
  ).toBeEmptyDOMElement();
});

test("a reflection's fact has nothing to draw: its sentence names the week and the issues", () => {
  const container = draw({
    kind: "reflection",
    proposal: { action: "add", text: "Restarts nightly." },
    evidence: {
      from_ms: new Date(2026, 10, 23).getTime(),
      to_ms: new Date(2026, 10, 30).getTime(),
      issue_ids: [3, 4],
    },
  });
  expect(container).toBeEmptyDOMElement();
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
  expect(
    [...container.querySelectorAll(".chip")].map((c) => c.textContent),
  ).toEqual(["Pattern", "Every stream"]);
  expect(screen.getByText("deprecated.*<b>removed</b>").tagName).toBe("CODE");
  expect(container).not.toHaveTextContent("another");
  expect(container).toHaveTextContent("It has ignored 412 lines.");
  // How long it has been quiet is the card's own sentence.
  expect(container).not.toHaveTextContent("31 days");
});

test("the rules of a stream that has gone are drawn, when it was last listed being the card's sentence", () => {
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
  expect(container).not.toHaveTextContent("last listed");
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
  expect(container).not.toHaveTextContent("45 days");
});

test("a fact gone unused that its title quotes whole has nothing to draw", () => {
  const container = draw({
    kind: "stale_fact",
    title: "Forget “Runs on the old disk.”",
    proposal: { delete_facts: [4], texts: { 4: "Runs on the old disk." } },
    evidence: { fact_id: 4, days: 45 },
  });
  expect(container).toBeEmptyDOMElement();
});

test("an assistant's rule draws the stream it would ignore, its pattern being the card's quote", () => {
  const pattern = draw({
    kind: "mcp_ignore_rule",
    proposal: { kind: "regex", stream_id: 11, pattern: "WARN <overcommit>" },
  });
  expect(pattern).toBeEmptyDOMElement();
  const whole = draw({
    kind: "mcp_ignore_rule",
    proposal: { kind: "stream", stream_id: 11, pattern: null },
  });
  expect(whole).toHaveTextContent("Every line of caddy on web-1.");
});

test("an assistant's mute links the issue, how long being in its sentence", () => {
  const container = draw({
    kind: "mcp_snooze",
    proposal: { issue_id: 4, minutes: 120, title: "ERROR <n> retries" },
  });
  expect(screen.getByRole("link", { name: "ERROR n retries" })).toHaveAttribute(
    "href",
    "/issues/4",
  );
  expect(container).not.toHaveTextContent("2 hours");
});

test("an assistant's watch draws what it would take, as text, and what one as wide took", () => {
  const view = {
    kind: "mcp_watch",
    proposal: {
      issue_id: 4,
      scope: "topic",
      loud: "alert",
      title: "<b>Disk</b> errors",
    },
    evidence: { matched: 3, alerted_anyway: 1 },
  };
  const container = draw(view);
  expect(container).toHaveTextContent("<b>Disk</b> errors");
  expect(container).toHaveTextContent(
    "Any issue under this topic, on any host.",
  );
  expect(container).toHaveTextContent(
    "It would have matched 3 issues in the last 30 days, 1 of which alerted anyway.",
  );
  expect(
    screen.getByRole("link", { name: "The issue it came from" }),
  ).toHaveAttribute("href", "/issues/4");
  expect(
    draw({ ...view, evidence: { matched: 0, alerted_anyway: 0 } }),
  ).toHaveTextContent("It would have matched nothing in the last 30 days.");
});

test("an assistant's fact has nothing to draw: what it is about is the card's tag", () => {
  const container = draw({
    kind: "mcp_fact",
    proposal: { text: "The NAS sleeps at night." },
    source: null,
    stream: null,
  });
  expect(container).toBeEmptyDOMElement();
});

test("a kind with nothing kept to draw draws nothing", () => {
  const container = draw({ kind: "calibration", proposal: { pin: "digest" } });
  expect(container).toBeEmptyDOMElement();
});
