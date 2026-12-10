import { fireEvent, screen, within } from "@testing-library/preact";
import { expect, test } from "vitest";

import { dateOf } from "../format";
import { deletedClassesIn } from "../test-helpers";
import {
  readingWords,
  verdictWords,
  weeksWords,
  type Scorecard,
  type Service,
} from "./scorecard";
import { DAY, openAt, rowOf, scorecard } from "./test-kit";

const NOW = Date.UTC(2026, 11, 10, 12);
const WEEK = 7 * DAY;

function service(overrides: Partial<Service> = {}): Service {
  return {
    source: { id: 1, name: "build-1" },
    stream: { id: 7, name: "runner-1" },
    alerts: 3,
    needed: 0,
    quietened: 3,
    cleared: 0,
    fixed: 0,
    reading: "suggested_digest",
    pin: null,
    origin: null,
    ...overrides,
  };
}

function card(overrides: Partial<Scorecard> = {}): Scorecard {
  return {
    days: 30,
    kept_days: 90,
    alerts: 6,
    needed: 2,
    quietened: 3,
    cleared: 1,
    raised: 455,
    weeks: [
      { from_ms: NOW - 3 * WEEK, alerts: 1, quietened: 0 },
      { from_ms: NOW - 2 * WEEK, alerts: 0, quietened: 0 },
      { from_ms: NOW - WEEK, alerts: 5, quietened: 3 },
    ],
    services: [
      service(),
      service({
        source: { id: 2, name: "db-1" },
        stream: { id: 8, name: "postgres" },
        alerts: 2,
        needed: 1,
        quietened: 0,
        cleared: 1,
        reading: "right",
      }),
      service({
        source: { id: 3, name: "web-1" },
        stream: null,
        alerts: 1,
        needed: 1,
        quietened: 0,
        fixed: 1,
        reading: "fixed",
      }),
    ],
    ...overrides,
  };
}

function open(body: Scorecard = card()) {
  return openAt("/tuning/learning", {
    "GET /api/tuning/scorecard": { body },
  });
}

async function panel(): Promise<HTMLElement> {
  return screen.findByRole("region", { name: "How well it judged" });
}

test("shows the four figures, each with what it counts", async () => {
  const fetched = open();
  const figures = await within(await panel()).findByRole("list", {
    name: "Alerts in the period",
  });
  expect(
    within(figures)
      .getAllByRole("listitem")
      .map((item) => item.textContent),
  ).toEqual([
    "6alerts sent455 issues raised in the period",
    "2needed youresolved by you, or still open",
    "3you quietenedmuted, ignored or pinned down",
    "1cleared alonestopped with nothing from you",
  ]);
  expect(fetched.to("GET /api/tuning/scorecard")[0]?.path).toBe(
    "/api/tuning/scorecard?days=30",
  );
  expect(deletedClassesIn()).toEqual([]);
});

test("says how many alerts that needed you were asked about", async () => {
  open(card({ looked_into: 1 }));
  const figures = await within(await panel()).findByRole("list", {
    name: "Alerts in the period",
  });
  expect(within(figures).getAllByRole("listitem")[1]).toHaveTextContent(
    "2needed youresolved by you, or still open; 1 you asked the model about",
  );
});

test("says how many alerts were worth sending and where the rest came from", async () => {
  open();
  expect(
    await within(await panel()).findByText("3 of 6 alerts were worth sending."),
  ).toBeInTheDocument();
  expect(await panel()).toHaveTextContent(
    "3 of 6 alerts were worth sending. The other 3 were all from runner-1 on build-1.",
  );
});

test("words the verdict for every count", () => {
  const one = [service()];
  const two = [service(), service({ stream: { id: 9, name: "cache" } })];
  expect(verdictWords(card({ alerts: 5, quietened: 0, services: [] }))).toEqual(
    ["All 5 alerts were worth sending.", "You quietened none."],
  );
  expect(
    verdictWords(card({ alerts: 5, quietened: 2, services: two })),
  ).toEqual([
    "3 of 5 alerts were worth sending.",
    "The other 2 came from 2 services.",
  ]);
  expect(
    verdictWords(card({ alerts: 5, quietened: 1, services: one })),
  ).toEqual([
    "4 of 5 alerts were worth sending.",
    "The other was from runner-1 on build-1.",
  ]);
  expect(
    verdictWords(card({ alerts: 3, quietened: 3, services: one })),
  ).toEqual([
    "None of the 3 alerts was worth sending.",
    "They were all from runner-1 on build-1.",
  ]);
  expect(
    verdictWords(card({ alerts: 4, quietened: 4, services: two })),
  ).toEqual([
    "None of the 4 alerts was worth sending.",
    "They came from 2 services.",
  ]);
  expect(verdictWords(card({ alerts: 1, quietened: 0, services: [] }))).toEqual(
    ["The one alert was worth sending.", "You did not quieten it."],
  );
  expect(
    verdictWords(card({ alerts: 1, quietened: 1, services: one })),
  ).toEqual([
    "The one alert was not worth sending.",
    "It was from runner-1 on build-1.",
  ]);
  // Only the services with a quietened alert are where the rest came from.
  expect(
    verdictWords(
      card({
        alerts: 5,
        quietened: 2,
        services: [service({ quietened: 2 }), service({ quietened: 0 })],
      }),
    )[1],
  ).toBe("The other 2 were all from runner-1 on build-1.");
});

