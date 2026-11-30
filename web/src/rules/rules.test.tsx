import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/preact";
import { expect, test } from "vitest";

import { App } from "../app";
import { clock } from "../format";
import {
  deletedClassesIn,
  fill,
  press,
  signedInRoutes,
  streamsDashboard,
  selectsOutOfSystem,
  stubApi,
  type Reply,
} from "../test-helpers";

type Body = Record<string, unknown>;

const CREATED = new Date(2026, 10, 3, 9, 12).getTime();

function rule(overrides: Body = {}): Body {
  return {
    id: 1,
    kind: "regex",
    value: String.raw`deprecated api v\d`,
    stream: null,
    note: "noisy",
    created_ms: CREATED,
    problem: null,
    issue: null,
    ...overrides,
  };
}

function open(routes: Parameters<typeof stubApi>[0]) {
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/dashboard": streamsDashboard(),
      ...routes,
    }),
  );
  window.history.replaceState(null, "", "/ignore-rules");
  render(<App />);
  return fetched;
}

function rules(list: Body[]): Reply {
  return { body: { rules: list } };
}

test("the rules are a table of what each matches", async () => {
  open({
    "GET /api/ignore-rules": rules([
      rule(),
      rule({
        id: 2,
        kind: "stream",
        value: "",
        stream: { id: 11, name: "app" },
        note: null,
      }),
      rule({
        id: 3,
        kind: "fingerprint",
        value: "abc123",
        stream: { id: 12, name: "db" },
        note: null,
        issue: { id: 42, title: "Device <b>not</b> responding" },
      }),
    ]),
  });
  expect(
    await screen.findByRole("heading", { level: 1, name: "Ignore rules" }),
  ).toBeInTheDocument();
  const table = await screen.findByRole("table");
  expect(
    within(table)
      .getAllByRole("columnheader")
      .map((th) => th.textContent),
  ).toEqual(["Kind", "Matches", "Stream", "Note", "Created", "Actions"]);
  const rows = within(table).getAllByRole("row").slice(1);
  const [regex, stream, pattern] = rows as [
    HTMLElement,
    HTMLElement,
    HTMLElement,
  ];
  expect(within(regex).getByText("Pattern")).toBeVisible();
  expect(within(regex).getByText(String.raw`deprecated api v\d`)).toHaveClass(
    "mono",
  );
  expect(within(regex).getByText("Every stream")).toBeVisible();
  expect(within(regex).getByText("noisy")).toBeVisible();
  expect(within(regex).getByText(clock(CREATED))).toBeVisible();
  expect(within(stream).getByText("Whole stream")).toBeVisible();
  expect(within(stream).getByText("Every line")).toBeVisible();
  expect(within(stream).getByText("app")).toBeVisible();
  expect(within(pattern).getByText("Issue pattern")).toBeVisible();
  expect(
    within(pattern).getByRole("link", { name: "Device <b>not</b> responding" }),
  ).toHaveAttribute("href", "/issues/42");
});

test("the rules span the page and the form to add one follows them", async () => {
  open({ "GET /api/ignore-rules": rules([rule()]) });
  await screen.findByRole("table");
  const listed = screen.getByRole("region", { name: "Rules" });
  const adding = screen.getByRole("region", { name: "Add a rule" });
  expect(listed.parentElement).toHaveClass("rules-page");
  expect(adding.parentElement).toBe(listed.parentElement);
  expect(listed.nextElementSibling).toBe(adding);
  expect(adding.querySelectorAll(".btn.primary")).toHaveLength(1);
  expect(document.querySelectorAll("select.select").length).toBeGreaterThan(0);
  expect(selectsOutOfSystem()).toEqual([]);
  expect(deletedClassesIn()).toEqual([]);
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
  expect(within(row).getByText("Problem")).toHaveClass("state", "new");
  expect(
    within(row).getByText(
      "This pattern took too long on a log line, so it was passed over.",
    ),
  ).toBeVisible();
});

