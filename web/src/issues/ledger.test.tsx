import { fireEvent, render, screen, within } from "@testing-library/preact";
import type { ComponentChildren } from "preact";
import { expect, test, vi } from "vitest";

import type { IssueRow } from "./issue";
import { GroupHead, LedgerRow, type RowContext } from "./ledger";
import { ListActions, type ListActionsValue } from "./list-actions";

const NOW = new Date(2026, 10, 20, 14, 55).getTime();
const MIN = 60_000;

function issue(overrides: Partial<IssueRow> = {}): IssueRow {
  return {
    id: 7,
    title: "Proxy aborted a response",
    kind: "log",
    status: "open",
    hard_rule: false,
    level: 30,
    count: 111,
    first_seen_ms: NOW - 3 * 24 * 60 * MIN,
    last_seen_ms: NOW - 10 * MIN,
    source: { id: 1, name: "web-1" },
    stream: { id: 11, name: "caddy" },
    muted_until_ms: null,
    muted: false,
    pin: null,
    severity: "digest",
    stream_pin: null,
    flapping: false,
    during_learning: false,
    alert_sent_ms: null,
    summary: "Live event streams are cut off by the client.",
    fold: null,
    topic: "Proxy live stream interruptions",
    related: 0,
    last_day: Array<number>(24).fill(0),
    present: null,
    action: null,
    action_reason: null,
    ...overrides,
  };
}

function actions(over: Partial<ListActionsValue> = {}): ListActionsValue {
  return {
    selected: new Set(),
    toggle: vi.fn(),
    act: vi.fn(() => Promise.resolve()),
    busy: false,
    failures: new Map(),
    opened: vi.fn(),
    selectAll: vi.fn(),
    ...over,
  };
}

const CONTEXT: RowContext = {
  kinds: new Map([[1, "docker_agent"]]),
  named: false,
  now: NOW,
  since: null,
};

function show(
  row: IssueRow,
  opts: {
    grouped?: boolean;
    open?: boolean;
    onToggle?: () => void;
    context?: Partial<RowContext>;
    value?: ListActionsValue;
    children?: ComponentChildren;
  } = {},
) {
  return render(
    <ListActions.Provider value={opts.value ?? actions()}>
      <ul>
        <LedgerRow
          issue={row}
          context={{ ...CONTEXT, ...opts.context }}
          grouped={opts.grouped ?? true}
          open={opts.open ?? false}
          onToggle={opts.onToggle ?? vi.fn()}
        >
          {opts.children}
        </LedgerRow>
      </ul>
    </ListActions.Provider>,
  );
}

function part(container: Element, name: string): Element | null {
  return container.querySelector(`.lrow-${name}`);
}

test("a row shows its state unless it is a quiet Digest inside a what-to-do group", () => {
  const quiet = show(issue({ severity: "digest" }));
  expect(part(quiet.container, "state")).toBeNull();
  quiet.unmount();

  const worse = show(issue({ status: "worse" }));
  expect(part(worse.container, "state")).toHaveTextContent("Worse");
  expect(part(worse.container, "state")?.querySelector("svg path")).not.toBe(
    null,
  );
  worse.unmount();

  const listed = show(issue({ severity: "digest" }), { grouped: false });
  expect(part(listed.container, "state")).toHaveTextContent("Digest");
  listed.unmount();

  const noise = show(issue({ severity: "ignore" }));
  expect(part(noise.container, "state")).toHaveTextContent("Noise");
});

test("the headline is the topic, or the pattern with its placeholders as chips", () => {
  const topical = show(issue());
  const headline = part(topical.container, "headline");
  expect(headline).toHaveTextContent("Proxy live stream interruptions");
  expect(headline?.querySelector(".tok")).toBeNull();
  topical.unmount();

  const { container } = show(issue({ topic: null, title: "ERR query=<str>" }));
  const toks = container.querySelectorAll(".lrow-headline .tok");
  expect(toks).toHaveLength(1);
  expect(toks[0]).toHaveTextContent("str");
  expect(part(container, "headline")).toHaveTextContent("ERR query=str");
  expect(
    screen.getByRole("checkbox", { name: "Select ERR query=str" }),
  ).toBeInTheDocument();
});

