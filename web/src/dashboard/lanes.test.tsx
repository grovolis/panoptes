import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/preact";
import { afterEach, expect, test, vi } from "vitest";

import { App } from "../app";
import css from "../style.css?raw";
import { authState, healthy, stubApi, type Reply } from "../test-helpers";
import type { SourceView } from "./dashboard";
import { type Lane, type LanesBody, useLanes } from "./hosts";
import { HostsSection, shades, useHostsView, viewHours } from "./lanes";

const H = 3_600_000;
const VIEW_KEY = "panoptes.hosts-view";

type Body = Record<string, unknown>;

function source(overrides: Partial<SourceView> = {}): SourceView {
  return {
    id: 1,
    name: "db-1",
    network: null,
    kind: "docker_agent",
    enabled: true,
    state: "healthy",
    error: null,
    events_per_hour: 120,
    last_read_ms: Date.now() - 60_000,
    open_issues: 0,
    learning_until_ms: 0,
    streams: [],
    ...overrides,
  };
}

function lane(sourceId: number, overrides: Partial<Lane> = {}): Lane {
  return {
    source_id: sourceId,
    events: Array.from({ length: 72 }, (_, i) => (i % 6) * 10),
    marks: Array.from({ length: 72 }, () => null),
    need: null,
    can_wait: 0,
    ...overrides,
  };
}

function lanesReply(items: Lane[], hours = 72): Reply {
  const body: LanesBody = {
    first_hour_ms: Date.now() - (hours - 1) * H,
    hours,
    lanes: items,
  };
  return { body };
}

// The section as the dashboard holds it, without the dashboard's own read.
function Harness(props: { sources: SourceView[] }) {
  const [view, setView] = useHostsView();
  const { lanes, failed } = useLanes(viewHours(view));
  return (
    <HostsSection
      sources={props.sources}
      now={Date.now()}
      view={view}
      onView={setView}
      lanes={lanes}
      failed={failed}
    />
  );
}

function section(sources: SourceView[], lanes: Reply) {
  const fetched = stubApi({ "GET /api/sources/lanes": lanes });
  render(<Harness sources={sources} />);
  return fetched;
}

function dashboard(sources: Body[]): Body {
  const now = Date.now();
  return {
    verdict: {
      state: "attention",
      needs: 1,
      streams: 1,
      sources: sources.length,
      last_run_ms: now - 30_000,
      next_run_ms: now + 270_000,
      learning: [],
    },
    needs: [
      {
        reason: "new",
        title: "ERROR one",
        issue_id: 42,
        source: { id: 1, name: "db-1" },
        stream: { id: 11, name: "app" },
        since_ms: now - 600_000,
        count: 5,
        level: 40,
        error: null,
        muted: false,
        alert_sent_ms: null,
        summary: null,
        fold: null,
        folded: 1,
      },
    ],
    needs_more: 0,
    can_wait: [
      {
        reason: "digest",
        title: "Slow query",
        issue_id: 43,
        source: { id: 1, name: "db-1" },
        stream: { id: 11, name: "app" },
        since_ms: now - 600_000,
        count: 2,
        level: 30,
        error: null,
        muted: false,
        alert_sent_ms: null,
        summary: null,
        fold: null,
        folded: 1,
      },
    ],
    can_wait_more: 0,
    pipeline: {
      events_read: 1200,
      candidates: 40,
      patterns: 6,
      known_or_ignored: 5,
      new_issues: 1,
      runs: 3,
      triaged: 0,
      model_cost_usd: "0.000000",
      model_cost_known: true,
      digest_items: 0,
      alerts: 0,
    },
    model: {
      state: "off",
      reason: "no_provider",
      sentence: "No model provider is set up, so issues are judged by rules.",
      preset: null,
      model: null,
      priced: false,
      last_error: null,
    },
    sources,
    interval_seconds: 300,
    next_digest_ms: null,
  };
}

function openPage(sources: Body[], lanes: Reply) {
  window.history.replaceState(null, "", "/");
  const fetched = stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": authState({ signed_in: true }),
    "GET /api/settings/pipeline": {
      body: { values: { interval_seconds: 300 } },
    },
    "GET /api/dashboard": { body: dashboard(sources) },
    "GET /api/sources/lanes": lanes,
  });
  render(<App />);
  return fetched;
}

