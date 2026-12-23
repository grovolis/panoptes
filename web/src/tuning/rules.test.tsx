import { fireEvent, screen, waitFor, within } from "@testing-library/preact";
import { expect, test } from "vitest";

import {
  AFTERNOON,
  deletedClassesIn,
  fill,
  pickerSources,
  pinClock,
  press,
  selectsOutOfSystem,
  type Reply,
} from "../test-helpers";
import { type Rule } from "./rule";
import { rulesSentence } from "./rules";
import { DAY, HOUR, openAt, summary } from "./test-kit";

type Body = Record<string, unknown>;

function rule(overrides: Body = {}): Body {
  return {
    id: 1,
    kind: "regex",
    value: String.raw`deprecated api v\d`,
    stream: null,
    host: null,
    note: "noisy",
    created_ms: AFTERNOON - 30 * DAY,
    problem: null,
    issue: null,
    matches: 0,
    last_matched_ms: null,
    counted_from_ms: AFTERNOON - 30 * DAY,
    ...overrides,
  };
}

function open(routes: Parameters<typeof openAt>[1]) {
  pinClock();
  return openAt("/tuning/rules", {
    "GET /api/sources/streams": pickerSources(),
    ...routes,
  });
}

function rules(list: Body[]): Reply {
  return { body: { rules: list } };
}

function result(): HTMLElement {
  const found = document.querySelector<HTMLElement>(".tu-result");
  if (found === null) throw new Error("No result line");
  return found;
}

async function startAdding() {
  fireEvent.click(await screen.findByRole("button", { name: "Add a rule" }));
  await screen.findByRole("option", { name: "app" });
}

test("the rules are a table of what each matches, where, how much it took and when it last did", async () => {
  open({
    "GET /api/tuning": summary({ rules: 3 }),
    "GET /api/ignore-rules": rules([
      rule({
        matches: 1104,
        last_matched_ms: AFTERNOON - HOUR,
        stream: { id: 11, name: "app" },
        host: "nas",
      }),
      rule({
        id: 2,
        kind: "stream",
        value: "",
        stream: { id: 12, name: "db" },
        host: "nas",
        note: null,
        matches: 276,
        last_matched_ms: AFTERNOON - 31 * DAY,
      }),
      rule({
        id: 3,
        value: "never",
        note: null,
        counted_from_ms: new Date(2026, 10, 3).getTime(),
      }),
    ]),
  });
  const table = await screen.findByRole("table");
  expect(
    within(table)
      .getAllByRole("columnheader")
      .map((th) => th.textContent),
  ).toEqual([
    "Ignores",
    "On",
    "Lines ignored",
    "Last matched",
    "Note",
    "Actions",
  ]);
  const [first, second, third] = within(table).getAllByRole("row").slice(1) as [
    HTMLElement,
    HTMLElement,
    HTMLElement,
  ];
  expect(
    within(first)
      .getAllByRole("cell")
      .map((td) => td.textContent),
  ).toEqual([
    String.raw`Patterndeprecated api v\d`,
    "app on nas",
    "1,104",
    "Today",
    "noisy",
    "Remove",
  ]);
  expect(
    within(second)
      .getAllByRole("cell")
      .map((td) => td.textContent),
  ).toEqual([
    "Whole streamEvery line",
    "db on nas",
    "276",
    "31 days ago",
    "",
    "Remove",
  ]);
  expect(third).toHaveTextContent("Every stream");
  expect(third).toHaveTextContent("Never, counted since 3 Nov");
  // The bar is the count again, against the rule that took most.
  const bars = [first, second, third].map(
    (row) => row.querySelector<HTMLElement>(".bullet i")?.style.width,
  );
  expect(bars).toEqual(["100%", "25%", "0%"]);
  expect(first.querySelector(".bullet")).toHaveAttribute("aria-hidden", "true");
  const tabs = screen.getByRole("navigation", { name: "Tuning" });
  expect(
    await within(tabs).findByRole("link", { name: /^Ignore rules\s*3$/ }),
  ).toHaveAttribute("aria-current", "page");
  expect(deletedClassesIn()).toEqual([]);
});

