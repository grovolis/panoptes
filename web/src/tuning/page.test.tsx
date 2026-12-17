import { fireEvent, screen, waitFor, within } from "@testing-library/preact";
import { expect, test } from "vitest";

import { deletedClassesIn } from "../test-helpers";
import { noiseSentence, type SourceNoise } from "./noise";
import { openAt, summary } from "./test-kit";

function noise(overrides: Partial<SourceNoise> = {}): SourceNoise {
  return {
    source_id: 1,
    name: "nas",
    kind: "docker_local",
    raised: 0,
    alerted: 0,
    muted: 0,
    ignored: 0,
    pinned_down: 0,
    resolved_untouched: 0,
    ...overrides,
  };
}

const FIGURES = {
  body: {
    days: 30,
    sources: [
      noise({
        raised: 30,
        alerted: 10,
        muted: 4,
        ignored: 2,
        pinned_down: 1,
        resolved_untouched: 9,
      }),
      noise({
        source_id: 2,
        name: "edge-1",
        raised: 11,
        alerted: 4,
        muted: 1,
        resolved_untouched: 3,
      }),
    ],
  },
};

const COUNTS = summary({
  suggestions: 5,
  facts: 5,
  rules: 7,
  severity: 3,
  quiet_hours: 1,
  routines: 4,
  watches: 2,
});

test("the heading's sentence gives the alerts of 30 days and what the owner did with them", async () => {
  const fetched = openAt("/tuning", {
    "GET /api/tuning": COUNTS,
    "GET /api/diagnostics/noise": FIGURES,
  });
  expect(
    await screen.findByRole("heading", { level: 1, name: "Tuning" }),
  ).toBeVisible();
  expect(
    await screen.findByText(
      "Everything that shapes what Panoptes tells you, in one place. In the last 30 days it raised 41 issues and alerted on 14. You muted 5, ignored 2 and pinned down 1, and 12 resolved without you.",
    ),
  ).toBeVisible();
  expect(fetched.to("GET /api/diagnostics/noise")[0]?.path).toBe(
    "/api/diagnostics/noise?days=30",
  );
  expect(document.title).toBe("Tuning · Panoptes");
  expect(deletedClassesIn()).toEqual([]);
});

test("the sentence says so when nothing was raised, or nothing was quietened", () => {
  expect(noiseSentence([], 30)).toBe("In the last 30 days it raised nothing.");
  expect(noiseSentence([noise()], 30)).toBe(
    "In the last 30 days it raised nothing.",
  );
  expect(noiseSentence([noise({ raised: 1, resolved_untouched: 1 })], 30)).toBe(
    "In the last 30 days it raised 1 issue and alerted on 0. You quietened none, and 1 resolved without you.",
  );
  expect(
    noiseSentence([noise({ raised: 3, alerted: 2, ignored: 2 })], 30),
  ).toBe(
    "In the last 30 days it raised 3 issues and alerted on 2. You ignored 2, and 0 resolved without you.",
  );
});

test("without the figures the heading still says what the page is", async () => {
  openAt("/tuning", {
    "GET /api/diagnostics/noise": {
      status: 500,
      body: { detail: "The hub could not read the figures." },
    },
  });
  const head = (
    await screen.findByRole("heading", { level: 1, name: "Tuning" })
  ).closest(".tuning-head") as HTMLElement;
  await screen.findByText("Nothing to decide.");
  expect(head).toHaveTextContent(
    /^TuningEverything that shapes what Panoptes tells you, in one place\.$/,
  );
  expect(screen.queryByText("The hub could not read the figures.")).toBeNull();
});

test("the tabs are nine, each at its own address with its count", async () => {
  openAt("/tuning/learning", { "GET /api/tuning": COUNTS });
  const tabs = await screen.findByRole("navigation", { name: "Tuning" });
  await within(tabs).findByRole("link", { name: /^Facts\s*5$/ });
  expect(
    within(tabs)
      .getAllByRole("link")
      .map((a) => [
        a.firstChild?.textContent,
        a.querySelector(".n")?.textContent,
        a.getAttribute("href"),
      ]),
  ).toEqual([
    ["Suggestions", "5", "/tuning"],
    ["Facts", "5", "/tuning/facts"],
    ["Watches", "2", "/tuning/watches"],
    ["Ignore rules", "7", "/tuning/rules"],
    ["Severity", "3", "/tuning/severity"],
    ["Quiet hours", "1", "/tuning/quiet-hours"],
    ["Routines", "4", "/tuning/routines"],
    ["Dependencies", undefined, "/tuning/dependencies"],
    // Learning explains and counts nothing.
    ["Learning", undefined, "/tuning/learning"],
  ]);
  // No count is set on the amber: a suggestion is an offer, not a need.
  expect(tabs.querySelector(".n.hot")).toBeNull();
});

test("a tab opens in place, and the page's own reads are not made again for it", async () => {
  const fetched = openAt("/tuning", {
    "GET /api/tuning": COUNTS,
    "GET /api/facts": { body: { facts: [] } },
  });
  const tabs = await screen.findByRole("navigation", { name: "Tuning" });
  fireEvent.click(await within(tabs).findByRole("link", { name: /^Facts/ }));
  expect(await screen.findByRole("region", { name: "Facts" })).toBeVisible();
  expect(window.location.pathname).toBe("/tuning/facts");
  expect(within(tabs).getByRole("link", { current: "page" })).toHaveTextContent(
    "Facts",
  );
  expect(screen.queryByRole("region", { name: "Suggestions" })).toBeNull();
  expect(fetched.to("GET /api/tuning")).toHaveLength(1);
  expect(fetched.to("GET /api/diagnostics/noise")).toHaveLength(1);
});

test("on another tab the shell is told the open suggestions the page counted", async () => {
  openAt("/tuning/facts", {
    "GET /api/tuning": COUNTS,
    "GET /api/facts": { body: { facts: [] } },
  });
  const nav = await screen.findByRole("navigation", { name: "Pages" });
  expect(
    await within(nav).findByRole("link", { name: "Tuning 5 suggestions" }),
  ).toBeInTheDocument();
  expect(
    within(screen.getByRole("navigation", { name: "Tuning" })).getByRole(
      "link",
      { name: /^Suggestions\s*5$/ },
    ),
  ).toBeVisible();
});

test("the counts are read again when the window comes back", async () => {
  const fetched = openAt("/tuning", {
    "GET /api/tuning": [summary({ facts: 1 }), summary({ facts: 2 })],
  });
  const tabs = await screen.findByRole("navigation", { name: "Tuning" });
  await within(tabs).findByRole("link", { name: /^Facts\s*1$/ });
  fireEvent.focus(window);
  expect(
    await within(tabs).findByRole("link", { name: /^Facts\s*2$/ }),
  ).toBeVisible();
  expect(fetched.to("GET /api/tuning")).toHaveLength(2);
});

test("counts that cannot be read leave the tabs without them", async () => {
  openAt("/tuning", {
    "GET /api/tuning": { status: 500, body: { detail: "No counts." } },
    "GET /api/suggestions": { hang: true },
  });
  const tabs = await screen.findByRole("navigation", { name: "Tuning" });
  await waitFor(() => {
    expect(within(tabs).getAllByRole("link")).toHaveLength(9);
  });
  await Promise.resolve();
  expect(tabs.querySelector(".n")).toBeNull();
  expect(screen.queryByText("No counts.")).toBeNull();
});
