import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/preact";
import { expect, test } from "vitest";

import { App } from "../app";
import { forgetKept } from "../kept";
import {
  deletedClassesIn,
  pinClock,
  type Reply,
  signedInRoutes,
  stubApi,
} from "../test-helpers";
import { RunContext } from "../tab";
import { Status, pageOf } from "./status";

type Check = {
  name: string;
  status: "ok" | "warn" | "fail";
  summary: string;
  fix: string | null;
};

const AT = new Date(2026, 11, 3, 15, 20).getTime();

function check(
  name: string,
  status: Check["status"] = "ok",
  summary = "As it should be.",
  fix: string | null = null,
): Check {
  return { name, status, summary, fix };
}

function doctor(checks: Check[]): Reply {
  return {
    body: {
      checked_ms: AT,
      ok: checks.every((one) => one.status !== "fail"),
      checks,
    },
  };
}

const RUN = {
  id: 7,
  started_ms: AT - 60_000,
  finished_ms: AT - 56_000,
  events_read: 120,
  candidates: 4,
  new_issues: 0,
  triaged: 0,
  cost_usd: "0.000000",
  cost_known: true,
  digest_items: 0,
  alerts: 0,
  errors: [],
};

const HEALTHY = [
  check("data directory", "ok", "User 10001 can write to /data."),
  check("database", "ok", "At schema revision 0031."),
  check("source nas", "ok", "12 streams listed."),
  check("model triage and digest", "ok", "Anthropic answered with its models."),
  check("channel Phone", "ok", "Its address can be used. Nothing was sent."),
  check("heartbeat", "ok", "Not set."),
];

function routes(checks: Reply | Reply[], extra: Record<string, Reply> = {}) {
  return signedInRoutes({
    "GET /api/doctor": checks,
    "GET /api/diagnostics": { body: { runs: [RUN] } },
    ...extra,
  });
}

function rows(): HTMLElement[] {
  return within(screen.getByRole("list", { name: "Checks" })).getAllByRole(
    "listitem",
  );
}

test("a healthy hub says so, with its version, its last pass and every check", async () => {
  pinClock();
  stubApi(routes(doctor(HEALTHY)));
  window.history.replaceState(null, "", "/settings");
  render(<App />);
  await screen.findByRole("heading", {
    level: 1,
    name: "The hub is healthy.",
  });
  expect(document.title).toBe("Settings · Panoptes");
  await waitFor(() => {
    expect(
      screen.getByText(
        "Version 0.1.0.dev0. The last pass began at 15:19 and took 4 s. These checks were made at 15:20.",
      ),
    ).toBeInTheDocument();
  });
  expect(rows().map((row) => row.textContent)).toEqual([
    "Data directoryFine.User 10001 can write to /data.",
    "DatabaseFine.At schema revision 0031.",
    "Source nasFine.12 streams listed.Hosts",
    "Model triage and digestFine.Anthropic answered with its models.Model providers",
    "Channel PhoneFine.Its address can be used. Nothing was sent.Notifications",
    "HeartbeatFine.Not set.Heartbeat",
  ]);
  for (const row of rows()) {
    expect(row.querySelector(".state")).toHaveClass("s-ok");
  }
  expect(screen.getByText("panoptes doctor")).toBeInTheDocument();
  const nav = screen.getByRole("navigation", { name: "Settings" });
  expect(within(nav).getByRole("link", { current: "page" })).toHaveTextContent(
    "Status",
  );
  expect(deletedClassesIn()).toEqual([]);
});

