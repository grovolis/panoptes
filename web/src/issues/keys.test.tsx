import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/preact";
import { expect, onTestFinished, test, vi } from "vitest";

import { App } from "../app";
import {
  signedInRoutes,
  streamsDashboard,
  stubApi,
  type Call,
  type Reply,
} from "../test-helpers";
import { KEYS } from "./keys";
import { DONE_SHOWN_MS } from "./list";

const MIN = 60_000;

type Body = Record<string, unknown>;

const TOTALS = {
  open: 3,
  hosts: 1,
  needs: 0,
  can_wait: 3,
  types: {
    observation: 1,
    critical: 0,
    error: 2,
    warning: 0,
    info: 0,
    debug: 0,
    other: 0,
  },
};

function row(overrides: Body = {}): Body {
  return {
    id: 42,
    title: "Device not responding",
    kind: "log",
    status: "open",
    hard_rule: false,
    level: 40,
    count: 5,
    first_seen_ms: Date.now() - 60 * MIN,
    last_seen_ms: Date.now() - 3 * MIN,
    source: { id: 1, name: "nas" },
    stream: { id: 11, name: "app" },
    muted_until_ms: null,
    muted: false,
    pin: null,
    severity: "digest",
    stream_pin: null,
    stream_pin_origin: null,
    flapping: false,
    during_learning: false,
    alert_sent_ms: null,
    summary: null,
    fold: null,
    topic: null,
    related: 0,
    ...overrides,
  };
}

const ROWS = [
  row({ id: 1, title: "Disk is slow", action: "mute_day" }),
  row({ id: 2, title: "Noisy cron", action: "ignore_pattern" }),
  row({
    id: 3,
    title: "Container unhealthy",
    kind: "observation",
    level: null,
    stream: null,
    action: "resolve",
  }),
];

function detail(issue: Body): Reply {
  return {
    body: {
      ...issue,
      samples: [],
      hours: [],
      baseline_per_hour: null,
      events: [],
      changes: [],
      first_logged_ms: null,
      last_logged_ms: null,
      assessment: null,
      source_learning_until_ms: 0,
      related_issues: [],
    },
  };
}

function open(
  rows: Body[] = ROWS,
  extra: Body = {},
  path = "/issues?group=none",
  more: Parameters<typeof stubApi>[0] = {},
) {
  const answers: Parameters<typeof stubApi>[0] = {};
  for (const r of rows) {
    const id = String(r.id);
    answers[`GET /api/issues/${id}`] = detail(r);
    for (const what of ["resolve", "reopen", "mute", "ignore", "pin"]) {
      answers[`POST /api/issues/${id}/${what}`] = {
        body: {
          ...r,
          status:
            what === "resolve" || what === "ignore"
              ? "resolved"
              : what === "reopen"
                ? "open"
                : r.status,
          muted: what === "mute",
          rule_id: 5,
        },
      };
    }
  }
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/dashboard": streamsDashboard(),
      "GET /api/issues": {
        body: { issues: rows, next: null, folds: [], totals: TOTALS, ...extra },
      },
      ...answers,
      ...more,
    }),
  );
  window.history.replaceState(null, "", path);
  render(<App />);
  return fetched;
}

function posted(fetched: { calls: Call[] }): Call[] {
  return fetched.calls.filter(
    (c) => c.method === "POST" && c.path !== "/api/issues/looked",
  );
}

function wordsOf(name: string): HTMLElement {
  const found = [...document.querySelectorAll<HTMLElement>(".lrow-words")].find(
    (w) => w.textContent.includes(name),
  );
  if (found === undefined) throw new Error(`no row reads ${name}`);
  return found;
}

async function shown(name = "Container unhealthy"): Promise<void> {
  await waitFor(() => wordsOf(name));
}

// Whether the key was left to the browser (its default not prevented).
function key(
  name: string,
  init: KeyboardEventInit = {},
  target?: Element,
): boolean {
  return fireEvent.keyDown(target ?? document.activeElement ?? document.body, {
    key: name,
    ...init,
  });
}

