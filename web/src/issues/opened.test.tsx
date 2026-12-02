import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/preact";
import { useState } from "preact/hooks";
import { afterEach, expect, test, vi } from "vitest";

import { stubApi, type Reply } from "../test-helpers";
import type { IssueDetail, IssueRow } from "./issue";
import { ListActions, type ListActionsValue } from "./list-actions";
import { OpenedRow, RowHeadline } from "./opened";

const NOW = new Date(2026, 10, 20, 14, 55).getTime();
const MIN = 60_000;

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function issue(overrides: Partial<IssueRow> = {}): IssueRow {
  return {
    id: 7,
    title: "warn http.handlers.reverse_proxy: aborting",
    kind: "log",
    status: "open",
    hard_rule: false,
    level: 30,
    count: 111,
    first_seen_ms: new Date(2026, 10, 12, 10, 4).getTime(),
    last_seen_ms: NOW - 53 * MIN,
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
    summary: "Live event streams through the proxy are cut off.",
    fold: null,
    topic: "Proxy live stream interruptions",
    related: 0,
    last_day: Array<number>(24).fill(0),
    present: null,
    action: "mute_week",
    action_reason: "The proxy recovers each time.",
    ...overrides,
  };
}

const VERDICT = {
  summary: "Live event streams through the proxy are cut off by the client.",
  cause: "A browser closes a long-lived stream when its tab sleeps.",
  next_step: "Nothing to fix on the host.",
  by: "model",
  model: "test-model",
  note: null,
  at_ms: NOW - 120 * MIN,
  model_severity: "digest" as const,
  base: "digest" as const,
  action: "mute_week",
  action_reason: "The client closes these streams itself.",
};

const ON = {
  state: "on" as const,
  reason: null,
  sentence: null,
  preset: "ollama",
  model: "test-model",
  priced: true,
  last_error: null,
};

