import { fireEvent, screen, waitFor, within } from "@testing-library/preact";
import { expect, test } from "vitest";

import { deletedClassesIn, type Reply } from "../test-helpers";
import { openAt, summary, toast } from "./test-kit";

type Body = Record<string, unknown>;

function hours(overrides: Body = {}): Body {
  return {
    id: 1,
    scope: "stream",
    source_id: 1,
    stream_id: 11,
    name: "backup",
    host: "nas",
    weekdays: 127,
    start_minute: 90,
    minutes: 120,
    origin: "owner",
    ...overrides,
  };
}

function listing(rows: Body[], zone = "Europe/London"): Reply {
  return { body: { zone, quiet_hours: rows } };
}

function open(routes: Parameters<typeof openAt>[1]) {
  return openAt("/tuning/quiet-hours", routes);
}

// The tab once it has read the hours.
async function panel(): Promise<HTMLElement> {
  const found = await screen.findByRole("region", { name: "Quiet hours" });
  await waitFor(() => {
    expect(found).not.toHaveTextContent("Reading the quiet hours.");
  });
  return found;
}

function rows(quiet: HTMLElement): HTMLElement[] {
  return within(quiet).getAllByRole("row").slice(1);
}

test("lists each with its scope, days, times and where it came from", async () => {
  open({
    "GET /api/tuning": summary({ quiet_hours: 3 }),
    "GET /api/quiet-hours": listing([
      hours(),
      hours({
        id: 2,
        scope: "source",
        stream_id: null,
        name: "nas",
        weekdays: 0b1100000,
        start_minute: 23 * 60 + 30,
        minutes: 60,
        origin: "suggestion",
      }),
      hours({ id: 3, name: "sync", weekdays: 0b0000101, start_minute: 0 }),
    ]),
  });
  const quiet = await panel();
  expect(
    within(quiet)
      .getAllByRole("columnheader")
      .map((th) => th.textContent),
  ).toEqual(["For", "Days", "Times", "From", "Actions"]);
  expect(
    rows(quiet).map((row) =>
      [
        within(row).getByRole("rowheader").textContent,
        ...within(row)
          .getAllByRole("cell")
          .slice(0, 3)
          .map((td) => td.textContent),
      ].join(" | "),
    ),
  ).toEqual([
    "backup on nas | Every day | 01:30–03:30 | You",
    // Hours that run past midnight end on the next day's clock.
    "nas | Saturdays and Sundays | 23:30–00:30 | A suggestion you accepted",
    "sync on nas | Mondays and Wednesdays | 00:00–02:00 | You",
  ]);
  const tabs = screen.getByRole("navigation", { name: "Tuning" });
  expect(
    await within(tabs).findByRole("link", { name: /^Quiet hours\s*3$/ }),
  ).toHaveAttribute("aria-current", "page");
  expect(deletedClassesIn()).toEqual([]);
});

test("says the zone the times are in, and that crashes still alert", async () => {
  open({ "GET /api/quiet-hours": listing([hours()], "Europe/Athens") });
  const quiet = await panel();
  expect(quiet).toHaveTextContent(
    "Times are in the digest’s time zone, Europe/Athens. Alerts in these hours wait until they end; crashes, running out of memory, failing health checks and losing contact alert at once.",
  );
});

test("renders names as text", async () => {
  open({
    "GET /api/quiet-hours": listing([
      hours({ name: "<b>job</b>", host: "<i>box</i>" }),
    ]),
  });
  const quiet = await panel();
  expect(quiet).toHaveTextContent("<b>job</b> on <i>box</i>");
  expect(quiet.querySelector("b, i")).toBeNull();
});

test("says there are none yet", async () => {
  open({ "GET /api/quiet-hours": listing([]) });
  const quiet = await panel();
  expect(within(quiet).getByText("No quiet hours yet.")).toBeVisible();
  expect(quiet).toHaveTextContent(
    "Panoptes suggests them when a stream's problems keep to a regular time.",
  );
  expect(within(quiet).queryByRole("table")).toBeNull();
});

