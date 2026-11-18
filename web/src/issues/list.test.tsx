import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/preact";
import { expect, test, vi } from "vitest";

import { App } from "../app";
import css from "../style.css?raw";
import {
  press,
  signedInRoutes,
  streamsDashboard,
  stubApi,
  type Call,
  type Reply,
} from "../test-helpers";

const MIN = 60_000;

type Body = Record<string, unknown>;

function row(overrides: Body = {}): Body {
  return {
    id: 42,
    title: "Device not responding",
    kind: "log",
    status: "new",
    hard_rule: false,
    level: 40,
    count: 5,
    first_seen_ms: Date.now() - 60 * MIN,
    last_seen_ms: Date.now() - 3 * MIN,
    source: { id: 1, name: "nas" },
    stream: { id: 11, name: "app" },
    muted_until_ms: null,
    muted: false,
    pin: null,
    severity: null,
    stream_pin: null,
    flapping: false,
    during_learning: false,
    ...overrides,
  };
}

function query(call: Call): Record<string, string> {
  return Object.fromEntries(
    new URL(call.path, "http://hub").searchParams.entries(),
  );
}

function open(issues: (call: Call) => Reply, path = "/issues") {
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/dashboard": streamsDashboard(),
      "GET /api/issues": issues,
    }),
  );
  window.history.replaceState(null, "", path);
  render(<App />);
  return fetched;
}

test("issue filters build the query and Load more uses the cursor", async () => {
  const fetched = open((call) => {
    const q = query(call);
    if (q.before_id === "40") {
      return {
        body: { issues: [row({ id: 39, title: "Older" })], next: null },
      };
    }
    return {
      body: {
        issues: [row(), row({ id: 40, title: "Disk almost full" })],
        next: 40,
      },
    };
  });
  expect(
    await screen.findByRole("heading", { level: 1, name: "Issues" }),
  ).toBeInTheDocument();
  expect(
    await screen.findByRole("link", { name: "Device not responding" }),
  ).toHaveAttribute("href", "/issues/42");
  expect(query(fetched.to("GET /api/issues")[0] as Call)).toEqual({
    status: "open",
    limit: "50",
  });
  const table = screen.getByRole("table");
  expect(
    within(table)
      .getAllByRole("columnheader")
      .map((th) => th.textContent),
  ).toEqual(["Status", "Issue", "Where", "Last seen"]);

  await screen.findByRole("option", { name: "docker · nas" });
  fireEvent.change(screen.getByLabelText("Status"), {
    target: { value: "all" },
  });
  fireEvent.change(screen.getByLabelText("Source"), {
    target: { value: "1" },
  });
  fireEvent.change(screen.getByLabelText("Level"), {
    target: { value: "40" },
  });
  fireEvent.change(screen.getByLabelText("Kind"), {
    target: { value: "observation" },
  });
  expect(window.location.search).toBe(
    "?status=all&source=1&level=40&kind=observation",
  );
  await screen.findByRole("link", { name: "Disk almost full" });
  const calls = fetched.to("GET /api/issues");
  expect(query(calls[calls.length - 1] as Call)).toEqual({
    status: "all",
    source_id: "1",
    min_level: "40",
    kind: "observation",
    limit: "50",
  });

  press("Load more");
  expect(await screen.findByRole("link", { name: "Older" })).toBeVisible();
  const last = fetched.to("GET /api/issues").at(-1) as Call;
  expect(query(last)).toMatchObject({ before_id: "40", status: "all" });
  // The earlier rows stay, and there is nothing more to load.
  expect(screen.getByRole("link", { name: "Disk almost full" })).toBeVisible();
  expect(screen.queryByRole("button", { name: "Load more" })).toBeNull();
  expect(screen.getByRole("status")).toHaveTextContent("1 more issue shown.");
});

test("the where cell keeps the stream and the source whole and wraps only between them", async () => {
  open(() => ({
    body: {
      issues: [row(), row({ id: 7, title: "Probe failed", stream: null })],
      next: null,
    },
  }));
  await screen.findByRole("link", { name: "Device not responding" });
  const cells = document.querySelectorAll("td.where");
  const parts = (cell: Element | undefined) =>
    Array.from(cell?.querySelectorAll(".where-part") ?? []).map(
      (part) => part.textContent,
    );
  expect(cells[0]).toHaveTextContent("app · docker · nas");
  expect(parts(cells[0])).toEqual(["app ·", "docker · nas"]);
  expect(parts(cells[1])).toEqual(["docker · nas"]);
});

