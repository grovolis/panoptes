import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/preact";
import { expect, test, vi } from "vitest";

import { JumpBox } from "./jump";
import style from "./style.css?raw";
import { type Reply, ruleFor, stubApi, winning } from "./test-helpers";

const SOURCES: Reply = {
  body: {
    sources: [
      {
        id: 3,
        name: "db-1",
        kind: "docker_agent",
        enabled: true,
        first_read_ms: 0,
        streams: [
          { id: 31, name: "postgres", gone: false },
          { id: 32, name: "pgbackup", gone: false },
          { id: 33, name: "old-cron", gone: true },
        ],
      },
      {
        id: 4,
        name: "web-1",
        kind: "docker_local",
        enabled: true,
        first_read_ms: 0,
        streams: [{ id: 41, name: "caddy", gone: false }],
      },
    ],
  },
};

function issues(...rows: [number, string, string, string | null][]): Reply {
  return {
    body: {
      issues: rows.map(([id, title, host, stream]) => ({
        id,
        title,
        source: { id: 3, name: host },
        stream: stream === null ? null : { id: 31, name: stream },
      })),
      next: null,
      folds: [],
      cursor: null,
      now_ms: 0,
      totals: null,
    },
  };
}

function open(routes: Parameters<typeof stubApi>[0] = {}) {
  const fetched = stubApi({
    "GET /api/sources/streams": SOURCES,
    "GET /api/issues": issues(),
    ...routes,
  });
  const onClose = vi.fn();
  render(<JumpBox onClose={onClose} />);
  return { fetched, onClose };
}

function box(): HTMLInputElement {
  return screen.getByRole("combobox", {
    name: "Jump to a page, host, service or issue",
  });
}

function options(): string[] {
  return screen.queryAllByRole("option").map((o) => o.textContent);
}

function type(value: string) {
  fireEvent.input(box(), { target: { value } });
}

test("the box is a dialog over the page with its field focused and the seven pages listed", () => {
  open();
  const dialog = screen.getByRole("dialog", { name: "Jump to" });
  expect(dialog).toHaveAttribute("aria-modal", "true");
  expect(dialog.parentElement).toHaveClass("veil");
  expect(document.activeElement).toBe(box());
  expect(box()).toHaveAttribute(
    "placeholder",
    "Jump to a page, host, service or issue",
  );
  expect(options().slice(0, 7)).toEqual([
    "TodayPage",
    "IssuesPage",
    "TimelinePage",
    "HostsPage",
    "LogsPage",
    "TuningPage",
    "SettingsPage",
  ]);
  // The field owns the list, and says which row Enter would open.
  const list = screen.getByRole("listbox");
  expect(box()).toHaveAttribute("aria-controls", list.id);
  expect(box()).toHaveAttribute("aria-expanded", "true");
  const first = screen.getAllByRole("option")[0];
  expect(first).toHaveAttribute("aria-selected", "true");
  expect(box()).toHaveAttribute("aria-activedescendant", first?.id);
});

test("it reads the hosts and their services once, and finds them by name, case ignored", async () => {
  const { fetched } = open();
  await waitFor(() => {
    expect(options()).toContain("db-1Host");
  });
  type("DB");
  await waitFor(() => {
    expect(options()).toEqual([
      "db-1Host",
      "postgres on db-1Service",
      "pgbackup on db-1Service",
    ]);
  });
  type("cad");
  expect(options()).toEqual(["caddy on web-1Service"]);
  // A service that is gone is not somewhere to go.
  type("cron");
  expect(options()).toEqual([]);
  expect(fetched.to("GET /api/sources/streams")).toHaveLength(1);
  const hrefs = () =>
    screen
      .getAllByRole("option")
      .map((o) => o.querySelector("a")?.getAttribute("href"));
  type("db-1");
  expect(hrefs()).toEqual([
    "/hosts/3",
    "/hosts/3/services/31",
    "/hosts/3/services/32",
  ]);
});