// The lanes are read once the dashboard has answered, so wait for each read.
async function laneRead(
  fetched: ReturnType<typeof stubApi>,
  index: number,
): Promise<string> {
  return waitFor(() => {
    const call = fetched.to("GET /api/sources/lanes").at(index);
    if (call === undefined) throw new Error("not read yet");
    return call.path;
  });
}

async function cellsOf(link: HTMLElement): Promise<Element[]> {
  return waitFor(() => {
    const cells = Array.from(link.querySelectorAll(".cells i"));
    if (cells.length === 0) throw new Error("no cells yet");
    return cells;
  });
}

function laneLinks(region: HTMLElement): HTMLElement[] {
  return Array.from(region.querySelectorAll<HTMLElement>("a.lane"));
}

function viewButtons() {
  const group = screen.getByRole("group", { name: "Hosts view" });
  return {
    lanes: within(group).getByRole("button", { name: "Lanes" }),
    list: within(group).getByRole("button", { name: "List" }),
  };
}

// Every block that opens with this media query, joined.
function withinMedia(media: string): string {
  const opening = `@media ${media} {`;
  const blocks: string[] = [];
  for (
    let start = css.indexOf(opening);
    start >= 0;
    start = css.indexOf(opening, start + 1)
  ) {
    const body = start + opening.length;
    let depth = 1;
    for (let i = body; i < css.length; i += 1) {
      if (css[i] === "{") depth += 1;
      if (css[i] === "}") depth -= 1;
      if (depth === 0) {
        blocks.push(css.slice(body, i));
        break;
      }
    }
  }
  return blocks.join("\n");
}

function rule(selector: string, media: string): string {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return (
    new RegExp(`(?:^|[{}]\\s*)${escaped} \\{([^}]*)\\}`).exec(
      withinMedia(media),
    )?.[1] ?? ""
  );
}

afterEach(() => {
  vi.restoreAllMocks();
});

test("shades of nothing are nothing", () => {
  expect(shades([0, 0, 0])).toEqual([0, 0, 0]);
  expect(shades([])).toEqual([]);
});

test("shades keep the hours before a host was watched empty", () => {
  expect(shades([null, null, 0, 5])).toEqual([null, null, 0, 3]);
  expect(shades([null, null])).toEqual([null, null]);
});

test("shades are thirds of the busiest hour, the busiest itself the darkest", () => {
  expect(shades([1, 3, 4, 6, 7, 9])).toEqual([1, 1, 2, 2, 3, 3]);
});

test("one busy hour among quiet ones leaves the rest the palest", () => {
  expect(shades([2, 1, 3, 300, 0, 2])).toEqual([1, 1, 1, 3, 0, 1]);
});

test("lanes are grouped by network, those with a problem first and no network last", async () => {
  section(
    [
      source({ id: 1, name: "web-1", network: "Office" }),
      source({ id: 2, name: "db-1", network: "Warehouse", state: "attention" }),
      source({ id: 3, name: "ha-frontdesk", kind: "home_assistant" }),
      source({ id: 4, name: "web-2", network: "Office", enabled: false }),
      source({ id: 5, name: "backup-1", network: "Warehouse" }),
    ],
    lanesReply([
      lane(1),
      lane(2, {
        need: { reason: "worse", title: "Replication", stream: "postgres" },
      }),
      lane(3),
      lane(4),
      lane(5),
    ]),
  );
  const hosts = screen.getByRole("region", { name: "Hosts" });
  await within(hosts).findByRole("link", { name: "db-1: Worse, postgres" });
  expect(
    within(hosts)
      .getAllByRole("heading", { level: 3 })
      .map((h) => h.textContent),
  ).toEqual(["Warehouse", "Office", "No network"]);
  // A host turned off has no lane.
  expect(laneLinks(hosts).map((a) => a.getAttribute("href"))).toEqual([
    "/hosts/2",
    "/hosts/5",
    "/hosts/1",
    "/hosts/3",
  ]);
});

test("without any network there is no heading at all", async () => {
  section(
    [source({ id: 1, name: "web-1" }), source({ id: 2, name: "web-2" })],
    lanesReply([lane(1), lane(2)]),
  );
  const hosts = screen.getByRole("region", { name: "Hosts" });
  await within(hosts).findByRole("link", { name: "web-1: Quiet" });
  expect(within(hosts).queryByRole("heading", { level: 3 })).toBeNull();
  expect(within(hosts).queryByText("No network")).toBeNull();
});