test("draws a dot for each alert, the quietened as rings, and says them in words only", async () => {
  open();
  const shown = await panel();
  await within(shown).findByText("3 of 6 alerts were worth sending.");
  const dots = shown.querySelector(".tu-verdict .tu-dots");
  expect(dots).toHaveAttribute("aria-hidden", "true");
  expect(dots?.querySelectorAll("i.dark")).toHaveLength(3);
  expect(dots?.querySelectorAll("i.miss")).toHaveLength(3);
});

test("draws no dots for more alerts than a line holds", async () => {
  open(card({ alerts: 21, needed: 18, quietened: 3 }));
  await within(await panel()).findByText("18 of 21 alerts were worth sending.");
  expect((await panel()).querySelector(".tu-verdict .tu-dots")).toBeNull();
});

test("lists each service with what became of its alerts and what Panoptes makes of it", async () => {
  open();
  const table = await within(await panel()).findByRole("table", {
    name: "Alerts by service",
  });
  expect(
    within(table)
      .getAllByRole("columnheader")
      .map((cell) => cell.textContent),
  ).toEqual([
    "Service",
    "Alerts",
    "Needed you",
    "Quietened",
    "Cleared alone",
    "What Panoptes makes of it",
  ]);
  const cells = (name: string) =>
    within(rowOf(within(table).getByRole("rowheader", { name })))
      .getAllByRole("cell")
      .map((cell) => cell.textContent);
  expect(cells("runner-1 on build-1")).toEqual([
    "3",
    "0",
    "3",
    "0",
    "Too loud: digest only is suggested",
  ]);
  expect(cells("postgres on db-1")).toEqual([
    "2",
    "1",
    "0",
    "1",
    "About right",
  ]);
  expect(cells("web-1")).toEqual([
    "1",
    "1",
    "0",
    "0",
    "Container and host problems, which learning leaves alone",
  ]);
  expect(
    within(table).getByRole("link", { name: "digest only is suggested" }),
  ).toHaveAttribute("href", "/tuning");
});

test("words every reading", () => {
  const words = (overrides: Partial<Service>) =>
    readingWords(service(overrides));
  expect(words({ reading: "right" })).toBe("About right");
  expect(words({ reading: "mixed" })).toBe("Too loud at times");
  expect(words({ reading: "loud" })).toBe("Too loud");
  expect(words({ reading: "suggested_digest" })).toBe(
    "Too loud: digest only is suggested",
  );
  expect(words({ reading: "suggested_alert" })).toBe(
    "Too quiet: alerting on all of it is suggested",
  );
  expect(words({ reading: "fixed" })).toBe(
    "Container and host problems, which learning leaves alone",
  );
  expect(words({ reading: "pinned", pin: "digest", origin: "owner" })).toBe(
    "In the digest only, pinned by you",
  );
  expect(
    words({ reading: "pinned", pin: "digest", origin: "suggestion" }),
  ).toBe("In the digest only, by a suggestion you accepted");
  expect(words({ reading: "pinned", pin: "alert", origin: "owner" })).toBe(
    "Always alerts, pinned by you",
  );
  expect(words({ reading: "pinned", pin: "ignore", origin: "owner" })).toBe(
    "Treated as noise, pinned by you",
  );
  expect(words({ reading: "pinned", pin: "digest", origin: "trial" })).toBe(
    "In the digest only, on trial by Panoptes",
  );
  // A reading from a later hub is not guessed at.
  expect(words({ reading: "on_trial" })).toBe("");
});

test("says how many of a service's alerts learning leaves alone", async () => {
  open(
    card({
      services: [
        service({ fixed: 1, reading: "loud" }),
        service({
          source: { id: 2, name: "db-1" },
          stream: { id: 8, name: "postgres" },
          alerts: 3,
          fixed: 2,
          reading: "right",
        }),
      ],
    }),
  );
  const table = await within(await panel()).findByRole("table", {
    name: "Alerts by service",
  });
  expect(
    rowOf(
      within(table).getByRole("rowheader", { name: "runner-1 on build-1" }),
    ),
  ).toHaveTextContent("Too loud1 of them was a container or host problem");
  expect(
    rowOf(within(table).getByRole("rowheader", { name: "postgres on db-1" })),
  ).toHaveTextContent("About right2 of them were container or host problems");
});