function settle(): Promise<void> {
  return new Promise((r) => setTimeout(r, 20));
}

// Once an action has ended, when the rows' buttons take a press again.
function idle(): Promise<void> {
  return waitFor(() => {
    expect(document.querySelector('[aria-disabled="true"]')).toBeNull();
  });
}

function rowWithFocus(): string | undefined {
  return document.activeElement?.closest<HTMLElement>("li.lrow")?.textContent;
}

test("J and K move focus to the next and previous row, from anywhere on the page", async () => {
  // By host, where a topic's issues fold.
  open(
    [
      ...ROWS,
      row({ id: 4, title: "Fan a", topic: "Fans", fold: "topic:fans" }),
      row({ id: 5, title: "Fan b", topic: "Fans", fold: "topic:fans" }),
    ],
    { folds: [{ key: "topic:fans", label: "Fans", count: 2, hosts: 1 }] },
    "/issues?group=host",
  );
  await shown();
  // From the search field's neighbourhood, outside any row.
  (document.querySelector("h1") as HTMLElement).focus();
  key("j");
  expect(document.activeElement).toBe(wordsOf("Disk is slow"));
  key("j");
  expect(document.activeElement).toBe(wordsOf("Noisy cron"));
  key("k");
  expect(document.activeElement).toBe(wordsOf("Disk is slow"));
  // Stops at the top.
  key("k");
  expect(document.activeElement).toBe(wordsOf("Disk is slow"));
  key("j");
  key("j");
  key("j");
  // A fold is one stop, open or not; its members are not stops.
  const fold = document.activeElement as HTMLElement;
  expect(fold.closest("li.lrow")).toHaveAttribute("data-fold", "topic:fans");
  fireEvent.click(fold);
  expect(document.querySelectorAll(".lfold-member")).toHaveLength(2);
  key("j");
  expect(document.activeElement).toBe(fold);
  key("k");
  expect(document.activeElement).toBe(wordsOf("Container unhealthy"));
});

test("A accepts the focused row's suggestion; on an ignore it opens the confirm", async () => {
  const fetched = open();
  await shown();
  wordsOf("Disk is slow").focus();
  key("a");
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/1/mute")[0]?.body).toEqual({
      for_minutes: 1440,
    });
  });
  await waitFor(() => {
    expect(document.querySelector(".lrow-done")).toHaveTextContent(
      "Muted for a day",
    );
  });
  await idle();
  wordsOf("Noisy cron").focus();
  key("a");
  expect(
    await screen.findByRole("heading", { name: "Ignore this pattern?" }),
  ).toBeInTheDocument();
  expect(fetched.to("POST /api/issues/2/ignore")).toHaveLength(0);
});

test("E resolves the focused row", async () => {
  const fetched = open();
  await shown();
  wordsOf("Container unhealthy").focus();
  key("e");
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/3/resolve")).toHaveLength(1);
  });
  expect(posted(fetched)).toHaveLength(1);
});

test("J and E act with the focus on a row's tick box", async () => {
  const fetched = open();
  await shown();
  screen.getByRole("checkbox", { name: "Select Disk is slow" }).focus();
  key("j");
  expect(document.activeElement).toBe(wordsOf("Noisy cron"));
  screen.getByRole("checkbox", { name: "Select Container unhealthy" }).focus();
  key("e");
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/3/resolve")).toHaveLength(1);
  });
});

test("M opens the focused row's Mute menu", async () => {
  const fetched = open();
  await shown();
  wordsOf("Disk is slow").focus();
  key("m");
  const menu = await screen.findByRole("group", { name: "Mute for" });
  expect(menu.closest("li.lrow")?.textContent).toContain("Disk is slow");
  expect(posted(fetched)).toHaveLength(0);
});

test("I opens the Ignore confirm, and does nothing on an observation", async () => {
  const fetched = open();
  await shown();
  wordsOf("Container unhealthy").focus();
  key("i");
  await new Promise((r) => setTimeout(r, 20));
  expect(
    screen.queryByRole("heading", { name: "Ignore this pattern?" }),
  ).toBeNull();
  wordsOf("Disk is slow").focus();
  key("i");
  const heading = await screen.findByRole("heading", {
    name: "Ignore this pattern?",
  });
  expect(heading.closest("li.lrow")?.textContent).toContain("Disk is slow");
  expect(posted(fetched)).toHaveLength(0);
});