test("the second line is the type and the summary, or the type alone", () => {
  const full = show(issue());
  expect(part(full.container, "type")).toHaveTextContent("Warning");
  expect(part(full.container, "type")).toHaveClass("type-tag", "type-warning");
  expect(part(full.container, "summary")).toHaveTextContent(
    "Live event streams are cut off by the client.",
  );
  full.unmount();

  const bare = show(
    issue({ summary: null, kind: "observation", level: null, topic: null }),
  );
  expect(part(bare.container, "type")).toHaveTextContent("Observation");
  expect(part(bare.container, "summary")).toBeNull();
  expect(part(bare.container, "l2")?.textContent).toBe("Observation");
});

test("the host and the stream stand in their own column, and only the stream under a host heading", () => {
  const listed = show(issue());
  expect(part(listed.container, "host")).toHaveTextContent("web-1");
  expect(part(listed.container, "stream")).toHaveTextContent("caddy");
  expect(part(listed.container, "where")?.parentElement).toHaveClass(
    "lrow-main",
  );
  listed.unmount();

  const named = show(issue({ stream: null }), { context: { named: true } });
  expect(part(named.container, "host")).toBeNull();
  expect(part(named.container, "stream")).toHaveTextContent("The whole host");
});

test("a muted row says until when", () => {
  const until = show(
    issue({
      muted: true,
      muted_until_ms: new Date(2026, 10, 27, 9, 0).getTime(),
    }),
  );
  expect(until.container.querySelector(".lrow-l1 .fact")).toHaveTextContent(
    "Muted until 27 Nov",
  );
  until.unmount();

  const ever = show(issue({ muted: true, muted_until_ms: null }));
  expect(ever.container.querySelector(".lrow-l1 .fact")?.textContent).toBe(
    "Muted",
  );
});

test("a row first seen since the owner looked says so", () => {
  const { container } = show(issue({ first_seen_ms: NOW - 30 * MIN }), {
    context: { since: NOW - 60 * MIN },
  });
  expect(container.querySelector(".lrow-l1 .fact")).toHaveTextContent(
    "New since you looked",
  );
});

test("the activity is the strip with the rate and the count under it", () => {
  const hours = Array<number>(24).fill(0);
  hours[23] = 4;
  hours[20] = 1;
  const { container } = show(issue({ last_day: hours, count: 111 }));
  expect(container.querySelectorAll(".lrow-activity .strip .h")).toHaveLength(
    24,
  );
  expect(part(container, "rate")).toHaveTextContent("5 in 24 h");
  expect(part(container, "aside")).toHaveTextContent("111 seen");
});

test("the suggestion is one button with its reason as its title", () => {
  const value = actions();
  const { container } = show(
    issue({
      action: "mute_week",
      action_reason: "The client closes these streams itself.",
    }),
    { value },
  );
  const buttons = container.querySelectorAll(".lrow-do button");
  expect(buttons).toHaveLength(2);
  const suggest = screen.getByRole("button", { name: "Mute for a week" });
  expect(suggest).toHaveClass("lrow-suggest");
  expect(suggest).toHaveAttribute(
    "title",
    "The client closes these streams itself.",
  );
  fireEvent.click(suggest);
  expect(value.act).toHaveBeenCalledWith(
    [expect.objectContaining({ id: 7 })],
    { kind: "mute", minutes: 10080, label: "a week" },
    "row",
  );
});

test("a suggested ignore asks first, under the row", () => {
  const value = actions();
  const { container } = show(
    issue({ action: "ignore_pattern", action_reason: "It is harmless." }),
    { value },
  );
  const suggest = screen.getByRole("button", { name: "Ignore this pattern…" });
  expect(suggest).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(suggest);
  expect(suggest).toHaveAttribute("aria-expanded", "true");
  const confirm = screen.getByRole("group", { name: "Ignore this pattern?" });
  expect(confirm.closest(".lrow-main")).toBeNull();
  expect(confirm.closest("li.lrow")).not.toBeNull();
  // Only the question: none of the row's other actions come with it.
  expect(container.querySelector('[data-action="resolve"]')).toBeNull();
  expect(container.querySelector('[data-action="mute"]')).toBeNull();
  expect(value.act).not.toHaveBeenCalled();
  fireEvent.click(
    within(confirm).getByRole("button", { name: "Ignore the pattern" }),
  );
  expect(value.act).toHaveBeenCalledWith(
    [expect.objectContaining({ id: 7 })],
    { kind: "ignore", reason: undefined },
    "row",
  );
});