test("the sentence over the table says what the rules took of the day's candidate lines", async () => {
  const fetched = open({
    "GET /api/tuning": summary({}, { candidates: 4310, ignored: 2604 }),
    "GET /api/ignore-rules": rules([
      rule({ matches: 9, last_matched_ms: AFTERNOON - HOUR }),
      rule({ id: 2, value: "old", last_matched_ms: AFTERNOON - 31 * DAY }),
    ]),
  });
  expect(
    await screen.findByText(
      "Your rules took 2,604 of today’s 4,310 candidate lines out before anything was judged. One has matched nothing for 31 days.",
    ),
  ).toBeVisible();
  // The page's own midnight says where today starts.
  expect(fetched.to("GET /api/tuning")[0]?.path).toBe(
    `/api/tuning?day_start_ms=${String(new Date(2026, 11, 3).getTime())}`,
  );
});

test("the sentence counts the rules gone quiet, from when each was last matched or first counted", () => {
  const now = AFTERNOON;
  const of = (overrides: Body) => rule(overrides) as unknown as Rule;
  expect(rulesSentence(null, [], now)).toBe("");
  expect(rulesSentence({ candidates: 0, ignored: 0 }, [], now)).toBe(
    "No candidate lines have been read today.",
  );
  expect(rulesSentence({ candidates: 1, ignored: 0 }, [], now)).toBe(
    "Your rules took 0 of today’s 1 candidate line out before anything was judged.",
  );
  const quiet = [
    of({ last_matched_ms: now - 40 * DAY }),
    of({ id: 2, counted_from_ms: now - 35 * DAY }),
    // Counted for less than a month, so its silence says nothing yet.
    of({ id: 3, counted_from_ms: now - 29 * DAY }),
  ];
  expect(rulesSentence(null, quiet, now)).toBe(
    "2 have matched nothing for 30 days or more.",
  );
});

test("a rule with a problem shows it", async () => {
  open({
    "GET /api/ignore-rules": rules([
      rule({
        problem:
          "This pattern took too long on a log line, so it was passed over.",
      }),
    ]),
  });
  const row = (await screen.findByText(String.raw`deprecated api v\d`)).closest(
    "tr",
  ) as HTMLElement;
  expect(within(row).getByText("Problem")).toHaveClass("state", "s-needs");
  expect(
    within(row).getByText(
      "This pattern took too long on a log line, so it was passed over.",
    ),
  ).toBeVisible();
});

test("a rule is not offered a stream whose container is gone", async () => {
  open({
    "GET /api/ignore-rules": rules([]),
    "GET /api/sources/streams": pickerSources([
      {
        id: 1,
        name: "nas",
        kind: "docker_local",
        streams: [
          { id: 11, name: "app" },
          { id: 13, name: "one-off", gone: true },
        ],
      },
      // A host left with nothing but what went has no group.
      {
        id: 2,
        name: "retired",
        kind: "docker_local",
        streams: [{ id: 21, name: "old", gone: true }],
      },
    ]),
  });
  await startAdding();
  const picker = screen.getByLabelText("Stream");
  expect(
    within(picker)
      .getAllByRole("option")
      .map((o) => o.textContent),
  ).toEqual(["Every stream", "app"]);
  expect(within(picker).getAllByRole("group")).toHaveLength(1);
});

test("adding a regex rule posts it, lists it and closes the form", async () => {
  const fetched = open({
    "GET /api/ignore-rules": [rules([]), rules([rule({ id: 9 })])],
    "POST /api/ignore-rules": {
      status: 201,
      body: rule({ id: 9, resolved: 0 }),
    },
  });
  expect(await screen.findByText("No ignore rules yet.")).toBeInTheDocument();
  await startAdding();
  expect(selectsOutOfSystem()).toEqual([]);
  fill("Pattern", String.raw`deprecated api v\d`);
  fireEvent.change(screen.getByLabelText("Stream"), {
    target: { value: "11" },
  });
  fill("Note (optional)", "noisy");
  press("Add the rule");
  await waitFor(() => {
    expect(result()).toHaveTextContent("Added.");
  });
  expect(result()).toHaveAttribute("role", "status");
  expect(fetched.to("POST /api/ignore-rules")[0]?.body).toEqual({
    kind: "regex",
    value: String.raw`deprecated api v\d`,
    stream_id: 11,
    note: "noisy",
  });
  expect(
    fetched.to("POST /api/ignore-rules")[0]?.headers.get("X-CSRF-Token"),
  ).toBe("token-session");
  expect(
    await screen.findByText(String.raw`deprecated api v\d`, {
      selector: "td *",
    }),
  ).toBeInTheDocument();
  expect(screen.queryByRole("form")).toBeNull();
  expect(screen.getByRole("button", { name: "Add a rule" })).toHaveFocus();
});

