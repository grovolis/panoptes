import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/preact";
import { useState } from "preact/hooks";
import { afterEach, expect, test, vi } from "vitest";

import { App } from "../app";
import { clock } from "../format";
import css from "../style.css?raw";
import { authState, healthy, stubApi, type Reply } from "../test-helpers";
import type { SourceView } from "./dashboard";
import { type Lane, type LanesBody, useLanes } from "./hosts";
import {
  HostsSection,
  resetSweep,
  shades,
  useHostsView,
  ViewSwitch,
  viewHours,
} from "./lanes";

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

// The section as the dashboard holds it, without the dashboard's own read:
// the switch sits in the verdict row, so it is beside the section here too.
function Harness(props: { sources: SourceView[]; lastReadMs?: number | null }) {
  const [view, setView] = useHostsView();
  const [round, setRound] = useState(0);
  const { lanes, failed } = useLanes(viewHours(view), round);
  return (
    <>
      <ViewSwitch view={view} onChange={setView} />
      <button
        type="button"
        onClick={() => {
          setRound((n) => n + 1);
        }}
      >
        Read again
      </button>
      <HostsSection
        sources={props.sources}
        now={Date.now()}
        view={view}
        lanes={lanes}
        failed={failed}
        lastReadMs={props.lastReadMs ?? null}
      />
    </>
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
        topic: null,
        related: 0,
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
        topic: null,
        related: 0,
        folded: 1,
      },
    ],
    can_wait_more: 0,
    heartbeat: {
      configured: false,
      last_ms: null,
      ok: null,
      failing_since_ms: null,
    },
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
    "Maintenance",
    "Unreachable",
  ]);
});

