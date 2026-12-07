import { fireEvent, render, screen, within } from "@testing-library/preact";
import { afterEach, expect, test } from "vitest";

import { App } from "../app";
import { signedInRoutes, stubApi } from "../test-helpers";
import { THEME_KEY } from "../theme";
import { GROUPS, PAGES } from "./index";

afterEach(() => {
  document.documentElement.removeAttribute("data-theme");
});

async function openPage() {
  const api = stubApi(signedInRoutes({}));
  window.history.replaceState(null, "", "/settings/appearance");
  render(<App />);
  await screen.findByRole("heading", { level: 1, name: "Appearance" });
  return api;
}

test("listed in PAGES, last, in its own group for this browser", () => {
  expect(GROUPS.at(-1)).toBe("This browser");
  expect(PAGES.at(-1)).toEqual({
    title: "Appearance",
    href: "/settings/appearance",
    sentence: "Light, dark or as the system is, in this browser.",
    group: "This browser",
  });
});

test("offers Automatic, Light and Dark, Automatic chosen when nothing is kept", async () => {
  await openPage();
  const group = screen.getByRole("group", { name: "Theme" });
  const choices = within(group).getAllByRole("radio");
  expect(choices).toHaveLength(3);
  expect(screen.getByRole("radio", { name: "Automatic" })).toBeChecked();
  expect(screen.getByRole("radio", { name: "Light" })).not.toBeChecked();
  expect(screen.getByRole("radio", { name: "Dark" })).not.toBeChecked();
  expect(screen.getByText(/kept in this browser only/)).toBeInTheDocument();
});

test("a choice applies at once, is kept in this browser and sends nothing to the hub", async () => {
  const api = await openPage();
  const before = api.calls.length;
  fireEvent.click(screen.getByRole("radio", { name: "Dark" }));
  expect(screen.getByRole("radio", { name: "Dark" })).toBeChecked();
  expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
  expect(window.localStorage.getItem(THEME_KEY)).toBe("dark");

  fireEvent.click(screen.getByRole("radio", { name: "Automatic" }));
  expect(document.documentElement.hasAttribute("data-theme")).toBe(false);
  expect(window.localStorage.getItem(THEME_KEY)).toBeNull();
  expect(
    api.calls.slice(before).filter((call) => call.method !== "GET"),
  ).toEqual([]);
});

test("opens on the choice kept before", async () => {
  window.localStorage.setItem(THEME_KEY, "light");
  await openPage();
  expect(screen.getByRole("radio", { name: "Light" })).toBeChecked();
});
