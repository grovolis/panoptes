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
  stubApi,
  stubUserAgent,
} from "./test-helpers";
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

function side(): HTMLElement {
  const found = document.querySelector<HTMLElement>("header.sidebar");
  if (found === null) throw new Error("the page has no sidebar");
  return found;
}

function top(): HTMLElement {
  const found = document.querySelector<HTMLElement>("header.masthead");
  if (found === null) throw new Error("the page has no top bar");
  return found;
}

function topRead(): HTMLElement {
  const found = top().querySelector<HTMLElement>(".next-read");
  if (found === null) throw new Error("the top bar says nothing of the read");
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
  ["Settings", "/settings"],
];

test("the frame is the sidebar and the page, and on a phone the page and the bar", () => {
  const wide = renderShell({ needs: 0 });
  const names = () =>
    Array.from(document.querySelector(".frame")?.children ?? []).map(
      (c) => c.className,
    );
  expect(names()).toEqual(["sidebar", "main"]);
  expect(screen.getByRole("banner")).toBe(side());
  const main = screen.getByRole("main");
  expect(main).toHaveAttribute("id", "main");
  expect(
    within(main).getByRole("heading", { level: 1, name: "Issues" }),
  ).toBeInTheDocument();
  expect(screen.getAllByRole("navigation")).toHaveLength(1);
  wide.unmount();
  stubPhone();
  renderShell({ needs: 0 });
  expect(names()).toEqual(["masthead", "main", "tabbar"]);
  // One or the other, so that each page is named once.
  expect(document.querySelector(".sidebar")).toBeNull();
  expect(screen.getByRole("banner")).toBe(top());
  expect(screen.getAllByRole("navigation")).toEqual([bar()]);
});

test("off a phone there is no top bar", () => {
  stubPhone(false);
  renderShell({ needs: 0 });
  expect(document.querySelector(".masthead")).toBeNull();
});

test("a phone's top bar holds the brand, the next read and Jump, in that order", () => {
  vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
  vi.setSystemTime(START);
  stubPhone();
  renderShell({ needs: 0, run: RUN });
  expect(Array.from(top().children).map((child) => child.className)).toEqual([
    "brand",
    "next-read",
    "masthead-jump",
  ]);
});

test("the top bar's brand is the sidebar's, going to Today, its disc amber while something needs the owner", () => {
  stubPhone();
  const { unmount } = renderShell({ needs: 2 });
  const brand = within(top()).getByRole("link", { name: "Panoptes, Today" });
  expect(brand).toHaveAttribute("href", "/");
  expect(brand).toHaveClass("brand", "needs");
  expect(brand.querySelector("svg.brand-mark circle.disc")).not.toBeNull();
  expect(brand.querySelector(".word")).toHaveTextContent("Panoptes");
  unmount();
  renderShell({ needs: 0 });
  expect(top().querySelector(".brand")).not.toHaveClass("needs");
  const css = style.replace(/\s+/g, " ");
  expect(css).toMatch(
    /\.masthead \.brand\.needs \.disc \{ fill: var\(--amber\); \}/,
  );
  expect(css.slice(css.lastIndexOf("@media (forced-colors: active)"))).toMatch(
    /\.sidebar \.brand\.needs \.disc, \.masthead \.brand\.needs \.disc \{ fill: currentColor; \}/,
  );
});