test("from two letters on it asks the hub for the open issues of that name", async () => {
  const { fetched } = open({
    "GET /api/issues": issues(
      [44, "Disk nearly full", "db-1", null],
      [45, "Backup overran its disk quota", "db-1", "pgbackup"],
    ),
  });
  type("d");
  await new Promise((done) => setTimeout(done, 250));
  expect(fetched.to("GET /api/issues")).toHaveLength(0);
  type("disk");
  expect(await screen.findByText("Disk nearly full")).toBeInTheDocument();
  expect(options()).toEqual([
    "Disk nearly fullIssue on db-1",
    "Backup overran its disk quotaIssue, pgbackup on db-1",
  ]);
  const [call] = fetched.to("GET /api/issues");
  const asked = new URLSearchParams(call?.path.split("?")[1]);
  expect(Object.fromEntries(asked)).toEqual({
    status: "open",
    q: "disk",
    limit: "6",
    totals: "0",
  });
  expect(
    screen
      .getAllByRole("option")
      .map((o) => o.querySelector("a")?.getAttribute("href")),
  ).toEqual(["/issues/44", "/issues/45"]);
});

test("the letters typed while it waits ask once, for the last of them", async () => {
  const { fetched } = open({
    "GET /api/issues": issues([44, "Disk nearly full", "db-1", null]),
  });
  type("di");
  type("dis");
  type("disk");
  await screen.findByText("Disk nearly full");
  expect(fetched.to("GET /api/issues").map((c) => c.path)).toEqual([
    "/api/issues?status=open&q=disk&limit=6&totals=0",
  ]);
});

test("the issues of an earlier search are not shown under a later one", async () => {
  open({
    "GET /api/issues": (call) =>
      call.path.includes("q=disk")
        ? issues([44, "Disk nearly full", "db-1", null])
        : issues(),
  });
  type("disk");
  await screen.findByText("Disk nearly full");
  type("tuning");
  expect(options()).toEqual(["TuningPage"]);
});

test("the arrows move through the rows, round the ends, and Enter opens the chosen one", async () => {
  window.history.replaceState(null, "", "/");
  const { onClose } = open();
  await waitFor(() => {
    expect(options()).toContain("db-1Host");
  });
  type("o");
  const rows = () => screen.getAllByRole("option");
  const chosen = () =>
    rows().findIndex((o) => o.getAttribute("aria-selected") === "true");
  expect(options().slice(0, 3)).toEqual(["TodayPage", "HostsPage", "LogsPage"]);
  expect(chosen()).toBe(0);
  fireEvent.keyDown(box(), { key: "ArrowDown" });
  expect(chosen()).toBe(1);
  expect(box()).toHaveAttribute("aria-activedescendant", rows()[1]?.id);
  fireEvent.keyDown(box(), { key: "ArrowUp" });
  fireEvent.keyDown(box(), { key: "ArrowUp" });
  expect(chosen()).toBe(rows().length - 1);
  fireEvent.keyDown(box(), { key: "ArrowDown" });
  fireEvent.keyDown(box(), { key: "ArrowDown" });
  fireEvent.keyDown(box(), { key: "Enter" });
  expect(window.location.pathname).toBe("/hosts");
  expect(onClose).toHaveBeenCalledTimes(1);
});

test("typing starts again at the first row, and Enter with nothing found goes nowhere", () => {
  window.history.replaceState(null, "", "/issues");
  const { onClose } = open();
  fireEvent.keyDown(box(), { key: "ArrowDown" });
  fireEvent.keyDown(box(), { key: "ArrowDown" });
  type("s");
  expect(screen.getAllByRole("option")[0]).toHaveAttribute(
    "aria-selected",
    "true",
  );
  type("zzzz");
  expect(screen.getByText("Nothing by that name.")).toBeInTheDocument();
  expect(box()).not.toHaveAttribute("aria-activedescendant");
  fireEvent.keyDown(box(), { key: "Enter" });
  expect(window.location.pathname).toBe("/issues");
  expect(onClose).not.toHaveBeenCalled();
});

test("a press on a row opens it and closes the box, and a modified press is left to the browser", () => {
  window.history.replaceState(null, "", "/");
  const { onClose } = open();
  const tuning = screen.getByRole("option", { name: /Tuning/ });
  const link = tuning.querySelector("a") as HTMLElement;
  // The rows are reached with the arrows, so that Tab has one stop.
  expect(link).toHaveAttribute("tabindex", "-1");
  fireEvent.click(link, { metaKey: true });
  expect(window.location.pathname).toBe("/");
  fireEvent.click(link);
  expect(window.location.pathname).toBe("/tuning");
  expect(onClose).toHaveBeenCalled();
});

test("Escape closes it, and so does a press on the page behind, but not one inside", () => {
  const { onClose } = open();
  fireEvent.mouseDown(screen.getByRole("dialog"));
  fireEvent.mouseDown(box());
  expect(onClose).not.toHaveBeenCalled();
  fireEvent.keyDown(box(), { key: "Escape" });
  expect(onClose).toHaveBeenCalledTimes(1);
  fireEvent.mouseDown(document.querySelector(".veil") as Element);
  expect(onClose).toHaveBeenCalledTimes(2);
});