test("adding a regex rule posts it and lists it", async () => {
  const fetched = open({
    "GET /api/ignore-rules": [rules([]), rules([rule({ id: 9 })])],
    "POST /api/ignore-rules": {
      status: 201,
      body: rule({ id: 9, resolved: 0 }),
    },
  });
  expect(await screen.findByText("No ignore rules yet.")).toBeInTheDocument();
  await screen.findByRole("option", { name: "app" });
  fill("Pattern", String.raw`deprecated api v\d`);
  fireEvent.change(screen.getByLabelText("Stream"), {
    target: { value: "11" },
  });
  fill("Note (optional)", "noisy");
  press("Add the rule");
  await waitFor(() => {
    expect(screen.getByRole("status")).toHaveTextContent("Added.");
  });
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
  expect(screen.getByLabelText("Pattern")).toHaveValue("");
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
  await screen.findByRole("option", { name: "db" });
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
  await screen.findByText("No ignore rules yet.");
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

test("delete asks to confirm, moving the focus in and back", async () => {
  const fetched = open({
    "GET /api/ignore-rules": rules([rule(), rule({ id: 2, value: "other" })]),
    "DELETE /api/ignore-rules/1": { status: 204 },
  });
  await screen.findByText(String.raw`deprecated api v\d`);
  const remove = screen.getAllByRole("button", { name: /^Delete/ })[0];
  if (remove === undefined) throw new Error("no delete button");
  expect(remove).toHaveAccessibleName(
    String.raw`Delete the rule deprecated api v\d`,
  );
  remove.focus();
  fireEvent.click(remove);
  const heading = screen.getByRole("heading", { name: "Delete this rule?" });
  expect(heading).toHaveFocus();
  press("Cancel");
  expect(
    screen.queryByRole("heading", { name: "Delete this rule?" }),
  ).toBeNull();
  expect(remove).toHaveFocus();

  fireEvent.click(remove);
  fireEvent.keyDown(
    screen.getByRole("heading", { name: "Delete this rule?" }),
    {
      key: "Escape",
    },
  );
  expect(remove).toHaveFocus();

  fireEvent.click(remove);
  press("Delete the rule");
  expect(await screen.findByText("The rule is deleted.")).toBeInTheDocument();
  expect(fetched.to("DELETE /api/ignore-rules/1")).toHaveLength(1);
  expect(screen.queryByText(String.raw`deprecated api v\d`)).toBeNull();
  expect(screen.getByText("other")).toBeVisible();
  // The focus goes to the next rule's button rather than to the page.
  expect(
    screen.getByRole("button", { name: "Delete the rule other" }),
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
  press(String.raw`Delete the rule deprecated api v\d`);
  press("Delete the rule");
  expect(
    await screen.findByText("This rule had already been deleted."),
  ).toBeInTheDocument();
  expect(screen.queryByText(String.raw`deprecated api v\d`)).toBeNull();
  expect(screen.queryByText("No such rule.")).toBeNull();
  expect(screen.getByText("No ignore rules yet.")).toHaveFocus();
});

test("a rule says how many open issues it resolved", async () => {
  open({
    "GET /api/ignore-rules": rules([]),
    "POST /api/ignore-rules": [
      { status: 201, body: rule({ id: 9, resolved: 2 }) },
      { status: 201, body: rule({ id: 10, resolved: 1 }) },
    ],
  });
  await screen.findByText("No ignore rules yet.");
  fill("Pattern", "timed out");
  press("Add the rule");
  await screen.findByText("Added. It resolved 2 open issues.");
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
  expect(within(regex).getByText(String.raw`timeout <n> on (\S+)`)).toHaveClass(
    "mono",
  );
  expect(regex.querySelector(".tok")).toBeNull();
  const link = within(pattern).getByRole("link", {
    name: "Lost ip after n tries",
  });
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
      name: "Delete the rule Lost <ip> after <n> tries",
    }),
  ).toBeVisible();
});