test("draws the alerts of each week and says them in words", async () => {
  open();
  const weeks = card().weeks;
  const chart = await within(await panel()).findByRole("img", {
    name: "Alerts in each of the last 3 weeks, oldest first: 1; none; 5, of which you quietened 3.",
  });
  const columns = [...chart.querySelectorAll<HTMLElement>(":scope > i")];
  expect(columns.map((column) => column.style.height)).toEqual([
    "20%",
    "0%",
    "100%",
  ]);
  expect(
    columns.map((column) => column.querySelector("b")?.style.height),
  ).toEqual(["0%", undefined, "60%"]);
  expect(columns[2]).toHaveAttribute(
    "data-tip",
    `The week from ${dateOf(weeks[2]?.from_ms ?? 0)}: 5 alerts, of which you quietened 3`,
  );
  expect(columns[1]).toHaveAttribute(
    "data-tip",
    `The week from ${dateOf(weeks[1]?.from_ms ?? 0)}: no alerts`,
  );
  expect(await panel()).toHaveTextContent(
    `${dateOf(weeks[0]?.from_ms ?? 0)}worth sendingyou quietenednow`,
  );
});

test("words the weeks for one week and for a single alert", () => {
  expect(weeksWords([{ from_ms: NOW - WEEK, alerts: 1, quietened: 1 }])).toBe(
    "Alerts in the last week: 1, which you quietened.",
  );
  expect(
    weeksWords([
      { from_ms: NOW - 2 * WEEK, alerts: 0, quietened: 0 },
      { from_ms: NOW - WEEK, alerts: 2, quietened: 2 },
    ]),
  ).toBe(
    "Alerts in each of the last 2 weeks, oldest first: none; 2, both of which you quietened.",
  );
});

test("a period with no alert says so, and still draws the weeks that had one", async () => {
  open(
    card({
      days: 7,
      alerts: 0,
      needed: 0,
      quietened: 0,
      cleared: 0,
      services: [],
      weeks: [
        { from_ms: NOW - 2 * WEEK, alerts: 2, quietened: 0 },
        { from_ms: NOW - WEEK, alerts: 0, quietened: 0 },
      ],
    }),
  );
  const shown = await panel();
  expect(
    await within(shown).findByText(
      "No alert was sent in the last 7 days, so there is nothing to score.",
    ),
  ).toBeInTheDocument();
  expect(within(shown).queryByRole("table")).toBeNull();
  expect(within(shown).queryByRole("list")).toBeNull();
  expect(within(shown).getByRole("img")).toBeInTheDocument();
});

test("a hub that has never alerted draws no weeks", async () => {
  open(card({ alerts: 0, quietened: 0, services: [], weeks: [] }));
  const shown = await panel();
  await within(shown).findByText(
    "No alert was sent in the last 30 days, so there is nothing to score.",
  );
  expect(within(shown).queryByRole("img")).toBeNull();
});

test("says when the period is longer than the history that is kept", async () => {
  open(card({ days: 90, kept_days: 14 }));
  expect(
    await within(await panel()).findByText(
      "A resolved issue's history is kept for 14 days, so older alerts may be missing.",
    ),
  ).toBeInTheDocument();
});

test("says nothing of what is kept when it covers the period", async () => {
  open(card({ days: 30, kept_days: 30 }));
  await within(await panel()).findByRole("table");
  expect(await panel()).not.toHaveTextContent("history is kept");
});

test("reads another period when one is chosen", async () => {
  const fetched = openAt("/tuning/learning", {
    "GET /api/tuning/scorecard?days=30": { body: card() },
    "GET /api/tuning/scorecard?days=7": {
      body: card({ days: 7, alerts: 1, needed: 1, quietened: 0, services: [] }),
    },
  });
  const shown = await panel();
  await within(shown).findByText("3 of 6 alerts were worth sending.");
  const period = within(shown).getByRole("group", { name: "Period" });
  expect(
    within(period).getByRole("button", { name: "30 days" }),
  ).toHaveAttribute("aria-pressed", "true");
  fireEvent.click(within(period).getByRole("button", { name: "7 days" }));
  expect(
    await within(shown).findByText("The one alert was worth sending."),
  ).toBeInTheDocument();
  expect(fetched.to("GET /api/tuning/scorecard").at(-1)?.path).toBe(
    "/api/tuning/scorecard?days=7",
  );
});

test("a read that fails says so and can be tried again", async () => {
  openAt("/tuning/learning", {
    "GET /api/tuning/scorecard": [
      { status: 500, body: { detail: "The hub could not answer." } },
      scorecard({ alerts: 1, needed: 1, raised: 1 }),
    ],
  });
  const shown = await panel();
  expect(await within(shown).findByRole("alert")).toHaveTextContent(
    "The hub could not answer.",
  );
  fireEvent.click(within(shown).getByRole("button", { name: "Try again" }));
  expect(
    await within(shown).findByText("The one alert was worth sending."),
  ).toBeInTheDocument();
});
