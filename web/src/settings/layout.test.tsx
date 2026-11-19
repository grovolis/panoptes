import { render, screen, within } from "@testing-library/preact";
import { expect, test } from "vitest";

import { App } from "../app";
import css from "../style.css?raw";
import { signedInRoutes, stubApi } from "../test-helpers";
import { PAGES } from "./index";
import { SettingsLayout } from "./layout";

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

function rule(selector: string, media?: string): string {
  const text = media === undefined ? css : withinMedia(media);
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return (
    new RegExp(`(?:^|[{}])\\s*${escaped} \\{([^}]*)\\}`).exec(text)?.[1] ?? ""
  );
}

test("lists every settings page at the side, the current one marked", () => {
  window.history.replaceState(null, "", "/settings/watching");
  render(
    <SettingsLayout title="Watching">
      <p>The form</p>
    </SettingsLayout>,
  );
  const nav = screen.getByRole("navigation", { name: "Settings" });
  const links = within(nav).getAllByRole("link");
  expect(links.map((l) => [l.textContent, l.getAttribute("href")])).toEqual(
    PAGES.map((page) => [page.title, page.href]),
  );
  expect(within(nav).getByRole("link", { current: "page" })).toHaveTextContent(
    "Watching",
  );
  expect(
    links.filter((l) => l.getAttribute("aria-current") !== null),
  ).toHaveLength(1);
  expect(screen.getByText("The form")).toBeInTheDocument();
});

test("keeps the crumbs and the title, the list before them", () => {
  window.history.replaceState(null, "", "/settings/watching");
  render(
    <SettingsLayout title="Watching">
      <p>The form</p>
    </SettingsLayout>,
  );
  const crumbs = screen.getByRole("navigation", { name: "Breadcrumb" });
  expect(
    within(crumbs).getByRole("link", { name: "Settings" }),
  ).toHaveAttribute("href", "/settings");
  expect(crumbs).toHaveTextContent("Settings/Watching");
  const title = screen.getByRole("heading", { level: 1, name: "Watching" });
  const nav = screen.getByRole("navigation", { name: "Settings" });
  expect(
    nav.compareDocumentPosition(title) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  expect(document.title).toBe("Watching · Panoptes");
});

test("the list is hidden on a phone, where the index page serves", () => {
  expect(rule(".settings-nav", "(max-width: 879px)")).toMatch(
    /display:\s*none/,
  );
  expect(rule(".settings-layout", "(min-width: 880px)")).toMatch(
    /grid-template-columns/,
  );
});

test("fields stand in two columns from 720 px on a settings page", () => {
  expect(rule(".settings-layout .fields", "(min-width: 720px)")).toMatch(
    /repeat\(2, minmax\(0, 1fr\)\)/,
  );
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
});

test("the index page has no side list", async () => {
  stubApi(signedInRoutes({}));
  window.history.replaceState(null, "", "/settings");
  render(<App />);
  await screen.findByRole("heading", { level: 1, name: "Settings" });
  expect(
    screen.queryByRole("navigation", { name: "Settings" }),
  ).not.toBeInTheDocument();
});