test("the top bar counts down beside the ring, without the sidebar's second line", () => {
  vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
  vi.setSystemTime(START);
  stubPhone();
  renderShell({ run: RUN });
  const read = topRead();
  expect(within(read).getByText("Next read in 2:48").tagName).toBe("B");
  expect(read).not.toHaveTextContent(/Every|last at/);
  expect(read.querySelector("circle.run")).not.toBeNull();
  expect(read.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
  expect(read.closest("[aria-live]")).toBeNull();
});

test("with no read to count down to, the top bar says how often the hub reads, in short", async () => {
  stubPhone();
  renderShell();
  await vi.waitFor(() => {
    expect(topRead()).toHaveTextContent(/^Every 5 minutes$/);
  });
  expect(topRead()).toHaveClass("idle");
  expect(topRead().querySelector("circle")).toBeNull();
});

test("on a phone Jump is a 44 px button with the search icon and a name, opening the box", () => {
  stubPhone();
  renderShell(
    { needs: 0 },
    { "GET /api/sources/streams": { body: { sources: [] } } },
  );
  const jump = within(top()).getByRole("button", {
    name: "Jump to a page, host, service or issue",
  });
  expect(jump).toHaveClass("masthead-jump");
  expect(jump).toHaveAttribute("aria-haspopup", "dialog");
  expect(jump).toHaveAttribute("aria-expanded", "false");
  expect(jump.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
  jump.focus();
  fireEvent.click(jump);
  const dialog = screen.getByRole("dialog", { name: "Jump to" });
  expect(jump).toHaveAttribute("aria-expanded", "true");
  fireEvent.keyDown(within(dialog).getByRole("combobox"), { key: "Escape" });
  expect(document.activeElement).toBe(jump);
  const rule = ruleOf(".masthead-jump", "@media (max-width: 820px)");
  expect(rule).toMatch(/width: 44px;/);
  expect(rule).toMatch(/height: 44px;/);
});

test("the top bar is 48 px under the safe area, on the sidebar's ground, held at the top, and under the pane, the box and a toast", () => {
  const narrow = "@media (max-width: 820px)";
  expect(ruleOf(".masthead")).toMatch(/display: none;/);
  const rule = ruleOf(".masthead", narrow);
  expect(rule).toMatch(/position: sticky;/);
  expect(rule).toMatch(/top: 0;/);
  expect(rule).toMatch(/display: flex;/);
  expect(rule).toMatch(/height: calc\(48px \+ env\(safe-area-inset-top\)\);/);
  expect(rule).toMatch(/padding-top: env\(safe-area-inset-top\);/);
  expect(rule).toMatch(/border-bottom: 1px solid var\(--line\);/);
  expect(rule).toMatch(/background: var\(--bg-side\);/);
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

test("at 320 px the words of the top bar's read give way before the ring, and stay for a screen reader", () => {
  const narrow = "@media (max-width: 359px)";
  const rule = ruleOf(".masthead .next-read:not(.idle) b", narrow);
  expect(rule).toMatch(/position: absolute;/);
  expect(rule).toMatch(/clip-path: inset\(50%\);/);
  expect(rule).not.toMatch(/display: none/);
  // Nothing in the bar wraps or shrinks out of sight.
  expect(ruleOf(".masthead .next-read", "@media (max-width: 820px)")).toMatch(
    /white-space: nowrap;/,
  );
  expect(ruleOf(".masthead .brand", "@media (max-width: 820px)")).toMatch(
    /flex: none;/,
  );
});

test("the stylesheet hides the sidebar on a phone and the bar off one, at the width the frame asks about", () => {
  const css = style.replace(/\s+/g, " ");
  expect(css.match(/@media \(max-width: 820px\)/g)).toHaveLength(1);
  expect(ruleOf(".sidebar", "@media (max-width: 820px)")).toMatch(
    /display: none;/,
  );
  expect(ruleOf(".tabbar")).toMatch(/display: none;/);
});

test("the sidebar holds the brand, Jump, the pages, the next read and the hub's line, in that order", async () => {
  vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
  vi.setSystemTime(START);
  renderShell({ needs: 0, run: RUN });
  await within(side()).findByText("Hub 0.1.0.dev0");
  expect(Array.from(side().children).map((child) => child.className)).toEqual([
    "brand",
    "jump",
    "nav",
    "next-read",
    "hub-line",
  ]);
});

test("the sidebar's navigation has the seven pages in order, each with its icon, Settings set apart", () => {
  renderShell({ needs: 0 });
  const nav = within(side()).getByRole("navigation", { name: "Pages" });
  const links = within(nav).getAllByRole("link");
  expect(
    links.map((link) => [link.textContent, link.getAttribute("href")]),
  ).toEqual(LINKS);
  for (const link of links) {
    const icon = link.querySelector("svg");
    expect(icon).toHaveAttribute("aria-hidden", "true");
    expect(link.firstElementChild).toBe(icon);
  }
  // A rule before Settings, which is of another kind than the five above it.
  const rule = nav.querySelector("hr");
  expect(rule?.nextElementSibling).toBe(
    within(nav).getByRole("link", { name: "Settings" }),
  );
  expect(nav.querySelectorAll("hr")).toHaveLength(1);
});

test("the phone's bar has Today, Issues, Hosts, Tuning and Settings, and Logs and Timeline are reached from them", () => {
  stubPhone();
  renderShell({ needs: 0, current: "hosts" });
  expect(bar()).toHaveAttribute("aria-label", "Pages");
  const links = within(bar()).getAllByRole("link");
  expect(
    links.map((link) => [link.textContent, link.getAttribute("href")]),
  ).toEqual(
    LINKS.filter(([label]) => label !== "Logs" && label !== "Timeline"),
  );
  for (const link of links) {
    expect(link.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
  }
  expect(
    links.filter((l) => l.getAttribute("aria-current") === "page"),
  ).toEqual([within(bar()).getByRole("link", { name: "Hosts" })]);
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
  expect(
    within(side()).getByRole("link", { name: "Settings" }),
  ).toHaveAttribute("aria-current", "page");
  settings.unmount();
  // A digest is an earlier Today.
  const today = renderShell({ current: "today" });
  expect(within(side()).getByRole("link", { name: "Today" })).toHaveAttribute(
    "aria-current",
    "page",
  );
  today.unmount();
  renderShell({ current: null });
  expect(screen.queryAllByRole("link", { current: "page" })).toEqual([]);
});

test("the count beside Issues is what needs the owner, on the amber, and none shows at nought", () => {
  const { unmount } = renderShell({ needs: 3 });
  const issues = within(side()).getByRole("link", {
    name: "Issues 3 need you",
  });
  const count = issues.querySelector(".n");
  expect(count).toHaveTextContent(/^3$/);
  expect(count).toHaveClass("hot");
  unmount();
  const one = renderShell({ needs: 1 });
  expect(
    within(side()).getByRole("link", { name: "Issues 1 needs you" }),
  ).toBeInTheDocument();
  one.unmount();
  renderShell({ needs: 0 });
  expect(
    within(side()).getByRole("link", { name: "Issues" }),
  ).toHaveTextContent(/^Issues$/);
});

test("Tuning shows the open suggestions, calmly", () => {
  const { unmount } = renderShell({ needs: 0, suggestions: 4 });
  const tuning = within(side()).getByRole("link", {
    name: "Tuning 4 suggestions",
  });
  const count = tuning.querySelector(".n");
  expect(count).toHaveTextContent(/^4$/);
  expect(count).not.toHaveClass("hot");
  expect(document.title).not.toMatch(/\(4\)/);
  unmount();
  const one = renderShell({ needs: 0, suggestions: 1 });
  expect(
    within(side()).getByRole("link", { name: "Tuning 1 suggestion" }),
  ).toBeInTheDocument();
  one.unmount();
  renderShell({ needs: 0, suggestions: 0 });
  expect(
    within(side()).getByRole("link", { name: "Tuning" }),
  ).toHaveTextContent(/^Tuning$/);
});

test("the hub's version is a quiet line at the sidebar's foot", async () => {
  renderShell();
  await vi.waitFor(() => {
    expect(side().querySelector(".hub-line")).toHaveTextContent(
      /^Hub 0\.1\.0\.dev0$/,
    );
  });
  expect(side().lastElementChild).toHaveClass("hub-line");
  expect(document.querySelector("footer")).toBeNull();
  expect(document.querySelectorAll(".hub-line")).toHaveLength(1);
});

test("on a phone, which has no sidebar, the hub's line is a footer under the page", async () => {
  stubPhone();
  renderShell();
  const foot = await vi.waitFor(() => {
    const found = document.querySelector<HTMLElement>("footer.hub-foot");
    if (found === null) throw new Error("the page has no footer");
    return found;
  });
  expect(foot).toHaveClass("hub-line");
  expect(foot).toHaveTextContent(/^Hub 0\.1\.0\.dev0$/);
  // After the page, in its column.
  expect(foot.parentElement).toBe(screen.getByRole("main"));
  expect(foot.previousElementSibling).toBe(
    screen.getByRole("heading", { name: "Issues" }),
  );
  expect(document.querySelectorAll(".hub-line")).toHaveLength(1);
  const css = style.replace(/\s+/g, " ");
  expect(css).toMatch(
    /@media \(max-width: 820px\) \{.*\.hub-foot \{[^}]*padding: 0 16px 20px;/,
  );
});

test("the hub's line is left out when the hub could not say", async () => {
  const fetched = stubApi({});
  render(
    <Shell current="today">
      <h1>Today</h1>
    </Shell>,
  );
  await vi.waitFor(() => {
    expect(fetched.unanswered).toHaveLength(2);
  });
  expect(document.querySelector(".hub-line")).toBeNull();
  expect(document.querySelector("footer")).toBeNull();
  expect(screen.queryByText(/Hub/)).not.toBeInTheDocument();
});

test("the hub's line says when the hub cannot read its database, as a state in amber and not red", async () => {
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
  const problem = await within(side()).findByText("Database unavailable");
  expect(problem).toHaveClass("state", "s-needs");
  expect(side().querySelector(".hub-line")).toHaveTextContent("0.1.0.dev0");
});

test("a phone is told of the database too, under the page", async () => {
  stubPhone();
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
  expect(problem.closest("footer")).toHaveClass("hub-foot");
});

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

const START = new Date(2026, 10, 19, 16, 32, 12).getTime();
const RUN: RunTiming = {
  lastMs: START - 132_000,
  nextMs: START + 168_000,
  intervalS: 300,
};

function nextRead(): HTMLElement {
  const found = side().querySelector<HTMLElement>(".next-read");
  if (found === null) throw new Error("the sidebar says nothing of the read");
  return found;
}

function ring(): SVGCircleElement {
  const found = nextRead().querySelector<SVGCircleElement>("circle.run");
  if (found === null) throw new Error("the sidebar has no read ring");
  return found;
}

function offset(): number {
  return Number(ring().getAttribute("stroke-dashoffset"));
}

test("the brand is the kit's eye with its disc, and the word, and goes to Today", () => {
  renderShell({ needs: 0 });
  const brand = within(side()).getByRole("link", { name: "Panoptes, Today" });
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
  expect(side().querySelector(".brand")).toHaveClass("needs");
  unmount();
  renderShell({ needs: 0 });
  expect(side().querySelector(".brand")).not.toHaveClass("needs");
  const css = style.replace(/\s+/g, " ");
  expect(css).toMatch(
    /\.sidebar \.brand\.needs \.disc \{ fill: var\(--amber\); \}/,
  );
  // Told by the count and the tab too, so a forced palette may drop it.
  expect(css.slice(css.lastIndexOf("@media (forced-colors: active)"))).toMatch(
    /\.sidebar \.brand\.needs \.disc,[^{]*\{ fill: currentColor; \}/i,
  );
});

test("the sidebar counts down to the next read beside a ring that fills with the interval gone, and says how often and when last", () => {
  vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
  vi.setSystemTime(START);
  renderShell({ run: RUN });
  expect(within(nextRead()).getByText("Next read in 2:48").tagName).toBe("B");
  expect(
    within(nextRead()).getByText("Every 5 minutes, last at 16:30"),
  ).toBeInTheDocument();
  expect(side().querySelectorAll("circle.run")).toHaveLength(1);
  expect(ring()).toHaveAttribute("pathLength", "100");
  expect(offset()).toBeCloseTo(100 * (1 - 132 / 300), 1);
  expect(ring().closest("svg")).toHaveAttribute("aria-hidden", "true");
  // Said once a second, so never announced.
  expect(nextRead().closest("[aria-live]")).toBeNull();
  expect(nextRead().querySelector("[role]")).toBeNull();
});

test("the count moves on each second and the ring with it", async () => {
  vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
  vi.setSystemTime(START);
  renderShell({ run: RUN });
  await act(() => {
    vi.advanceTimersByTime(3000);
  });
  expect(screen.getByText("Next read in 2:45")).toBeInTheDocument();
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
    expect(
      within(nextRead()).getByText("Every 5 minutes, last at 16:30"),
    ).toBeInTheDocument();
  });
});

test("a timing more than an interval past due leaves only how often the hub reads", async () => {
  vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
  vi.setSystemTime(START);
  renderShell({ run: RUN });
  await act(() => {
    vi.advanceTimersByTime(168_000 + 301_000);
  });
  expect(side()).not.toHaveTextContent(/Next read|Reading|last at/);
  expect(nextRead()).toHaveClass("idle");
  expect(nextRead()).toHaveTextContent(/^Reads every 5 minutes$/);
  expect(nextRead().querySelector("circle")).toBeNull();
});

test("with no run known there is no countdown and no ring, and with no interval either nothing at all", async () => {
  const known = renderShell();
  await vi.waitFor(() => {
    expect(nextRead()).toHaveTextContent(/^Reads every 5 minutes$/);
  });
  expect(nextRead().querySelector("circle")).toBeNull();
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
  expect(side().querySelector(".n.hot")).toHaveTextContent("3");
});

test("Jump is a button with its key that opens the box, and nothing is read before it is pressed", async () => {
  stubUserAgent(
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
  );
  const { fetched } = renderShell(
    { needs: 0 },
    {
      "GET /api/sources/streams": { body: { sources: [] } },
    },
  );
  const jump = within(side()).getByRole("button", { name: "Jump to…" });
  expect(jump).toHaveClass("jump");
  expect(jump).toHaveAttribute("aria-haspopup", "dialog");
  expect(jump).toHaveAttribute("aria-expanded", "false");
  expect(jump).toHaveAttribute("aria-keyshortcuts", "Meta+K");
  expect(jump.querySelector("kbd")).toHaveTextContent("⌘K");
  expect(jump.querySelector("kbd")).toHaveAttribute("aria-hidden", "true");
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
  const jump = within(side()).getByRole("button", { name: "Jump to…" });
  expect(jump.querySelector("kbd")).toHaveTextContent("Ctrl K");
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
  fireEvent.click(within(side()).getByRole("button", { name: "Jump to…" }));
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
  fireEvent.click(within(side()).getByRole("button", { name: "Jump to…" }));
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

test("the sidebar is the design's 228 px column, held in view as the page scrolls", () => {
  const frame = ruleOf(".frame");
  expect(frame).toMatch(/grid-template-columns: 228px minmax\(0, 1fr\);/);
  expect(frame).toMatch(/min-height: 100vh;/);
  const sidebar = ruleOf(".sidebar");
  expect(sidebar).toMatch(/position: sticky;/);
  expect(sidebar).toMatch(/height: 100vh;/);
  // The design's 16 px under the status bar, which a Home Screen app draws over the page.
  expect(sidebar).toMatch(
    /padding: calc\(16px \+ env\(safe-area-inset-top, 0px\)\) 12px 12px;/,
  );
  expect(sidebar).toMatch(/background: var\(--bg-side\);/);
  expect(sidebar).toMatch(/border-right: 1px solid var\(--line\);/);
  // A short window scrolls the sidebar within itself.
  expect(sidebar).toMatch(/overflow-y: auto;/);
  expect(ruleOf(".sidebar .brand-mark")).toMatch(/width: 26px;/);
  expect(ruleOf(".sidebar .brand")).toMatch(/font-family: var\(--display\);/);
  expect(ruleOf(".nav a")).toMatch(/padding: 7px 10px;/);
  const current = ruleOf('.nav a[aria-current="page"]');
  expect(current).toMatch(/background: var\(--bg\);/);
  expect(current).toMatch(
    /box-shadow: 0 0 0 1px var\(--line\), var\(--shadow-low\);/,
  );
  expect(ruleOf(".next-read")).toMatch(/margin-top: auto;/);
  expect(ruleOf(".nav .n.hot, .tabs .n.hot")).toMatch(
    /background: var\(--amber\); color: var\(--amber-on\);/,
  );
});

test("on a phone the sidebar gives way to a bar of five along the bottom, which the page ends clear of", () => {
  const narrow = "@media (max-width: 820px)";
  expect(ruleOf(".tabbar")).toMatch(/display: none;/);
  expect(ruleOf(".frame", narrow)).toMatch(
    /grid-template-columns: minmax\(0, 1fr\);/,
  );
  expect(ruleOf(".sidebar", narrow)).toMatch(/display: none;/);
  const bar = ruleOf(".tabbar", narrow);
  expect(bar).toMatch(/position: fixed;/);
  expect(bar).toMatch(/bottom: 0;/);
  expect(bar).toMatch(/grid-template-columns: repeat\(5, 1fr\);/);
  expect(bar).toMatch(/padding-bottom: env\(safe-area-inset-bottom\);/);
  expect(bar).toMatch(/border-top: 1px solid var\(--line\);/);
  // Each of the five is taller than a finger needs.
  expect(ruleOf(".tabbar a", narrow)).toMatch(/min-height: 52px;/);
  expect(ruleOf(".main", narrow)).toMatch(
    /padding-bottom: calc\(60px \+ env\(safe-area-inset-bottom\)\);/,
  );
});

test("the sidebar's controls are 44 px targets on a touch screen, and the current page shows when forced", () => {
  const css = style.replace(/\s+/g, " ");
  expect(css).toMatch(
    /@media \(pointer: coarse\) \{ \.nav a, \.jump,[^{]*\{ min-height: 44px; \}/,
  );
  expect(css.slice(css.lastIndexOf("@media (forced-colors: active)"))).toMatch(
    /\.nav a\[aria-current="page"\], \.tabbar a\[aria-current="page"\],[^{]*\{ forced-color-adjust: none; background: Highlight; color: HighlightText; \}/,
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

test("past its widest a page is centred in the room beside the sidebar, and the split view keeps the whole width", () => {
  const page = ruleOf(".page");
  expect(page).toMatch(/max-width: 1320px;/);
  expect(page).toMatch(/margin: 0 auto;/);
  const split = ruleOf(".page.split");
  expect(split).toMatch(/max-width: none;/);
});