test("one quiet host with no network is a single lane with nothing amber or red", async () => {
  section([source()], lanesReply([lane(1)]));
  const hosts = screen.getByRole("region", { name: "Hosts" });
  await within(hosts).findByRole("link", { name: "db-1: Quiet" });
  expect(laneLinks(hosts)).toHaveLength(1);
  expect(within(hosts).queryByRole("heading", { level: 3 })).toBeNull();
  expect(hosts.querySelector(".mark.down, .mark.worse, .mark.new")).toBeNull();
  expect(hosts.querySelector(".cells i.down, .cells i.now")).toBeNull();
  expect(hosts.querySelector(".cells i.earlier")).toBeNull();
});

test("a lane is one link named for its host and state, its cells hidden", async () => {
  const marks: Lane["marks"] = Array.from({ length: 72 }, () => null);
  marks[69] = "earlier";
  marks[70] = "now";
  marks[71] = "down";
  const events: Lane["events"] = Array.from({ length: 72 }, (_, i) =>
    i < 10 ? null : 6,
  );
  events[40] = 12;
  section(
    [source({ id: 7, name: "backup-1", state: "unreachable" })],
    lanesReply([
      lane(7, {
        events,
        marks,
        need: {
          reason: "unreachable",
          title: "backup-1 cannot be reached",
          stream: null,
        },
      }),
    ]),
  );
  const link = await screen.findByRole("link", {
    name: "backup-1: Unreachable",
  });
  expect(link).toHaveAttribute("href", "/hosts/7");
  expect(within(link).getByText("Unreachable")).toHaveClass("state", "down");
  const cells = await cellsOf(link);
  expect(link.querySelector(".cells")).toHaveAttribute("aria-hidden", "true");
  expect(cells).toHaveLength(72);
  // Oldest first: the hours before the host was watched are empty, and a
  // mark overrides the shade.
  expect(cells[0]).toHaveClass("none");
  expect(cells[10]).toHaveClass("s2");
  expect(cells[40]).toHaveClass("s3");
  expect(cells[69]).toHaveClass("earlier");
  expect(cells[70]).toHaveClass("now");
  expect(cells[71]).toHaveClass("down");
  expect(cells[71]).not.toHaveClass("s2");
  expect(within(link).getByText("120")).toHaveClass("rate");
});

test("a new host's history is right-aligned when it is shorter than the window", async () => {
  section(
    [source()],
    lanesReply([lane(1, { events: [3, 6], marks: [null, "alerted"] })]),
  );
  const link = await screen.findByRole("link", { name: "db-1: Quiet" });
  const cells = await cellsOf(link);
  expect(cells).toHaveLength(72);
  expect(cells[69]).toHaveClass("none");
  expect(cells[70]).toHaveClass("s2");
  expect(cells[71]).toHaveClass("alerted");
});

test("the legend names each mark", async () => {
  section([source()], lanesReply([lane(1)]));
  const hosts = screen.getByRole("region", { name: "Hosts" });
  await within(hosts).findByRole("link", { name: "db-1: Quiet" });
  const legend = hosts.querySelector(".lane-key") as HTMLElement;
  expect(
    Array.from(legend.querySelectorAll(":scope > span")).map(
      (s) => s.textContent,
    ),
  ).toEqual([
    "Activity, low to high",
    "Needs attention now",
    "Open earlier",
    "Alert sent, since resolved",
    "Unreachable",
  ]);
});

test("the stylesheet shows 72 cells on a wide screen, 48 at mid widths and 24 on a phone, and the legend only when wide", () => {
  expect(
    rule(".cells i:nth-last-child(n + 49)", "(max-width: 1179px)"),
  ).toContain("display: none;");
  expect(
    rule(".cells i:nth-last-child(n + 25)", "(max-width: 719px)"),
  ).toContain("display: none;");
  expect(rule(".lane-key", "(max-width: 1179px)")).toContain("display: none;");
});

test("the lanes' header spreads its hours over the strip and names the columns over theirs", () => {
  const head = /(?:^|[{}]\s*)\.lane\.lane-head \.ticks \{([^}]*)\}/.exec(
    css,
  )?.[1];
  expect(head).toContain("justify-content: space-between;");
  // Each width labels the first of the cells it shows.
  expect(rule(".lane.lane-head .from-72", "(max-width: 1179px)")).toContain(
    "display: none;",
  );
  expect(rule(".lane.lane-head .from-48", "(max-width: 1179px)")).toContain(
    "display: inline;",
  );
  expect(rule(".lane.lane-head .from-24", "(max-width: 719px)")).toContain(
    "display: inline;",
  );
  expect(/(?:^|[{}]\s*)\.lane \.rate \{([^}]*)\}/.exec(css)?.[1]).toContain(
    "text-align: right;",
  );
});

