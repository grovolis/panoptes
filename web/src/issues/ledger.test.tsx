import { fireEvent, render, screen, within } from "@testing-library/preact";
import type { ComponentChildren } from "preact";
import { expect, test, vi } from "vitest";

import { stubApi } from "../test-helpers";
import type { IssueRow } from "./issue";
import {
  type Fold,
  FoldRow,
  foldKind,
  GroupHead,
  LedgerRow,
  type RowContext,
} from "./ledger";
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
    stream_pin_origin: null,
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
    done: new Map(),
    undo: vi.fn(),
    undoLast: vi.fn(),
    copy: vi.fn(),
    assessed: vi.fn(),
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

test("row shows After fact", () => {
  const linked = show(
    issue({
      maintenance: { id: 3, words: "the Docker upgrade on <b>alpha</b>" },
    }),
  );
  const facts = Array.from(
    linked.container.querySelectorAll(".lrow-l1 .fact"),
  ).map((f) => f.textContent);
  expect(facts).toContain("After the Docker upgrade on <b>alpha</b>");
  expect(linked.container.querySelector(".lrow-l1 b")).toBeNull();
  linked.unmount();

  const plain = show(issue({ maintenance: null }));
  expect(plain.container.querySelector(".lrow-l1 .fact")).toBeNull();
});

test("a row first seen since the owner looked says so, in an activity group only", () => {
  for (const bucket of ["live", "wait", "stopped"]) {
    const { container, unmount } = show(
      issue({ first_seen_ms: NOW - 30 * MIN, bucket }),
      { context: { since: NOW - 60 * MIN } },
    );
    expect(container.querySelector(".lrow-l1 .fact"), bucket).toHaveTextContent(
      "New since you looked",
    );
    unmount();
  }
  for (const bucket of ["needs", "aside", null]) {
    const { container, unmount } = show(
      issue({ first_seen_ms: NOW - 30 * MIN, bucket }),
      { context: { since: NOW - 60 * MIN } },
    );
    expect(container.textContent, String(bucket)).not.toContain(
      "New since you looked",
    );
    unmount();
  }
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
      line="You were alerted about these, or they changed since they were assessed."
      select={null}
      needs
    />,
  );
  expect(needs.container.querySelector(".lhead")).toHaveClass("needs");
  expect(needs.container.querySelector(".lhead")).toHaveTextContent("1 issue");
});

// --- folds ---------------------------------------------------------------------------------

function showFold(
  fold: Fold,
  members: IssueRow[],
  opts: { value?: ListActionsValue; context?: Partial<RowContext> } = {},
) {
  return render(
    <ListActions.Provider value={opts.value ?? actions()}>
      <ul>
        <FoldRow
          fold={fold}
          members={members}
          context={{ ...CONTEXT, ...opts.context }}
          grouped
        />
      </ul>
    </ListActions.Provider>,
  );
}

const REGISTRY = "ERR query timed out table=<str>";

function registry(): IssueRow[] {
  const db = Array<number>(24).fill(0);
  db[23] = 2;
  db[20] = 1;
  const store = Array<number>(24).fill(0);
  store[23] = 3;
  return [
    issue({
      id: 21,
      title: REGISTRY,
      level: 40,
      topic: null,
      count: 17,
      summary: "Hourly at times.",
      source: { id: 2, name: "db-1" },
      stream: { id: 21, name: "registry-agent" },
      fold: `hosts:${REGISTRY}`,
      last_day: db,
      last_seen_ms: NOW - 35 * MIN,
    }),
    issue({
      id: 22,
      title: REGISTRY,
      level: 40,
      topic: null,
      count: 6,
      summary: "About every five hours.",
      source: { id: 3, name: "store-2" },
      stream: { id: 22, name: "registry-agent" },
      fold: `hosts:${REGISTRY}`,
      last_day: store,
      last_seen_ms: NOW - 24 * MIN,
    }),
  ];
}

const HOSTS_FOLD: Fold = {
  key: `hosts:${REGISTRY}`,
  label: REGISTRY,
  count: 2,
  hosts: 2,
};

function media(): IssueRow[] {
  return [
    "Connection lost",
    "Error setting up connection",
    "Closed by peer",
  ].map((title, n) =>
    issue({
      id: 31 + n,
      title: `${title} id=<n>`,
      count: 12 - n,
      topic: "Media player reconnects",
      summary: `Member ${String(n)}.`,
      source: { id: 4, name: "Home Assistant" },
      stream: { id: 41, name: "Core" },
      fold: "topic:media player reconnects",
    }),
  );
}

