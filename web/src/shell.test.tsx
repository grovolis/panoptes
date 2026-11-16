import { fireEvent, render, screen, within } from "@testing-library/preact";
import { expect, test, vi } from "vitest";

import { Shell } from "./shell";
import { healthy, stubApi } from "./test-helpers";

function renderShell() {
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
    <Shell current="issues" issueCount={3}>
      <h1>Issues</h1>
    </Shell>,
  );
}

test("the sidebar marks the current page, counts issues and shows the hub", async () => {
  renderShell();
  const side = screen.getByRole("complementary", { name: "Panoptes" });
  const main = within(side).getByRole("navigation", { name: "Main" });
  expect(
    within(main)
      .getAllByRole("link")
      .map((link) => link.textContent),
  ).toEqual(["Dashboard", "Issues3", "Logs", "Digests"]);
  const configure = within(side).getByRole("navigation", { name: "Configure" });
  expect(
    within(configure)
      .getAllByRole("link")
      .map((link) => link.getAttribute("href")),
  ).toEqual(["/ignore-rules", "/learning", "/settings"]);
  expect(within(main).getByRole("link", { name: /Issues/ })).toHaveAttribute(
    "aria-current",
    "page",
  );
  expect(await within(side).findByText("0.1.0.dev0")).toBeInTheDocument();
  expect(await within(side).findByText("5 min")).toBeInTheDocument();
});

test("sidebar lists Digests after Logs and marks it when it is current", () => {
  stubApi({
    "GET /api/health": healthy,
    "GET /api/settings/pipeline": { body: { values: {} } },
  });
  render(
    <Shell current="digests" issueCount={undefined}>
      <h1>Digests</h1>
    </Shell>,
  );
  const side = screen.getByRole("complementary", { name: "Panoptes" });
  const main = within(side).getByRole("navigation", { name: "Main" });
  const links = within(main).getAllByRole("link");
  expect(links.map((link) => link.textContent)).toEqual([
    "Dashboard",
    "Issues",
    "Logs",
    "Digests",
  ]);
  expect(within(main).getByRole("link", { name: "Digests" })).toHaveAttribute(
    "href",
    "/digests",
  );
  expect(within(main).getByRole("link", { name: "Digests" })).toHaveAttribute(
    "aria-current",
    "page",
  );
});

test("the phone menu opens, traps focus, closes on Escape and returns focus", async () => {
  renderShell();
  const menu = screen.getByRole("button", { name: "Menu" });
  expect(menu).toHaveAttribute("aria-expanded", "false");
  menu.focus();
  fireEvent.click(menu);

  const sheet = screen.getByRole("dialog", { name: "Menu" });
  expect(menu).toHaveAttribute("aria-expanded", "true");
  const close = within(sheet).getByRole("button", { name: "Close" });
  expect(close).toHaveFocus();
  expect(
    within(sheet)
      .getAllByRole("link")
      .map((link) => link.getAttribute("href")),
  ).toEqual([
    "/",
    "/issues",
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
    <Shell current="dashboard">
      <h1>Dashboard</h1>
    </Shell>,
  );
  await vi.waitFor(() => {
    expect(fetched.unanswered).toHaveLength(2);
  });
  const side = screen.getByRole("complementary", { name: "Panoptes" });
  expect(within(side).queryByText(/Hub/)).not.toBeInTheDocument();
  expect(within(side).queryByText(/Interval/)).not.toBeInTheDocument();
  expect(within(side).queryByText(/Model/)).not.toBeInTheDocument();
});

test("the foot says when the hub cannot read its database", async () => {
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
    <Shell current="dashboard">
      <h1>Dashboard</h1>
    </Shell>,
  );
  const side = screen.getByRole("complementary", { name: "Panoptes" });
  expect(await within(side).findByText("0.1.0.dev0")).toBeInTheDocument();
  expect(within(side).getByText("Database unavailable")).toBeInTheDocument();
});