test("a where part wraps inside itself when it is wider than the cell, never widening the page", () => {
  const rule = /\.where-part \{([^}]*)\}/.exec(css)?.[1] ?? "";
  expect(rule).toContain("display: inline-block;");
  expect(rule).toContain("max-width: 100%;");
  expect(rule).toContain("overflow-wrap: anywhere;");
  expect(rule).not.toContain("nowrap");
});

test("the where cell keeps room for a normal stream and source name when the table is wide", () => {
  const wide =
    /@media \(min-width: 720px\) \{\s*\.problems td\.where \{([^}]*)\}/.exec(
      css,
    )?.[1];
  expect(wide).toContain("min-width: 12rem;");
});

test("filters in the address open the list on them, and an empty list says so per filter", async () => {
  const fetched = open(
    () => ({ body: { issues: [], next: null } }),
    "/issues?status=resolved",
  );
  expect(await screen.findByText("No resolved issues.")).toBeInTheDocument();
  expect(screen.getByLabelText("Status")).toHaveValue("resolved");
  expect(query(fetched.to("GET /api/issues")[0] as Call)).toMatchObject({
    status: "resolved",
  });

  fireEvent.change(screen.getByLabelText("Status"), {
    target: { value: "open" },
  });
  expect(await screen.findByText("No open issues.")).toBeInTheDocument();

  fireEvent.change(screen.getByLabelText("Kind"), {
    target: { value: "log" },
  });
  expect(
    await screen.findByText("No open issues match these filters."),
  ).toBeInTheDocument();
  fireEvent.click(screen.getByRole("link", { name: "Clear the filters" }));
  expect(await screen.findByText("No open issues.")).toBeInTheDocument();
  expect(window.location.search).toBe("");
});

test("a row shows its state in words and a hostile title as text", async () => {
  const hostile = '<script>alert("x")</script><b>bold</b>';
  open(() => ({
    body: {
      issues: [
        row({ title: hostile, hard_rule: true, muted: true, status: "worse" }),
        row({ id: 7, stream: null, kind: "observation", level: null }),
      ],
      next: null,
    },
  }));
  const link = await screen.findByRole("link", { name: hostile });
  expect(document.querySelector("script")).toBeNull();
  const first = link.closest("tr") as HTMLElement;
  expect(within(first).getByText("Worse")).toBeInTheDocument();
  expect(within(first).getByText("Serious")).toBeInTheDocument();
  expect(within(first).getByText("Muted")).toBeInTheDocument();
  expect(first.querySelector("td.where")).toHaveTextContent(
    "app · docker · nas",
  );
  expect(within(first).getByText("3 min ago")).toBeInTheDocument();
  const rows = screen.getAllByRole("row");
  expect(
    within(rows[2] as HTMLElement).getByText("docker · nas"),
  ).toBeVisible();
});

test("a list the hub refuses says why and can be read again", async () => {
  const fetched = open(() => ({
    status: 422,
    body: { detail: "status must be open, resolved or all." },
  }));
  expect(
    await screen.findByText("status must be open, resolved or all."),
  ).toBeInTheDocument();
  press("Try again");
  expect(fetched.to("GET /api/issues")).toHaveLength(2);
});

test("a page asked for under old filters never lands under new ones", async () => {
  const fetched = open((call) => {
    const q = query(call);
    if (q.before_id === "40") return { hang: true };
    if (q.kind === "log") {
      return {
        body: { issues: [row({ id: 5, title: "Log only" })], next: null },
      };
    }
    return {
      body: { issues: [row({ id: 40, title: "Disk almost full" })], next: 40 },
    };
  });
  await screen.findByRole("link", { name: "Disk almost full" });
  press("Load more");
  fireEvent.change(screen.getByLabelText("Kind"), { target: { value: "log" } });
  expect(await screen.findByRole("link", { name: "Log only" })).toBeVisible();
  expect(fetched.calls.some((c) => c.path.includes("before_id=40"))).toBe(true);
  // The page asked for under the old filters is given up.
  const init = vi
    .mocked(fetch)
    .mock.calls.find(([path]) =>
      (path as string).includes("before_id=40"),
    )?.[1];
  expect(init?.signal?.aborted).toBe(true);
  expect(screen.queryByRole("link", { name: "Disk almost full" })).toBeNull();
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.queryByRole("button", { name: "Load more" })).toBeNull();
});