test("the lanes' header is laid out as a lane, with a label for the first hour and now", async () => {
  section([source()], lanesReply([lane(1)]));
  const hosts = screen.getByRole("region", { name: "Hosts" });
  await within(hosts).findByRole("link", { name: "db-1: Quiet" });
  const head = hosts.querySelector(".lane-head") as HTMLElement;
  expect(head).toHaveAttribute("aria-hidden", "true");
  expect(head).not.toHaveClass("axis");
  const ticks = head.querySelector(".ticks") as HTMLElement;
  expect(
    Array.from(ticks.children).map((c) => c.getAttribute("class")),
  ).toEqual(["from-72", "from-48", "from-24", null]);
  expect(ticks.lastElementChild).toHaveTextContent("now");
});

test("a host turned off has no lane, and the heading counts it apart", async () => {
  section(
    [
      source({ id: 1, name: "web-1" }),
      source({ id: 2, name: "web-2" }),
      source({ id: 3, name: "db-1", enabled: false, state: "off" }),
    ],
    lanesReply([lane(1), lane(2), lane(3)]),
  );
  const hosts = screen.getByRole("region", { name: "Hosts" });
  await within(hosts).findByRole("link", { name: "web-1: Quiet" });
  expect(laneLinks(hosts)).toHaveLength(2);
  expect(
    within(hosts).getByText("2 hosts, 0 streams, 1 turned off"),
  ).toBeInTheDocument();
  // The list shows every host, so counts them all.
  fireEvent.click(viewButtons().list);
  expect(within(hosts).getByText("3 hosts, 0 streams")).toBeInTheDocument();
});

test("with every host turned off the lanes say so", async () => {
  section([source({ enabled: false, state: "off" })], lanesReply([lane(1)]));
  expect(await screen.findByText("No host is turned on.")).toBeInTheDocument();
  expect(document.querySelector("a.lane")).toBeNull();
});

test("with no hosts at all the lanes say so", async () => {
  section([], lanesReply([]));
  expect(await screen.findByText("No hosts yet.")).toBeInTheDocument();
  expect(document.querySelector(".lane-head")).toBeNull();
});

test("switching views never draws the other view's hours, and a failed read says so", async () => {
  localStorage.setItem(VIEW_KEY, "list");
  const day = lanesReply(
    [
      lane(1, {
        events: Array.from({ length: 24 }, () => 5),
        marks: Array.from({ length: 24 }, () => null),
      }),
    ],
    24,
  );
  const fetched = stubApi({
    "GET /api/sources/lanes": (call) =>
      call.path.endsWith("hours=24")
        ? day
        : { status: 500, body: { detail: "Busy." } },
  });
  render(<Harness sources={[source()]} />);
  const hosts = screen.getByRole("region", { name: "Hosts" });
  await waitFor(() => {
    expect(hosts.querySelectorAll(".spark i")).toHaveLength(24);
  });
  fireEvent.click(viewButtons().lanes);
  // The day the list read is not drawn as three days with two empty.
  expect(hosts.querySelector(".cells")).toBeNull();
  expect(await laneRead(fetched, 1)).toBe("/api/sources/lanes?hours=72");
  expect(
    await within(hosts).findByText("The hosts' activity could not be read."),
  ).toBeInTheDocument();
  expect(hosts.querySelector(".cells")).toBeNull();
  expect(
    within(hosts).getByRole("link", { name: "db-1: Quiet" }),
  ).toBeInTheDocument();
});

test("a long host name or state wraps inside its lane", () => {
  for (const selector of [".lane .name", ".lane .say .state"]) {
    const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const body = new RegExp(`(?:^|[{}]\\s*)${escaped} \\{([^}]*)\\}`).exec(
      css,
    )?.[1];
    expect(body).toContain("overflow-wrap: anywhere;");
  }
  expect(rule(".lane", "(max-width: 719px)")).toContain(
    "grid-template-columns: minmax(0, 1fr) minmax(0, max-content);",
  );
});

test("the stylesheet gives the Lanes and List buttons 44 px targets on a coarse pointer", () => {
  expect(rule(".view-switch button", "(pointer: coarse)")).toContain(
    "min-height: 44px;",
  );
});

