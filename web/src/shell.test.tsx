import {
  act,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/preact";
import { afterEach, expect, test, vi } from "vitest";

import type { RunTiming } from "./run";
import { Bare, type Section, Shell } from "./shell";
import style from "./style.css?raw";
import { healthy, stubApi } from "./test-helpers";
import { PageHead } from "./ui";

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
) {
  stubApi({
    "GET /api/health": healthy,
    "GET /api/settings/pipeline": {
      body: {
        values: { interval_seconds: 300 },
        defaults: {},
        bounds: {},
        after_restart: [],
      },
    },
  });
  return render(
    <Shell
      current={props.current ?? "issues"}
      needs={props.needs ?? 3}
      suggestions={props.suggestions}
      run={props.run}
    >
      <PageHead title="Issues" />
    </Shell>,
  );
}

function footer(): HTMLElement {
  const found = document.querySelector<HTMLElement>("footer");
  if (found === null) throw new Error("the page has no footer");
  return found;
}

const LINKS: [string, string][] = [
  ["Overview", "/"],
  ["Issues", "/issues"],
  ["Hosts", "/hosts"],
  ["Logs", "/logs"],
  ["Digests", "/digests"],
  ["Rules", "/ignore-rules"],
  ["Learning", "/learning"],
  ["Settings", "/settings"],
];

test("the top bar's navigation has the seven pages in order, then Settings", () => {
  renderShell({ needs: 0 });
  const bar = screen.getByRole("banner");
  const main = within(bar).getByRole("navigation", { name: "Main" });
  expect(
    within(main)
      .getAllByRole("link")
      .map((link) => [link.textContent, link.getAttribute("href")]),
  ).toEqual(LINKS);
  expect(screen.getAllByRole("navigation")).toHaveLength(1);
  expect(screen.queryByText("Configure")).not.toBeInTheDocument();
  expect(within(main).getByRole("link", { name: "Settings" })).toHaveClass(
    "settings-link",
  );
  expect(screen.queryByRole("complementary")).not.toBeInTheDocument();
});

test("the current page is marked, and Settings is current under Settings", () => {
  const { unmount } = renderShell({ current: "hosts" });
  expect(screen.getByRole("link", { name: "Hosts" })).toHaveAttribute(
    "aria-current",
    "page",
  );
  expect(
    screen.getAllByRole("link", { current: "page" }).map((l) => l.textContent),
  ).toEqual(["Hosts"]);
  unmount();
  renderShell({ current: "settings" });
  expect(screen.getByRole("link", { name: "Settings" })).toHaveAttribute(
    "aria-current",
    "page",
  );
});

test("the count beside Issues is what needs attention, and none shows at nought", () => {
  const { unmount } = renderShell({ needs: 3 });
  const issues = screen.getByRole("link", { name: "Issues 3 need you" });
  expect(issues.querySelector(".needs-count")).toHaveTextContent(/^3$/);
  unmount();
  const one = renderShell({ needs: 1 });
  expect(
    screen.getByRole("link", { name: "Issues 1 needs you" }),
  ).toBeInTheDocument();
  one.unmount();
  renderShell({ needs: 0 });
  expect(screen.getByRole("link", { name: "Issues" })).toHaveTextContent(
    /^Issues$/,
  );
});

