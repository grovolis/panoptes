import { fireEvent, screen, waitFor, within } from "@testing-library/preact";
import { expect, test } from "vitest";

import {
  deletedClassesIn,
  pinClock,
  press,
  selectsOutOfSystem,
  type Reply,
} from "../test-helpers";
import { openAt, summary, toast } from "./test-kit";

type Body = Record<string, unknown>;

const MIN = 60_000;
// Thursday 3 December 2026 at 22:47, on the browser's own clock.
const NOW = new Date(2026, 11, 3, 22, 47).getTime();
// A day of the table's week: up to the 3rd in December, from the 27th in
// November.
const at = (day: number, hour: number, minute = 0) =>
  new Date(2026, day <= 3 ? 11 : 10, day, hour, minute).getTime();
const WEEK = [27, 28, 29, 30, 1, 2, 3];

function ran(slot: number, minutes: number, state = "ok"): Body {
  return { slot_ms: slot, start_ms: slot, end_ms: slot + minutes * MIN, state };
}

function missed(slot: number): Body {
  return { slot_ms: slot, start_ms: null, end_ms: null, state: "missed" };
}

function routine(overrides: Body = {}): Body {
  return {
    id: 1,
    name: "Backup",
    stream: { id: 2, name: "backup" },
    schedule: {
      period_minutes: 1440,
      weekdays: 127,
      phase_minute: 19 * 60 + 10,
      tolerance_minutes: 10,
    },
    usual_minutes: 40,
    long_minutes: 55,
    on_miss: "digest",
    runs: WEEK.map((day) => ran(at(day, 19, 10), 40)),
    last_run: ran(at(3, 19, 10), 40),
    issue: null,
    ...overrides,
  };
}

function body(hosts: Body[]): Reply {
  return {
    body: { from_ms: at(27, 0), now_ms: NOW, hosts },
  };
}

const TWO_HOSTS = [
  {
    id: 1,
    name: "db-1",
    routines: [
      routine(),
      routine({
        id: 2,
        name: "Vacuum",
        stream: { id: 3, name: "postgres" },
        schedule: {
          period_minutes: 1440,
          weekdays: 127,
          phase_minute: 3 * 60 + 30,
          tolerance_minutes: 5,
        },
        usual_minutes: 1,
        on_miss: "alert",
        runs: [
          ...WEEK.slice(0, 5).map((day) => ran(at(day, 3, 30), 1)),
          ran(at(2, 3, 30), 9, "late"),
          missed(at(3, 3, 30)),
        ],
        last_run: ran(at(2, 3, 30), 9, "late"),
        issue: { id: 77, needs_you: true },
      }),
    ],
    offered: [],
  },
  {
    id: 2,
    name: "files-1",
    routines: [],
    offered: [
      {
        suggestion_id: 9,
        name: "Sync",
        stream: { id: 4, name: "sync" },
        schedule: {
          period_minutes: 360,
          weekdays: 127,
          phase_minute: 10,
          tolerance_minutes: 5,
        },
      },
    ],
  },
];

function open(routes: Parameters<typeof openAt>[1]) {
  pinClock(NOW);
  return openAt("/tuning/routines", routes);
}

async function panel(): Promise<HTMLElement> {
  const found = await screen.findByRole("region", { name: "Routines" });
  await waitFor(() => {
    expect(found).not.toHaveTextContent("Reading the routines.");
  });
  return found;
}

function dots(row: HTMLElement): string[] {
  return Array.from(row.querySelectorAll(".tu-dots i")).map(
    (dot) => dot.className,
  );
}

test("every host's routines are one table, with the week's runs as dots", async () => {
  const fetched = open({
    "GET /api/tuning": summary({ routines: 2 }),
    "GET /api/tuning/routines": body(TWO_HOSTS),
  });
  const shown = await panel();
  // The week the dots cover starts at the page's own midnight six days back.
  expect(fetched.to("GET /api/tuning/routines")[0]?.path).toBe(
    `/api/tuning/routines?from_ms=${String(at(27, 0))}`,
  );
  expect(
    within(shown)
      .getAllByRole("columnheader")
      .map((th) => th.textContent),
  ).toEqual([
    "Routine",
    "Schedule",
    "Usually takes",
    "Last 7 days",
    "Latest",
    "If a run is missed",
  ]);
  const [backup, vacuum] = within(shown).getAllByRole("row").slice(1) as [
    HTMLElement,
    HTMLElement,
  ];
  expect(within(backup).getByRole("rowheader")).toHaveTextContent("Backup");
  expect(
    within(backup).getByRole("link", { name: "backup on db-1" }),
  ).toHaveAttribute("href", "/hosts/1");
  expect(backup).toHaveTextContent("Every evening at about 19:10");
  expect(backup).toHaveTextContent("40 minutes");
  expect(dots(backup)).toEqual(["", "", "", "", "", "", ""]);
  expect(
    within(backup).getByRole("img", {
      name: "Ran on 7 of the last 7 days",
    }),
  ).toBeVisible();
  expect(backup).toHaveTextContent("Ran 7 of the last 7 nights");
  expect(
    within(backup).getByRole("combobox", {
      name: "If a run of Backup is missed",
    }),
  ).toHaveValue("digest");

  // A late run is amber, and so is the ring of the run that did not come,
  // since it needs the owner; what needs the owner says so and opens its
  // issue.
  expect(vacuum).toHaveTextContent("1 minute");
  expect(dots(vacuum)).toEqual(["", "", "", "", "", "hot", "owed"]);
  expect(
    within(vacuum).getByRole("img", {
      name: "Ran on 6 of the last 7 days, missed Thursday",
    }),
  ).toBeVisible();
  const latest = within(vacuum).getByRole("link", {
    name: "Missed today; ran 6 of the last 7 nights",
  });
  expect(latest).toHaveAttribute("href", "/issues/77");
  expect(latest.querySelector(".state")).toHaveClass("s-needs");
  expect(
    within(vacuum).getByRole("combobox", {
      name: "If a run of Vacuum is missed",
    }),
  ).toHaveValue("alert");
  const tabs = screen.getByRole("navigation", { name: "Tuning" });
  expect(
    await within(tabs).findByRole("link", { name: /^Routines\s*2$/ }),
  ).toHaveAttribute("aria-current", "page");
  expect(deletedClassesIn()).toEqual([]);
  expect(selectsOutOfSystem()).toEqual([]);
});