test("I then Cancel or Esc on a row with no suggestion leaves the focus on its words", async () => {
  open([...ROWS, row({ id: 4, title: "Quiet log", action: null })]);
  await shown("Quiet log");
  for (const leave of ["cancel", "escape"] as const) {
    wordsOf("Quiet log").focus();
    key("i");
    const heading = await screen.findByRole("heading", {
      name: "Ignore this pattern?",
    });
    const item = heading.closest("li.lrow") as HTMLElement;
    if (leave === "cancel") {
      fireEvent.click(within(item).getByRole("button", { name: "Cancel" }));
    } else {
      key("Escape");
    }
    await waitFor(() => {
      expect(
        screen.queryByRole("heading", { name: "Ignore this pattern?" }),
      ).toBeNull();
    });
    expect(document.activeElement, leave).toBe(wordsOf("Quiet log"));
  }
});

test("X ticks the focused row", async () => {
  open();
  await shown();
  wordsOf("Noisy cron").focus();
  key("x");
  await waitFor(() => {
    expect(
      screen.getByRole("checkbox", { name: "Select Noisy cron" }),
    ).toBeChecked();
  });
  key("x");
  await waitFor(() => {
    expect(
      screen.getByRole("checkbox", { name: "Select Noisy cron" }),
    ).not.toBeChecked();
  });
});

test("Z undoes the last change, wherever the focus is", async () => {
  const fetched = open();
  await shown();
  wordsOf("Container unhealthy").focus();
  key("e");
  await waitFor(() => {
    expect(document.querySelector(".lrow-undo")).not.toBeNull();
  });
  await idle();
  (document.querySelector("h1") as HTMLElement).focus();
  key("z");
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/3/reopen")).toHaveLength(1);
  });
});

test("Esc closes the open menu, then the open row", async () => {
  open();
  await shown();
  const words = wordsOf("Disk is slow");
  words.focus();
  key("Enter");
  fireEvent.click(words);
  expect(words).toHaveAttribute("aria-expanded", "true");
  key("m");
  await screen.findByRole("group", { name: "Mute for" });
  // The focus is put back on the words, out of the menu.
  words.focus();
  key("Escape");
  await waitFor(() => {
    expect(screen.queryByRole("group", { name: "Mute for" })).toBeNull();
  });
  expect(words).toHaveAttribute("aria-expanded", "true");
  words.focus();
  key("Escape");
  await waitFor(() => {
    expect(words).toHaveAttribute("aria-expanded", "false");
  });
  expect(document.activeElement).toBe(words);
});

test("a key does nothing while the owner types, holds a modifier or has a menu open", async () => {
  const fetched = open();
  await shown();
  const search = screen.getByRole("searchbox", { name: "Search issues" });
  search.focus();
  key("e", {}, search);
  wordsOf("Container unhealthy").focus();
  key("a", { metaKey: true });
  key("e", { ctrlKey: true });
  key("e", { altKey: true });
  wordsOf("Disk is slow").focus();
  key("m");
  await screen.findByRole("group", { name: "Mute for" });
  wordsOf("Container unhealthy").focus();
  key("m");
  key("e");
  await new Promise((r) => setTimeout(r, 20));
  expect(posted(fetched)).toHaveLength(0);
  expect(screen.getAllByRole("group", { name: "Mute for" })).toHaveLength(1);
});

test("with no row focused, A, E, M, I and X do nothing", async () => {
  const fetched = open();
  await shown();
  (document.querySelector("h1") as HTMLElement).focus();
  for (const k of ["a", "e", "m", "i", "x"]) key(k);
  await new Promise((r) => setTimeout(r, 20));
  expect(posted(fetched)).toHaveLength(0);
  expect(screen.queryByRole("group", { name: "Mute for" })).toBeNull();
  expect(screen.queryByRole("group", { name: "Selected issues" })).toBeNull();
  expect(rowWithFocus()).toBeUndefined();
});

