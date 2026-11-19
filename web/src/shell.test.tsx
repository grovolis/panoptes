import { fireEvent, render, screen, within } from "@testing-library/preact";
import { expect, test, vi } from "vitest";

import { type Section, Shell } from "./shell";
import style from "./style.css?raw";
import { healthy, stubApi } from "./test-helpers";

function renderShell(props: { current?: Section | null; needs?: number } = {}) {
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
    <Shell current={props.current ?? "issues"} needs={props.needs ?? 3}>
      <h1>Issues</h1>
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

test("the top bar's navigation has the seven pages in order, then Settings, and a wordmark with no glyph", () => {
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
  const brand = bar.querySelector(".brand");
  expect(brand).toHaveTextContent(/^Panoptes$/);
  expect(brand?.children).toHaveLength(0);
  expect(bar.querySelector(".glyph")).toBeNull();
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
  const issues = screen.getByRole("link", { name: "Issues 3 need attention" });
  expect(issues.querySelector(".needs-count")).toHaveTextContent(/^3$/);
  unmount();
  const one = renderShell({ needs: 1 });
  expect(
    screen.getByRole("link", { name: "Issues 1 needs attention" }),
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
