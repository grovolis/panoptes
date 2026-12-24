import { fireEvent, screen, waitFor, within } from "@testing-library/preact";
import { expect, test } from "vitest";

import type { Reply } from "../test-helpers";
import { openAt, summary, toast } from "./test-kit";

type Body = Record<string, unknown>;

function watch(overrides: Body = {}): Body {
  return {
    id: 1,
    scope: "issue",
    title: "Backup finished with skipped files",
    host: { id: 1, name: "db-1" },
    service: { id: 11, name: "backup" },
    topic: null,
    loud: "alert",
    cadence: "back",
    every_minutes: null,
    through_quiet: true,
    reason: "A skipped file means an incomplete copy.",
    origin: "owner",
    from_issue_id: 42,
    created_ms: 1,
    changed_ms: 1,
    ...overrides,
  };
}

function listing(rows: Body[]): Reply {
  return { body: { watches: rows } };
}

const TOPIC = watch({
  id: 2,
  scope: "topic",
  title: "Certificate expiry",
  host: null,
  service: null,
  topic: "Certificate expiry",
  cadence: "again",
  every_minutes: 1440,
  through_quiet: false,
  reason: null,
});

async function panel(): Promise<HTMLElement> {
  const found = await screen.findByRole("region", { name: "Watches" });
  await waitFor(() => {
    expect(found).not.toHaveTextContent("Reading the watches.");
  });
  return found;
}

function rows(found: HTMLElement): HTMLElement[] {
  return within(found)
    .getAllByRole("row")
    .slice(1)
    .filter((row) => within(row).queryByRole("rowheader") !== null);
}

test("the page is listed under How loud with its count, and lists each watch", async () => {
  openAt("/tuning/watches", {
    "GET /api/tuning": summary({ watches: 2 }),
    "GET /api/watches": listing([watch(), TOPIC]),
  });
  const found = await panel();
  const tabs = screen.getByRole("navigation", { name: "Tuning" });
  expect(
    within(tabs)
      .getAllByRole("link")
      .map((link) => link.textContent)
      .slice(1, 4),
  ).toEqual(["Learning", "Watches2", "Severity0"]);
  expect(
    rows(found).map((row) =>
      [
        within(row).getByRole("rowheader").textContent,
        ...within(row)
          .getAllByRole("cell")
          .slice(0, 3)
          .map((td) => td.textContent),
      ].join(" | "),
    ),
  ).toEqual([
    "“Backup finished with skipped files” on backup | Alert | Every time it comes back, quiet hours included | A skipped file means an incomplete copy.",
    "Anything about “Certificate expiry”, on any host | Alert | Again every day while it goes on | No reason given",
  ]);
});

test("a watch is changed under its row and removed with focus kept", async () => {
  const fetched = openAt("/tuning/watches", {
    "GET /api/watches": listing([watch(), TOPIC]),
    "PATCH /api/watches/1": {
      body: watch({ loud: "digest", cadence: "once", through_quiet: false }),
    },
    "DELETE /api/watches/1": { status: 204 },
  });
  const found = await panel();
  fireEvent.click(
    within(found).getByRole("button", {
      name: "Change the watch on Backup finished with skipped files",
    }),
  );
  const form = await within(found).findByRole("group", {
    name: /^Change the watch on/,
  });
  fireEvent.click(within(form).getByRole("button", { name: "Digest" }));
  fireEvent.click(within(form).getByRole("button", { name: "Save" }));
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Watch changed.");
  });
  expect(fetched.to("PATCH /api/watches/1")[0]?.body).toEqual({
    loud: "digest",
    cadence: "back",
    every_minutes: null,
    through_quiet: false,
    reason: "A skipped file means an incomplete copy.",
  });
  expect(rows(found)[0]).toHaveTextContent("Digest");
  fireEvent.click(
    within(found).getByRole("button", {
      name: "Remove the watch on Backup finished with skipped files",
    }),
  );
  await waitFor(() => {
    expect(toast()).toHaveTextContent("Watch removed.");
  });
  expect(rows(found)).toHaveLength(1);
  expect(
    within(found).getByRole("button", {
      name: "Remove the watch on Certificate expiry",
    }),
  ).toHaveFocus();
});

test("with none it says how to make one", async () => {
  openAt("/tuning/watches", { "GET /api/watches": listing([]) });
  const found = await panel();
  expect(found).toHaveTextContent(
    "No watches yet.On an issue Panoptes kept quiet, choose Watch this… to say how it should tell you from now on.",
  );
});

test("a watch whose every match alerted anyway says what it adds", async () => {
  openAt("/tuning/watches", {
    "GET /api/watches": listing([
      watch({ cadence: "once", matched: 3, alerted_anyway: 3 }),
      watch({ id: 2, matched: 2, alerted_anyway: 2 }),
      watch({ id: 3, matched: 2, alerted_anyway: 1 }),
    ]),
  });
  const found = await panel();
  const [once, back, some] = rows(found);
  expect(once).toHaveTextContent(
    "Panoptes alerted on everything this matched by itself, so it adds nothing.",
  );
  expect(back).toHaveTextContent("the watch only adds the repeats.");
  expect(some).not.toHaveTextContent("by itself");
});