const TOPIC_FOLD: Fold = {
  key: "topic:media player reconnects",
  label: "Media player reconnects",
  count: 3,
  hosts: 1,
};

const CHECK_FOLD: Fold = {
  key: "4:device_offline:open",
  label: "14 devices are offline in Home Assistant",
  count: 14,
  hosts: 1,
};

function devices(): IssueRow[] {
  return [0, 1, 2].map((n) =>
    issue({
      id: 51 + n,
      title: `Device offline: sensor-${String(n)}`,
      kind: "observation",
      level: null,
      topic: null,
      count: 1,
      summary: null,
      source: { id: 4, name: "Home Assistant" },
      stream: null,
      fold: CHECK_FOLD.key,
      present: Array<boolean>(24).fill(true),
    }),
  );
}

const HA_CONTEXT = { kinds: new Map([[4, "home_assistant"]]) };

test("the kind of a fold is told by its key", () => {
  expect(foldKind(`hosts:${REGISTRY}`)).toBe("hosts");
  expect(foldKind("topic:media player reconnects")).toBe("topic");
  expect(foldKind("4:device_offline:open")).toBe("check");
});

test("a hosts fold says how many hosts and names them", () => {
  const { container } = showFold(HOSTS_FOLD, registry());
  const row = container.querySelector("li.lrow") as HTMLElement;
  expect(row).toHaveAttribute("data-fold", HOSTS_FOLD.key);
  expect(part(row, "host")).toHaveTextContent("2 hosts");
  expect(part(row, "stream")).toHaveTextContent("db-1, store-2");
  // The lead's headline: no topic here, so its pattern with chips.
  expect(part(row, "headline")).toHaveTextContent(
    "ERR query timed out table=str",
  );
  expect(row.querySelectorAll(".lrow-headline .tok")).toHaveLength(1);
  // Where already counts the hosts, and the board draws no count chip.
  expect(row.querySelector(".lrow-count")).toBeNull();
  expect(part(row, "type")).toHaveTextContent("Error");
  // The members are equally quiet, so the first on the page leads.
  expect(part(row, "summary")).toHaveTextContent("Hourly at times.");
  expect(part(row, "aside")).toHaveTextContent("23 seen");
  // No suggestion: only the chevron.
  const buttons = row.querySelectorAll(".lrow-do button");
  expect(buttons).toHaveLength(1);
  expect(buttons[0]).toHaveClass("lrow-chev");
});

test("a hosts fold leads with the topic when its lead has one", () => {
  const [db, store] = registry() as [IssueRow, IssueRow];
  const { container } = showFold(HOSTS_FOLD, [
    { ...db, topic: "Registry agent database timeouts" },
    { ...store, topic: "Registry agent database timeouts" },
  ]);
  expect(part(container, "headline")).toHaveTextContent(
    "Registry agent database timeouts",
  );
  expect(container.querySelector(".lrow-headline .tok")).toBeNull();
});

test("a topic fold names its host over how many issues", () => {
  const listed = showFold(TOPIC_FOLD, media(), { context: HA_CONTEXT });
  const row = listed.container.querySelector("li.lrow") as HTMLElement;
  expect(part(row, "headline")).toHaveTextContent("Media player reconnects");
  expect(row.querySelector(".lrow-count")).toHaveTextContent("3");
  expect(part(row, "host")).toHaveTextContent("Home Assistant");
  expect(part(row, "stream")).toHaveTextContent("3 issues");
  expect(part(row, "type")).toHaveTextContent("Warning");
  expect(part(row, "summary")?.textContent).toBe("Member 0.");
  expect(part(row, "aside")).toHaveTextContent("33 seen");
  listed.unmount();

  const named = showFold(TOPIC_FOLD, media(), {
    context: { ...HA_CONTEXT, named: true },
  });
  expect(part(named.container, "host")).toBeNull();
  expect(part(named.container, "stream")).toHaveTextContent("3 issues");
});

test("a topic fold across two hosts says 2 hosts and names them", () => {
  const [first, second, third] = media() as [IssueRow, IssueRow, IssueRow];
  const { container } = showFold({ ...TOPIC_FOLD, hosts: 2 }, [
    first,
    { ...second, source: { id: 5, name: "Kitchen hub" } },
    { ...third, source: { id: 5, name: "Kitchen hub" } },
  ]);
  const row = container.querySelector("li.lrow") as HTMLElement;
  expect(part(row, "headline")).toHaveTextContent("Media player reconnects");
  expect(row.querySelector(".lrow-count")).toHaveTextContent("3");
  expect(part(row, "host")).toHaveTextContent("2 hosts");
  expect(part(row, "stream")).toHaveTextContent("Home Assistant, Kitchen hub");
});

