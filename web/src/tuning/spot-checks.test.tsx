import { fireEvent, screen, waitFor, within } from "@testing-library/preact";
import { expect, test } from "vitest";

import { deletedClassesIn, type Reply } from "../test-helpers";
import { type Check, tallyWords } from "./spot-checks";
import { DAY, openAt } from "./test-kit";

function check(overrides: Partial<Check> = {}): Check {
  return {
    id: 1,
    issue_id: 41,
    title: "cache volume nearly full at <n>%",
    source: "build-1",
    stream: "runner-1",
    answer: null,
    answered_ms: null,
    ...overrides,
  };
}

function week(checks: Check[], tally: [number, number] = [0, 0]): Reply {
  return {
    body: {
      week_start_ms: Date.now() - 2 * DAY,
      checks,
      checked: tally[0],
      missed: tally[1],
    },
  };
}

const THREE = [
  check(),
  check({ id: 2, issue_id: 42, title: "host said hello", stream: null }),
  check({
    id: 3,
    issue_id: 43,
    title: "<b>bold</b>",
    source: "web-1",
    stream: "app",
  }),
];

function open(routes: Parameters<typeof openAt>[1]) {
  return openAt("/tuning/learning", routes);
}

async function panel(): Promise<HTMLElement> {
  return screen.findByRole("region", { name: "Kept from you" });
}

test("lists the week's three with where each is from and its two answers", async () => {
  open({ "GET /api/tuning/spot-checks": week(THREE) });
  const shown = await panel();
  const rows = within(
    await within(shown).findByRole("list", { name: "Kept from you this week" }),
  ).getAllByRole("listitem");
  expect(rows).toHaveLength(3);
  expect(rows[0]).toHaveTextContent("cache volume nearly full at <n>%");
  expect(rows[0]).toHaveTextContent("runner-1 on build-1");
  expect(rows[1]).toHaveTextContent("build-1");
  expect(
    within(rows[0] as HTMLElement).getByRole("link", {
      name: "cache volume nearly full at <n>%",
    }),
  ).toHaveAttribute("href", "/issues/41");
  expect(
    within(rows[0] as HTMLElement)
      .getAllByRole("button")
      .map((button) => button.textContent),
  ).toEqual(["That was right", "Should have reached me"]);
  // A title is a log line, shown as text.
  expect(rows[2]?.querySelector("b")).toBeNull();
  expect(rows[2]).toHaveTextContent("<b>bold</b>");
  expect(shown).toHaveTextContent(
    "Each week Panoptes shows three things it judged noise and never told you of, so that a wrong silence is found. Saying one should have reached you pins it to the digest.",
  );
  expect(deletedClassesIn()).toEqual([]);
});

test("it comes after the scorecard and before the ledger", async () => {
  open({ "GET /api/tuning/spot-checks": week(THREE) });
  await panel();
  const found = screen
    .getAllByRole("region")
    .map((region) => region.getAttribute("aria-label") ?? "")
    .filter((name) => name !== "" && !name.endsWith("table"));
  expect(found.slice(0, 3)).toEqual([
    "How well it judged",
    "Kept from you",
    "What has been changed",
  ]);
});

test("That was right posts the answer and the row then says so", async () => {
  const fetched = open({
    "GET /api/tuning/spot-checks": [
      week(THREE),
      week(
        [check({ answer: "right", answered_ms: 5 }), ...THREE.slice(1)],
        [1, 0],
      ),
    ],
    "POST /api/tuning/spot-checks/1": { body: check({ answer: "right" }) },
  });
  fireEvent.click(
    await within(await panel()).findByRole("button", {
      name: "That was right: cache volume nearly full at <n>%",
    }),
  );
  await waitFor(() => {
    expect(fetched.to("POST /api/tuning/spot-checks/1")[0]?.body).toEqual({
      answer: "right",
    });
  });
  const shown = await panel();
  expect(
    await within(shown).findByText("You said this was right."),
  ).toBeInTheDocument();
  expect(
    within(shown).queryByRole("button", {
      name: "That was right: cache volume nearly full at <n>%",
    }),
  ).toBeNull();
  expect(shown).toHaveTextContent(
    "The one silence you have checked in the last 90 days was right.",
  );
});

test("Should have reached me posts the answer and says the issue is pinned", async () => {
  const fetched = open({
    "GET /api/tuning/spot-checks": [
      week(THREE),
      week(
        [
          THREE[0] as Check,
          check({
            id: 2,
            issue_id: 42,
            title: "host said hello",
            stream: null,
            answer: "missed",
          }),
          THREE[2] as Check,
        ],
        [4, 1],
      ),
    ],
    "POST /api/tuning/spot-checks/2": {
      body: check({ id: 2, answer: "missed" }),
    },
  });
  fireEvent.click(
    await within(await panel()).findByRole("button", {
      name: "Should have reached me: host said hello",
    }),
  );
  await waitFor(() => {
    expect(fetched.to("POST /api/tuning/spot-checks/2")[0]?.body).toEqual({
      answer: "missed",
    });
  });
  const shown = await panel();
  expect(
    await within(shown).findByText(
      "You said this should have reached you. It is pinned to the digest from now on.",
    ),
  ).toBeInTheDocument();
  expect(shown).toHaveTextContent(
    "Of the 4 silences you have checked in the last 90 days, 1 should have reached you.",
  );
});

test("words the tally", () => {
  expect(tallyWords(0, 0)).toBe("");
  expect(tallyWords(1, 1)).toBe(
    "The one silence you have checked in the last 90 days should have reached you.",
  );
  expect(tallyWords(12, 0)).toBe(
    "Of the 12 silences you have checked in the last 90 days, none should have reached you.",
  );
  expect(tallyWords(3, 3)).toBe(
    "Of the 3 silences you have checked in the last 90 days, all should have reached you.",
  );
});

test("a refused answer says why and reads the checks again", async () => {
  const fetched = open({
    "GET /api/tuning/spot-checks": week(THREE),
    "POST /api/tuning/spot-checks/1": {
      status: 409,
      body: { detail: "This check has already been answered." },
    },
  });
  fireEvent.click(
    await within(await panel()).findByRole("button", {
      name: "That was right: cache volume nearly full at <n>%",
    }),
  );
  expect(await within(await panel()).findByRole("alert")).toHaveTextContent(
    "This check has already been answered.",
  );
  await waitFor(() => {
    expect(fetched.to("GET /api/tuning/spot-checks").length).toBeGreaterThan(1);
  });
});

test("a week with nothing drawn says so", async () => {
  open({ "GET /api/tuning/spot-checks": week([]) });
  expect(
    await within(await panel()).findByText("Nothing to check this week."),
  ).toBeInTheDocument();
  expect(within(await panel()).queryByRole("list")).toBeNull();
});

test("a read that fails says so and can be tried again", async () => {
  open({
    "GET /api/tuning/spot-checks": [
      { status: 500, body: { detail: "The hub could not answer." } },
      week(THREE),
    ],
  });
  const shown = await panel();
  expect(await within(shown).findByRole("alert")).toHaveTextContent(
    "The hub could not answer.",
  );
  fireEvent.click(within(shown).getByRole("button", { name: "Try again" }));
  expect(
    await within(shown).findByRole("list", { name: "Kept from you this week" }),
  ).toBeInTheDocument();
});