test("the hint line names the keys and turns them off, remembered", async () => {
  window.localStorage.removeItem(KEYS);
  const fetched = open();
  await shown();
  const hint = document.querySelector(".keys-hint") as HTMLElement;
  expect(hint.textContent).toBe(
    "J K move Enter open in place A accept the suggestion E resolve M mute I ignore X tick Z undo Esc close Turn the shortcuts off",
  );
  fireEvent.click(
    screen.getByRole("button", { name: "Turn the shortcuts off" }),
  );
  expect(window.localStorage.getItem(KEYS)).toBe("off");
  // Turned off, no key acts and the line shrinks to the way back.
  expect(document.querySelector(".keys-hint")?.textContent).toBe(
    "Turn the shortcuts on",
  );
  (document.querySelector("h1") as HTMLElement).focus();
  key("j");
  expect(rowWithFocus()).toBeUndefined();
  wordsOf("Container unhealthy").focus();
  key("e");
  await new Promise((r) => setTimeout(r, 20));
  expect(posted(fetched)).toHaveLength(0);
  fireEvent.click(
    screen.getByRole("button", { name: "Turn the shortcuts on" }),
  );
  expect(window.localStorage.getItem(KEYS)).toBeNull();
  key("e");
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/3/resolve")).toHaveLength(1);
  });
});

test("turned off in an earlier visit, no key acts and the line reads Turn the shortcuts on", async () => {
  window.localStorage.setItem(KEYS, "off");
  const fetched = open();
  await shown();
  expect(document.querySelector(".keys-hint")?.textContent).toBe(
    "Turn the shortcuts on",
  );
  wordsOf("Container unhealthy").focus();
  key("e");
  key("j");
  await new Promise((r) => setTimeout(r, 20));
  expect(posted(fetched)).toHaveLength(0);
  expect(document.activeElement).toBe(wordsOf("Container unhealthy"));
  window.localStorage.removeItem(KEYS);
});

test("a storage that throws reads as on", async () => {
  vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
    throw new Error("blocked");
  });
  onTestFinished(() => {
    vi.restoreAllMocks();
  });
  open();
  await shown();
  expect(
    screen.getByRole("button", { name: "Turn the shortcuts off" }),
  ).toBeInTheDocument();
});

test("on a coarse pointer there is no hint line and no listener", async () => {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: query === "(pointer: coarse)",
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  }));
  const adding = vi.spyOn(document, "addEventListener");
  onTestFinished(() => {
    vi.restoreAllMocks();
  });
  const fetched = open();
  await shown();
  expect(document.querySelector(".keys-hint")).toBeNull();
  const kinds = adding.mock.calls.map(([type]) => type);
  // The search's slash is its own; the keys add nothing beyond it.
  expect(kinds.filter((t) => t === "keydown")).toHaveLength(1);
  wordsOf("Container unhealthy").focus();
  key("e");
  await new Promise((r) => setTimeout(r, 20));
  expect(posted(fetched)).toHaveLength(0);
});

test("on a phone there is no hint line and no key acts", async () => {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: query === "(max-width: 719px)",
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  }));
  const fetched = open();
  await shown();
  expect(document.querySelector(".keys-hint")).toBeNull();
  wordsOf("Container unhealthy").focus();
  key("e");
  await new Promise((r) => setTimeout(r, 20));
  expect(posted(fetched)).toHaveLength(0);
});

test("with a modal dialog open, Z and J send nothing and move no focus", async () => {
  const fetched = open();
  await shown();
  wordsOf("Container unhealthy").focus();
  key("e");
  await waitFor(() => {
    expect(document.querySelector(".lrow-undo")).not.toBeNull();
  });
  await idle();
  const sheet = document.createElement("div");
  sheet.setAttribute("role", "dialog");
  sheet.setAttribute("aria-modal", "true");
  sheet.innerHTML = '<button type="button">Close</button>';
  document.body.append(sheet);
  const inside = sheet.querySelector<HTMLElement>("button") as HTMLElement;
  inside.focus();
  key("z");
  key("j");
  await settle();
  expect(fetched.to("POST /api/issues/3/reopen")).toHaveLength(0);
  expect(document.activeElement).toBe(inside);
  // Pressed from outside the sheet, the keys still leave it alone.
  key("j", {}, document.body);
  await settle();
  expect(document.activeElement).toBe(inside);
  sheet.remove();
});