test("a topic fold across hosts says N hosts with one member on the page", () => {
  const [first] = media() as [IssueRow];
  const { container } = showFold({ ...TOPIC_FOLD, count: 3, hosts: 2 }, [
    first,
  ]);
  const row = container.querySelector("li.lrow") as HTMLElement;
  expect(part(row, "host")).toHaveTextContent("2 hosts");
});

test("an open topic fold across hosts names each member's host", () => {
  window.history.replaceState({ folds: [TOPIC_FOLD.key] }, "", "/issues");
  const [first, second, third] = media() as [IssueRow, IssueRow, IssueRow];
  const members = [
    first,
    { ...second, source: { id: 5, name: "Kitchen hub" } },
    third,
  ];
  const across = showFold({ ...TOPIC_FOLD, hosts: 2 }, members);
  let names = [...across.container.querySelectorAll(".lfold-name")].map(
    (a) => a.textContent,
  );
  expect(names).toHaveLength(3);
  expect(names[0]).toContain("Home Assistant");
  expect(names[1]).toContain("Kitchen hub");
  expect(names[1]).toContain("Error setting up connection id=n");
  across.unmount();

  const one = showFold(TOPIC_FOLD, media(), { context: HA_CONTEXT });
  names = [...one.container.querySelectorAll(".lfold-name")].map(
    (a) => a.textContent,
  );
  expect(names[0]).toBe("Connection lost id=n");
});

test("a check's fold is the hub's sentence, which counts it, with no chip", () => {
  const { container } = showFold(CHECK_FOLD, devices(), {
    context: HA_CONTEXT,
  });
  expect(part(container, "headline")?.textContent).toBe(
    "14 devices are offline in Home Assistant",
  );
  expect(container.querySelector(".lrow-count")).toBeNull();
  expect(part(container, "type")).toHaveTextContent("Observation");
  expect(part(container, "host")).toHaveTextContent("Home Assistant");
  expect(part(container, "stream")).toHaveTextContent("The whole instance");
  expect(part(container, "rate")).toHaveTextContent("All day");
  expect(part(container, "aside")).toHaveTextContent("14 issues");
});

test("a fold's hours are its members' added up", () => {
  const { container } = showFold(HOSTS_FOLD, registry());
  const cells = container.querySelectorAll(".lrow-activity .strip .h");
  expect(cells).toHaveLength(24);
  // 5 in the last hour is the peak; 1 three hours before is a fifth of it.
  expect(cells[23]).toHaveClass("s3");
  expect(cells[20]).toHaveClass("s1");
  expect(part(container, "rate")).toHaveTextContent("About every 4 h");
});

test("opened, its members are lines that link to their pages", () => {
  const hosts = showFold(HOSTS_FOLD, registry());
  expect(hosts.container.querySelector(".lfold-members")).toBeNull();
  const words = part(hosts.container, "words") as HTMLElement;
  expect(words).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(words);
  expect(words).toHaveAttribute("aria-expanded", "true");
  const box = hosts.container.querySelector(".lfold-members") as HTMLElement;
  expect(words).toHaveAttribute("aria-controls", box.id);
  expect(window.history.state).toEqual({ folds: [HOSTS_FOLD.key] });
  const lines = box.querySelectorAll(".lfold-member");
  expect(lines).toHaveLength(2);
  const first = lines[0] as HTMLElement;
  const name = first.querySelector(".lfold-name") as HTMLElement;
  expect(name.tagName).toBe("A");
  expect(name).toHaveTextContent("db-1");
  expect(name).toHaveAttribute("href", "/issues/21");
  expect(first.querySelector(".lfold-summary")).toHaveTextContent(
    "Hourly at times.",
  );
  expect(first.querySelectorAll(".strip .h")).toHaveLength(24);
  expect(first.querySelector(".lfold-count")).toHaveTextContent("17 seen");
  // A member is a line: no tick box and no button of its own.
  expect(box.querySelector("input, button")).toBeNull();
  expect(box.querySelector("li.lrow, .lrow-main")).toBeNull();
  hosts.unmount();
  window.history.replaceState(null, "", "/");

  const topic = showFold(TOPIC_FOLD, media(), { context: HA_CONTEXT });
  fireEvent.click(part(topic.container, "chev") as HTMLElement);
  const names = [...topic.container.querySelectorAll(".lfold-name")];
  // The members share the topic, so each is named by its pattern.
  expect(names.map((a) => a.textContent)).toEqual([
    "Connection lost id=n",
    "Error setting up connection id=n",
    "Closed by peer id=n",
  ]);
  expect(names[1]).toHaveAttribute("href", "/issues/32");
});