test("a run that did not come and can wait is a ring in ink", async () => {
  const [db] = TWO_HOSTS;
  const waiting = db?.routines.map((r) =>
    r.id === 2 ? { ...r, issue: { id: 77, needs_you: false } } : r,
  );
  open({
    "GET /api/tuning/routines": body([{ ...db, routines: waiting }]),
  });
  const shown = await panel();
  const vacuum = within(shown).getAllByRole("row")[2] as HTMLElement;
  expect(dots(vacuum)).toEqual(["", "", "", "", "", "hot", "miss"]);
  expect(
    within(vacuum).getByRole("img", {
      name: "Ran on 6 of the last 7 days, missed Thursday",
    }),
  ).toBeVisible();
  expect(vacuum.querySelector(".s-needs")).toBeNull();
});

test("those offered and not yet accepted are listed, each to decide under Suggestions", async () => {
  open({ "GET /api/tuning/routines": body(TWO_HOSTS) });
  const shown = await panel();
  expect(
    within(shown).getByRole("heading", {
      level: 2,
      name: "Offered, not yet accepted",
    }),
  ).toBeVisible();
  const [offer] = within(shown).getAllByRole("listitem") as [HTMLElement];
  expect(offer).toHaveTextContent("Sync");
  expect(offer).toHaveTextContent("Every 6 hours");
  expect(
    within(offer).getByRole("link", { name: "sync on files-1" }),
  ).toHaveAttribute("href", "/hosts/2");
  expect(
    within(offer).getByRole("link", { name: "Decide it under Suggestions" }),
  ).toHaveAttribute("href", "/tuning");
});

test("what a missed run does is changed in its row", async () => {
  const fetched = open({
    "GET /api/tuning/routines": body(TWO_HOSTS),
    "PATCH /api/routines/1": { status: 204 },
  });
  await panel();
  const select = screen.getByRole("combobox", {
    name: "If a run of Backup is missed",
  });
  expect(
    within(select)
      .getAllByRole("option")
      .map((o) => o.textContent),
  ).toEqual(["Tell me in the digest", "Tell me at once"]);
  fireEvent.change(select, { target: { value: "alert" } });
  await waitFor(() => {
    expect(toast()).toHaveTextContent(
      "A missed run of Backup is told at once.",
    );
  });
  expect(fetched.to("PATCH /api/routines/1")[0]?.body).toEqual({
    on_miss: "alert",
  });
  expect(select).toHaveValue("alert");
});

test("a refused change shows the hub's sentence and reads the routines again", async () => {
  const fetched = open({
    "GET /api/tuning/routines": [body(TWO_HOSTS), body([])],
    "PATCH /api/routines/1": {
      status: 404,
      body: { detail: "No such routine." },
    },
  });
  await panel();
  fireEvent.change(
    screen.getByRole("combobox", { name: "If a run of Backup is missed" }),
    { target: { value: "alert" } },
  );
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "No such routine.",
  );
  await waitFor(() => {
    expect(fetched.to("GET /api/tuning/routines")).toHaveLength(2);
  });
  expect(await screen.findByText("No routines yet.")).toBeVisible();
});

test("with none it says how one comes to be offered", async () => {
  open({ "GET /api/tuning/routines": body([]) });
  const shown = await panel();
  expect(within(shown).getByText("No routines yet.")).toBeVisible();
  expect(shown).toHaveTextContent(
    "A job that logs on a schedule is offered under Suggestions once it has run for two weeks.",
  );
  expect(within(shown).queryByRole("table")).toBeNull();
});

test("routines that cannot be read say so and can be tried again", async () => {
  open({
    "GET /api/tuning/routines": [
      { status: 500, body: { detail: "The hub could not read routines." } },
      body(TWO_HOSTS),
    ],
  });
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The hub could not read routines.",
  );
  press("Try again");
  expect(
    await screen.findByRole("link", { name: "backup on db-1" }),
  ).toBeVisible();
});
