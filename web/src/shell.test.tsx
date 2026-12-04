import { act, render, screen, within } from "@testing-library/preact";
import { afterEach, expect, test, vi } from "vitest";

import type { RunTiming } from "./run";
import { Bare, type Section, Shell } from "./shell";
import style from "./style.css?raw";
import { deletedClassesIn, healthy, stubApi } from "./test-helpers";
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

function rail(): HTMLElement {
  const found = document.querySelector<HTMLElement>("header.rail");
  if (found === null) throw new Error("the page has no sidebar");
  return found;
}

test("the sidebar holds the brand, the navigation and the time to the next read, in that order", () => {
  renderShell({ needs: 0 });
  const side = screen.getByRole("banner");
  expect(side).toBe(rail());
  expect(Array.from(side.children).map((child) => child.className)).toEqual([
    "brand",
    "rail-nav",
    "rail-foot",
  ]);
  expect(screen.queryByRole("complementary")).not.toBeInTheDocument();
});

test("the sidebar's navigation has the eight pages in order, Settings last", () => {
  renderShell({ needs: 0 });
  const main = within(rail()).getByRole("navigation", { name: "Main" });
  expect(
    within(main)
      .getAllByRole("link")
      .map((link) => [link.textContent, link.getAttribute("href")]),
  ).toEqual(LINKS);
  expect(screen.getAllByRole("navigation")).toHaveLength(1);
  expect(screen.queryByText("Configure")).not.toBeInTheDocument();
});