test("a fold's lines and hosts come busiest first, whatever the page's order", () => {
  window.history.replaceState({ folds: [HOSTS_FOLD.key] }, "", "/issues");
  const { container } = showFold(HOSTS_FOLD, [...registry()].reverse());
  expect(part(container, "stream")).toHaveTextContent("db-1, store-2");
  expect(
    [...container.querySelectorAll(".lfold-name")].map((a) => a.textContent),
  ).toEqual(["db-1", "store-2"]);
  // Equally quiet, so the busiest leads.
  expect(part(container, "summary")).toHaveTextContent("Hourly at times.");
});

test("a member's link keeps the list's place for the way back", () => {
  window.history.replaceState({ folds: [HOSTS_FOLD.key] }, "", "/issues?q=x");
  window.scrollY = 300;
  const { container } = showFold(HOSTS_FOLD, registry());
  fireEvent.click(container.querySelector(".lfold-name") as HTMLElement);
  expect(window.location.pathname).toBe("/issues/21");
  expect(window.history.state).toEqual({ from: "/issues?q=x" });
  // The list's own entry, one back, kept where it was and its open fold.
  window.history.back();
  return vi.waitFor(() => {
    expect(window.location.pathname).toBe("/issues");
    expect(window.history.state).toEqual({
      folds: [HOSTS_FOLD.key],
      scroll: 300,
      rows: 0,
    });
  });
});

test("ticking a topic fold reads its members on every host, by topic alone", async () => {
  const shown = media();
  const rest = issue({
    id: 34,
    title: "Reconnected id=<n>",
    topic: "Media player reconnects",
    source: { id: 4, name: "Home Assistant" },
    fold: TOPIC_FOLD.key,
  });
  // The same topic, but in a check's fold, and in none.
  const checked = issue({
    id: 35,
    topic: "Media player reconnects",
    fold: "4:integration:open",
  });
  const loose = issue({
    id: 36,
    topic: "Media player reconnects",
    fold: null,
  });
  const fetched = stubApi({
    "GET /api/issues": {
      body: {
        issues: [...shown, rest, checked, loose],
        next: null,
        folds: [],
      },
    },
  });
  const value = actions();
  showFold({ ...TOPIC_FOLD, count: 4 }, shown, {
    value,
    context: HA_CONTEXT,
  });
  fireEvent.click(
    screen.getByRole("checkbox", { name: "Select Media player reconnects" }),
  );
  const more = vi.mocked(value.selectAll).mock.calls[0]?.[1];
  const read = await (more as () => Promise<IssueRow[]>)();
  expect(read.map((r) => r.id)).toEqual([31, 32, 33, 34]);
  const call = fetched.to("GET /api/issues")[0];
  expect(
    Object.fromEntries(new URLSearchParams(call?.path.split("?")[1] ?? "")),
  ).toEqual({
    status: "open",
    topic: "Media player reconnects",
    limit: "200",
  });
});

test("ticking a fold ticks every member", () => {
  const value = actions();
  showFold(TOPIC_FOLD, media(), { value, context: HA_CONTEXT });
  fireEvent.click(
    screen.getByRole("checkbox", {
      name: "Select Media player reconnects",
    }),
  );
  expect(value.selectAll).toHaveBeenCalledWith(media(), undefined);
});

test("ticking a hosts fold reads the members not shown by exact title", async () => {
  const shown = registry();
  const elsewhere = issue({
    id: 23,
    title: REGISTRY,
    source: { id: 5, name: "edge-3" },
    fold: HOSTS_FOLD.key,
  });
  const apart = issue({ id: 24, title: REGISTRY, fold: null });
  const fetched = stubApi({
    "GET /api/issues": {
      body: { issues: [...shown, elsewhere, apart], next: null, folds: [] },
    },
  });
  const value = actions();
  showFold({ ...HOSTS_FOLD, count: 3 }, shown, { value });
  fireEvent.click(
    screen.getByRole("checkbox", {
      name: "Select ERR query timed out table=str",
    }),
  );
  const more = vi.mocked(value.selectAll).mock.calls[0]?.[1];
  expect(more).toBeTypeOf("function");
  const read = await (more as () => Promise<IssueRow[]>)();
  expect(read.map((r) => r.id)).toEqual([21, 22, 23]);
  const call = fetched.to("GET /api/issues")[0];
  expect(
    Object.fromEntries(new URLSearchParams(call?.path.split("?")[1] ?? "")),
  ).toEqual({ status: "open", kind: "log", title: REGISTRY, limit: "200" });
});

