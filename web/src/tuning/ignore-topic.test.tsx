import { fireEvent, screen, waitFor, within } from "@testing-library/preact";
import { expect, test } from "vitest";

import { openAt } from "./test-kit";

type Body = Record<string, unknown>;

const PATTERNS = [
  {
    issue_id: 21,
    title: "radio: retry <n> of <n>",
    stream: "radio",
    per_day: 120,
    days: 12,
  },
  {
    issue_id: 22,
    title: "radio: slow answer from <ip>",
    stream: "radio",
    per_day: 35,
    days: 9,
  },
  {
    issue_id: 23,
    title: "radio: scan took <n> s",
    stream: "radio",
    per_day: 0.4,
    days: 3,
  },
  {
    issue_id: 24,
    title: "<b>radio</b>: queue full",
    stream: "radio",
    per_day: 6,
    days: 4,
  },
];

function noise(overrides: Body = {}): Body {
  return {
    undoable: false,
    id: 7,
    kind: "ignore_topic",
    status: "open",
    title: "Ignore “Radio retries” on lab",
    why: "The model judged these 4 patterns harmless each of the 9 times it looked at them.",
    proposal: { source_id: 1, topic: "Radio retries" },
    evidence: {
      patterns: PATTERNS,
      seen: [0, 0, 1, 2, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4],
      per_day: 161,
      looked: 9,
      reason: "Routine retries that recover by themselves.",
    },
    created_ms: Date.now() - 3_600_000,
    decided_ms: null,
    revision: 0,
    source: { id: 1, name: "lab" },
    stream: null,
    ...overrides,
  };
}

function listed(): { body: Body } {
  return { body: { open: [noise()], open_total: 1, recent: [], notes: [] } };
}

async function card(): Promise<HTMLElement> {
  const heading = await screen.findByRole("heading", {
    name: "Ignore “Radio retries” on lab",
  });
  return heading.closest("li") as HTMLElement;
}

test("a topic's noise shows the model's reason, what is given up and a few of its patterns", async () => {
  openAt("/tuning", { "GET /api/suggestions": listed() });
  const found = await card();
  expect(
    [...found.querySelectorAll(".tu-chips .chip")]
      .slice(0, 2)
      .map((c) => c.textContent),
  ).toEqual(["From noise set aside", "lab"]);
  expect(found).toHaveTextContent(
    "The model’s reason: “Routine retries that recover by themselves.”",
  );
  expect(found).toHaveTextContent("What you give up.");
  expect(found).toHaveTextContent("radio: retry n of n");
  expect(found).toHaveTextContent("120 a day");
  expect(found).toHaveTextContent("under 1 a day");
  // Three beside the card, the rest counted.
  expect(found).not.toHaveTextContent("queue full");
  expect(found).toHaveTextContent("and 1 more pattern.");
  expect(found).toHaveTextContent("Seen on 12 of the last 14 days");
  expect(found).toHaveTextContent("about 161");
  expect(found).toHaveTextContent("9 times");
});

test("ignoring all accepts the whole card", async () => {
  const fetched = openAt("/tuning", {
    "GET /api/suggestions": listed(),
    "POST /api/suggestions/7/accept": {
      body: noise({ status: "accepted", revision: 1 }),
    },
  });
  const found = await card();
  fireEvent.click(
    within(found).getByRole("button", {
      name: "Ignore all of Ignore “Radio retries” on lab",
    }),
  );
  await waitFor(() => {
    expect(fetched.to("POST /api/suggestions/7/accept")).toHaveLength(1);
  });
  expect(fetched.to("POST /api/suggestions/7/accept")[0]?.body).toEqual({
    revision: 0,
  });
});

test("choosing lists every pattern, as text, and accepts only those left ticked", async () => {
  const fetched = openAt("/tuning", {
    "GET /api/suggestions": listed(),
    "POST /api/suggestions/7/accept": {
      body: noise({ status: "accepted", revision: 1 }),
    },
  });
  const found = await card();
  fireEvent.click(
    within(found).getByRole("button", {
      name: "Choose among the patterns of Ignore “Radio retries” on lab",
    }),
  );
  const pick = within(found).getByRole("group", {
    name: "The 4 patterns. Untick any you want kept.",
  });
  const boxes = within(pick).getAllByRole("checkbox");
  expect(boxes).toHaveLength(4);
  // A pattern with markup in it is its text.
  expect(pick.querySelector("b")).toBeNull();
  expect(pick).toHaveTextContent("<b>radio</b>: queue full");
  fireEvent.click(boxes[1] as HTMLElement);
  fireEvent.click(
    within(found).getByRole("button", { name: "Ignore 3 chosen" }),
  );
  await waitFor(() => {
    expect(fetched.to("POST /api/suggestions/7/accept")).toHaveLength(1);
  });
  expect(fetched.to("POST /api/suggestions/7/accept")[0]?.body).toEqual({
    revision: 0,
    issue_ids: [21, 23, 24],
  });
});

test("with nothing ticked, nothing can be ignored, and Cancel goes back to the card", async () => {
  const fetched = openAt("/tuning", { "GET /api/suggestions": listed() });
  const found = await card();
  fireEvent.click(
    within(found).getByRole("button", {
      name: "Choose among the patterns of Ignore “Radio retries” on lab",
    }),
  );
  for (const box of within(found).getAllByRole("checkbox")) {
    fireEvent.click(box);
  }
  const none = within(found).getByRole("button", { name: "Ignore 0 chosen" });
  expect(none).toHaveAttribute("aria-disabled", "true");
  fireEvent.click(none);
  fireEvent.click(within(found).getByRole("button", { name: "Cancel" }));
  expect(within(found).queryByRole("checkbox")).toBeNull();
  expect(fetched.to("POST /api/suggestions/7/accept")).toHaveLength(0);
});
