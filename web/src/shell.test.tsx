import {
  act,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/preact";
import { afterEach, expect, test, vi } from "vitest";

import type { RunTiming } from "./run";
import { type Section, Shell } from "./shell";
import sheet from "./style.css?raw";
import {
  deletedClassesIn,
  healthy,
  ruleFor,
  stubApi,
  stubUserAgent,
  winning,
} from "./test-helpers";
import { Tips } from "./tip";
import { useTitle } from "./ui";

// The frame's styles end where the pages' own parts begin, and each of those
// has media blocks of its own.
const style = sheet.slice(0, sheet.indexOf("/* Today."));

afterEach(() => {
  vi.useRealTimers();
  document.head.querySelectorAll('link[rel="icon"]').forEach((l) => {
    l.remove();
  });
});

const SVG_ICON = 'link[rel="icon"][type="image/svg+xml"]';

function pageIcons() {
  const ico = document.createElement("link");
  ico.rel = "icon";
  ico.href = "/favicon.ico";
  ico.setAttribute("sizes", "48x48");
  const svg = document.createElement("link");
  svg.rel = "icon";
  svg.type = "image/svg+xml";
  svg.href = "/favicon.svg";
  document.head.append(ico, svg);
  return { ico, svg };
}

function renderShell(
  props: {
    current?: Section | null;
    needs?: number;
    suggestions?: number;
    run?: RunTiming;
  } = {},
  routes: Parameters<typeof stubApi>[0] = {},
) {
  const fetched = stubApi({
    "GET /api/health": healthy,
    "GET /api/settings/pipeline": {
      body: {
        values: { interval_seconds: 300 },
        defaults: {},
        bounds: {},
        after_restart: [],
      },
    },
    ...routes,
  });
  const view = render(
    <Shell
      current={"current" in props ? (props.current ?? null) : "issues"}
      needs={props.needs ?? 3}
      suggestions={props.suggestions}
      run={props.run}
    >
      <Titled />
    </Shell>,
  );
  return { ...view, fetched };
}

// A page that names the tab, as every page of the frame does.
function Titled() {
  useTitle("Issues");
  return <h1>Issues</h1>;
}

// A window as narrow as a phone's, or not.
function stubPhone(phone = true) {
  vi.stubGlobal(
    "matchMedia",
    vi.fn((query: string) => ({
      matches: phone && query === "(max-width: 820px)",
      media: query,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    })),
  );
}

// A window of this width, for the questions the frame asks about one.
function stubWidth(width: number) {
  vi.stubGlobal(
    "matchMedia",
    vi.fn((query: string) => ({
      matches: width <= Number(/max-width: (\d+)px/.exec(query)?.[1] ?? 0),
      media: query,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    })),
  );
}

function top(): HTMLElement {
  const found = document.querySelector<HTMLElement>("header.masthead");
  if (found === null) throw new Error("the page has no top bar");
  return found;
}

function bar(): HTMLElement {
  const found = document.querySelector<HTMLElement>("nav.tabbar");
  if (found === null) throw new Error("the page has no bottom bar");
  return found;
}

const LINKS: [string, string][] = [
  ["Today", "/"],
  ["Issues", "/issues"],
  ["Timeline", "/timeline"],
  ["Hosts", "/hosts"],
  ["Logs", "/logs"],
  ["Tuning", "/tuning"],
];

test("the frame is the bar along the top and the page, and on a phone a bar along the bottom too", () => {
  const wide = renderShell({ needs: 0 });
  const names = () =>
    Array.from(document.querySelector(".frame")?.children ?? []).map(
      (c) => c.className,
    );
  expect(names()).toEqual(["masthead", "main"]);
  expect(screen.getByRole("banner")).toBe(top());
  const main = screen.getByRole("main");
  expect(main).toHaveAttribute("id", "main");
  expect(
    within(main).getByRole("heading", { level: 1, name: "Issues" }),
  ).toBeInTheDocument();
  expect(screen.getAllByRole("navigation")).toHaveLength(1);
  wide.unmount();
  stubPhone();
  renderShell({ needs: 0 });
  expect(names()).toEqual(["masthead", "main", "tabbar glass"]);
  // The pages are in one bar or the other, so that each is named once.
  expect(document.querySelector(".pillnav")).toBeNull();
  expect(screen.getAllByRole("navigation")).toEqual([bar()]);
});

test("a wide window has the pages in a bar along the top, and no sidebar", () => {
  renderShell({ current: "issues", needs: 1, suggestions: 12 });
  const pages = screen.getByRole("navigation", { name: "Pages" });
  expect(top()).toContainElement(pages);
  const links = within(pages).getAllByRole("link");
  expect(links.map((a) => a.textContent)).toEqual([
    "Today",
    "Issues1",
    "Timeline",
    "Hosts",
    "Logs",
    "Tuning12",
  ]);
  expect(links.map((a) => a.getAttribute("href"))).toEqual(
    LINKS.map(([, href]) => href),
  );
  for (const link of links) {
    const icon = link.querySelector("svg");
    expect(icon).toHaveAttribute("aria-hidden", "true");
    expect(link.firstElementChild).toBe(icon);
  }
  expect(within(pages).getByRole("link", { name: /Issues/ })).toHaveAttribute(
    "aria-current",
    "page",
  );
  expect(screen.getByRole("link", { name: "Settings" })).toBeInTheDocument();
  expect(document.querySelector(".sidebar")).toBeNull();
});

test("the bar holds the brand, the pages, the next read, Jump and Settings, in that order", () => {
  vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
  vi.setSystemTime(START);
  const wide = renderShell({ needs: 0, run: RUN });
  expect(Array.from(top().children).map((child) => child.className)).toEqual([
    "brand",
    "pillnav",
    "masthead-end",
  ]);
  const end = () =>
    Array.from(top().querySelector(".masthead-end")?.children ?? []).map(
      (child) => child.getAttribute("aria-label") ?? child.className,
    );
  expect(end()).toEqual([
    "next-read",
    "Jump to a page, host, service or issue",
    "Settings",
  ]);
  wide.unmount();
  // Settings is in the bar along the bottom there.
  stubPhone();
  renderShell({ needs: 0, run: RUN });
  expect(end()).toEqual([
    "next-read",
    "Jump to a page, host, service or issue",
  ]);
});

test("on a phone the current page is said in words and the others are named", () => {
  stubPhone();
  renderShell({ current: "today" });
  const pages = screen.getByRole("navigation", { name: "Pages" });
  expect(pages).toHaveClass("tabbar", "glass");
  expect(within(pages).getByRole("link", { name: "Today" })).toHaveAttribute(
    "aria-current",
    "page",
  );
  const links = within(pages).getAllByRole("link");
  expect(
    links.map((a) => a.getAttribute("aria-label") ?? a.textContent),
  ).toEqual(["Today", "Issues", "Hosts", "Tuning", "Settings"]);
  // The others are their icon alone.
  expect(links.map((a) => a.textContent)).toEqual(["Today", "", "", "", ""]);
  for (const link of links) {
    expect(link.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
  }
});

test("a phone's Issues carries an amber dot while something needs the owner, unless it is the current page", () => {
  stubPhone();
  const dots = () =>
    Array.from(bar().querySelectorAll(".dot")).map((dot) =>
      dot.closest("a")?.getAttribute("href"),
    );
  const one = renderShell({ current: "today", needs: 1 });
  expect(dots()).toEqual(["/issues"]);
  one.unmount();
  const none = renderShell({ current: "today", needs: 0 });
  expect(dots()).toEqual([]);
  none.unmount();
  renderShell({ current: "issues", needs: 1 });
  expect(dots()).toEqual([]);
});

test("the dot on a phone's Issues is said as the link's description, and its name stays", () => {
  stubPhone();
  const one = renderShell({ current: "today", needs: 1 });
  const issues = () => within(bar()).getByRole("link", { name: "Issues" });
  expect(issues()).toHaveAccessibleDescription("1 needs you");
  one.unmount();
  const two = renderShell({ current: "today", needs: 2 });
  expect(issues()).toHaveAccessibleDescription("2 need you");
  // Heard as the link's own, not met again beside it.
  expect(within(bar()).getByText("2 need you")).not.toBeVisible();
  two.unmount();
  renderShell({ current: "today", needs: 0 });
  expect(issues()).not.toHaveAttribute("aria-describedby");
});

test("a page that is not in the phone's bar lights none of the five", () => {
  stubPhone();
  renderShell({ needs: 0, current: "logs" });
  expect(within(bar()).queryAllByRole("link", { current: "page" })).toEqual([]);
});

test("the bar is one line at every width, with words giving way to icons", () => {
  expect(ruleFor(".masthead")).toMatch(/flex-wrap:\s*nowrap/);
  vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
  vi.setSystemTime(START);
  // The words that give way are kept for a screen reader, in the one class
  // that hides from the eye alone.
  const hidden = (width: number) => {
    stubWidth(width);
    const view = renderShell({ current: "issues", needs: 0, run: RUN });
    const said = Array.from(top().querySelectorAll(".sr")).map(
      (part) => part.textContent,
    );
    view.unmount();
    return said;
  };
  expect(hidden(1440)).toEqual([]);
  expect(hidden(1180)).toEqual(["Next read in"]);
  expect(hidden(1000)).toEqual([
    "Today",
    "Timeline",
    "Hosts",
    "Logs",
    "Tuning",
    "Next read in",
  ]);
  // Where there is no ring to stand for them, the words are cut, not the bar.
  expect(ruleFor(".masthead-end:has(.next-read.idle)")).toMatch(
    /min-width: 0;/,
  );
});

test("on a phone Jump is a 44 px button", () => {
  const rule = ruleOf(".masthead .round", "@media (max-width: 820px)");
  expect(rule).toMatch(/width: 44px;/);
  expect(rule).toMatch(/height: 44px;/);
});

test("the top bar is a panel held at the top under the safe area, and under the pane, the box and a toast", () => {
  const rule = ruleOf(".masthead");
  expect(rule).toMatch(/position: sticky;/);
  expect(rule).toMatch(/top: 0;/);
  expect(rule).toMatch(
    /height: calc\(64px \+ env\(safe-area-inset-top, 0px\)\);/,
  );
  expect(rule).toMatch(/border-bottom: 1px solid var\(--line\);/);
  expect(rule).toMatch(/background: var\(--bg\);/);
  expect(ruleOf(".masthead", "@media (max-width: 820px)")).toMatch(
    /height: calc\(54px \+ env\(safe-area-inset-top, 0px\)\);/,
  );
  const z = (r: string) => Number(/z-index: (\d+);/.exec(r)?.[1] ?? NaN);
  const below = z(rule);
  expect(below).toBeGreaterThan(0);
  const css = sheet.replace(/\s+/g, " ");
  for (const selector of [
    "\\.page\\.split > \\.pane",
    "\\.veil",
    "\\.toaster",
  ]) {
    const found = new RegExp(`${selector} \\{[^}]*z-index: (\\d+);`).exec(css);
    expect(Number(found?.[1]), selector).toBeGreaterThan(below);
  }
});

test("what fills the window leaves out the bar's height, and what takes the focus is scrolled clear of it", () => {
  for (const selector of [".page.split", ".logs"]) {
    expect(ruleFor(selector), selector).toMatch(
      /height: calc\(100vh - 64px - env\(safe-area-inset-top, 0px\)\);/,
    );
  }
  // Each side of the logs scrolls in that height, rather than the window.
  expect(ruleFor(".logs")).toMatch(/grid-template-rows: minmax\(0, 1fr\);/);
  for (const selector of [".logs-tree", ".logs-reader"]) {
    expect(ruleFor(selector), selector).toMatch(/position: relative;/);
  }
  expect(ruleFor("html")).toMatch(/scroll-padding-top: calc\(80px/);
});

test("the stylesheet asks about a phone once in the frame, at the width the frame asks about", () => {
  const css = style.replace(/\s+/g, " ");
  expect(css.match(/@media \(max-width: 820px\)/g)).toHaveLength(1);
});

test("there is no Menu button and no sheet", () => {
  renderShell();
  expect(screen.queryByRole("button", { name: "Menu" })).toBeNull();
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("the current page is marked, and nothing is under no section", () => {
  const { unmount } = renderShell({ current: "hosts" });
  expect(
    screen.getAllByRole("link", { current: "page" }).map((l) => l.textContent),
  ).toEqual(["Hosts"]);
  unmount();
  const settings = renderShell({ current: "settings" });
  expect(within(top()).getByRole("link", { name: "Settings" })).toHaveAttribute(
    "aria-current",
    "page",
  );
  settings.unmount();
  // A digest is an earlier Today.
  const today = renderShell({ current: "today" });
  expect(within(top()).getByRole("link", { name: "Today" })).toHaveAttribute(
    "aria-current",
    "page",
  );
  today.unmount();
  renderShell({ current: null });
  expect(screen.queryAllByRole("link", { current: "page" })).toEqual([]);
});

test("the count beside Issues is what needs the owner, on the amber, and none shows at nought", () => {
  const { unmount } = renderShell({ needs: 3 });
  const issues = within(top()).getByRole("link", {
    name: "Issues 3 need you",
  });
  const count = issues.querySelector(".n");
  expect(count).toHaveTextContent(/^3$/);
  expect(count).toHaveClass("hot");
  unmount();
  const one = renderShell({ needs: 1 });
  expect(
    within(top()).getByRole("link", { name: "Issues 1 needs you" }),
  ).toBeInTheDocument();
  one.unmount();
  renderShell({ needs: 0 });
  expect(within(top()).getByRole("link", { name: "Issues" })).toHaveTextContent(
    /^Issues$/,
  );
});

test("Tuning shows the open suggestions, calmly", () => {
  const { unmount } = renderShell({ needs: 0, suggestions: 4 });
  const tuning = within(top()).getByRole("link", {
    name: "Tuning 4 suggestions",
  });
  const count = tuning.querySelector(".n");
  expect(count).toHaveTextContent(/^4$/);
  expect(count).not.toHaveClass("hot");
  expect(document.title).not.toMatch(/\(4\)/);
  unmount();
  const one = renderShell({ needs: 0, suggestions: 1 });
  expect(
    within(top()).getByRole("link", { name: "Tuning 1 suggestion" }),
  ).toBeInTheDocument();
  one.unmount();
  renderShell({ needs: 0, suggestions: 0 });
  expect(within(top()).getByRole("link", { name: "Tuning" })).toHaveTextContent(
    /^Tuning$/,
  );
});

test("while the hub can read its database there is no line under the page, at either width", async () => {
  for (const phone of [false, true]) {
    stubPhone(phone);
    const { fetched, unmount } = renderShell();
    await vi.waitFor(() => {
      expect(fetched.to("GET /api/health")).toHaveLength(1);
    });
    await act(() => Promise.resolve());
    expect(document.querySelector("footer")).toBeNull();
    // The version is in the next read's tip and description alone.
    expect(within(document.body).queryAllByText(/Hub 0/)).toEqual(
      Array.from(document.querySelectorAll(".next-read > [hidden]")),
    );
    unmount();
  }
});

test("nothing is said of the hub when it could not say", async () => {
  const fetched = stubApi({});
  render(
    <Shell current="today">
      <h1>Today</h1>
    </Shell>,
  );
  await vi.waitFor(() => {
    expect(fetched.unanswered).toHaveLength(2);
  });
  expect(document.querySelector("footer")).toBeNull();
  expect(screen.queryByText(/Hub/)).not.toBeInTheDocument();
});

test.each([false, true])(
  "a line under the page says when the hub cannot read its database, in amber and not red (on a phone: %s)",
  async (phone) => {
    stubPhone(phone);
    stubApi({
      "GET /api/health": {
        status: 503,
        body: {
          status: "degraded",
          version: "0.1.0.dev0",
          checks: { database: "error" },
        },
      },
      "GET /api/settings/pipeline": { status: 500 },
    });
    render(
      <Shell current="today">
        <h1>Today</h1>
      </Shell>,
    );
    const problem = await screen.findByText("Database unavailable");
    expect(problem).toHaveClass("state", "s-needs");
    const foot = problem.closest("footer");
    expect(foot).toHaveClass("hub-foot");
    expect(foot).toHaveTextContent(/^Database unavailable$/);
    // After the page, in its column.
    expect(foot?.parentElement).toBe(screen.getByRole("main"));
    expect(foot?.previousElementSibling).toBe(
      screen.getByRole("heading", { name: "Today" }),
    );
  },
);

test("Command K opens the box on a phone too, where the bar's button is the only one", () => {
  stubPhone();
  renderShell(
    { needs: 0 },
    { "GET /api/sources/streams": { body: { sources: [] } } },
  );
  expect(screen.queryAllByRole("button", { name: /Jump/ })).toEqual([
    within(top()).getByRole("button"),
  ]);
  fireEvent.keyDown(document.body, { key: "k", metaKey: true });
  expect(screen.getByRole("dialog", { name: "Jump to" })).toBeInTheDocument();
});

const JUMP = "Jump to a page, host, service or issue";

const START = new Date(2026, 10, 19, 16, 32, 12).getTime();
const RUN: RunTiming = {
  lastMs: START - 132_000,
  nextMs: START + 168_000,
  intervalS: 300,
};

function nextRead(): HTMLElement {
  const found = top().querySelector<HTMLElement>(".next-read");
  if (found === null) throw new Error("the bar says nothing of the read");
  return found;
}

function readLink(): HTMLElement {
  return within(nextRead()).getByRole("link");
}

function ring(): SVGCircleElement {
  const found = nextRead().querySelector<SVGCircleElement>("circle.run");
  if (found === null) throw new Error("the bar has no read ring");
  return found;
}

function offset(): number {
  return Number(ring().getAttribute("stroke-dashoffset"));
}

test("the brand is the kit's eye with its disc, and the word, and goes to Today", () => {
  renderShell({ needs: 0 });
  const brand = within(top()).getByRole("link", { name: "Panoptes, Today" });
  expect(brand).toHaveClass("brand");
  expect(brand).toHaveAttribute("href", "/");
  expect(brand).toHaveTextContent(/^Panoptes$/);
  const mark = brand.querySelector("svg");
  expect(mark).toHaveClass("brand-mark");
  expect(mark).toHaveAttribute("aria-hidden", "true");
  expect(mark).toHaveAttribute("viewBox", "4 29 192 142");
  expect(mark?.querySelectorAll("path")).toHaveLength(1);
  const disc = mark?.querySelector("circle.disc");
  expect(disc).toHaveAttribute("r", "17.5");
  expect(brand.querySelector(".word")).toHaveTextContent("Panoptes");
});

test("the eye's disc is amber while something needs the owner, and the ink otherwise", () => {
  const { unmount } = renderShell({ needs: 2 });
  expect(top().querySelector(".brand")).toHaveClass("needs");
  unmount();
  renderShell({ needs: 0 });
  expect(top().querySelector(".brand")).not.toHaveClass("needs");
  const css = style.replace(/\s+/g, " ");
  expect(css).toMatch(/\.brand\.needs \.disc \{ fill: var\(--amber\); \}/);
  // Told by the count and the tab too, so a forced palette may drop it.
  expect(css.slice(css.lastIndexOf("@media (forced-colors: active)"))).toMatch(
    /\.brand\.needs \.disc \{ fill: currentColor; \}/i,
  );
});

test("the bar counts down to the next read beside a ring that fills with the interval gone", () => {
  vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
  vi.setSystemTime(START);
  renderShell({ run: RUN });
  expect(readLink()).toHaveTextContent(/^Next read in 2:48$/);
  expect(readLink()).toHaveClass("chip");
  expect(top().querySelectorAll("circle.run")).toHaveLength(1);
  expect(ring()).toHaveAttribute("pathLength", "100");
  expect(offset()).toBeCloseTo(100 * (1 - 132 / 300), 1);
  expect(ring().closest("svg")).toHaveAttribute("aria-hidden", "true");
  // Said once a second, so never announced.
  expect(nextRead().closest("[aria-live]")).toBeNull();
  expect(nextRead().querySelector("[role]")).toBeNull();
});

test("the time stands apart from its words, in a slot that nothing beside it moves with", () => {
  vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
  vi.setSystemTime(START);
  renderShell({ run: RUN });
  expect(within(nextRead()).getByText("Next read in").tagName).toBe("SPAN");
  expect(within(nextRead()).getByText("2:48").tagName).toBe("B");
  // As the page has it: a chip's own rule for what it holds sets a width too.
  const time = within(nextRead()).getByText("2:48");
  expect(winning(time, "min-width")).toBe("4ch");
  expect(winning(time, "text-align")).toBe("right");
});

test("the next read says the interval, the last read and the hub's version in its tip", async () => {
  vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
  vi.setSystemTime(START);
  renderShell(
    { current: "today", run: RUN },
    {
      "GET /api/health": {
        body: {
          status: "ok",
          version: "0.10.0",
          checks: { database: "ok" },
        },
      },
    },
  );
  await vi.waitFor(() => {
    expect(
      screen.getByText(/Next read in/).closest("[data-tip]"),
    ).toHaveAttribute(
      "data-tip",
      "Every 5 minutes, last at 16:30. Hub 0.10.0.",
    );
  });
});

test("the next read leads to the hub's status, and says to the keyboard and a screen reader what its tip says to a pointer", async () => {
  vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
  vi.setSystemTime(START);
  renderShell({ run: RUN });
  render(<Tips />);
  const link = screen.getByRole("link", { name: "Next read in 2:48" });
  expect(link).toHaveAttribute("href", "/settings");
  const said = "Every 5 minutes, last at 16:30. Hub 0.1.0.dev0.";
  // The name is the count, so only the description can say where it leads.
  const described = `${said} Opens the hub's status.`;
  await vi.waitFor(() => {
    expect(link).toHaveAccessibleDescription(described);
  });
  // It describes the link and is not met a second time after it.
  expect(within(nextRead()).getByText(described)).not.toBeVisible();
  await act(() => {
    link.focus();
  });
  expect(document.querySelector(".tip")).toHaveTextContent(said);
});

test("while the hub reads, the tip and the description say so first, since a narrow bar clips the words", async () => {
  vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
  vi.setSystemTime(START + 169_000);
  renderShell({ run: RUN });
  const said =
    "Reading your hosts. Every 5 minutes, last at 16:30. Hub 0.1.0.dev0.";
  await vi.waitFor(() => {
    expect(nextRead()).toHaveAttribute("data-tip", said);
  });
  expect(
    screen.getByRole("link", { name: "Reading your hosts" }),
  ).toHaveAccessibleDescription(`${said} Opens the hub's status.`);
});

test("a page's link has its name as a tip only where it is its icon alone, and never the current one", () => {
  const tips = () =>
    within(screen.getByRole("navigation", { name: "Pages" }))
      .getAllByRole("link")
      .map((link) => link.dataset.tip);
  stubWidth(1001);
  const wide = renderShell({ current: "hosts", needs: 1 });
  expect(tips()).toEqual(Array(6).fill(undefined));
  wide.unmount();
  stubWidth(1000);
  renderShell({ current: "hosts", needs: 1 });
  expect(tips()).toEqual([
    "Today",
    "Issues",
    "Timeline",
    undefined,
    "Logs",
    "Tuning",
  ]);
});

test("the count moves on each second and the ring with it", async () => {
  vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
  vi.setSystemTime(START);
  renderShell({ run: RUN });
  await act(() => {
    vi.advanceTimersByTime(3000);
  });
  expect(readLink()).toHaveTextContent(/^Next read in 2:45$/);
  expect(offset()).toBeCloseTo(100 * (1 - 135 / 300), 1);
});

test("the ring blinks while the hub reads and stops counting", async () => {
  vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
  vi.setSystemTime(START);
  renderShell({ run: RUN });
  expect(nextRead()).not.toHaveClass("reading");
  await act(() => {
    vi.advanceTimersByTime(169_000);
  });
  expect(screen.getByText("Reading your hosts")).toBeInTheDocument();
  expect(nextRead()).toHaveClass("reading");
  expect(offset()).toBe(0);
});

test("the interval comes from the settings where the timing has none", async () => {
  vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
  vi.setSystemTime(START);
  renderShell({ run: { ...RUN, intervalS: null } });
  await vi.waitFor(() => {
    expect(nextRead()).toHaveAttribute(
      "data-tip",
      expect.stringMatching(/^Every 5 minutes, last at 16:30\./),
    );
  });
});

test("a timing more than an interval past due leaves only how often the hub reads", async () => {
  vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
  vi.setSystemTime(START);
  renderShell({ run: RUN });
  await act(() => {
    vi.advanceTimersByTime(168_000 + 301_000);
  });
  expect(top()).not.toHaveTextContent(/Next read|Reading/);
  expect(nextRead().dataset.tip ?? "").not.toMatch(/last at/);
  expect(nextRead()).toHaveClass("idle");
  expect(readLink()).toHaveTextContent(/^Every 5 minutes$/);
  expect(nextRead().querySelector("circle")).toBeNull();
});

test("with no run known there is no countdown and no ring, and with no interval either nothing at all", async () => {
  const known = renderShell();
  await vi.waitFor(() => {
    expect(readLink()).toHaveTextContent(/^Every 5 minutes$/);
  });
  expect(nextRead().querySelector("circle")).toBeNull();
  // Whole in the tip too, since a narrow bar cuts them.
  await vi.waitFor(() => {
    expect(nextRead()).toHaveAttribute(
      "data-tip",
      "Every 5 minutes. Hub 0.1.0.dev0.",
    );
  });
  known.unmount();
  const fetched = stubApi({});
  render(
    <Shell current="today">
      <h1>Today</h1>
    </Shell>,
  );
  await vi.waitFor(() => {
    expect(fetched.unanswered).toHaveLength(2);
  });
  expect(document.querySelector(".next-read")).toBeNull();
});

test("the ring stays in the ink while something needs the owner, which the amber count says", () => {
  vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
  vi.setSystemTime(START);
  renderShell({ needs: 3, run: RUN });
  const css = style.replace(/\s+/g, " ");
  expect(css).toMatch(/\.next-read \.run \{ stroke: var\(--ink\);/);
  expect(css).not.toMatch(/\.needs \.next-read|\.next-read\.needs/);
  expect(top().querySelector(".n.hot")).toHaveTextContent("3");
});

test("Jump is a round button that opens the box, and nothing is read before it is pressed", async () => {
  stubUserAgent(
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
  );
  const { fetched } = renderShell(
    { needs: 0 },
    {
      "GET /api/sources/streams": { body: { sources: [] } },
    },
  );
  const jump = within(top()).getByRole("button", { name: JUMP });
  expect(jump).toHaveClass("round");
  expect(jump).toHaveAttribute("aria-haspopup", "dialog");
  expect(jump).toHaveAttribute("aria-expanded", "false");
  expect(jump).toHaveAttribute("aria-keyshortcuts", "Meta+K");
  expect(jump.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
  expect(fetched.to("GET /api/sources/streams")).toHaveLength(0);
  jump.focus();
  fireEvent.click(jump);
  const dialog = screen.getByRole("dialog", { name: "Jump to" });
  expect(jump).toHaveAttribute("aria-expanded", "true");
  expect(document.activeElement).toBe(within(dialog).getByRole("combobox"));
  await vi.waitFor(() => {
    expect(fetched.to("GET /api/sources/streams")).toHaveLength(1);
  });
  // Closed, the focus goes back to where it was.
  fireEvent.keyDown(within(dialog).getByRole("combobox"), { key: "Escape" });
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.activeElement).toBe(jump);
});

test("off a Mac the key is Ctrl K", () => {
  stubUserAgent("Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101");
  renderShell({ needs: 0 });
  const jump = within(top()).getByRole("button", { name: JUMP });
  expect(jump).toHaveAttribute("aria-keyshortcuts", "Control+K");
});

test("Command K and Control K open the box from anywhere and close it again", () => {
  renderShell(
    { needs: 0 },
    { "GET /api/sources/streams": { body: { sources: [] } } },
  );
  const opened = fireEvent.keyDown(document.body, { key: "k", metaKey: true });
  // Taken from the browser, whose own key it otherwise is.
  expect(opened).toBe(false);
  expect(screen.getByRole("dialog", { name: "Jump to" })).toBeInTheDocument();
  fireEvent.keyDown(document.body, { key: "K", ctrlKey: true });
  expect(screen.queryByRole("dialog")).toBeNull();
  fireEvent.keyDown(document.body, { key: "k", ctrlKey: true });
  expect(screen.getByRole("dialog", { name: "Jump to" })).toBeInTheDocument();
  // A plain K is a page's own key, and so is one with more held.
  fireEvent.keyDown(document.body, { key: "Escape" });
  expect(screen.queryByRole("dialog")).toBeNull();
  fireEvent.keyDown(document.body, { key: "k" });
  expect(screen.queryByRole("dialog")).toBeNull();
  const shifted = fireEvent.keyDown(document.body, {
    key: "k",
    metaKey: true,
    shiftKey: true,
  });
  expect(shifted).toBe(true);
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("opening a row of the box goes there and closes it", async () => {
  window.history.replaceState(null, "", "/issues");
  renderShell(
    { needs: 0 },
    { "GET /api/sources/streams": { body: { sources: [] } } },
  );
  fireEvent.click(within(top()).getByRole("button", { name: JUMP }));
  const field = screen.getByRole("combobox");
  fireEvent.input(field, { target: { value: "tun" } });
  fireEvent.keyDown(field, { key: "Enter" });
  expect(window.location.pathname).toBe("/tuning");
  await vi.waitFor(() => {
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});

test("the box closes when the page changes under it", async () => {
  window.history.replaceState(null, "", "/issues");
  renderShell(
    { needs: 0 },
    { "GET /api/sources/streams": { body: { sources: [] } } },
  );
  fireEvent.click(within(top()).getByRole("button", { name: JUMP }));
  expect(screen.getByRole("dialog")).toBeInTheDocument();
  await act(() => {
    window.history.pushState(null, "", "/hosts");
    window.dispatchEvent(new PopStateEvent("popstate"));
  });
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("the tab carries the count and its icon turns to the attention one", () => {
  const { rerender } = renderShell({ needs: 3 });
  expect(document.title).toBe("(3) Issues · Panoptes");
  const icon = document.head.querySelector<HTMLLinkElement>(SVG_ICON);
  expect(icon).toHaveAttribute("href", "/favicon-attention.svg");
  rerender(
    <Shell current="issues" needs={0}>
      <Titled />
    </Shell>,
  );
  expect(document.title).toBe("Issues · Panoptes");
  expect(icon).toHaveAttribute("href", "/favicon.svg");
});

test("the tab has no count before the overview has been read", () => {
  render(
    <Shell current="issues">
      <Titled />
    </Shell>,
  );
  expect(document.title).toBe("Issues · Panoptes");
  expect(document.head.querySelector(SVG_ICON)).toHaveAttribute(
    "href",
    "/favicon.svg",
  );
});

test("the attention icon swaps both the SVG and the .ico link", () => {
  const { ico, svg } = pageIcons();
  renderShell({ needs: 2 });
  expect(svg).toHaveAttribute("href", "/favicon-attention.svg");
  expect(ico).toHaveAttribute("href", "/favicon-attention.ico");
  expect(document.head.querySelectorAll('link[rel="icon"]')).toHaveLength(2);
});

test("the tab's icons go back to the plain ones when the shell is gone", async () => {
  const { ico, svg } = pageIcons();
  const view = renderShell({ needs: 2 });
  expect(svg).toHaveAttribute("href", "/favicon-attention.svg");
  expect(ico).toHaveAttribute("href", "/favicon-attention.ico");
  await act(() => {
    view.unmount();
  });
  expect(svg).toHaveAttribute("href", "/favicon.svg");
  expect(ico).toHaveAttribute("href", "/favicon.ico");
});

test("the ring stops moving under reduced motion and keeps its colours when forced", () => {
  const css = style.replace(/\s+/g, " ");
  expect(css).toMatch(/\.next-read\.reading \.run \{ animation: [^}]*blink/);
  expect(css).toMatch(/\.next-read \.run \{[^}]*transition: stroke-dashoffset/);
  const reduced = css.slice(
    css.indexOf("@media (prefers-reduced-motion: reduce)"),
  );
  expect(reduced).toMatch(/animation: none !important/);
  expect(reduced).toMatch(/transition: none !important/);
  const forced = css.slice(css.lastIndexOf("@media (forced-colors: active)"));
  expect(forced).toMatch(/\.next-read \.track \{ stroke: GrayText/);
  expect(forced).toMatch(/\.next-read \.run \{ stroke: CanvasText/);
});

// One rule's body, whitespace folded, from the first block that opens with
// the selector; inside the given media block when one is named.
function ruleOf(selector: string, media?: string): string {
  const css = style.replace(/\/\*[\s\S]*?\*\//g, "").replace(/\s+/g, " ");
  const scope = media === undefined ? css : css.slice(css.lastIndexOf(media));
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const found = new RegExp(`(^|[}\\s])${escaped} \\{([^}]*)\\}`).exec(scope);
  if (found === null) throw new Error(`no rule for ${selector}`);
  return found[2] ?? "";
}

test("the bar is the design's: 64 px, the pages in a pill, the current one on the ink, and a count on the amber or the line", () => {
  const frame = ruleOf(".frame");
  expect(frame).toMatch(/grid-template-columns: minmax\(0, 1fr\);/);
  expect(frame).toMatch(/grid-template-rows: auto minmax\(0, 1fr\);/);
  expect(frame).toMatch(/min-height: 100vh;/);
  expect(ruleOf(".masthead .brand")).toMatch(/font-size: 19px;/);
  expect(ruleOf(".masthead .brand")).toMatch(/font-weight: 700;/);
  const pill = ruleOf(".pillnav");
  expect(pill).toMatch(/border-radius: 999px;/);
  expect(pill).toMatch(/background: var\(--tile\);/);
  expect(ruleOf(".pillnav a")).toMatch(/min-height: 34px;/);
  expect(ruleOf('.pillnav a[aria-current="page"]')).toMatch(
    /background: var\(--ink\); color: var\(--on-ink\);/,
  );
  expect(ruleOf(".pillnav .n")).toMatch(
    /background: var\(--line\); color: var\(--ink-2\);/,
  );
  expect(ruleOf(".pillnav .n.hot, .tabs .n.hot")).toMatch(
    /background: var\(--amber\); color: var\(--amber-on\);/,
  );
  expect(ruleOf('.masthead .round[aria-current="page"]')).toMatch(
    /background: var\(--ink\); color: var\(--on-ink\);/,
  );
});

test("a phone's bar floats 18 px above the bottom inset, 60 px tall, and the page ends clear of it", () => {
  const narrow = "@media (max-width: 820px)";
  const tabbar = ruleOf(".tabbar", narrow);
  expect(tabbar).toMatch(/position: fixed;/);
  expect(tabbar).toMatch(
    /bottom: calc\(18px \+ env\(safe-area-inset-bottom, 0px\)\);/,
  );
  expect(tabbar).toMatch(/height: 60px;/);
  expect(tabbar).toMatch(/border-radius: 999px;/);
  // Each of the five is more than a finger needs.
  const item = ruleOf(".tabbar a", narrow);
  expect(item).toMatch(/min-width: 48px;/);
  expect(item).toMatch(/height: 48px;/);
  expect(ruleOf('.tabbar a[aria-current="page"]', narrow)).toMatch(
    /background: var\(--ink\); color: var\(--on-ink\);/,
  );
  // At 320 px the longest word still fits its pill beside four targets.
  const narrowest = "@media (max-width: 359px)";
  expect(ruleOf(".tabbar a", narrowest)).toMatch(/min-width: 44px;/);
  expect(ruleOf('.tabbar a[aria-current="page"]', narrowest)).toMatch(
    /padding: 0 10px;/,
  );
  expect(ruleOf(".main", narrow)).toMatch(
    /padding-bottom: calc\(96px \+ env\(safe-area-inset-bottom, 0px\)\);/,
  );
});

test("the next read, which is a link, is a 44 px target on a touch screen", () => {
  expect(style.replace(/\s+/g, " ")).toMatch(
    /@media \(pointer: coarse\) \{ [^}]*\.masthead \.next-read \.chip[^}]*\{ min-height: 44px; \}/,
  );
});

test("the pages are 44 px targets on a touch screen, and the current one shows when forced", () => {
  const css = style.replace(/\s+/g, " ");
  expect(css).toMatch(
    /@media \(pointer: coarse\) \{ \.pillnav a,[^{]*\{ min-height: 44px; \}/,
  );
  expect(css.slice(css.lastIndexOf("@media (forced-colors: active)"))).toMatch(
    /\.pillnav a\[aria-current="page"\], \.masthead \.round\[aria-current="page"\], \.tabbar a\[aria-current="page"\],[^{]*\{ forced-color-adjust: none; background: Highlight; color: HighlightText; \}/,
  );
});

test("no class of the frames before this one is left on the page", () => {
  renderShell();
  expect(deletedClassesIn()).toEqual([]);
  for (const name of ["shell", "rail", "rail-nav", "rail-foot", "nav-count"]) {
    expect(document.querySelector(`.${name}`), name).toBeNull();
    expect(sheet, name).not.toMatch(new RegExp(`\\.${name}(?![\\w-])`));
  }
});

test("past its widest a page is centred on the ground, and a wide one goes further", () => {
  const page = ruleOf(".page");
  expect(page).toMatch(/gap: 20px;/);
  expect(page).toMatch(/max-width: 1320px;/);
  expect(page).toMatch(/margin: 0 auto;/);
  expect(page).toMatch(/padding: 24px 28px 48px;/);
  expect(ruleOf(".page.wide, .page.split")).toMatch(/max-width: 1440px;/);
});