test("a Mute menu asked for is not opened over a failed read, nor later", async () => {
  open(ROWS, {}, "/issues?group=none", {
    "GET /api/issues/1": { status: 500, body: { detail: "The hub failed." } },
  });
  await shown();
  const words = wordsOf("Disk is slow");
  words.focus();
  key("m");
  await screen.findByText("The hub failed.");
  await settle();
  expect(screen.queryByRole("group", { name: "Mute for" })).toBeNull();
  // Opened again by hand, the row does not open the menu either.
  fireEvent.click(words);
  fireEvent.click(words);
  await screen.findByText("The hub failed.");
  await settle();
  expect(screen.queryByRole("group", { name: "Mute for" })).toBeNull();
});

test("a close no menu took does not close a confirm opened later", async () => {
  open();
  await shown();
  // A confirm of the list's that is no row's controls.
  const foreign = document.createElement("div");
  foreign.className = "confirm";
  document.querySelector(".issue-list")?.append(foreign);
  wordsOf("Disk is slow").focus();
  key("Escape");
  await settle();
  foreign.remove();
  const item = wordsOf("Noisy cron").closest("li.lrow") as HTMLElement;
  fireEvent.click(
    within(item).getByRole("button", { name: /Ignore this pattern/ }),
  );
  await settle();
  expect(
    screen.getByRole("heading", { name: "Ignore this pattern?" }),
  ).toBeInTheDocument();
});

test("E and X do nothing while an action runs", async () => {
  const fetched = open();
  await shown();
  wordsOf("Container unhealthy").focus();
  key("e");
  key("e");
  wordsOf("Disk is slow").focus();
  key("x");
  key("e");
  await idle();
  expect(posted(fetched).map((c) => c.path)).toEqual(["/api/issues/3/resolve"]);
  expect(
    screen.getByRole("checkbox", { name: "Select Disk is slow" }),
  ).not.toBeChecked();
});

test("J, K and Z keep the browser's default when they do nothing", async () => {
  open();
  await shown();
  wordsOf("Disk is slow").focus();
  // The first row: K has nowhere to go; J has.
  expect(key("k")).toBe(true);
  expect(key("j")).toBe(false);
  // Nothing to take back.
  expect(key("z")).toBe(true);
  wordsOf("Container unhealthy").focus();
  expect(key("j")).toBe(true);
});

test("the Mute menu M asks for still opens when the rows are read again while its row reads", async () => {
  vi.useFakeTimers({
    shouldAdvanceTime: true,
    toFake: ["setTimeout", "clearTimeout"],
  });
  onTestFinished(() => {
    vi.useRealTimers();
  });
  const fetched = open();
  await shown();
  wordsOf("Container unhealthy").focus();
  key("e");
  await waitFor(() => {
    expect(document.querySelector(".lrow-undo")).not.toBeNull();
  });
  await idle();
  // The opened row's detail waits until the rows have been read again.
  let release = () => {};
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  const stubbed = globalThis.fetch;
  vi.stubGlobal("fetch", (input: string, init?: RequestInit) =>
    input.endsWith("/api/issues/1")
      ? gate.then(() => stubbed(input, init))
      : stubbed(input, init),
  );
  wordsOf("Disk is slow").focus();
  key("m");
  const reads = fetched.to("GET /api/issues").length;
  // The resolved row leaves, and the list reads its rows again.
  vi.advanceTimersByTime(DONE_SHOWN_MS);
  await waitFor(() => {
    expect(fetched.to("GET /api/issues").length).toBeGreaterThan(reads);
  });
  await settle();
  release();
  expect(
    await screen.findByRole("group", { name: "Mute for" }),
  ).toBeInTheDocument();
});