test("what failed comes first, then the warnings, each with its fix and its page", async () => {
  stubApi(
    routes(
      doctor([
        check("database", "ok", "At schema revision 0031."),
        check(
          "backups",
          "warn",
          "No nightly copy yet; 0 nightly and 1 before an upgrade.",
          "Look in the hub's log for why the copy failed.",
        ),
        check(
          "source store-1",
          "fail",
          "It did not answer within 20 seconds.",
          "Open it on the Hosts page to test it or change how it is reached.",
        ),
        check(
          "model triage",
          "warn",
          "The month's cap is reached.",
          "Raise the cap in Settings, Spending if the month should go on.",
        ),
        check("heartbeat", "ok", "Not set."),
      ]),
    ),
  );
  render(<Status />);
  await screen.findByRole("heading", {
    level: 1,
    name: "One check failed: source store-1.",
  });
  expect(rows().map((row) => row.querySelector(".state")?.textContent)).toEqual(
    ["Source store-1", "Backups", "Model triage", "Database", "Heartbeat"],
  );
  const [failed, backups, model, database] = rows() as [
    HTMLElement,
    HTMLElement,
    HTMLElement,
    HTMLElement,
  ];
  expect(failed.querySelector(".state")).toHaveClass("s-serious");
  expect(within(failed).getByText("Failed.")).toBeVisible();
  expect(
    within(failed).getByText(
      "Open it on the Hosts page to test it or change how it is reached.",
    ),
  ).toBeInTheDocument();
  expect(within(failed).getByRole("link", { name: "Hosts" })).toHaveAttribute(
    "href",
    "/hosts",
  );
  expect(backups.querySelector(".state")).toHaveClass("s-needs");
  expect(within(backups).getByText("Warning.")).toBeVisible();
  expect(within(backups).queryByRole("link")).not.toBeInTheDocument();
  // The fix names the page that mends it, which is not the check's own.
  expect(within(model).getByRole("link", { name: "Spending" })).toHaveAttribute(
    "href",
    "/settings/spending",
  );
  expect(within(database).queryByRole("link")).not.toBeInTheDocument();
});

test("the heading counts the failures and names the first of them", async () => {
  stubApi(
    routes(
      doctor([
        check("source a", "fail"),
        check("channel b", "fail"),
        check("heartbeat", "warn"),
      ]),
    ),
  );
  const first = render(<Status />);
  await screen.findByRole("heading", {
    level: 1,
    name: "2 checks failed: source a and channel b.",
  });
  first.unmount();

  stubApi(
    routes(
      doctor([
        check("source a", "fail"),
        check("source b", "fail"),
        check("source c", "fail"),
        check("source d", "fail"),
        check("source e", "fail"),
      ]),
    ),
  );
  render(<Status />);
  await screen.findByRole("heading", {
    level: 1,
    name: "5 checks failed: source a, source b, source c and 2 more.",
  });
});

test("warnings alone leave the hub healthy, and are counted", async () => {
  stubApi(routes(doctor([check("heartbeat", "warn"), check("database")])));
  const one = render(<Status />);
  await screen.findByRole("heading", {
    level: 1,
    name: "The hub is healthy, with one warning.",
  });
  one.unmount();
  stubApi(
    routes(doctor([check("heartbeat", "warn"), check("backups", "warn")])),
  );
  render(<Status />);
  await screen.findByRole("heading", {
    level: 1,
    name: "The hub is healthy, with 2 warnings.",
  });
});

test("a check is linked to the page its fix names, or its own", () => {
  const to = (name: string, fix: string | null = null) =>
    pageOf({ name, status: "ok", summary: "", fix })?.href;
  expect(to("source nas")).toBe("/hosts");
  expect(to("model triage and digest")).toBe("/settings/model");
  expect(to("channel Phone")).toBe("/settings/notifications");
  expect(to("heartbeat")).toBe("/settings/heartbeat");
  expect(to("registration")).toBe("/settings/access");
  expect(to("addresses")).toBe("/settings/access");
  expect(to("database size")).toBe("/settings/watching");
  expect(to("database")).toBeUndefined();
  expect(to("data directory")).toBeUndefined();
  expect(to("secret key")).toBeUndefined();
  expect(to("sign-in")).toBeUndefined();
  expect(to("backups")).toBeUndefined();
  expect(to("free space")).toBeUndefined();
  expect(
    to("model digest", "Raise the cap in Settings, Spending if you wish."),
  ).toBe("/settings/spending");
  expect(
    to("addresses", "connectors are then allowed in Settings, Access."),
  ).toBe("/settings/access");
});