test("the choice of List is remembered and asks for a day", async () => {
  const fetched = openPage([source()], lanesReply([lane(1)]));
  await screen.findByRole("group", { name: "Hosts view" });
  let buttons = viewButtons();
  expect(buttons.lanes).toHaveAttribute("aria-pressed", "true");
  expect(buttons.list).toHaveAttribute("aria-pressed", "false");
  expect(await laneRead(fetched, 0)).toBe("/api/sources/lanes?hours=72");

  fireEvent.click(buttons.list);
  buttons = viewButtons();
  expect(buttons.list).toHaveAttribute("aria-pressed", "true");
  expect(buttons.lanes).toHaveAttribute("aria-pressed", "false");
  expect(await laneRead(fetched, 1)).toBe("/api/sources/lanes?hours=24");
  expect(localStorage.getItem(VIEW_KEY)).toBe("list");
  expect(document.querySelector(".overview")).toHaveClass("list");

  cleanup();
  const again = openPage([source()], lanesReply([lane(1)], 24));
  await screen.findByRole("group", { name: "Hosts view" });
  expect(viewButtons().list).toHaveAttribute("aria-pressed", "true");
  expect(await laneRead(again, 0)).toBe("/api/sources/lanes?hours=24");
  expect(document.querySelector(".host-list")).not.toBeNull();
  expect(document.querySelector("a.lane")).toBeNull();
});

test("without storage the page starts in Lanes and the control still switches", async () => {
  vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
    throw new DOMException("The operation is insecure.", "SecurityError");
  });
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
    throw new DOMException(
      "The quota has been exceeded.",
      "QuotaExceededError",
    );
  });
  openPage([source()], lanesReply([lane(1)]));
  await screen.findByRole("group", { name: "Hosts view" });
  expect(viewButtons().lanes).toHaveAttribute("aria-pressed", "true");
  expect(document.querySelector(".overview")).toHaveClass("lanes");

  fireEvent.click(viewButtons().list);
  expect(viewButtons().list).toHaveAttribute("aria-pressed", "true");
  expect(document.querySelector(".overview")).toHaveClass("list");

  fireEvent.click(viewButtons().lanes);
  expect(viewButtons().lanes).toHaveAttribute("aria-pressed", "true");
});

test("anything else in storage is Lanes", async () => {
  localStorage.setItem(VIEW_KEY, "grid");
  const fetched = openPage([source()], lanesReply([lane(1)]));
  await screen.findByRole("group", { name: "Hosts view" });
  expect(viewButtons().lanes).toHaveAttribute("aria-pressed", "true");
  expect(await laneRead(fetched, 0)).toBe("/api/sources/lanes?hours=72");
});

test("when the lanes cannot be read the page still shows, and each host keeps its state", async () => {
  openPage(
    [
      source({ id: 1, name: "db-1" }),
      source({ id: 2, name: "backup-1", state: "unreachable" }),
    ],
    { status: 500, body: { detail: "Busy." } },
  );
  expect(
    await screen.findByRole("heading", {
      level: 1,
      name: "1 issue needs your attention",
    }),
  ).toBeInTheDocument();
  expect(
    screen.getByRole("region", {
      name: "Since midnight, from log lines to alerts",
    }),
  ).toBeInTheDocument();
  expect(
    within(screen.getByRole("region", { name: "Needs attention" })).getByText(
      "ERROR one",
    ),
  ).toBeInTheDocument();
  expect(
    within(screen.getByRole("region", { name: "Can wait" })).getByText(
      "Slow query",
    ),
  ).toBeInTheDocument();
  const hosts = screen.getByRole("region", { name: "Hosts" });
  expect(
    await within(hosts).findByText("The hosts' activity could not be read."),
  ).toBeInTheDocument();
  const down = within(hosts).getByRole("link", {
    name: "backup-1: Unreachable",
  });
  expect(within(down).getByText("Unreachable")).toHaveClass("state", "down");
  expect(down.querySelector(".cells")).toBeNull();
  expect(
    within(hosts).getByRole("link", { name: "db-1: Quiet" }),
  ).toBeInTheDocument();

  // The control still switches, and the list keeps the hosts too.
  fireEvent.click(viewButtons().list);
  expect(viewButtons().list).toHaveAttribute("aria-pressed", "true");
  const list = screen.getByRole("region", { name: "Hosts" });
  expect(
    await within(list).findByText("The hosts' activity could not be read."),
  ).toBeInTheDocument();
  const row = within(list).getByRole("link", { name: /backup-1/ });
  expect(within(row).getByText("Unreachable")).toHaveClass("state", "down");
});
