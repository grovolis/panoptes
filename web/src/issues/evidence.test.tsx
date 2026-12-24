import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/preact";
import { expect, test, vi } from "vitest";

import { held, stubApi } from "../test-helpers";
import {
  around,
  type Covered,
  coveredWords,
  type Evidence,
  MORE_QUESTION,
  MoreToIt,
  type OneEvidence,
  PinQuestion,
  quieter,
  savedWords,
  Weigh,
} from "./evidence";
import { wouldWords } from "../watch";

const AT = new Date(2026, 11, 12, 9).getTime();
const NONE: Evidence = {
  issue_id: 42,
  matters: false,
  always_raised: false,
  outages: null,
  beside: null,
  alerts: null,
  alerts_30d: 0,
  worse: null,
  fix_noted: false,
  will_fix: false,
  days_seen: 0,
  returns: 0,
};
const ONE: OneEvidence = {
  ...NONE,
  kept_days: null,
  windows: [],
  questions_left: 0,
  questions: 12,
};
const COVERED: Covered = {
  issues: 0,
  open: 0,
  services: [],
  alerts: 0,
  worth: [],
  worth_total: 0,
  cut_short: false,
};
const EVIDENCE = "GET /api/issues/42/evidence";
const ASK = "POST /api/issues/42/conversation";

function part(): HTMLElement {
  return screen.getByRole("region", { name: "Is there more to it?" });
}

async function lines(): Promise<(string | null)[]> {
  return (await within(part()).findAllByRole("listitem")).map(
    (item) => item.textContent,
  );
}

function one(found: Partial<OneEvidence>) {
  stubApi({ [EVIDENCE]: { body: { ...ONE, ...found } } });
  render(<MoreToIt issues={[42]} />);
}

const YEAR = new Date().getFullYear() === 2026 ? "" : " 2026";

test.each<[Partial<OneEvidence>, string]>([
  [
    { always_raised: true },
    "!It is one of the problems Panoptes always alerts on.",
  ],
  [
    { outages: { times: 1, latest_ms: AT, host: "db-1" } },
    `!It began within 5 minutes of db-1 going out of reach, on 12 Dec${YEAR}.`,
  ],
  [
    { outages: { times: 2, latest_ms: AT, host: "db-1" } },
    `!It began within 5 minutes of a host going out of reach twice, last on 12 Dec${YEAR} with db-1.`,
  ],
  [
    {
      beside: {
        times: 1,
        latest_ms: AT,
        issue_id: 7,
        name: "Disk full",
        together: true,
      },
    },
    `!It began together with Disk full, which alerted, on 12 Dec${YEAR}.`,
  ],
  [
    {
      beside: {
        times: 3,
        latest_ms: AT,
        issue_id: 7,
        name: "Disk full",
        together: true,
      },
    },
    `!It began within an hour of something that alerted 3 times, last on 12 Dec${YEAR} with Disk full.`,
  ],
  [
    {
      beside: {
        times: 1,
        latest_ms: AT,
        issue_id: 7,
        name: "Disk full",
        together: false,
      },
    },
    `!It began within an hour of Disk full, which alerted, on 12 Dec${YEAR}.`,
  ],
  [
    { alerts: { times: 1, latest_ms: AT } },
    `!It alerted once, on 12 Dec${YEAR}.`,
  ],
  [
    { worse: { times: 2, latest_ms: AT } },
    `!It got worse twice, last on 12 Dec${YEAR}.`,
  ],
  [{ fix_noted: true }, "!You wrote down what fixed it before."],
  [{ will_fix: true }, "!You said you would fix it."],
  [{ days_seen: 9 }, "·Seen on 9 of the last 14 days."],
  [{ returns: 1 }, "·It came back once."],
])("%o is said as %s", async (found, words) => {
  one(found);
  expect(await lines()).toEqual([words]);
});

test("the issue it began with is a link, and four signs are the most", async () => {
  one({
    always_raised: true,
    outages: { times: 1, latest_ms: AT, host: "db-1" },
    beside: {
      times: 1,
      latest_ms: AT,
      issue_id: 7,
      name: "<b>Disk</b>",
      together: true,
    },
    alerts: { times: 1, latest_ms: AT },
    worse: { times: 1, latest_ms: AT },
    days_seen: 2,
  });
  expect(await lines()).toHaveLength(5);
  expect(screen.getByRole("link", { name: "<b>Disk</b>" })).toHaveAttribute(
    "href",
    "/issues/7",
  );
  expect(part()).not.toHaveTextContent("got worse");
});

test("nothing found says what was looked for, and never that it is safe", async () => {
  one({ days_seen: 3, kept_days: 90 });
  expect(
    await within(part()).findByText(
      "Panoptes found no sign of more to it: it has not alerted or got worse, and nothing that alerted began with it.",
    ),
  ).toBeInTheDocument();
  expect(part()).toHaveTextContent("older than the 90 days of history");
  expect(part()).not.toHaveTextContent(/safe|harmless/i);
  expect(
    screen.queryByRole("button", { name: /^Ask the model/ }),
  ).not.toBeInTheDocument();
});