test("the bar gives way to the Menu button under 820 px", () => {
  const css = style.replace(/\s+/g, " ");
  const narrow = css.slice(css.indexOf("@media (max-width: 819px)"));
  expect(narrow).toContain("@media (max-width: 819px)");
  expect(narrow).toMatch(/\.topbar nav \{ display: none;/);
  expect(narrow).toMatch(/\.topbar \.menu-button \{ display: inline-flex;/);
  expect(css).toMatch(/\.topbar \.menu-button \{ display: none;/);
});

test("the sheet closes when the bar comes back at 820 px", () => {
  const listeners: ((event: Event) => void)[] = [];
  const queries: string[] = [];
  const wide = {
    matches: false,
    addEventListener: (_: string, fn: (event: Event) => void) => {
      listeners.push(fn);
    },
    removeEventListener: () => undefined,
  };
  vi.stubGlobal("matchMedia", (query: string) => {
    queries.push(query);
    return wide;
  });
  renderShell();
  fireEvent.click(screen.getByRole("button", { name: "Menu" }));
  expect(queries).toEqual(["(min-width: 820px)"]);
  wide.matches = true;
  for (const fn of listeners) fn(new Event("change"));
  return vi.waitFor(() => {
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
});

test("the hub line is a footer after the page", async () => {
  renderShell();
  const foot = await vi.waitFor(footer);
  expect(await within(foot).findByText("0.1.0.dev0")).toBeInTheDocument();
  expect(within(foot).getByText("5 min")).toBeInTheDocument();
  const page = screen.getByRole("main");
  expect(
    page.compareDocumentPosition(foot) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  expect(page).not.toContainElement(foot);
});

test("the phone menu opens, traps focus, closes on Escape and returns focus", async () => {
  renderShell();
  const menu = screen.getByRole("button", { name: "Menu" });
  expect(menu).toHaveAttribute("aria-expanded", "false");
  menu.focus();
  fireEvent.click(menu);

  const sheet = screen.getByRole("dialog", { name: "Menu" });
  expect(menu).toHaveAttribute("aria-expanded", "true");
  const nav = within(sheet).getByRole("navigation", { name: "Main" });
  expect(within(nav).getByRole("link", { name: "Settings" })).toBeVisible();
  const close = within(sheet).getByRole("button", { name: "Close" });
  expect(close).toHaveFocus();
  expect(
    within(sheet)
      .getAllByRole("link")
      .map((link) => link.getAttribute("href")),
  ).toEqual([
    "/",
    "/issues",
    "/hosts",
    "/logs",
    "/digests",
    "/ignore-rules",
    "/learning",
    "/settings",
  ]);
  await within(sheet).findByText("5 min");

  // Tab from the last item comes round to the first, and back again.
  const links = within(sheet).getAllByRole("link");
  const last = links[links.length - 1];
  if (last === undefined) throw new Error("the sheet has no links");
  last.focus();
  fireEvent.keyDown(last, { key: "Tab" });
  expect(close).toHaveFocus();
  fireEvent.keyDown(close, { key: "Tab", shiftKey: true });
  expect(last).toHaveFocus();

  fireEvent.keyDown(last, { key: "Escape" });
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(menu).toHaveFocus();

  fireEvent.click(menu);
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(menu).toHaveFocus();
});

test("choosing a page in the phone menu goes there and closes the menu", () => {
  renderShell();
  fireEvent.click(screen.getByRole("button", { name: "Menu" }));
  const sheet = screen.getByRole("dialog", { name: "Menu" });
  fireEvent.click(within(sheet).getByRole("link", { name: "Logs" }));
  expect(window.location.pathname).toBe("/logs");
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

test("the foot leaves out what the hub could not give", async () => {
  const fetched = stubApi({});
  render(
    <Shell current="overview">
      <h1>Overview</h1>
    </Shell>,
  );
  await vi.waitFor(() => {
    expect(fetched.unanswered).toHaveLength(2);
  });
  expect(document.querySelector("footer")).toBeNull();
  expect(screen.queryByText(/Hub/)).not.toBeInTheDocument();
  expect(screen.queryByText(/Interval/)).not.toBeInTheDocument();
});

test("the foot says when the hub cannot read its database, in amber and not red", async () => {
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
    <Shell current="overview">
      <h1>Overview</h1>
    </Shell>,
  );
  const foot = await vi.waitFor(footer);
  expect(await within(foot).findByText("0.1.0.dev0")).toBeInTheDocument();
  const problem = within(foot).getByText("Database unavailable");
  expect(problem).toHaveClass("state", "new");
  expect(style).not.toMatch(/\.hub-problem\s*\{[^}]*--red/);
});

const START = Date.UTC(2026, 10, 19, 9, 0, 0);
const RUN: RunTiming = {
  lastMs: START - 108_000,
  nextMs: START + 192_000,
  intervalS: 300,
};

function ring(): SVGCircleElement {
  const found = screen
    .getByRole("banner")
    .querySelector<SVGCircleElement>("circle.run");
  if (found === null) throw new Error("the bar has no read ring");
  return found;
}

function offset(): number {
  return Number(ring().getAttribute("stroke-dashoffset"));
}

test("the brand is the mark with the read ring at its centre, and the word", () => {
  renderShell();
  const bar = screen.getByRole("banner");
  const brand = bar.querySelector(".brand");
  expect(brand).toHaveTextContent(/^Panoptes$/);
  const mark = brand?.querySelector("svg");
  expect(mark).toHaveAttribute("aria-hidden", "true");
  expect(mark).toHaveAttribute("viewBox", "6 27 188 146");
  expect(brand?.querySelector(".word")).toHaveTextContent("Panoptes");
  // The ring is the mark's centre, so the bar holds one and only one.
  expect(bar.querySelectorAll("circle.run")).toHaveLength(1);
  expect(bar.querySelectorAll("circle.track")).toHaveLength(1);
  expect(mark).toContainElement(ring());
  expect(ring()).toHaveAttribute("pathLength", "100");
});

test("the bar counts down to the next read and the ring fills with the interval gone", () => {
  vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
  vi.setSystemTime(START);
  renderShell({ run: RUN });
  const bar = screen.getByRole("banner");
  expect(within(bar).getByText("Next read in 3:12")).toBeInTheDocument();
  expect(offset()).toBeCloseTo(100 * (1 - 108 / 300), 1);
  expect(ring().closest("svg")).toHaveAttribute("aria-hidden", "true");
});

test("the count moves on each second and the ring with it", async () => {
  vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
  vi.setSystemTime(START);
  renderShell({ run: RUN });
  await act(() => {
    vi.advanceTimersByTime(3000);
  });
  expect(screen.getByText("Next read in 3:09")).toBeInTheDocument();
  expect(offset()).toBeCloseTo(100 * (1 - 111 / 300), 1);
});

test("the ring blinks while the hub reads and stops counting", async () => {
  vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
  vi.setSystemTime(START);
  renderShell({ run: RUN });
  expect(ring().closest(".brand")).not.toHaveClass("reading");
  await act(() => {
    vi.advanceTimersByTime(193_000);
  });
  expect(screen.getByText("Reading your hosts")).toBeInTheDocument();
  expect(ring().closest(".brand")).toHaveClass("reading");
  expect(offset()).toBe(0);
});

test("a timing more than an interval past due hides the label and empties the ring", async () => {
  vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
  vi.setSystemTime(START);
  renderShell({ run: RUN });
  await act(() => {
    vi.advanceTimersByTime(192_000 + 301_000);
  });
  expect(screen.getByRole("banner")).not.toHaveTextContent(/Next read|Reading/);
  expect(offset()).toBe(100);
  expect(ring().closest(".brand")).not.toHaveClass("reading");
});

test("with no run known the ring sits empty and there is no countdown", () => {
  renderShell();
  expect(offset()).toBe(100);
  expect(screen.getByRole("banner")).not.toHaveTextContent(/Next read|Reading/);
  expect(document.querySelector(".read-label")).toBeNull();
});

test("the ring is amber only while something needs attention", () => {
  const { rerender } = renderShell({ needs: 3 });
  expect(ring().closest(".brand")).toHaveClass("attention");
  rerender(
    <Shell current="issues" needs={0}>
      <PageHead title="Issues" />
    </Shell>,
  );
  expect(ring().closest(".brand")).not.toHaveClass("attention");
});

test("the Learning item shows the open count without the attention state", () => {
  const { unmount } = renderShell({ needs: 0, suggestions: 4 });
  const learning = screen.getByRole("link", { name: "Learning 4 suggestions" });
  const count = learning.querySelector(".tag");
  expect(count).toHaveTextContent(/^4$/);
  expect(count).not.toHaveClass("needs-count");
  expect(learning.closest(".attention")).toBeNull();
  expect(ring().closest(".brand")).not.toHaveClass("attention");
  expect(document.title).not.toMatch(/\(4\)/);
  unmount();
  const one = renderShell({ needs: 0, suggestions: 1 });
  expect(
    screen.getByRole("link", { name: "Learning 1 suggestion" }),
  ).toBeInTheDocument();
  one.unmount();
  renderShell({ needs: 0, suggestions: 0 });
  expect(screen.getByRole("link", { name: "Learning" })).toHaveTextContent(
    /^Learning$/,
  );
});

test("the needs count is a tag after Issues", () => {
  renderShell({ needs: 3 });
  const issues = screen.getByRole("link", { name: "Issues 3 need you" });
  expect(issues.querySelector(".needs-count")).toHaveClass("tag");
});

test("the tab carries the count and its icon turns to the attention one", () => {
  const { rerender } = renderShell({ needs: 3 });
  expect(document.title).toBe("(3) Issues · Panoptes");
  const icon = document.head.querySelector<HTMLLinkElement>(SVG_ICON);
  expect(icon).toHaveAttribute("href", "/favicon-attention.svg");
  rerender(
    <Shell current="issues" needs={0}>
      <PageHead title="Issues" />
    </Shell>,
  );
  expect(document.title).toBe("Issues · Panoptes");
  expect(icon).toHaveAttribute("href", "/favicon.svg");
});

test("the tab has no count before the overview has been read", () => {
  render(
    <Shell current="issues">
      <PageHead title="Issues" />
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

test("the ring stops its blink under reduced motion and keeps its colours when forced", () => {
  const css = style.replace(/\s+/g, " ");
  expect(css).toMatch(/\.brand\.reading \.run \{ animation: [^}]*blink/);
  const reduced = css.slice(css.indexOf("@media (prefers-reduced-motion"));
  expect(reduced).toMatch(/animation: none !important/);
  const forced = css.slice(css.indexOf("@media (forced-colors: active)"));
  expect(forced).toMatch(/\.brand \.track \{ stroke: GrayText/);
  expect(forced).toMatch(/\.brand\.attention \.run \{ stroke: CanvasText/);
});

test("the bar's contents sit in an inner wrapper, the bar itself staying full width", () => {
  renderShell({ current: "issues" });
  const bar = screen.getByRole("banner");
  const inner = bar.querySelector(".topbar-in");
  expect(inner).not.toBeNull();
  expect(bar.children).toHaveLength(1);
  expect(inner).toContainElement(bar.querySelector(".brand"));
  expect(inner).toContainElement(screen.getAllByRole("navigation")[0] ?? null);
  expect(inner).toContainElement(
    bar.querySelector<HTMLElement>(".menu-button"),
  );
});

test("the inner bar is capped at the page's width with the page's gutters", () => {
  const css = style.replace(/\s+/g, " ");
  const maxOf = (selector: string) =>
    new RegExp(`${selector} \\{[^}]*max-width: (\\d+px)`).exec(css)?.[1];
  expect(maxOf("\\.page")).toBe("1440px");
  expect(maxOf("\\.topbar-in")).toBe(maxOf("\\.page"));
  expect(maxOf("footer\\.hub")).toBe(maxOf("\\.page"));
  expect(css).toMatch(/\.topbar-in \{[^}]*margin: 0 auto/);
  expect(css).toMatch(/\.topbar-in \{[^}]*padding: 0 var\(--s4\)/);
  expect(css).toMatch(
    /@media \(min-width: 720px\) \{[^@]*\.topbar-in \{ padding: 0 var\(--s6\)/,
  );
  // The bar's own band holds no side padding, or the cap would not line up.
  expect(css).not.toMatch(/\.topbar \{[^}]*padding/);
  expect(css).not.toMatch(/max-width: 819px\) \{ \.topbar \{ padding/);
});

test("the logo in the top bar goes to the Overview", () => {
  renderShell();
  const bar = document.querySelector<HTMLElement>(".topbar");
  if (bar === null) throw new Error("no top bar");
  const home = within(bar).getByRole("link", { name: "Panoptes, Overview" });
  expect(home).toHaveAttribute("href", "/");
  expect(home.querySelector(".brand-mark")).not.toBeNull();
});

test("the bare bar of sign-in and setup has no logo link", () => {
  render(
    <Bare>
      <p>Sign in</p>
    </Bare>,
  );
  expect(screen.queryByRole("link", { name: "Panoptes, Overview" })).toBeNull();
});
