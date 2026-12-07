import { fireEvent, render, screen, within } from "@testing-library/preact";
import { expect, test, vi } from "vitest";

import { App } from "../app";
import { deletedClassesIn, signedInRoutes, stubApi } from "../test-helpers";
import { GROUPS, PAGES, pagesOf } from "./index";
import { SettingsLayout } from "./layout";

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

test("the pages keep their titles and addresses", () => {
  expect(PAGES.map((page) => [page.title, page.href])).toEqual([
    ["Model providers", "/settings/model"],
    ["Volume and privacy", "/settings/volume"],
    ["Spending", "/settings/spending"],
    ["Dry run", "/settings/dry-run"],
    ["Notifications", "/settings/notifications"],
    ["Heartbeat", "/settings/heartbeat"],
    ["Watching", "/settings/watching"],
    ["Account and security", "/settings/account"],
    ["Access", "/settings/access"],
    ["Diagnostics", "/settings/diagnostics"],
    ["Rebuild", "/settings/rebuild"],
    ["Appearance", "/settings/appearance"],
  ]);
});

test("the side list groups the pages under Status, the current one marked", () => {
  window.history.replaceState(null, "", "/settings/watching");
  render(
    <SettingsLayout title="Watching">
      <p>The form</p>
    </SettingsLayout>,
  );
  const nav = screen.getByRole("navigation", { name: "Settings" });
  const links = within(nav).getAllByRole("link");
  expect(links.map((l) => [l.textContent, l.getAttribute("href")])).toEqual([
    ["Status", "/settings"],
    ...PAGES.map((page) => [page.title, page.href]),
  ]);
  expect(GROUPS).toEqual([
    "The model",
    "Telling you",
    "Watching",
    "Access",
    "The hub",
    "This browser",
  ]);
  for (const group of GROUPS) {
    const list = within(nav).getByRole("list", { name: group });
    expect(
      within(list)
        .getAllByRole("link")
        .map((l) => l.textContent),
    ).toEqual(pagesOf(group).map((page) => page.title));
  }
  expect(
    within(within(nav).getByRole("list", { name: "The model" }))
      .getAllByRole("link")
      .map((l) => l.textContent),
  ).toEqual(["Model providers", "Volume and privacy", "Spending", "Dry run"]);
  expect(within(nav).getByRole("link", { current: "page" })).toHaveTextContent(
    "Watching",
  );
  expect(
    links.filter((l) => l.getAttribute("aria-current") !== null),
  ).toHaveLength(1);
  expect(screen.getByText("The form")).toBeInTheDocument();
});

test("a page is headed by its title and its sentence, after the list", () => {
  window.history.replaceState(null, "", "/settings/watching");
  render(
    <SettingsLayout title="Watching">
      <p>The form</p>
    </SettingsLayout>,
  );
  const title = screen.getByRole("heading", { level: 1, name: "Watching" });
  expect(
    screen.getByText("How logs are read and when a problem becomes an issue."),
  ).toBeInTheDocument();
  const nav = screen.getByRole("navigation", { name: "Settings" });
  expect(
    nav.compareDocumentPosition(title) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  expect(document.title).toBe("Watching · Panoptes");
  expect(
    screen.queryByRole("navigation", { name: "Breadcrumb" }),
  ).not.toBeInTheDocument();
});

test("a page that words its own heading is given none", () => {
  window.history.replaceState(null, "", "/settings/spending");
  render(
    <SettingsLayout title="Spending" head={false}>
      <h1>A sentence</h1>
    </SettingsLayout>,
  );
  expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
});

test("on a phone the list is a picker that goes to the page chosen", () => {
  stubPhone();
  window.history.replaceState(null, "", "/settings/watching");
  render(
    <SettingsLayout title="Watching">
      <p>The form</p>
    </SettingsLayout>,
  );
  expect(
    screen.queryByRole("navigation", { name: "Settings" }),
  ).not.toBeInTheDocument();
  const picker = screen.getByRole<HTMLSelectElement>("combobox", {
    name: "Settings page",
  });
  expect(picker.value).toBe("/settings/watching");
  expect(picker).toHaveClass("select");
  expect([...picker.options].map((o) => [o.textContent, o.value])).toEqual([
    ["Status", "/settings"],
    ...PAGES.map((page) => [page.title, page.href]),
  ]);
  expect([...picker.querySelectorAll("optgroup")].map((g) => g.label)).toEqual(
    GROUPS,
  );
  fireEvent.change(picker, { target: { value: "/settings/spending" } });
  expect(window.location.pathname).toBe("/settings/spending");
});

test("a wide window has the list and no picker", () => {
  stubPhone(false);
  window.history.replaceState(null, "", "/settings/watching");
  render(
    <SettingsLayout title="Watching">
      <p>The form</p>
    </SettingsLayout>,
  );
  expect(screen.getByRole("navigation", { name: "Settings" })).toBeVisible();
  expect(
    screen.queryByRole("combobox", { name: "Settings page" }),
  ).not.toBeInTheDocument();
});

test("every settings page renders inside the layout", async () => {
  stubApi(signedInRoutes({}));
  window.history.replaceState(null, "", "/settings/dry-run");
  render(<App />);
  await screen.findByRole("heading", { level: 1, name: "Dry run" });
  const nav = screen.getByRole("navigation", { name: "Settings" });
  expect(within(nav).getByRole("link", { current: "page" })).toHaveTextContent(
    "Dry run",
  );
  expect(
    screen.getByRole("link", { name: "Settings", current: "page" }),
  ).toBeInTheDocument();
  expect(deletedClassesIn()).toEqual([]);
});

test("an unknown settings address keeps Settings current", async () => {
  stubApi(signedInRoutes({}));
  window.history.replaceState(null, "", "/settings/nowhere");
  render(<App />);
  await screen.findByRole("heading", { level: 1, name: "No such page" });
  expect(
    screen.getByRole("link", { name: "Settings", current: "page" }),
  ).toBeInTheDocument();
});