test("a pattern says what it matches when asked, and not of a pattern typed since", async () => {
  const fetched = open({
    "GET /api/ignore-rules": rules([]),
    "POST /api/evidence": {
      body: {
        issues: 2,
        open: 0,
        services: ["app on nas"],
        alerts: 0,
        worth: [],
        worth_total: 0,
        cut_short: false,
      },
    },
  });
  await startAdding();
  const look = screen.getByRole("button", { name: "See what it matches" });
  expect(look).toHaveAttribute("aria-disabled", "true");
  fill("Pattern", "retrying");
  expect(fetched.to("POST /api/evidence")).toHaveLength(0);
  press("See what it matches");
  expect(await screen.findByText(/^It covers 2 issues/)).toBeInTheDocument();
  expect(fetched.to("POST /api/evidence")[0]?.body).toEqual({
    what: "rule",
    value: "retrying",
  });
  fill("Pattern", "retrying job");
  expect(screen.queryByText(/^It covers 2 issues/)).toBeNull();
  expect(
    screen.getByRole("button", { name: "See what it matches" }),
  ).not.toHaveAttribute("aria-disabled", "true");
});

test("a whole-stream rule sends the stream and no pattern", async () => {
  const fetched = open({
    "GET /api/ignore-rules": rules([]),
    "POST /api/ignore-rules": {
      status: 201,
      body: rule({
        kind: "stream",
        stream: { id: 12, name: "db" },
        resolved: 0,
      }),
    },
  });
  await startAdding();
  fireEvent.click(screen.getByLabelText("Everything from one stream"));
  expect(screen.queryByLabelText("Pattern")).toBeNull();
  fireEvent.change(screen.getByLabelText("Stream"), {
    target: { value: "12" },
  });
  press("Add the rule");
  await screen.findByText("Added.");
  expect(fetched.to("POST /api/ignore-rules")[0]?.body).toEqual({
    kind: "stream",
    stream_id: 12,
  });
});

test("a regex the hub refuses shows its sentence under the field", async () => {
  open({
    "GET /api/ignore-rules": rules([]),
    "POST /api/ignore-rules": [
      {
        status: 422,
        body: {
          detail:
            "This is not a pattern Panoptes can read. Check its brackets and escapes.",
        },
      },
      { status: 422, body: { detail: "Choose the stream to ignore." } },
    ],
  });
  await startAdding();
  fill("Pattern", "(unclosed");
  press("Add the rule");
  const sentence = await screen.findByText(
    "This is not a pattern Panoptes can read. Check its brackets and escapes.",
  );
  const field = screen.getByLabelText("Pattern");
  expect(field).toHaveAttribute("aria-invalid", "true");
  expect(field.getAttribute("aria-describedby")).toContain(sentence.id);
  expect(sentence).toHaveClass("field-error");

  fireEvent.click(screen.getByLabelText("Everything from one stream"));
  press("Add the rule");
  const stream = await screen.findByText("Choose the stream to ignore.");
  expect(
    screen.getByLabelText("Stream").getAttribute("aria-describedby"),
  ).toContain(stream.id);
});

test("Cancel closes the form to add a rule, and nothing is sent", async () => {
  const fetched = open({ "GET /api/ignore-rules": rules([]) });
  await startAdding();
  press("Cancel");
  expect(screen.queryByRole("form")).toBeNull();
  expect(screen.getByRole("button", { name: "Add a rule" })).toHaveFocus();
  expect(fetched.to("POST /api/ignore-rules")).toHaveLength(0);
});

test("delete asks to confirm, moving the focus in and back", async () => {
  const fetched = open({
    "GET /api/ignore-rules": rules([rule(), rule({ id: 2, value: "other" })]),
    "DELETE /api/ignore-rules/1": { status: 204 },
  });
  await screen.findByText(String.raw`deprecated api v\d`);
  const remove = screen.getAllByRole("button", { name: /^Remove/ })[0];
  if (remove === undefined) throw new Error("no delete button");
  expect(remove).toHaveAccessibleName(
    String.raw`Remove the rule deprecated api v\d`,
  );
  remove.focus();
  fireEvent.click(remove);
  const heading = screen.getByRole("heading", { name: "Remove this rule?" });
  expect(heading).toHaveFocus();
  expect(
    screen.getByText(
      "What it ignores can raise issues again from the next run.",
    ),
  ).toBeVisible();
  press("Cancel");
  expect(
    screen.queryByRole("heading", { name: "Remove this rule?" }),
  ).toBeNull();
  expect(remove).toHaveFocus();

  fireEvent.click(remove);
  fireEvent.keyDown(
    screen.getByRole("heading", { name: "Remove this rule?" }),
    {
      key: "Escape",
    },
  );
  expect(remove).toHaveFocus();

  fireEvent.click(remove);
  press("Remove the rule");
  expect(await screen.findByText("The rule is removed.")).toBeInTheDocument();
  expect(fetched.to("DELETE /api/ignore-rules/1")).toHaveLength(1);
  expect(screen.queryByText(String.raw`deprecated api v\d`)).toBeNull();
  expect(screen.getByText("other")).toBeVisible();
  // The focus goes to the next rule's button rather than to the page.
  expect(
    screen.getByRole("button", { name: "Remove the rule other" }),
  ).toHaveFocus();
});