test("ticking a fold reads its members in its own group under the list's filters, less those held", async () => {
  const shown = registry();
  const elsewhere = issue({
    id: 23,
    title: REGISTRY,
    source: { id: 5, name: "edge-3" },
    fold: HOSTS_FOLD.key,
  });
  const held = issue({
    id: 25,
    title: REGISTRY,
    source: { id: 6, name: "web-1" },
    fold: HOSTS_FOLD.key,
  });
  const fetched = stubApi({
    "GET /api/issues": {
      body: { issues: [...shown, elsewhere, held], next: null, folds: [] },
    },
  });
  const value = actions({
    done: new Map([[25, { words: "Set to Noise", undo: null, answer: held }]]),
  });
  showFold({ ...HOSTS_FOLD, count: 4 }, shown, {
    value,
    context: {
      scope: {
        filters: "status=open&q=query&severity=digest&limit=50",
        group: "live",
      },
    },
  });
  fireEvent.click(
    screen.getByRole("checkbox", {
      name: "Select ERR query timed out table=str",
    }),
  );
  const more = vi.mocked(value.selectAll).mock.calls[0]?.[1];
  const read = await (more as () => Promise<IssueRow[]>)();
  expect(read.map((r) => r.id)).toEqual([21, 22, 23]);
  const call = fetched.to("GET /api/issues")[0];
  expect(
    Object.fromEntries(new URLSearchParams(call?.path.split("?")[1] ?? "")),
  ).toEqual({
    status: "open",
    q: "query",
    severity: "digest",
    kind: "log",
    title: REGISTRY,
    bucket: "live",
    limit: "200",
  });
});

test("the rest of a fold is said and linked as built", () => {
  window.history.replaceState({ folds: [CHECK_FOLD.key] }, "", "/issues");
  const check = showFold(CHECK_FOLD, devices(), { context: HA_CONTEXT });
  expect(
    screen.getByRole("link", { name: "and 11 more of the same kind" }),
  ).toHaveAttribute("href", "/issues?source=4&type=observation&group=none");
  check.unmount();

  window.history.replaceState({ folds: [TOPIC_FOLD.key] }, "", "/issues");
  const topic = showFold({ ...TOPIC_FOLD, count: 5 }, media(), {
    context: HA_CONTEXT,
  });
  expect(
    screen.getByRole("link", { name: "and 2 more related" }),
  ).toHaveAttribute("href", "/issues?topic=Media+player+reconnects&group=none");
  topic.unmount();

  window.history.replaceState({ folds: [HOSTS_FOLD.key] }, "", "/issues");
  showFold({ ...HOSTS_FOLD, count: 4 }, registry());
  const rest = screen.getByRole("link", {
    name: "and 2 more of the same pattern",
  });
  expect(rest).toHaveAttribute(
    "href",
    `/issues?${new URLSearchParams({ q: REGISTRY, group: "none" }).toString()}`,
  );
  expect(rest.closest(".lfold-members")).toBeNull();
});

test("the rest of a hosts fold searches for its title within the search's limit", () => {
  const long = `ERR ${"x".repeat(120)}`;
  const [db, store] = registry() as [IssueRow, IssueRow];
  window.history.replaceState({ folds: [`hosts:${long}`] }, "", "/issues");
  showFold({ key: `hosts:${long}`, label: long, count: 3, hosts: 2 }, [
    { ...db, title: long },
    { ...store, title: long },
  ]);
  const rest = screen.getByRole("link", {
    name: "and 1 more of the same pattern",
  });
  const q = new URLSearchParams(
    rest.getAttribute("href")?.split("?")[1] ?? "",
  ).get("q");
  expect(q).toBe(long.slice(0, 100));
});