test("a press inside the box leaves the focus in the field", () => {
  open();
  const dialog = screen.getByRole("dialog");
  // Refused, which is what keeps the focus where it is.
  expect(fireEvent.mouseDown(dialog)).toBe(false);
  expect(
    fireEvent.mouseDown(screen.getAllByRole("option")[0] as HTMLElement),
  ).toBe(false);
  // In the field itself a press places the caret, as in any field.
  expect(fireEvent.mouseDown(box())).toBe(true);
  expect(document.activeElement).toBe(box());
});

test("Tab stays in the box, which has one stop", () => {
  open();
  const tab = fireEvent.keyDown(box(), { key: "Tab" });
  // Refused, so that the focus cannot leave for the page behind.
  expect(tab).toBe(false);
  expect(document.activeElement).toBe(box());
});

test("when the hub answers neither read the pages are still there", async () => {
  const { fetched } = open({
    "GET /api/sources/streams": { status: 500 },
    "GET /api/issues": { status: 500 },
  });
  type("is");
  await waitFor(() => {
    expect(fetched.to("GET /api/issues")).toHaveLength(1);
  });
  expect(options()).toEqual(["IssuesPage"]);
});

test("names from a host or a log are shown as text", async () => {
  const hostile = '<img src=x onerror="alert(1)">';
  open({
    "GET /api/sources/streams": {
      body: {
        sources: [
          {
            id: 9,
            name: hostile,
            kind: "docker_local",
            enabled: true,
            first_read_ms: 0,
            streams: [],
          },
        ],
      },
    },
    "GET /api/issues": issues([7, hostile, hostile, null]),
  });
  type("img");
  await waitFor(() => {
    expect(screen.getAllByRole("option")).toHaveLength(2);
  });
  expect(document.querySelector("img")).toBeNull();
  expect(
    within(screen.getByRole("listbox")).getAllByText(hostile),
  ).toHaveLength(2);
});

test("at most nine rows are shown", async () => {
  open({
    "GET /api/sources/streams": {
      body: {
        sources: Array.from({ length: 12 }, (_, at) => ({
          id: at + 1,
          name: `host-${String(at + 1)}`,
          kind: "docker_agent",
          enabled: true,
          first_read_ms: 0,
          streams: [],
        })),
      },
    },
  });
  await waitFor(() => {
    expect(options()).toHaveLength(9);
  });
  type("host-");
  expect(options()).toHaveLength(9);
});

test("the box sits over everything, its rows are touch-sized on a touch screen and the chosen one shows when forced", () => {
  const css = style.replace(/\/\*[\s\S]*?\*\//g, "").replace(/\s+/g, " ");
  expect(css).toMatch(
    /\.veil \{[^}]*position: fixed;[^}]*inset: 0;[^}]*background: var\(--veil\);/,
  );
  expect(css).toMatch(/\.palette \{[^}]*width: min\(620px, 92vw\);/);
  expect(css).toMatch(
    /\.palette li\[aria-selected="true"\] a \{ background: var\(--tile\);/,
  );
  expect(css).toMatch(
    /@media \(pointer: coarse\) \{[^@]*\.palette li a(,[^{]*)? \{ min-height: 44px; \}/,
  );
  expect(css).toMatch(
    /@media \(forced-colors: active\) \{[^@]*\.palette li\[aria-selected="true"\] a \{ forced-color-adjust: none; background: Highlight; color: HighlightText; \}/,
  );
  // The field's caret is its focus mark, since the focus never leaves it.
  expect(css).toMatch(/\.palette input:focus-visible \{ outline: none; \}/);
});

test("the box floats as glass over the veil", () => {
  open();
  const dialog = screen.getByRole("dialog", { name: "Jump to" });
  expect(dialog).toHaveClass("glass");
  // The glass's own ground, corners and shadow, with nothing of the box's over
  // them.
  expect(winning(dialog, "background")).toBe("var(--glass)");
  expect(winning(dialog, "border-radius")).toBe("20px");
  expect(winning(dialog, "box-shadow")).toBe("var(--shadow-glass)");
  expect(ruleFor(".palette input")).toMatch(/height: 48px;/);
  expect(ruleFor(".palette li a")).toMatch(/border-radius: 12px;/);
});