test("text from the hub and its hosts is shown as text", async () => {
  stubApi(
    routes(
      doctor([
        check("source <b>nas</b>", "fail", "<i>It broke</i>", "<u>x</u>"),
      ]),
    ),
  );
  render(<Status />);
  await screen.findByText("<i>It broke</i>");
  const [row] = rows() as [HTMLElement];
  expect(row.querySelector("b:not(.set-flag), i:not(.mark), u")).toBeNull();
  expect(row).toHaveTextContent("Source <b>nas</b>");
});

test("while the checks are read the page says so", () => {
  stubApi(routes({ hang: true }));
  render(<Status />);
  expect(
    screen.getByRole("heading", { level: 1, name: "Status" }),
  ).toBeVisible();
  const reading = screen.getByRole("status");
  expect(reading).toHaveTextContent("Reading the hub's checks.");
  // Said to a screen reader; the eye sees the list's rows held.
  expect(reading).toHaveClass("sr");
  expect(reading.closest(".held")).toHaveAttribute("aria-busy", "true");
});

test("opened again, the checks are the last ones at once, with the time they were made", async () => {
  pinClock();
  stubApi(routes(doctor(HEALTHY)));
  const first = render(<Status />);
  await screen.findByRole("heading", { level: 1, name: "The hub is healthy." });
  first.unmount();

  stubApi(routes({ hang: true }));
  render(<Status />);
  expect(
    screen.getByRole("heading", { level: 1, name: "The hub is healthy." }),
  ).toBeVisible();
  expect(screen.getByText(/These checks were made at 15:20\./)).toBeVisible();
  expect(screen.queryByText("Reading the hub's checks.")).toBeNull();
});

test("checks that could not be read are asked for again", async () => {
  const fetched = stubApi(
    routes([
      { status: 500, body: { detail: "The hub could not answer." } },
      doctor(HEALTHY),
    ]),
  );
  render(<Status />);
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The hub could not answer.",
  );
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  await screen.findByRole("heading", {
    level: 1,
    name: "The hub is healthy.",
  });
  expect(fetched.to("GET /api/doctor")).toHaveLength(2);
});

test("a hub that has not finished a pass says so, and one that cannot list its runs says nothing of them", async () => {
  pinClock();
  stubApi(
    routes(doctor(HEALTHY), {
      "GET /api/diagnostics": { body: { runs: [] } },
    }),
  );
  const none = render(<Status />);
  await screen.findByText(
    "Version 0.1.0.dev0. No pass has finished yet. These checks were made at 15:20.",
  );
  none.unmount();
  // Another session, which has kept nothing of the first.
  forgetKept();
  stubApi(
    routes(doctor(HEALTHY), {
      "GET /api/diagnostics": { status: 500 },
      "GET /api/health": { status: 500 },
    }),
  );
  render(<Status />);
  await screen.findByText("These checks were made at 15:20.");
});

test("the checks are read again after each of the hub's reads and on focus, keeping what is shown if that fails", async () => {
  const fetched = stubApi(
    routes([
      doctor(HEALTHY),
      doctor([check("source nas", "fail", "It could not be read.")]),
      { status: 500 },
    ]),
  );
  const timing = (lastMs: number) => ({ lastMs, nextMs: null, intervalS: 300 });
  const view = render(
    <RunContext.Provider value={timing(1)}>
      <Status />
    </RunContext.Provider>,
  );
  await screen.findByRole("heading", { level: 1, name: "The hub is healthy." });
  view.rerender(
    <RunContext.Provider value={timing(2)}>
      <Status />
    </RunContext.Provider>,
  );
  await screen.findByRole("heading", {
    level: 1,
    name: "One check failed: source nas.",
  });
  fireEvent.focus(window);
  await waitFor(() => {
    expect(fetched.to("GET /api/doctor")).toHaveLength(3);
  });
  expect(
    screen.getByRole("heading", {
      level: 1,
      name: "One check failed: source nas.",
    }),
  ).toBeVisible();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});
