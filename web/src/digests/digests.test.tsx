import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/preact";
import { expect, test } from "vitest";

import { App } from "../app";
import { dateOf } from "../format";
import { keep } from "../kept";
import { deletedClassesIn, signedInRoutes, stubApi } from "../test-helpers";

const DAY = 86_400_000;
const END = new Date(2026, 10, 12, 8, 0).getTime();

type Body = Record<string, unknown>;

function digest(id: number, overrides: Body = {}): Body {
  return {
    id,
    period_start_ms: END - DAY,
    period_end_ms: END,
    created_ms: END + 10_000,
    kind: "summary",
    delivered: "sent",
    ...overrides,
  };
}

function open(routes: Parameters<typeof stubApi>[0]) {
  const fetched = stubApi(signedInRoutes(routes));
  window.history.replaceState(null, "", "/digests");
  render(<App />);
  return fetched;
}

test("digests list shows kinds as words", async () => {
  open({
    "GET /api/digests": {
      body: {
        digests: [
          digest(3, { kind: "all_clear", delivered: "none" }),
          digest(2, { kind: "list", period_end_ms: END - DAY }),
          digest(1, {
            period_end_ms: END - 2 * DAY,
            delivered: "failed",
          }),
        ],
      },
    },
  });
  await screen.findByRole("heading", { level: 1, name: "Digests" });
  expect(document.title).toBe("Digests · Panoptes");
  const table = await screen.findByRole("table");
  expect(table.closest(".panel")).not.toBeNull();
  expect(
    within(table)
      .getAllByRole("columnheader")
      .map((h) => h.textContent),
  ).toEqual(["Period ending", "Kind", "Delivered"]);
  const rows = within(table).getAllByRole("row").slice(1);
  expect(rows.map((row) => row.textContent)).toEqual([
    `${dateOf(END)}All clearNot sent`,
    `${dateOf(END - DAY)}ListSent`,
    `${dateOf(END - 2 * DAY)}SummaryFailed`,
  ]);
  expect(
    within(table).getByRole("link", { name: dateOf(END) }),
  ).toHaveAttribute("href", "/digests/3");
  expect(within(table).getByText("Failed")).toHaveClass("state", "s-needs");
  expect(within(table).getByText("Sent")).toHaveClass("state", "s-ok");
  expect(within(table).getByText("Not sent")).toHaveClass("state", "s-aside");
  expect(deletedClassesIn()).toEqual([]);
  expect(
    screen.getByRole("link", { name: "Today", current: "page" }),
  ).toBeInTheDocument();
});

test("the list leads back to Today", async () => {
  open({ "GET /api/digests": { body: { digests: [digest(1)] } } });
  await screen.findByRole("table");
  const main = screen.getByRole("main");
  expect(
    within(main).getByRole("link", { name: "Back to Today" }),
  ).toHaveAttribute("href", "/");
});

test("each word for how far a digest got is its own", async () => {
  open({
    "GET /api/digests": {
      body: {
        digests: [
          digest(4, { delivered: "pending" }),
          digest(3, { delivered: "logged" }),
          digest(2, { delivered: "none" }),
          digest(1, { delivered: "sent" }),
        ],
      },
    },
  });
  const table = await screen.findByRole("table");
  const words = within(table)
    .getAllByRole("row")
    .slice(1)
    .map((row) => row.querySelector(".state")?.textContent);
  expect(words).toEqual(["Waiting", "Logged (dry run)", "Not sent", "Sent"]);
});

test("Load older asks for the digests before the last and adds them", async () => {
  const first = Array.from({ length: 30 }, (_, i) =>
    digest(40 - i, { period_end_ms: END - i * DAY }),
  );
  const fetched = open({
    "GET /api/digests": { body: { digests: first } },
    "GET /api/digests?before_id=11": {
      body: { digests: [digest(10), digest(9)] },
    },
  });
  await screen.findByRole("table");
  expect(screen.getAllByRole("row")).toHaveLength(31);
  fireEvent.click(screen.getByRole("button", { name: "Load older" }));
  await waitFor(() => {
    expect(screen.getAllByRole("row")).toHaveLength(33);
  });
  expect(fetched.to("GET /api/digests")).toHaveLength(2);
  expect(screen.queryByRole("button", { name: "Load older" })).toBeNull();
});

test("a short first page has nothing older", async () => {
  open({ "GET /api/digests": { body: { digests: [digest(1)] } } });
  await screen.findByRole("table");
  expect(screen.queryByRole("button", { name: "Load older" })).toBeNull();
});

test("says when no digest has been made", async () => {
  open({ "GET /api/digests": { body: { digests: [] } } });
  const none = await screen.findByText("No digest has been made yet.");
  expect(none.closest(".panel")).not.toBeNull();
  expect(screen.queryByRole("table")).toBeNull();
  expect(deletedClassesIn()).toEqual([]);
});

test("says that the digests are being read until they are", async () => {
  open({ "GET /api/digests": { hang: true } });
  expect(await screen.findByText("Reading the digests.")).toHaveAttribute(
    "role",
    "status",
  );
  expect(
    screen.getByRole("heading", { level: 1, name: "Digests" }),
  ).toBeInTheDocument();
});

test("a failed Load older keeps the list and says why", async () => {
  const first = Array.from({ length: 30 }, (_, i) => digest(40 - i));
  open({
    "GET /api/digests": { body: { digests: first } },
    "GET /api/digests?before_id=11": {
      status: 500,
      body: { detail: "The database is busy." },
    },
  });
  await screen.findByRole("table");
  fireEvent.click(screen.getByRole("button", { name: "Load older" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The database is busy.",
  );
  expect(screen.getAllByRole("row")).toHaveLength(31);
  expect(
    screen.getByRole("button", { name: "Load older" }),
  ).toBeInTheDocument();
});

test("a list the hub refuses says so and can be read again", async () => {
  open({
    "GET /api/digests": [
      { status: 500, body: { detail: "The database is busy." } },
      { body: { digests: [digest(1)] } },
    ],
  });
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The database is busy.",
  );
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByRole("table")).toBeInTheDocument();
});

test("draws the digests this session last read while it reads again", async () => {
  keep("/api/digests", { digests: [digest(3)] });
  open({ "GET /api/digests": { hang: true } });
  const table = await screen.findByRole("table");
  expect(within(table).getAllByRole("row")).toHaveLength(2);
});