test("there is no Menu button and no sheet, since the bar scrolls on a phone", () => {
  renderShell();
  expect(screen.queryByRole("button", { name: "Menu" })).toBeNull();
  expect(screen.queryByRole("dialog")).toBeNull();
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

test("the hub line is a footer after the page, beside the sidebar", async () => {
  renderShell();
  const foot = await vi.waitFor(footer);
  expect(await within(foot).findByText("0.1.0.dev0")).toBeInTheDocument();
  expect(within(foot).getByText("5 min")).toBeInTheDocument();
  const page = screen.getByRole("main");
  expect(
    page.compareDocumentPosition(foot) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  expect(page).not.toContainElement(foot);
  expect(rail()).not.toContainElement(foot);
  // The page and its foot share the column to the right of the sidebar.
  expect(page.parentElement).toBe(foot.parentElement);
  expect(page.parentElement).toHaveClass("frame");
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
  const found = rail().querySelector<SVGCircleElement>(".next-read circle.run");
  if (found === null) throw new Error("the foot has no read ring");
  return found;
}

function offset(): number {
  return Number(ring().getAttribute("stroke-dashoffset"));
}

test("the brand is the kit's eye with its disc, and the word", () => {
  renderShell();
  const brand = rail().querySelector(".brand");
  expect(brand).toHaveTextContent(/^Panoptes$/);
  const mark = brand?.querySelector("svg");
  expect(mark).toHaveAttribute("aria-hidden", "true");
  expect(mark).toHaveAttribute("viewBox", "4 29 192 142");
  expect(mark?.querySelectorAll("path")).toHaveLength(2);
  // The read ring is the foot's, as the reference draws it, not the mark's.
  expect(mark?.querySelector("circle")).toBeNull();
  expect(brand?.querySelector(".word")).toHaveTextContent("Panoptes");
});

test("the logo in the sidebar goes to the Overview", () => {
  renderShell();
  const home = within(rail()).getByRole("link", { name: "Panoptes, Overview" });
  expect(home).toHaveAttribute("href", "/");
  expect(home.querySelector(".brand-mark")).not.toBeNull();
});

test("the foot counts down to the next read beside a ring that fills with the interval gone", () => {
  vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
  vi.setSystemTime(START);
  renderShell({ run: RUN });
  const foot = rail().querySelector<HTMLElement>(".rail-foot");
  if (foot === null) throw new Error("the sidebar has no foot");
  const next = within(foot).getByText("Next read in 3:12");
  expect(next.closest(".next-read")).toContainElement(ring());
  expect(rail().querySelectorAll("circle.run")).toHaveLength(1);
  expect(ring()).toHaveAttribute("pathLength", "100");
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
  expect(ring().closest(".next-read")).not.toHaveClass("reading");
  await act(() => {
    vi.advanceTimersByTime(193_000);
  });
  expect(screen.getByText("Reading your hosts")).toBeInTheDocument();
  expect(ring().closest(".next-read")).toHaveClass("reading");
  expect(offset()).toBe(0);
});

test("a timing more than an interval past due leaves the foot empty", async () => {
  vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
  vi.setSystemTime(START);
  renderShell({ run: RUN });
  await act(() => {
    vi.advanceTimersByTime(192_000 + 301_000);
  });
  expect(rail()).not.toHaveTextContent(/Next read|Reading/);
  expect(document.querySelector(".next-read")).toBeNull();
});

test("with no run known there is no countdown and no ring", () => {
  renderShell();
  expect(rail()).not.toHaveTextContent(/Next read|Reading/);
  expect(document.querySelector(".next-read")).toBeNull();
  expect(rail().querySelector("circle")).toBeNull();
});

test("the ring stays in the ink while something needs attention, which the amber count says", () => {
  vi.useFakeTimers({ toFake: ["Date", "setInterval", "clearInterval"] });
  vi.setSystemTime(START);
  renderShell({ needs: 3, run: RUN });
  expect(ring().closest(".attention")).toBeNull();
  expect(rail().querySelector(".needs-count")).toHaveTextContent("3");
});

test("the Learning item shows the open count without the attention state", () => {
  const { unmount } = renderShell({ needs: 0, suggestions: 4 });
  const learning = screen.getByRole("link", { name: "Learning 4 suggestions" });
  const count = learning.querySelector(".nav-count");
  expect(count).toHaveTextContent(/^4$/);
  expect(count).toHaveClass("calm");
  expect(count).not.toHaveClass("needs-count");
  expect(learning.closest(".attention")).toBeNull();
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

test("the needs count is the sidebar's amber count after Issues", () => {
  renderShell({ needs: 3 });
  const issues = screen.getByRole("link", { name: "Issues 3 need you" });
  const count = issues.querySelector(".needs-count");
  expect(count).toHaveClass("nav-count");
  expect(count).not.toHaveClass("tag");
  expect(count).not.toHaveClass("calm");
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

test("the ring stops moving under reduced motion and keeps its colours when forced", () => {
  const css = style.replace(/\s+/g, " ");
  expect(css).toMatch(/\.next-read\.reading \.run \{ animation: [^}]*blink/);
  expect(css).toMatch(/\.next-read \.run \{[^}]*transition: stroke-dashoffset/);
  const reduced = css.slice(css.indexOf("@media (prefers-reduced-motion"));
  expect(reduced).toMatch(/animation: none !important/);
  expect(reduced).toMatch(/transition: none !important/);
  const forced = css.slice(css.indexOf("@media (forced-colors: active)"));
  expect(forced).toMatch(
    /\.bare-bar \.brand \.track, \.next-read \.track \{ stroke: GrayText/,
  );
  expect(forced).toMatch(/\.next-read \.run \{ stroke: CanvasText/);
});

// One rule's body, whitespace folded, from the first block that opens with
// the selector; inside the given media block when one is named.
function ruleOf(selector: string, media?: string): string {
  const css = style.replace(/\/\*[\s\S]*?\*\//g, "").replace(/\s+/g, " ");
  const scope = media === undefined ? css : css.slice(css.indexOf(media));
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const found = new RegExp(`(^|[}\\s])${escaped} \\{([^}]*)\\}`).exec(scope);
  if (found === null) throw new Error(`no rule for ${selector}`);
  return found[2] ?? "";
}

test("the sidebar is the reference's 224 px column, held in view as the page scrolls", () => {
  const shell = ruleOf(".shell");
  expect(shell).toMatch(/grid-template-columns: 224px minmax\(0, 1fr\);/);
  // The reference's text is smoothed so; the pages outside the shell keep
  // their own.
  expect(shell).toMatch(/-webkit-font-smoothing: antialiased;/);
  const side = ruleOf(".rail");
  expect(side).toMatch(/position: sticky;/);
  expect(side).toMatch(/height: 100vh;/);
  expect(side).toMatch(/padding: 20px 12px 16px;/);
  expect(side).toMatch(/background: var\(--rail\);/);
  expect(side).toMatch(/border-right: 1px solid var\(--line\);/);
  expect(ruleOf(".rail .brand-mark")).toMatch(/width: 26px;/);
  expect(ruleOf(".rail-nav a")).toMatch(/padding: 7px 10px;/);
  expect(ruleOf('.rail-nav a[aria-current="page"]')).toMatch(
    /background: var\(--raised\);/,
  );
  expect(ruleOf(".rail-foot")).toMatch(/margin-top: auto;/);
});

test("below 860 px the sidebar is a bar across the top that scrolls sideways within itself", () => {
  const narrow = "@media (max-width: 860px)";
  const shell = ruleOf(".shell", narrow);
  expect(shell).toMatch(/grid-template-columns: minmax\(0, 1fr\);/);
  // A short page gives its spare height to the page, not to the bar.
  expect(shell).toMatch(/grid-template-rows: auto 1fr;/);
  const bar = ruleOf(".rail", narrow);
  // Relative, so that the words out of sight in its counts stay inside it
  // rather than widen the page.
  expect(bar).toMatch(/position: relative;/);
  expect(bar).toMatch(/flex-direction: row;/);
  expect(bar).toMatch(/overflow-x: auto;/);
  expect(bar).toMatch(/border-bottom: 1px solid var\(--line\);/);
  expect(ruleOf(".rail-nav a", narrow)).toMatch(/white-space: nowrap;/);
  expect(ruleOf(".rail-foot", narrow)).toMatch(/display: none;/);
});

test("no part of the top bar is left on the page", () => {
  renderShell();
  expect(deletedClassesIn()).toEqual([]);
});

test("the bare bar of sign-in and setup has no logo link and no navigation", () => {
  render(
    <Bare label="Setup">
      <p>Sign in</p>
    </Bare>,
  );
  expect(screen.queryByRole("link", { name: "Panoptes, Overview" })).toBeNull();
  expect(screen.queryByRole("navigation")).toBeNull();
  const bar = screen.getByRole("banner");
  expect(bar).toHaveClass("bare-bar");
  expect(bar).toHaveTextContent(/^PanoptesSetup$/);
});