test("the lines kept as it began are there to open", async () => {
  const lines = [{ at_ms: AT, text: "ERROR pool <i>full</i>" }];
  one({
    windows: [
      { onset_ms: AT, trigger: 0, lines },
      { onset_ms: AT - 1, trigger: 0, lines },
    ],
  });
  const summary = await within(part()).findByText(
    "Lines around it, the last 2 times it began",
  );
  expect(summary.closest("details")).not.toHaveAttribute("open");
  expect(within(part()).getAllByText(/ERROR pool <i>full<\/i>/)).toHaveLength(
    2,
  );
});

test("a read that fails is one sentence", async () => {
  stubApi({ [EVIDENCE]: { status: 500, body: { detail: "It broke." } } });
  render(<MoreToIt issues={[42]} />);
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "What Panoptes knows of it could not be read. It broke.",
  );
});

function answered(logs: string) {
  return {
    thread: {
      turns: [
        { id: 1, role: "owner", text: MORE_QUESTION, at_ms: AT },
        {
          id: 2,
          role: "model",
          text: "The pool is full.\n\nLook at db-1.",
          at_ms: AT,
        },
      ],
    },
    earlier: [],
    limits: { questions: 12, question_chars: 1, calls_per_hour: 1 },
    logs,
  };
}

test("the button asks the issue's own conversation once, with the lines, and shows the answer", async () => {
  const reply = held({ body: answered("sent") });
  const fetched = stubApi({
    [EVIDENCE]: { body: { ...ONE, questions_left: 11 } },
    [ASK]: reply.reply,
  });
  const onAsked = vi.fn();
  render(<MoreToIt issues={[42]} onAsked={onAsked} />);
  const button = await screen.findByRole("button", {
    name: "Ask the model if there’s more to it",
  });
  expect(part()).toHaveTextContent(
    "Sends the lines around it too. Uses 1 of the 11 questions left in its conversation.",
  );
  button.focus();
  fireEvent.click(button);
  fireEvent.click(button);
  expect(button).toHaveTextContent("Asking the model…");
  reply.release();
  const said = await screen.findByRole("group", {
    name: "What the model says",
  });
  await waitFor(() => {
    expect(said).toHaveFocus();
  });
  expect(said).toHaveTextContent("The pool is full.");
  expect(said).toHaveTextContent("Look at db-1.");
  expect(said).toHaveTextContent("It read the lines around it.");
  expect(fetched.to(ASK).map((call) => call.body)).toEqual([
    { text: MORE_QUESTION, with_logs: true },
  ]);
  expect(onAsked).toHaveBeenCalledOnce();
});

test("an answer without lines says so, and a refusal leaves the button", async () => {
  stubApi({
    [EVIDENCE]: { body: { ...ONE, questions_left: 1 } },
    [ASK]: [
      { status: 422, body: { detail: "The hour's questions are used." } },
      { body: answered("none") },
    ],
  });
  render(<MoreToIt issues={[42]} />);
  const name = "Ask the model if there’s more to it";
  fireEvent.click(await screen.findByRole("button", { name }));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The hour's questions are used.",
  );
  fireEvent.click(screen.getByRole("button", { name }));
  expect(
    await screen.findByText(/No lines around it could be had/),
  ).toBeInTheDocument();
});

test("several issues name those with something to them, and count the rest", async () => {
  const fetched = stubApi({
    "POST /api/evidence": {
      body: {
        ...COVERED,
        issues: 9,
        alerts: 2,
        worth: [
          {
            issue: { id: 7, name: "Disk full", on: "app on nas" },
            evidence: { ...NONE, alerts: { times: 2, latest_ms: AT } },
          },
        ],
        worth_total: 3,
      },
    },
  });
  render(<MoreToIt issues={[7, 8, 9]} />);
  expect(await lines()).toEqual([
    `!Disk full on app on nas. It alerted twice, last on 12 Dec${YEAR}. `,
  ]);
  expect(part()).toHaveTextContent("2 more have something like this.");
  expect(part()).not.toHaveTextContent("saved you");
  expect(fetched.to("POST /api/evidence")[0]?.body).toEqual({
    what: "issues",
    issue_ids: [7, 8, 9],
  });
});

