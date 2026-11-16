import { render, screen, within } from "@testing-library/preact";
import { expect, test } from "vitest";

import { App } from "../app";
import { signedInRoutes, stubApi } from "../test-helpers";

test("lists the settings pages", async () => {
  stubApi(signedInRoutes({}));
  window.history.replaceState(null, "", "/settings");
  render(<App />);
  await screen.findByRole("heading", { level: 1, name: "Settings" });
  const pages = screen.getByRole("navigation", { name: "Settings pages" });
  const links = within(pages).getAllByRole("link");
  expect(links.map((l) => [l.textContent, l.getAttribute("href")])).toEqual([
    ["Model providers", "/settings/model"],
    ["Volume and privacy", "/settings/volume"],
    ["Spending", "/settings/spending"],
    ["Sources", "/settings/sources"],
    ["Notifications", "/settings/notifications"],
    ["Dry run", "/settings/dry-run"],
    ["Watching", "/settings/watching"],
    ["Diagnostics", "/settings/diagnostics"],
    ["Account and security", "/settings/account"],
  ]);
  expect(
    within(pages).getByText(
      "The model that assesses issues and writes the digest, and its key.",
    ),
  ).toBeInTheDocument();
  expect(
    within(pages).getByText(
      "How much is sent to the model, and what is hidden from it.",
    ),
  ).toBeInTheDocument();
  expect(
    within(pages).getByText("This month's spend and the caps."),
  ).toBeInTheDocument();
  expect(
    within(pages).getByText(
      "The Docker host and Home Assistant that Panoptes reads.",
    ),
  ).toBeInTheDocument();
  expect(
    within(pages).getByText(
      "See what would be sent to the model without sending it.",
    ),
  ).toBeInTheDocument();
  expect(
    within(pages).getByText("Recent runs and the provider's last error."),
  ).toBeInTheDocument();
  expect(
    within(pages).getByText(
      "How logs are read and when a problem becomes an issue.",
    ),
  ).toBeInTheDocument();
  expect(
    within(pages).getByText(
      "Change the password, make new recovery codes or sign out.",
    ),
  ).toBeInTheDocument();
  const side = screen.getByRole("complementary", { name: "Panoptes" });
  expect(within(side).getByRole("link", { name: "Settings" })).toHaveAttribute(
    "aria-current",
    "page",
  );
});

test("an unknown settings address keeps Settings current", async () => {
  stubApi(signedInRoutes({}));
  window.history.replaceState(null, "", "/settings/nowhere");
  render(<App />);
  await screen.findByRole("heading", { level: 1, name: "No such page" });
  const side = screen.getByRole("complementary", { name: "Panoptes" });
  expect(within(side).getByRole("link", { name: "Settings" })).toHaveAttribute(
    "aria-current",
    "page",
  );
});