test("a rule already deleted elsewhere leaves the list and says so", async () => {
  open({
    "GET /api/ignore-rules": rules([rule()]),
    "DELETE /api/ignore-rules/1": {
      status: 404,
      body: { detail: "No such rule." },
    },
  });
  await screen.findByText(String.raw`deprecated api v\d`);
  press(String.raw`Remove the rule deprecated api v\d`);
  press("Remove the rule");
  expect(
    await screen.findByText("This rule had already been removed."),
  ).toBeInTheDocument();
  expect(screen.queryByText(String.raw`deprecated api v\d`)).toBeNull();
  expect(screen.queryByText("No such rule.")).toBeNull();
  expect(screen.getByText("No ignore rules yet.").closest("p")).toHaveFocus();
});

test("a rule says how many open issues it resolved", async () => {
  open({
    "GET /api/ignore-rules": rules([]),
    "POST /api/ignore-rules": [
      { status: 201, body: rule({ id: 9, resolved: 2 }) },
      { status: 201, body: rule({ id: 10, resolved: 1 }) },
    ],
  });
  await startAdding();
  fill("Pattern", "timed out");
  press("Add the rule");
  await screen.findByText("Added. It resolved 2 open issues.");
  await startAdding();
  fill("Pattern", "refused");
  press("Add the rule");
  await screen.findByText("Added. It resolved 1 open issue.");
});

test("a pattern rule's issue title shows chips, and a written pattern stays as typed", async () => {
  open({
    "GET /api/ignore-rules": rules([
      rule({ value: String.raw`timeout <n> on (\S+)` }),
      rule({
        id: 3,
        kind: "fingerprint",
        value: "abc123",
        stream: { id: 12, name: "db" },
        host: "nas",
        note: null,
        issue: { id: 42, title: "Lost <ip> after <n> tries" },
      }),
    ]),
  });
  const table = await screen.findByRole("table");
  const [regex, pattern] = within(table).getAllByRole("row").slice(1) as [
    HTMLElement,
    HTMLElement,
  ];
  // What the owner wrote is a regular expression, not a log template.
  expect(
    within(regex).getByText(String.raw`timeout <n> on (\S+)`).tagName,
  ).toBe("CODE");
  expect(regex.querySelector(".tok")).toBeNull();
  expect(within(pattern).getByText("Issue pattern")).toBeVisible();
  const link = within(pattern).getByRole("link", {
    name: "Lost ip after n tries",
  });
  expect(link).toHaveAttribute("href", "/issues/42");
  expect(
    Array.from(link.querySelectorAll(".tok")).map((c) => c.textContent),
  ).toEqual(["ip", "n"]);
});

test("a rule restored from a file shows its line title in the page's own words", async () => {
  open({
    "GET /api/ignore-rules": rules([
      rule({
        id: 4,
        kind: "title",
        value: "Lost <ip> after <n> tries",
        stream: { id: 12, name: "db" },
        host: "nas",
        note: null,
      }),
    ]),
  });
  const table = await screen.findByRole("table");
  const row = within(table).getAllByRole("row")[1] as HTMLElement;
  expect(within(row).getByText("Line title")).toBeVisible();
  expect(within(row).queryByText("title")).toBeNull();
  expect(
    Array.from(row.querySelectorAll(".tok")).map((c) => c.textContent),
  ).toEqual(["ip", "n"]);
  expect(
    within(row).getByRole("button", {
      name: "Remove the rule Lost <ip> after <n> tries",
    }),
  ).toBeVisible();
});

test("rules that cannot be read say so and can be tried again", async () => {
  open({
    "GET /api/ignore-rules": [
      { status: 500, body: { detail: "The hub could not read the rules." } },
      rules([rule()]),
    ],
  });
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The hub could not read the rules.",
  );
  press("Try again");
  expect(await screen.findByText(String.raw`deprecated api v\d`)).toBeVisible();
});