test("a pattern says what it covers, how it was looked for and what it would have saved", async () => {
  stubApi({
    "POST /api/evidence": {
      body: {
        ...COVERED,
        issues: 2,
        open: 1,
        services: ["app on nas"],
        alerts: 1,
        cut_short: true,
      },
    },
  });
  render(<Weigh of={{ what: "rule", value: "x" }} />);
  await within(part()).findByText(/^It covers/);
  expect([...part().querySelectorAll("p")].map((p) => p.textContent)).toEqual([
    "It covers at least 2 issues from the last 30 days, on app on nas. 1 is open now and would be resolved.",
    "Panoptes found no sign of more to any of them: none has alerted or got worse, and nothing that alerted began with them.",
    "Looked for in the titles and the sample lines Panoptes kept, not in every line logged.",
    "There was too much to read it all, so there may be more.",
    "Ignoring it would have saved you up to 1 alert in 30 days.",
  ]);
});

test("what is covered, in words", () => {
  expect(coveredWords(COVERED, true)).toBe(
    "It matches nothing Panoptes kept from the last 30 days.",
  );
  expect(coveredWords(COVERED, false)).toBe(
    "No issue of this service was seen in the last 30 days.",
  );
  const many = {
    ...COVERED,
    issues: 6,
    services: ["a on x", "b on x", "c on x", "d on x", "e on x"],
  };
  expect(coveredWords(many, true)).toBe(
    "It covers 6 issues from the last 30 days, on a on x, b on x, c on x and 2 other services. None is open now.",
  );
  expect(coveredWords(many, false)).toBe(
    "It covers 6 issues from the last 30 days.",
  );
  expect(coveredWords({ ...COVERED, cut_short: true }, true)).toBe(
    "It matches nothing in the part Panoptes read.",
  );
  expect(savedWords(0, true)).toBeNull();
  expect(savedWords(2, false)).toBe(
    "This choice would have saved you up to 2 alerts in 30 days.",
  );
  expect(around(NONE)).toEqual([]);
});

test("only a choice that tells the owner less is asked about", () => {
  expect(quieter(null, "digest")).toBe(true);
  expect(quieter("alert", "ignore")).toBe(true);
  expect(quieter("digest", "ignore")).toBe(true);
  expect(quieter("ignore", "digest")).toBe(false);
  expect(quieter(null, "alert")).toBe(false);
  expect(quieter("ignore", null)).toBe(false);
  expect(quieter("ignore", "ignore")).toBe(false);
  expect(quieter("digest", "digest")).toBe(false);
});

test("a quieter pin can be made while what is known is still being read, or taken back", async () => {
  stubApi({ [EVIDENCE]: { hang: true } });
  const onPin = vi.fn();
  const onCancel = vi.fn();
  render(
    <PinQuestion
      pin="ignore"
      subject="this issue"
      of={{ issue: 42 }}
      onPin={onPin}
      onCancel={onCancel}
    />,
  );
  const question = screen.getByRole("group", {
    name: "Pin this issue to Noise?",
  });
  await waitFor(() => {
    expect(within(question).getByRole("heading", { level: 3 })).toHaveFocus();
  });
  expect(question).toHaveTextContent("Reading what Panoptes knows of it.");
  fireEvent.keyDown(question, { key: "Escape" });
  expect(onCancel).toHaveBeenCalledOnce();
  fireEvent.click(within(question).getByRole("button", { name: "Pin it" }));
  expect(onPin).toHaveBeenCalledOnce();
});

test.each([
  [undefined, undefined, null],
  [0, 0, "This would have matched nothing in 30 days."],
  [
    1,
    0,
    "This would have matched 1 issue in 30 days, which did not alert by itself.",
  ],
  [1, 1, "This would have matched 1 issue in 30 days, which alerted anyway."],
  [
    3,
    0,
    "This would have matched 3 issues in 30 days; Panoptes alerted on none of them by itself.",
  ],
  [
    6,
    2,
    "This would have matched 6 issues in 30 days; 2 of them alerted anyway.",
  ],
])("a watch over %s issues, %s alerted, says %s", (matched, anyway, words) => {
  expect(
    wouldWords({
      scope: "issue",
      title: "x",
      ...(matched === undefined ? {} : { matched }),
      ...(anyway === undefined ? {} : { alerted_anyway: anyway }),
    }),
  ).toBe(words);
});

test("an answer leaves the focus with a reason being typed", async () => {
  const reply = held({ body: answered("sent") });
  stubApi({
    [EVIDENCE]: { body: { ...ONE, questions_left: 11 } },
    [ASK]: reply.reply,
  });
  render(
    <>
      <MoreToIt issues={[42]} />
      <input aria-label="Reason" />
    </>,
  );
  fireEvent.click(
    await screen.findByRole("button", { name: /^Ask the model/ }),
  );
  const reason = screen.getByLabelText("Reason");
  reason.focus();
  reply.release();
  const said = await screen.findByRole("group", {
    name: "What the model says",
  });
  await waitFor(() => {
    expect(said.closest("[aria-live]")).not.toBeNull();
  });
  await new Promise((resolve) => setTimeout(resolve, 50));
  expect(reason).toHaveFocus();
});