test("lane draws maintenance mark and legend", async () => {
  const marks: Lane["marks"] = Array.from({ length: 72 }, () => null);
  marks[60] = "maintenance";
  section([source()], lanesReply([lane(1, { marks })]));
  const link = await screen.findByRole("link", { name: "db-1: Quiet" });
  const cells = await cellsOf(link);
  expect(cells[60]).toHaveClass("maintenance");
  expect(cells[60]).not.toHaveClass("s2");
  const hosts = screen.getByRole("region", { name: "Hosts" });
  expect(hosts.querySelector(".lane-key i.maintenance")).not.toBeNull();
  expect(css).toMatch(/\.cells i\.maintenance,\s*\.lane-key i\.maintenance \{/);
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
  expect(
    within(screen.getByRole("region", { name: "Hosts" })).getByText(
      "3 hosts, 0 streams",
    ),
  ).toBeInTheDocument();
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
  await waitFor(() => {
    expect(
      screen
        .getByRole("region", { name: "Hosts" })
        .querySelectorAll(".spark i"),
    ).toHaveLength(24);
  });
  fireEvent.click(viewButtons().lanes);
  const hosts = screen.getByRole("region", { name: "Hosts" });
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

test("a long state wraps inside its lane and a long host name is cut", () => {
  const body = /(?:^|[{}]\s*)\.lane \.say \.state \{([^}]*)\}/.exec(css)?.[1];
  expect(body).toContain("overflow-wrap: anywhere;");
  expect(rule(".lane", "(max-width: 719px)")).toContain(
    "grid-template-columns: minmax(0, 1fr) minmax(0, max-content);",
  );
  const name = /(?:^|[{}]\s*)\.lane \.name b \{([^}]*)\}/.exec(css)?.[1];
  expect(name).toContain("text-overflow: ellipsis;");
  expect(name).toContain("white-space: nowrap;");
  expect(name).toContain("overflow: hidden;");
});

test("a host name of 80 characters with no space is one cut name, whole in the link's name", async () => {
  const long = "w".repeat(80);
  section([source({ name: long })], lanesReply([lane(1)]));
  const link = await screen.findByRole("link", { name: `${long}: Quiet` });
  const name = link.querySelector(".name b") as HTMLElement;
  expect(name).toHaveTextContent(long);
  expect(link.querySelector(".name .who")).toContainElement(name);
});

test("each lane has a tile of the host's initials, hidden from assistive technology, and keeps its name", async () => {
  section(
    [
      source({ id: 1, name: "web-1" }),
      source({ id: 2, name: "Home Assistant", kind: "home_assistant" }),
    ],
    lanesReply([lane(1), lane(2)]),
  );
  const web = await screen.findByRole("link", { name: "web-1: Quiet" });
  const tile = web.querySelector(".tile") as HTMLElement;
  expect(tile).toHaveTextContent("W1");
  expect(tile).toHaveAttribute("aria-hidden", "true");
  const ha = screen.getByRole("link", { name: "Home Assistant: Quiet" });
  expect(ha.querySelector(".tile")).toHaveTextContent("HA");
  expect(
    within(ha).getByText("Home Assistant", { selector: "b" }),
  ).toBeTruthy();
});

test("a lane whose first hours were not watched says since when, over those hours", async () => {
  const events = Array.from({ length: 72 }, (_, i) => (i < 29 ? null : 4));
  const first = new Date(2026, 10, 16, 10, 0).getTime();
  const fetched = stubApi({
    "GET /api/sources/lanes": {
      body: {
        first_hour_ms: first,
        hours: 72,
        lanes: [lane(1, { events }), lane(2)],
      },
    },
  });
  render(
    <Harness sources={[source({ id: 1 }), source({ id: 2, name: "web-1" })]} />,
  );
  await waitFor(() => {
    expect(fetched.to("GET /api/sources/lanes")).toHaveLength(1);
  });
  const young = await screen.findByRole("link", { name: "db-1: Quiet" });
  const since = await waitFor(() => {
    const found = young.querySelector(".cells .since");
    if (found === null) throw new Error("not drawn yet");
    return found;
  });
  expect(since).toHaveTextContent(/^Watched since (Mon|Tue) \d\d:00$/);
  expect(since.textContent).toBe("Watched since Tue 15:00");
  // The cells are still the 72 hours, so the note adds none.
  expect(young.querySelectorAll(".cells i")).toHaveLength(72);
  const old = screen.getByRole("link", { name: "web-1: Quiet" });
  expect(old.querySelector(".since")).toBeNull();
});

test("the ticks end in a tag with the time of the last read, and in plain now before one", async () => {
  section([source()], lanesReply([lane(1)]));
  const hosts = screen.getByRole("region", { name: "Hosts" });
  await within(hosts).findByRole("link", { name: "db-1: Quiet" });
  expect(hosts.querySelector(".lane-head .read-tag")).toBeNull();
  cleanup();

  const read = new Date(2026, 10, 19, 14, 5).getTime();
  stubApi({ "GET /api/sources/lanes": lanesReply([lane(1)]) });
  render(<Harness sources={[source()]} lastReadMs={read} />);
  const again = screen.getByRole("region", { name: "Hosts" });
  await within(again).findByRole("link", { name: "db-1: Quiet" });
  const tag = again.querySelector(".lane-head .ticks .read-tag");
  expect(tag).toHaveTextContent(clock(read));
  expect(tag?.parentElement?.lastElementChild).toBe(tag);
});

test("the lanes are a watch window, and its switch sits outside it", async () => {
  section([source({ network: "Office" })], lanesReply([lane(1)]));
  const hosts = screen.getByRole("region", { name: "Hosts" });
  await within(hosts).findByRole("link", { name: "db-1: Quiet" });
  expect(hosts).toHaveClass("window");
  expect(hosts).not.toHaveClass("panel");
  expect(hosts.querySelector(".lanes")).not.toBeNull();
  expect(hosts.querySelector(".lanes a.lane")).not.toBeNull();
  expect(hosts.querySelector(".lane-key")).not.toBeNull();
  expect(within(hosts).queryByRole("group", { name: "Hosts view" })).toBeNull();
  fireEvent.click(viewButtons().list);
  const list = screen.getByRole("region", { name: "Hosts" });
  expect(list).not.toHaveClass("window");
});

test("the first drawing of the lanes in a visit sweeps, and later ones are settled", async () => {
  resetSweep();
  section([source()], lanesReply([lane(1)]));
  await cellsOf(await screen.findByRole("link", { name: "db-1: Quiet" }));
  expect(document.querySelector(".lanes")).not.toHaveClass("settled");
  expect(document.querySelector(".cells i")).toHaveAttribute("style");
  cleanup();
  section([source()], lanesReply([lane(1)]));
  await cellsOf(await screen.findByRole("link", { name: "db-1: Quiet" }));
  expect(document.querySelector(".lanes")).toHaveClass("settled");
  expect(document.querySelector(".cells i")).not.toHaveAttribute("style");
});

test("each later read marks the newest hour as fresh, the first does not", async () => {
  resetSweep();
  section([source()], lanesReply([lane(1)]));
  const link = await screen.findByRole("link", { name: "db-1: Quiet" });
  const cells = await cellsOf(link);
  expect(link.querySelector(".cells i.fresh")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Read again" }));
  await waitFor(() => {
    expect(link.querySelectorAll(".cells i.fresh")).toHaveLength(1);
  });
  const fresh = link.querySelector(".cells i.fresh");
  expect(fresh).toBe(link.querySelectorAll(".cells i")[71]);
  expect(cells).toHaveLength(72);
});

test("the sweep, the fresh hour and the pulse are animations that reduced motion stops, and cells keep their colours when forced", () => {
  expect(css).toMatch(
    /\.lanes:not\(\.settled\) \.cells i \{[^}]*animation: sweep/,
  );
  expect(css).toMatch(/\.cells i\.fresh \{[^}]*animation: fresh/);
  expect(css).toMatch(/\.pulse::after \{[^}]*animation: ping/);
  const reduced = withinMedia("(prefers-reduced-motion: reduce)");
  expect(reduced).toContain("animation: none !important;");
  const forced = withinMedia("(forced-colors: active)");
  expect(forced).toMatch(/\.window[^{]*\{[^}]*forced-color-adjust: none;/);
});

test("the window is the one dark-ground box, with the cells 22 px tall and 2 px apart", () => {
  const plain = css.replace(/\/\*[\s\S]*?\*\//g, "");
  const window = /(?:^|[{}]\s*)\.window \{([^}]*)\}/.exec(plain)?.[1] ?? "";
  expect(window).toContain("background: var(--win);");
  expect(window).toContain("border: 1px solid var(--win-edge);");
  expect(window).toContain("border-radius: var(--r-window);");
  expect(window).toContain(
    "box-shadow: inset 0 1px 0 var(--win-top), var(--sh-2);",
  );
  const cells = /(?:^|[{}]\s*)\.cells \{([^}]*)\}/.exec(plain)?.[1] ?? "";
  expect(cells).toContain("height: 22px;");
  expect(cells).toContain("gap: 2px;");
  const lane = /(?:^|[{}]\s*)\.lane \{([^}]*)\}/.exec(plain)?.[1] ?? "";
  expect(lane).toContain(
    "grid-template-columns: 184px minmax(0, 1fr) 76px 148px;",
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
  expect(document.querySelector(".overview")).toHaveClass("across");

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
    within(screen.getByRole("region", { name: "Needs attention" })).getByText(
      /1 can wait/,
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

// Boxes for the elements the readout measures, as a browser would lay them
// out: the lanes 1 000 px wide from 100, each cell 8 px at a 13 px pitch from
// 110, the readout 210 by 80.
function stubGeometry(sizes = { lanes: 1000, readout: 210 }) {
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(
    function (this: Element) {
      const box = (left: number, top: number, width: number, height: number) =>
        ({
          left,
          top,
          width,
          height,
          right: left + width,
          bottom: top + height,
          x: left,
          y: top,
          toJSON: () => ({}),
        }) as DOMRect;
      if (this.classList.contains("lanes"))
        return box(100, 50, sizes.lanes, 300);
      if (this.classList.contains("readout"))
        return box(0, 0, sizes.readout, 80);
      if (this.matches("a.lane")) {
        const row = Array.from(document.querySelectorAll("a.lane")).indexOf(
          this,
        );
        return box(100, 120 + row * 40, 1000, 36);
      }
      const hour = this.getAttribute("data-hour");
      if (hour !== null) return box(110 + Number(hour) * 13, 130, 8, 22);
      return box(0, 0, 0, 0);
    },
  );
}

const MON_10 = new Date(2026, 10, 16, 10).getTime();

function fixedHours(items: Lane[]): Reply {
  const body: LanesBody = {
    first_hour_ms: MON_10,
    hours: items[0]?.events.length ?? 0,
    lanes: items,
  };
  return { body };
}

async function hover(name: string, hour: number | null = null) {
  const link = await screen.findByRole("link", { name });
  const cells = await cellsOf(link);
  const cell =
    hour === null
      ? cells[0]
      : link.querySelector(`[data-hour="${String(hour)}"]`);
  if (cell === null || cell === undefined) throw new Error("no such cell");
  fireEvent.pointerMove(cell);
  return { link, cell };
}

test("a cell carries its host and its hour in the lane, and the lane keeps its label", async () => {
  section([source()], fixedHours([lane(1)]));
  const link = await screen.findByRole("link", { name: "db-1: Quiet" });
  const cells = await cellsOf(link);
  expect(cells[0]).toHaveAttribute("data-source", "1");
  expect(cells[0]).toHaveAttribute("data-hour", "0");
  expect(cells[71]).toHaveAttribute("data-hour", "71");
  expect(link.querySelector(".cells")).toHaveAttribute("aria-hidden", "true");
});

test("the pointer over a cell shows one readout with the host and the hour", async () => {
  stubGeometry();
  section(
    [source()],
    fixedHours([lane(1, { events: Array.from({ length: 72 }, () => 312) })]),
  );
  expect(screen.queryByRole("tooltip")).toBeNull();
  await hover("db-1: Quiet", 5);
  const tip = screen.getByRole("tooltip");
  expect(screen.getAllByRole("tooltip")).toHaveLength(1);
  expect(within(tip).getByText("db-1")).toBeInTheDocument();
  expect(within(tip).getByText("Mon 16 Nov, 15:00")).toBeInTheDocument();
  expect(within(tip).getByText("312 lines")).toBeInTheDocument();
  expect(within(tip).getByText("Quiet")).toBeInTheDocument();
});

test("the readout takes the hour of the cell under the pointer when the lane is longer than the cells shown", async () => {
  stubGeometry();
  section(
    [source()],
    fixedHours([
      lane(1, {
        events: Array.from({ length: 80 }, (_, i) => i),
        marks: Array.from({ length: 80 }, () => null),
      }),
    ]),
  );
  const link = await screen.findByRole("link", { name: "db-1: Quiet" });
  const cells = await cellsOf(link);
  expect(cells).toHaveLength(72);
  expect(cells[0]).toHaveAttribute("data-hour", "8");
  fireEvent.pointerMove(cells[0] as Element);
  const tip = screen.getByRole("tooltip");
  expect(within(tip).getByText("Mon 16 Nov, 18:00")).toBeInTheDocument();
  expect(within(tip).getByText("8 lines")).toBeInTheDocument();
});

test("the cells before a short lane's history are not read", async () => {
  stubGeometry();
  section(
    [source()],
    fixedHours([lane(1, { events: [4, 5, 6], marks: [null, null, null] })]),
  );
  const link = await screen.findByRole("link", { name: "db-1: Quiet" });
  const cells = await cellsOf(link);
  expect(cells).toHaveLength(72);
  fireEvent.pointerMove(cells[0] as Element);
  expect(screen.queryByRole("tooltip")).toBeNull();
  fireEvent.pointerMove(cells[69] as Element);
  expect(
    within(screen.getByRole("tooltip")).getByText("Mon 16 Nov, 10:00"),
  ).toBeInTheDocument();
});

test("the readout names the state of a marked hour and not-watched ones", async () => {
  stubGeometry();
  const marks = Array.from({ length: 72 }, () => null) as Lane["marks"];
  marks[3] = "down";
  const events: (number | null)[] = Array.from({ length: 72 }, () => 9);
  events[0] = null;
  section([source()], fixedHours([lane(1, { events, marks })]));
  await hover("db-1: Quiet", 3);
  expect(
    within(screen.getByRole("tooltip")).getByText("Unreachable"),
  ).toHaveClass("red");
  fireEvent.pointerMove(document.querySelector('[data-hour="0"]') as Element);
  const tip = screen.getByRole("tooltip");
  expect(within(tip).getByText("Not watched yet")).toBeInTheDocument();
  expect(within(tip).getByText("No lines")).toBeInTheDocument();
});

test("the readout is clamped inside the lanes at either end", async () => {
  stubGeometry();
  section([source()], fixedHours([lane(1)]));
  await hover("db-1: Quiet", 0);
  expect(screen.getByRole("tooltip").style.left).toBe("0px");
  fireEvent.pointerMove(document.querySelector('[data-hour="71"]') as Element);
  expect(screen.getByRole("tooltip").style.left).toBe("790px");
  fireEvent.pointerMove(document.querySelector('[data-hour="30"]') as Element);
  // 110 + 390 - 100 is the cell's place in the lanes; the readout is centred on it.
  expect(screen.getByRole("tooltip").style.left).toBe(
    `${String(110 + 390 - 100 + 4 - 105)}px`,
  );
});

test("the crosshair is one column over the hour in every lane", async () => {
  stubGeometry();
  section(
    [source(), source({ id: 2, name: "web-1" })],
    fixedHours([lane(1), lane(2)]),
  );
  await hover("db-1: Quiet", 10);
  const cross = document.querySelector(".cross") as HTMLElement;
  expect(document.querySelectorAll(".cross")).toHaveLength(1);
  // From the first lane's top to the last lane's bottom, inside the lanes.
  expect(cross.style.left).toBe(`${String(110 + 130 - 100 - 1)}px`);
  expect(cross.style.width).toBe("10px");
  expect(cross.style.top).toBe(`${String(120 - 50 + 4)}px`);
  expect(cross.style.height).toBe(`${String(120 + 40 + 36 - 120 - 8)}px`);
  expect(cross).toHaveAttribute("aria-hidden", "true");
});

test("moving to another host's cell names that host", async () => {
  stubGeometry();
  section(
    [source(), source({ id: 2, name: "web-1" })],
    fixedHours([lane(1), lane(2)]),
  );
  await hover("db-1: Quiet", 1);
  const other = await screen.findByRole("link", { name: "web-1: Quiet" });
  fireEvent.pointerMove(other.querySelector('[data-hour="2"]') as Element);
  const tip = screen.getByRole("tooltip");
  expect(within(tip).getByText("web-1")).toBeInTheDocument();
  expect(within(tip).getByText("Mon 16 Nov, 12:00")).toBeInTheDocument();
});

test("a host name is shown as text", async () => {
  stubGeometry();
  section([source({ name: "<b>db</b>-1" })], fixedHours([lane(1)]));
  await hover("<b>db</b>-1: Quiet", 1);
  const tip = screen.getByRole("tooltip");
  expect(tip.querySelector("b b, b > b")).toBeNull();
  expect(within(tip).getByText("<b>db</b>-1")).toBeInTheDocument();
});

test("leaving the lanes, or moving off the cells, hides the readout and the crosshair", async () => {
  stubGeometry();
  section([source()], fixedHours([lane(1)]));
  const { link } = await hover("db-1: Quiet", 4);
  expect(document.querySelector(".cross")).not.toBeNull();
  fireEvent.pointerMove(link.querySelector(".name") as Element);
  expect(screen.queryByRole("tooltip")).toBeNull();
  expect(document.querySelector(".cross")).toBeNull();
  fireEvent.pointerMove(link.querySelector('[data-hour="4"]') as Element);
  expect(screen.getByRole("tooltip")).toBeInTheDocument();
  fireEvent.pointerLeave(document.querySelector(".lanes") as Element);
  expect(screen.queryByRole("tooltip")).toBeNull();
  expect(document.querySelector(".cross")).toBeNull();
});

test("a touch is not a pointer over the lanes", async () => {
  stubGeometry();
  section([source()], fixedHours([lane(1)]));
  const link = await screen.findByRole("link", { name: "db-1: Quiet" });
  const cells = await cellsOf(link);
  const touch = new Event("pointermove", { bubbles: true });
  Object.defineProperty(touch, "pointerType", { value: "touch" });
  fireEvent(cells[0] as Element, touch);
  expect(screen.queryByRole("tooltip")).toBeNull();
});

test("the readout is for the pointer alone: it is not focusable, not a live region, and the lane's label is as it was", async () => {
  stubGeometry();
  section([source()], fixedHours([lane(1)]));
  const { link } = await hover("db-1: Quiet", 4);
  const tip = screen.getByRole("tooltip");
  expect(tip).not.toHaveAttribute("tabindex");
  expect(tip).not.toHaveAttribute("aria-live");
  expect(link).toHaveAttribute("aria-label", "db-1: Quiet");
});

test("the stylesheet draws the readout raised, hides it without hover, keeps it still and readable when forced", () => {
  const plain = css.replace(/\/\*[\s\S]*?\*\//g, "");
  const readout = /(?:^|[{}]\s*)\.readout \{([^}]*)\}/.exec(plain)?.[1] ?? "";
  expect(readout).toContain("background: var(--raised);");
  expect(readout).toContain("border: 1px solid var(--line2);");
  expect(readout).toContain("box-shadow: var(--sh-pop);");
  expect(readout).toContain("pointer-events: none;");
  const cross = /(?:^|[{}]\s*)\.cross \{([^}]*)\}/.exec(plain)?.[1] ?? "";
  expect(cross).toContain("pointer-events: none;");
  // Neither moves with a transition, so that reduced motion has nothing to stop.
  expect(readout).not.toContain("transition");
  expect(cross).not.toContain("transition");
  expect(withinMedia("(hover: none)")).toMatch(
    /\.cross,\s*\.readout \{[^}]*display: none;/,
  );
  const forced = withinMedia("(forced-colors: active)");
  expect(forced).toMatch(/\.readout \{[^}]*forced-color-adjust: auto;/);
  expect(forced).toMatch(/\.cross \{[^}]*outline: [^;]*Highlight;/);
});

test("a long unbroken host name leaves the readout inside the lanes", async () => {
  // As a browser would size it: no wider than the lanes it sits in.
  stubGeometry({ lanes: 240, readout: 240 });
  const name = "d".repeat(60);
  section([source({ name })], fixedHours([lane(1)]));
  await hover(`${name}: Quiet`, 71);
  const tip = screen.getByRole("tooltip");
  expect(within(tip).getByText(name)).toBeInTheDocument();
  expect(tip.style.left).toBe("0px");
  fireEvent.pointerMove(document.querySelector('[data-hour="0"]') as Element);
  expect(screen.getByRole("tooltip").style.left).toBe("0px");
});

test("the stylesheet cuts a long name inside the readout instead of widening it", () => {
  const plain = css.replace(/\/\*[\s\S]*?\*\//g, "");
  const readout = /(?:^|[{}]\s*)\.readout \{([^}]*)\}/.exec(plain)?.[1] ?? "";
  expect(readout).toContain("max-width: 100%;");
  expect(readout).toContain("min-width: min(190px, 100%);");
  const name = /(?:^|[{}]\s*)\.readout b \{([^}]*)\}/.exec(plain)?.[1] ?? "";
  expect(name).toContain("overflow: hidden;");
  expect(name).toContain("text-overflow: ellipsis;");
});