function detail(row: IssueRow, overrides: Partial<IssueDetail> = {}) {
  return {
    ...row,
    samples: [
      {
        at_ms: new Date(2026, 10, 20, 9, 30).getTime(),
        slot: "recent",
        text: "an older sample",
      },
      {
        at_ms: new Date(2026, 10, 20, 14, 2).getTime(),
        slot: "recent",
        text: "warn  aborting with incomplete response\n  reading: context canceled\n  third line\n  fourth line\n",
      },
    ],
    hours: [],
    baseline_per_hour: null,
    events: [],
    changes: [],
    first_logged_ms: null,
    last_logged_ms: null,
    assessment: VERDICT,
    source_learning_until_ms: 0,
    model: ON,
    agent_details: null,
    related_issues: [],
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

function show(
  row: IssueRow,
  reply: Reply | ((call: { path: string }) => Reply),
  value = actions(),
) {
  const fetched = stubApi({ [`GET /api/issues/${String(row.id)}`]: reply });
  const view = render(
    <ListActions.Provider value={value}>
      <OpenedRow issue={row} now={NOW} />
    </ListActions.Provider>,
  );
  return { fetched, view, value };
}

async function well(): Promise<HTMLElement> {
  return waitFor(() => {
    const found = document.querySelector<HTMLElement>(".lopen-prose");
    if (found === null) throw new Error("not read yet");
    return found.closest<HTMLElement>(".lopen") as HTMLElement;
  });
}

test("opening a row reads its detail and shows the summary, cause, next step and latest lines", async () => {
  const row = issue();
  const { fetched } = show(row, { body: detail(row) });
  const opened = await well();
  expect(fetched.to("GET /api/issues/7")).toHaveLength(1);
  expect(opened.querySelector(".lopen-prose")).toHaveTextContent(
    VERDICT.summary,
  );
  const terms = opened.querySelector(".lopen-terms");
  expect(terms).toHaveTextContent(`Cause${VERDICT.cause}`);
  expect(terms).toHaveTextContent(`Next step${VERDICT.next_step}`);
  expect(opened.querySelector(".lopen-lines > span")).toHaveTextContent(
    "Latest lines, 14:02",
  );
  const pre = opened.querySelector(".lopen-lines pre");
  expect(pre?.textContent).toBe(
    "warn  aborting with incomplete response\n  reading: context canceled\n  third line",
  );
});

test("text from the hub is shown as text, never as markup", async () => {
  const row = issue();
  show(row, {
    body: detail(row, {
      assessment: { ...VERDICT, summary: "<b>bold</b>" },
      samples: [{ at_ms: NOW, slot: "recent", text: "<i>line</i> [redacted]" }],
    }),
  });
  const opened = await well();
  expect(opened.querySelector("b")).toBeNull();
  expect(opened.querySelector("i")).toBeNull();
  expect(opened.querySelector(".lopen-prose")).toHaveTextContent("<b>bold</b>");
  expect(opened.querySelector(".lopen-lines .redacted")).toHaveTextContent(
    "[redacted]",
  );
});

test("an observation shows its last day in place of lines", async () => {
  const present = Array<boolean>(24).fill(true);
  const row = issue({
    kind: "observation",
    level: null,
    stream: null,
    first_seen_ms: new Date(2026, 10, 17, 9, 12).getTime(),
    last_seen_ms: NOW - 2 * MIN,
    present,
  });
  show(row, { body: detail(row, { samples: [] }) });
  const opened = await well();
  expect(opened.querySelector("pre")).toBeNull();
  const day = opened.querySelector(".lopen-day");
  expect(day).toHaveTextContent("Last 24 hours");
  expect(day?.querySelectorAll(".strip .h")).toHaveLength(24);
  expect(day).toHaveTextContent("All day First seen 17 November at 09:12");
});

test("a row with a suggestion shows it filled, with the model's reason beside it", async () => {
  const row = issue();
  const { value } = show(row, { body: detail(row) });
  const opened = await well();
  const suggested = opened.querySelector<HTMLElement>(".lopen-suggested");
  expect(suggested).not.toBeNull();
  const go = within(suggested as HTMLElement).getByRole("button", {
    name: "Mute for a week",
  });
  expect(go).toHaveClass("btn", "primary");
  expect(suggested?.querySelector(".lopen-reason")).toHaveTextContent(
    VERDICT.action_reason,
  );
  fireEvent.click(go);
  expect(value.act).toHaveBeenCalledWith(
    [row],
    { kind: "mute", minutes: 10080, label: "a week" },
    "row",
  );
});

test("one without has no Suggested row", async () => {
  const row = issue({ action: null, action_reason: null });
  show(row, {
    body: detail(row, {
      assessment: { ...VERDICT, action: null, action_reason: null },
    }),
  });
  const opened = await well();
  expect(opened.querySelector(".lopen-suggested")).toBeNull();
  expect(
    within(opened).getByRole("button", { name: "Resolve" }),
  ).toBeInTheDocument();
});

test("an issue not assessed says so and offers Assess now", async () => {
  const row = issue({ status: "new", action: null, action_reason: null });
  const assessed = detail(row);
  const fetched = stubApi({
    "GET /api/issues/7": {
      body: detail(row, {
        assessment: null,
        source_learning_until_ms: NOW + 60 * MIN,
      }),
    },
    "POST /api/issues/7/assess": { body: assessed },
  });
  render(
    <ListActions.Provider value={actions()}>
      <OpenedRow issue={row} now={NOW} />
    </ListActions.Provider>,
  );
  const opened = await well();
  expect(opened.querySelector(".lopen-prose")).toHaveTextContent(
    "Not assessed yet. Its host is still learning what is normal, so Panoptes has not asked the model about it.",
  );
  // One way to assess it: the actions offer Assess again only once assessed.
  expect(
    within(opened).queryByRole("button", { name: "Assess again" }),
  ).toBeNull();
  fireEvent.click(within(opened).getByRole("button", { name: "Assess now" }));
  await waitFor(() => {
    expect(document.querySelector(".lopen-terms")).not.toBeNull();
  });
  expect(fetched.to("POST /api/issues/7/assess")).toHaveLength(1);
});

test("Assess again is disabled with the model's sentence while the model is off", async () => {
  const row = issue();
  show(row, {
    body: detail(row, {
      model: {
        ...ON,
        state: "off",
        reason: "no_provider",
        sentence:
          "No model provider is set up, so Panoptes runs without the model.",
      },
    }),
  });
  const opened = await well();
  const again = within(opened).getByRole("button", { name: "Assess again" });
  expect(again).toHaveAttribute("aria-disabled", "true");
  expect(opened).toHaveTextContent(
    "No model provider is set up, so Panoptes runs without the model.",
  );
});

test("Resolve, Mute and Ignore act as the row's did", async () => {
  const row = issue();
  const { value } = show(row, { body: detail(row) });
  const opened = await well();
  const bar = opened.querySelector<HTMLElement>(".lopen-actions");
  if (bar === null) throw new Error("no actions");
  const buttons = within(bar)
    .getAllByRole("button")
    .map((b) => b.textContent);
  expect(buttons).toEqual(["Resolve", "Mute…", "Ignore…", "Assess again"]);
  expect(bar.querySelector("svg")).toBeNull();

  fireEvent.click(within(bar).getByRole("button", { name: "Resolve" }));
  expect(value.act).toHaveBeenCalledWith([row], { kind: "resolve" }, "row");

  fireEvent.click(within(bar).getByRole("button", { name: "Mute…" }));
  const menu = within(bar).getByRole("group", { name: "Mute for" });
  expect(within(menu).getByLabelText(/reason/i)).toBeInTheDocument();
  fireEvent.click(within(menu).getByRole("button", { name: "1 hour" }));
  expect(value.act).toHaveBeenLastCalledWith(
    [row],
    expect.objectContaining({ kind: "mute", minutes: 60 }),
    "row",
  );

  fireEvent.click(within(bar).getByRole("button", { name: "Ignore…" }));
  const confirm = within(bar).getByRole("group", {
    name: "Ignore this pattern?",
  });
  expect(within(confirm).getByLabelText(/reason/i)).toBeInTheDocument();
  fireEvent.click(
    within(confirm).getByRole("button", { name: "Ignore the pattern" }),
  );
  expect(value.act).toHaveBeenLastCalledWith(
    [row],
    { kind: "ignore", reason: undefined },
    "row",
  );
});

test("Ignore is absent for an observation", async () => {
  const row = issue({ kind: "observation", level: null, stream: null });
  show(row, { body: detail(row, { samples: [] }) });
  const opened = await well();
  expect(within(opened).queryByRole("button", { name: "Ignore…" })).toBeNull();
  expect(
    within(opened).getByRole("button", { name: "Mute…" }),
  ).toBeInTheDocument();
});

test("a suggested ignore asks first, under the actions", async () => {
  const row = issue({ action: "ignore_pattern" });
  const { value } = show(row, {
    body: detail(row, {
      assessment: { ...VERDICT, action: "ignore_pattern" },
    }),
  });
  const opened = await well();
  fireEvent.click(
    within(opened).getByRole("button", { name: "Ignore this pattern…" }),
  );
  const bar = opened.querySelector<HTMLElement>(".lopen-actions");
  const confirm = within(bar as HTMLElement).getByRole("group", {
    name: "Ignore this pattern?",
  });
  expect(value.act).not.toHaveBeenCalled();
  fireEvent.click(
    within(confirm).getByRole("button", { name: "Ignore the pattern" }),
  );
  expect(value.act).toHaveBeenCalledWith(
    [row],
    { kind: "ignore", reason: undefined },
    "row",
  );
});

test("Open the issue goes to its page", async () => {
  const row = issue();
  show(row, { body: detail(row) });
  const opened = await well();
  const link = within(opened).getByRole("link", { name: "Open the issue" });
  expect(link).toHaveAttribute("href", "/issues/7");
  expect(link).toHaveClass("lopen-open");
});

test("while it is read the well says Reading the assessment.", () => {
  const row = issue();
  show(row, { hang: true });
  const opened = document.querySelector(".lopen");
  expect(opened).toHaveTextContent("Reading the assessment.");
  expect(screen.getByRole("status")).toHaveTextContent(
    "Reading the assessment.",
  );
  expect(opened?.querySelector(".lopen-actions")).toBeNull();
});

test("a failed read shows the hub's sentence, announced, and still offers what can be done", async () => {
  const row = issue();
  const { value } = show(row, {
    status: 404,
    body: { detail: "No such issue." },
  });
  expect(await screen.findByRole("alert")).toHaveTextContent("No such issue.");
  const opened = document.querySelector<HTMLElement>(".lopen");
  expect(opened).not.toHaveTextContent("Reading the assessment.");
  const bar = opened?.querySelector<HTMLElement>(".lopen-actions");
  if (bar == null) throw new Error("no actions");
  expect(
    within(bar)
      .getAllByRole("button")
      .map((b) => b.textContent),
  ).toEqual(["Resolve", "Mute…", "Ignore…"]);
  expect(
    within(bar).getByRole("link", { name: "Open the issue" }),
  ).toHaveAttribute("href", "/issues/7");
  fireEvent.click(within(bar).getByRole("button", { name: "Resolve" }));
  expect(value.act).toHaveBeenCalledWith([row], { kind: "resolve" }, "row");
});

test("another issue's well starts reading again rather than show the last one's", async () => {
  const first = issue();
  const second = issue({ id: 8, title: "another" });
  stubApi({
    "GET /api/issues/7": { body: detail(first) },
    "GET /api/issues/8": { hang: true },
  });
  const view = render(
    <ListActions.Provider value={actions()}>
      <OpenedRow issue={first} now={NOW} />
    </ListActions.Provider>,
  );
  await well();
  view.rerender(
    <ListActions.Provider value={actions()}>
      <OpenedRow issue={second} now={NOW} />
    </ListActions.Provider>,
  );
  await waitFor(() => {
    expect(document.querySelector(".lopen")).toHaveTextContent(
      "Reading the assessment.",
    );
  });
  expect(document.querySelector(".lopen-prose")).toBeNull();
});

test("the well's own buttons are described by the row's headline", async () => {
  const row = issue();
  stubApi({ "GET /api/issues/7": { body: detail(row) } });
  render(
    <ListActions.Provider value={actions()}>
      <RowHeadline.Provider value="headline-7">
        <OpenedRow issue={row} now={NOW} />
      </RowHeadline.Provider>
    </ListActions.Provider>,
  );
  const opened = await well();
  for (const name of ["Mute for a week", "Assess again", "Resolve"]) {
    expect(within(opened).getByRole("button", { name })).toHaveAttribute(
      "aria-describedby",
      "headline-7",
    );
  }
});

test("a detail that arrives after its row was closed is dropped", async () => {
  const row = issue();
  let answer: (value: Response) => void = () => {};
  const error = vi.spyOn(console, "error");
  vi.stubGlobal(
    "fetch",
    vi.fn(
      () =>
        new Promise<Response>((resolve) => {
          answer = resolve;
        }),
    ),
  );
  function Toggle() {
    const [open, setOpen] = useState(true);
    return (
      <ListActions.Provider value={actions()}>
        <button
          type="button"
          onClick={() => {
            setOpen(false);
          }}
        >
          Close
        </button>
        {open && <OpenedRow issue={row} now={NOW} />}
      </ListActions.Provider>
    );
  }
  render(<Toggle />);
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  answer(
    new Response(JSON.stringify(detail(row)), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    }),
  );
  await new Promise((r) => setTimeout(r, 20));
  expect(document.querySelector(".lopen")).toBeNull();
  expect(error).not.toHaveBeenCalled();
});

test("the read is aborted when the row closes", async () => {
  const row = issue();
  let signal: AbortSignal | undefined;
  vi.stubGlobal(
    "fetch",
    vi.fn((_: string, init?: RequestInit) => {
      signal = init?.signal ?? undefined;
      return new Promise<Response>(() => {});
    }),
  );
  const view = render(
    <ListActions.Provider value={actions()}>
      <OpenedRow issue={row} now={NOW} />
    </ListActions.Provider>,
  );
  await waitFor(() => {
    expect(signal).toBeDefined();
  });
  view.unmount();
  // Preact runs an unmounted effect's cleanup after the next paint.
  await waitFor(() => {
    expect(signal?.aborted).toBe(true);
  });
});