test("text from the hub in a member is shown as text", () => {
  const [db, store] = registry() as [IssueRow, IssueRow];
  window.history.replaceState({ folds: [HOSTS_FOLD.key] }, "", "/issues");
  const { container } = showFold(HOSTS_FOLD, [
    { ...db, summary: "<img src=x>", source: { id: 2, name: "<b>db</b>" } },
    store,
  ]);
  const box = container.querySelector(".lfold-members") as HTMLElement;
  expect(box.querySelector("img, b")).toBeNull();
  expect(box.querySelector(".lfold-name")).toHaveTextContent("<b>db</b>");
});

// A phone's width, as the page reads it through matchMedia.
function onPhone() {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: query === "(max-width: 719px)",
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  }));
}

test("More actions opens the row in place", () => {
  onPhone();
  const onToggle = vi.fn();
  const { container } = show(issue({ action: "mute_week" }), { onToggle });
  const more = screen.getByRole("button", { name: "More actions" });
  expect(more).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(more);
  expect(onToggle).toHaveBeenCalledTimes(1);
  // The suggestion and the button sit together under the row's lines.
  const buttons = more.parentElement as HTMLElement;
  expect(within(buttons).getByRole("button", { name: "Mute for a week" })).toBe(
    container.querySelector(".lrow-suggest"),
  );
});

test("on a phone a row with no suggestion has no button row, and a row is a column without its tick box, count, facts or chevron", () => {
  onPhone();
  const { container } = show(
    issue({ muted: true, muted_until_ms: NOW + 60 * MIN }),
    { context: { since: NOW - 30 * 24 * 60 * MIN } },
  );
  expect(screen.queryByRole("button", { name: "More actions" })).toBeNull();
  expect(container.querySelector(".lrow-do")).toBeNull();
  expect(container.querySelector(".lrow-tick")).toBeNull();
  expect(container.querySelector(".lrow-aside")).toBeNull();
  expect(container.querySelector(".fact")).toBeNull();
  expect(container.querySelector(".lrow-chev")).toBeNull();
  // The words, then the type, host and stream beside the strip and the rate.
  const main = container.querySelector(".lrow-main") as HTMLElement;
  expect([...main.children].map((c) => c.className)).toEqual([
    "lrow-words",
    "lrow-meta",
  ]);
  const meta = part(container, "meta") as HTMLElement;
  expect(meta.textContent.startsWith("Warningweb-1caddy")).toBe(true);
  expect(meta.querySelectorAll(".strip .h")).toHaveLength(12);
  expect(meta.querySelector(".lrow-rate")).not.toBeNull();
});

test("on a phone an opened row's well is inside the row", () => {
  onPhone();
  const { container } = show(issue(), {
    open: true,
    children: <div class="lopen">Well</div>,
  });
  const main = container.querySelector(".lrow-main") as HTMLElement;
  expect(main.querySelector(".lopen")).toHaveTextContent("Well");
});

test("on a phone a fold's members stack their name, strip and count over the summary", () => {
  onPhone();
  const [db, store] = registry() as [IssueRow, IssueRow];
  window.history.replaceState({ folds: [HOSTS_FOLD.key] }, "", "/issues");
  const { container } = showFold(HOSTS_FOLD, [db, store]);
  const main = container.querySelector(".lrow-main") as HTMLElement;
  expect(main.querySelector(".lfold-members")).not.toBeNull();
  const member = container.querySelector(".lfold-member") as HTMLElement;
  expect([...member.children].map((c) => c.className)).toEqual([
    "lfold-top",
    "lfold-summary",
  ]);
  expect(member.querySelector(".lfold-count .strip")).not.toBeNull();
  expect(member.querySelectorAll(".strip .h")).toHaveLength(12);
});

test("on a phone a group's head stacks its name and count, its line and its action, with no tick box", () => {
  onPhone();
  const { container } = render(
    <GroupHead
      id="g"
      name="Stopped"
      count={2}
      line="Not seen for 12 hours or more."
      select={<input type="checkbox" aria-label="Select every issue" />}
      action={<button type="button">Resolve all 2</button>}
    />,
  );
  const head = container.querySelector(".lhead") as HTMLElement;
  expect(screen.queryByRole("checkbox")).toBeNull();
  expect([...head.children].map((c) => c.tagName)).toEqual([
    "DIV",
    "SPAN",
    "BUTTON",
  ]);
  expect(head.children[0]).toHaveTextContent("Stopped2 issues");
});

test("above 720 px a row has no More actions", () => {
  show(issue({ action: "mute_week" }));
  expect(screen.queryByRole("button", { name: "More actions" })).toBeNull();
});