test("Remove deletes the row, says so and offers no Undo", async () => {
  const fetched = open({
    "GET /api/quiet-hours": listing([hours(), hours({ id: 2, name: "sync" })]),
    "DELETE /api/quiet-hours/1": { status: 204 },
  });
  const quiet = await panel();
  fireEvent.click(
    within(quiet).getByRole("button", {
      name: "Remove quiet hours for backup",
    }),
  );
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Quiet hours removed.");
  });
  expect(within(toast()).queryByRole("button")).toBeNull();
  expect(fetched.to("DELETE /api/quiet-hours/1")).toHaveLength(1);
  expect(rows(quiet)).toHaveLength(1);
  expect(rows(quiet)[0]).toHaveTextContent("sync on nas");
  expect(
    within(quiet).getByRole("button", { name: "Remove quiet hours for sync" }),
  ).toHaveFocus();
});

test("removing the last row shows the empty sentence", async () => {
  open({
    "GET /api/quiet-hours": listing([hours()]),
    "DELETE /api/quiet-hours/1": { status: 204 },
  });
  const quiet = await panel();
  fireEvent.click(
    within(quiet).getByRole("button", {
      name: "Remove quiet hours for backup",
    }),
  );
  const none = await within(quiet).findByText("No quiet hours yet.");
  expect(none.closest("p")).toHaveFocus();
});

test("a refusal shows the hub's sentence, keeps the row and reads the list again", async () => {
  const fetched = open({
    "GET /api/quiet-hours": listing([hours()]),
    "DELETE /api/quiet-hours/1": {
      status: 404,
      body: { detail: "No such quiet hours." },
    },
  });
  const quiet = await panel();
  fireEvent.click(
    within(quiet).getByRole("button", {
      name: "Remove quiet hours for backup",
    }),
  );
  expect(await within(quiet).findByRole("alert")).toHaveTextContent(
    "No such quiet hours.",
  );
  expect(within(quiet).getByText("backup on nas")).toBeVisible();
  await waitFor(() => {
    expect(fetched.to("GET /api/quiet-hours")).toHaveLength(2);
  });
});

test("a list that cannot be read says so and can be tried again", async () => {
  open({
    "GET /api/quiet-hours": [
      { status: 500, body: { detail: "The hub could not read the hours." } },
      listing([hours()]),
    ],
  });
  const quiet = await screen.findByRole("region", { name: "Quiet hours" });
  expect(await within(quiet).findByRole("alert")).toHaveTextContent(
    "The hub could not read the hours.",
  );
  fireEvent.click(within(quiet).getByRole("button", { name: "Try again" }));
  expect(await within(quiet).findByText("backup on nas")).toBeVisible();
});

test("a list read before a removal does not bring the row back", async () => {
  let release = () => {};
  const late = new Promise<void>((resolve) => {
    release = resolve;
  });
  const both = listing([hours(), hours({ id: 2, name: "sync" })]);
  const fetched = open({
    "GET /api/quiet-hours": [both, { ...both, after: late }],
    "DELETE /api/quiet-hours/1": { status: 204 },
  });
  const quiet = await panel();
  // The window comes back, and the list is read again while the owner acts.
  fireEvent.focus(window);
  await waitFor(() => {
    expect(fetched.to("GET /api/quiet-hours")).toHaveLength(2);
  });
  fireEvent.click(
    within(quiet).getByRole("button", {
      name: "Remove quiet hours for backup",
    }),
  );
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Quiet hours removed.");
  });
  release();
  await late;
  await new Promise((resolve) => setTimeout(resolve, 0));
  expect(rows(quiet)).toHaveLength(1);
  expect(rows(quiet)[0]).toHaveTextContent("sync");
});

test("a list that cannot be read again after a refusal says it may be out of date", async () => {
  open({
    "GET /api/quiet-hours": [
      listing([hours()]),
      { status: 500, body: { detail: "The hub could not read the hours." } },
      listing([hours({ id: 2, name: "sync" })]),
    ],
    "DELETE /api/quiet-hours/1": {
      status: 404,
      body: { detail: "No such quiet hours." },
    },
  });
  const quiet = await panel();
  fireEvent.click(
    within(quiet).getByRole("button", {
      name: "Remove quiet hours for backup",
    }),
  );
  expect(
    await within(quiet).findByText(
      "The quiet hours could not be read again, so this list may be out of date.",
    ),
  ).toBeVisible();
  expect(within(quiet).getByText("backup on nas")).toBeVisible();
  fireEvent.click(within(quiet).getByRole("button", { name: "Try again" }));
  expect(await within(quiet).findByText("sync on nas")).toBeVisible();
  expect(within(quiet).queryByText(/could not be read again/)).toBeNull();
});