test("each row's state is a mark and a word, with its facts beside it", async () => {
  open(() => ({
    body: {
      issues: [
        row({ status: "open", severity: "digest" }),
        row({ id: 43, title: "Restart loop", hard_rule: true, muted: true }),
        row({ id: 44, title: "Disk almost full", status: "worse" }),
      ],
      next: null,
    },
  }));
  await screen.findByRole("link", { name: "Device not responding" });
  const [digest, loop, worse] = screen.getAllByRole("row").slice(1) as [
    HTMLElement,
    HTMLElement,
    HTMLElement,
  ];
  // The state already says Digest, so the severity is not said twice.
  expect(within(digest).getByText("Digest")).toHaveClass("state", "quiet");
  expect(within(loop).getByText("New")).toHaveClass("state", "down");
  expect(within(loop).getByText("Serious")).toHaveClass("fact");
  expect(within(loop).getByText("Muted")).toHaveClass("fact");
  expect(within(worse).getByText("Worse")).toHaveClass("state", "worse");
});

test("filters the list by severity and shows each row's word", async () => {
  const fetched = open(() => ({
    body: {
      issues: [
        row({ severity: "digest" }),
        row({ id: 43, title: "Disk almost full", severity: "alert" }),
        row({ id: 44, title: "Not assessed", severity: null }),
      ],
      next: null,
    },
  }));
  await screen.findByRole("link", { name: "Device not responding" });
  const severity = screen.getByLabelText("Severity");
  expect(
    within(severity)
      .getAllByRole("option")
      .map((o) => o.textContent),
  ).toEqual(["Any", "Alert", "Digest", "Ignore"]);
  const rows = screen.getAllByRole("row");
  expect(within(rows[1] as HTMLElement).getByText("Digest")).toHaveClass(
    "fact",
  );
  expect(within(rows[2] as HTMLElement).getByText("Alert")).toHaveClass("fact");
  expect(
    within(rows[3] as HTMLElement).queryByText(/^(Alert|Digest|Ignore)$/),
  ).toBeNull();

  fireEvent.change(severity, { target: { value: "digest" } });
  expect(window.location.search).toBe("?severity=digest");
  await waitFor(() => {
    const calls = fetched.to("GET /api/issues");
    expect(query(calls[calls.length - 1] as Call)).toEqual({
      status: "open",
      severity: "digest",
      limit: "50",
    });
  });
});

test("a severity in the address the hub would refuse is no filter", async () => {
  const fetched = open(
    () => ({ body: { issues: [], next: null } }),
    "/issues?severity=loud",
  );
  await screen.findByText("No open issues.");
  expect(
    query(fetched.to("GET /api/issues")[0] as Call).severity,
  ).toBeUndefined();
  expect(screen.getByLabelText("Severity")).toHaveValue("");
});

test("the stream and the text filter are kept in the address and sent to the hub", async () => {
  const fetched = open(() => ({
    body: { issues: [row()], next: null },
  }));
  await screen.findByRole("link", { name: "Device not responding" });
  await screen.findByRole("option", { name: "db" });

  fireEvent.change(screen.getByLabelText("Stream"), {
    target: { value: "12" },
  });
  fireEvent.input(screen.getByLabelText("Search"), {
    target: { value: "timed out" },
  });
  await waitFor(() => {
    expect(window.location.search).toBe("?stream=12&q=timed+out");
  });
  await waitFor(() => {
    const last = fetched.to("GET /api/issues").at(-1) as Call;
    expect(query(last)).toEqual({
      status: "open",
      stream_id: "12",
      q: "timed out",
      limit: "50",
    });
  });
});

test("a stream and a search in the address open the list on them, and are cleared with the rest", async () => {
  const fetched = open(
    () => ({ body: { issues: [], next: null } }),
    "/issues?stream=11&q=refused",
  );
  expect(
    await screen.findByText("No open issues match these filters."),
  ).toBeInTheDocument();
  expect(screen.getByLabelText("Search")).toHaveValue("refused");
  await screen.findByRole("option", { name: "app" });
  expect(screen.getByLabelText("Stream")).toHaveValue("11");
  expect(query(fetched.to("GET /api/issues")[0] as Call)).toMatchObject({
    stream_id: "11",
    q: "refused",
  });
  fireEvent.click(screen.getByRole("link", { name: "Clear the filters" }));
  expect(await screen.findByText("No open issues.")).toBeInTheDocument();
  expect(window.location.search).toBe("");
});

test("a stream or a search the hub would refuse is no filter", async () => {
  const fetched = open(
    () => ({ body: { issues: [], next: null } }),
    `/issues?stream=abc&q=${"x".repeat(101)}`,
  );
  expect(await screen.findByText("No open issues.")).toBeInTheDocument();
  expect(query(fetched.to("GET /api/issues")[0] as Call)).toEqual({
    status: "open",
    limit: "50",
  });
});