test("a row with no suggestion has only the chevron", () => {
  const { container } = show(issue());
  const buttons = container.querySelectorAll(".lrow-do button");
  expect(buttons).toHaveLength(1);
  expect(buttons[0]).toHaveClass("lrow-chev");
  expect(buttons[0]).toHaveAttribute(
    "aria-label",
    "Open Proxy live stream interruptions",
  );
});

test("a resolved row offers Reopen", () => {
  const value = actions();
  show(issue({ status: "resolved", action: "resolve" }), {
    value,
    grouped: false,
  });
  expect(screen.queryByRole("button", { name: "Resolve" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Reopen" }));
  expect(value.act).toHaveBeenCalledWith(
    [expect.objectContaining({ id: 7 })],
    { kind: "reopen" },
    "row",
  );
});

test("text from the hub is shown as text", () => {
  const { container } = show(
    issue({ topic: "<b>x</b>", summary: "<img src=x>" }),
  );
  const row = container.querySelector("li.lrow");
  expect(row?.querySelector("b:not(.lrow-host)")).toBeNull();
  expect(row?.querySelector("img")).toBeNull();
  expect(part(container, "headline")).toHaveTextContent("<b>x</b>");
  expect(part(container, "summary")).toHaveTextContent("<img src=x>");
});

test("the words and the chevron toggle and are not links", () => {
  const onToggle = vi.fn();
  const closed = show(issue(), { onToggle });
  expect(closed.container.querySelector('a[href^="/issues/"]')).toBeNull();
  const words = part(closed.container, "words") as HTMLElement;
  expect(words.tagName).toBe("BUTTON");
  expect(words).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(words);
  fireEvent.click(part(closed.container, "chev") as HTMLElement);
  expect(onToggle).toHaveBeenCalledTimes(2);
  closed.unmount();

  const opened = show(issue(), { open: true, children: <p>Under</p> });
  expect(part(opened.container, "words")).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  expect(part(opened.container, "chev")).toHaveAttribute(
    "aria-label",
    "Close Proxy live stream interruptions",
  );
  expect(screen.getByText("Under").closest(".lrow-main")).toBeNull();
});

test("both toggles say whether the row is open, and the words name what they open", () => {
  const closed = show(issue());
  expect(part(closed.container, "chev")).toHaveAttribute(
    "aria-expanded",
    "false",
  );
  expect(part(closed.container, "words")).not.toHaveAttribute("aria-controls");
  closed.unmount();

  const opened = show(issue(), { open: true, children: <p>Under</p> });
  expect(part(opened.container, "chev")).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  const controls = part(opened.container, "words")?.getAttribute(
    "aria-controls",
  );
  expect(document.getElementById(controls ?? "")).toContainElement(
    screen.getByText("Under"),
  );
});

test("a failure the hub gave for the row is said under it", () => {
  const { container } = show(issue(), {
    value: actions({ failures: new Map([[7, "The hub refused it."]]) }),
  });
  expect(container.querySelector(".row-failure")).toHaveTextContent(
    "The hub refused it.",
  );
});

test("a group's head holds its tick box, name, count, line and action in one row", () => {
  const { container } = render(
    <GroupHead
      id="g"
      name="Stopped"
      count={2}
      line="Not seen for 12 hours or more. Any that come back will say so."
      select={<input type="checkbox" aria-label="Select every issue" />}
      action={<button type="button">Resolve all 2</button>}
    />,
  );
  const head = container.querySelector(".lhead") as HTMLElement;
  expect(head).not.toHaveClass("needs");
  expect([...head.children].map((c) => c.tagName)).toEqual([
    "INPUT",
    "H2",
    "SPAN",
    "SPAN",
    "BUTTON",
  ]);
  expect(head.querySelector("h2")).toHaveAttribute("id", "g");
  expect(head.querySelector("h2")).toHaveTextContent("Stopped");
  expect(head.children[2]).toHaveTextContent("2 issues");
  expect(head.querySelector(".lhead-line")).toHaveTextContent(
    "Not seen for 12 hours or more.",
  );

  const needs = render(
    <GroupHead
      id="n"
      name="Needs you"
      count={1}
      line="You were alerted about these, or they changed since triage."
      select={null}
      needs
    />,
  );
  expect(needs.container.querySelector(".lhead")).toHaveClass("needs");
  expect(needs.container.querySelector(".lhead")).toHaveTextContent("1 issue");
});
