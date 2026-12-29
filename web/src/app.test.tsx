import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/preact";
import { expect, test } from "vitest";

import { App, attentionWait } from "./app";
import { keep, kept } from "./kept";
import {
  authState,
  deletedClassesIn,
  fill,
  healthy,
  press,
  signedInRoutes,
  pickerSources,
  stubApi,
} from "./test-helpers";

test("says so when the hub cannot be reached", async () => {
  stubApi({});
  render(<App />);
  expect(
    await screen.findByText("The hub is not responding"),
  ).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
});

test("a hub that does not answer is out of reach, which is said in red", async () => {
  stubApi({});
  render(<App />);
  const said = await screen.findByText("The hub is not responding");
  expect(said).toHaveClass("state", "s-serious");
  expect(said.querySelector(".mark")).toHaveAttribute("aria-hidden", "true");
  expect(screen.getByRole("status")).toHaveTextContent(
    "The hub is not responding",
  );
});

test("the unavailable screen stands alone: the mark and the name, then one panel", async () => {
  stubApi({});
  render(<App />);
  const said = await screen.findByText("The hub is not responding");
  const main = screen.getByRole("main");
  expect(main).toHaveClass("gate");
  // The name is the screen's heading, since it has no other.
  expect(screen.getByRole("heading", { level: 1, name: "Panoptes" })).toBe(
    main.querySelector(".gate-brand .gate-name"),
  );
  const panel = said.closest(".panel") as HTMLElement;
  expect(panel).toHaveClass("gate-panel");
  expect(
    within(panel).getByRole("button", { name: "Try again" }),
  ).not.toHaveClass("primary");
  expect(screen.queryByRole("navigation")).toBeNull();
  expect(screen.queryByRole("banner")).toBeNull();
  expect(deletedClassesIn()).toEqual([]);
});

test("the mark's disc is amber on the unavailable screen, where the hub needs its owner", async () => {
  stubApi({});
  render(<App />);
  await screen.findByText("The hub is not responding");
  const mark = document.querySelector("svg.gate-mark");
  expect(mark).toHaveClass("needs");
  expect(mark?.querySelector("circle.disc")).not.toBeNull();
});

test("a hub that answers but cannot say who is signed in needs its owner, in amber, and gives its version", async () => {
  stubApi({
    "GET /api/auth/state": { status: 500, body: { detail: "Internal error" } },
    "GET /api/health": healthy,
  });
  render(<App />);
  expect(
    await screen.findByText("The hub could not say who is signed in."),
  ).toHaveClass("state", "s-needs");
  expect(await screen.findByText("0.1.0.dev0")).toBeInTheDocument();
});

test("while the hub is asked who is signed in, the screen says so under the mark", async () => {
  stubApi({
    "GET /api/auth/state": { hang: true },
    "GET /api/health": healthy,
  });
  render(<App />);
  const said = await screen.findByText("Checking the hub.");
  expect(said).toHaveAttribute("role", "status");
  expect(said.closest("main")).toHaveClass("gate");
  expect(document.querySelector("svg.gate-mark")).not.toHaveClass("needs");
  expect(deletedClassesIn()).toEqual([]);
});

test("says so when the hub is up but cannot read its database", async () => {
  stubApi({
    "GET /api/auth/state": { status: 500, body: { detail: "Internal error" } },
    "GET /api/health": {
      status: 503,
      body: {
        status: "degraded",
        version: "0.1.0.dev0",
        checks: { database: "error" },
      },
    },
  });
  render(<App />);
  expect(
    await screen.findByText(
      "The hub is running, but its database is unavailable",
    ),
  ).toHaveClass("state", "s-needs");
});

test("try again reads the state once more", async () => {
  stubApi({
    "GET /api/auth/state": [{ status: 502 }, authState({ account: false })],
    "GET /api/health": { status: 502 },
  });
  render(<App />);
  await screen.findByRole("button", { name: "Try again" });
  press("Try again");
  expect(
    await screen.findByRole("heading", { name: "Create the owner's account" }),
  ).toBeInTheDocument();
});

test("an account that is signed out gets the sign-in form", async () => {
  stubApi({ "GET /api/auth/state": authState() });
  render(<App />);
  expect(
    await screen.findByRole("button", { name: "Sign in" }),
  ).toBeInTheDocument();
});

test("a 401 from a protected call returns to sign-in", async () => {
  const fetched = stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": [
      authState({ signed_in: true, csrf: "token-session" }),
      authState({ csrf: "token-after" }),
    ],
    "GET /api/settings/pipeline": {
      status: 401,
      body: { detail: "Sign in first." },
    },
  });
  render(<App />);
  expect(
    await screen.findByRole("button", { name: "Sign in" }),
  ).toBeInTheDocument();
  expect(screen.getByRole("status")).toHaveTextContent(
    "Your session has ended. Sign in again.",
  );
  expect(fetched.to("GET /api/auth/state")).toHaveLength(2);
});

test("sign out everywhere posts and returns to sign-in", async () => {
  const fetched = stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": [
      authState({ signed_in: true, csrf: "token-session" }),
      authState({ csrf: "token-after" }),
    ],
    "POST /api/auth/sign-out-everywhere": { status: 204 },
  });
  window.history.replaceState(null, "", "/settings/account");
  render(<App />);
  await screen.findByRole("heading", { name: "Sign out" });
  press("Sign out everywhere");
  expect(
    await screen.findByRole("button", { name: "Sign in" }),
  ).toBeInTheDocument();
  const [call] = fetched.to("POST /api/auth/sign-out-everywhere");
  expect(call?.headers.get("X-CSRF-Token")).toBe("token-session");
  expect(fetched.to("GET /api/auth/state")).toHaveLength(2);
});

test("sign out posts and returns to sign-in", async () => {
  const fetched = stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": [
      authState({ signed_in: true }),
      authState({ csrf: "token-after" }),
    ],
    "POST /api/auth/sign-out": { status: 204 },
  });
  window.history.replaceState(null, "", "/settings/account");
  render(<App />);
  await screen.findByRole("heading", { name: "Sign out" });
  press("Sign out");
  expect(
    await screen.findByRole("button", { name: "Sign in" }),
  ).toBeInTheDocument();
  expect(fetched.to("POST /api/auth/sign-out")).toHaveLength(1);
});

test("sign out empties what the pages kept, even under the same token", async () => {
  stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": [
      authState({ signed_in: true }),
      authState({ signed_in: false }),
    ],
    "POST /api/auth/sign-out": { status: 204 },
  });
  window.history.replaceState(null, "", "/settings/account");
  render(<App />);
  await screen.findByRole("heading", { name: "Sign out" });
  keep("/api/things", { n: 1 });
  press("Sign out");
  await screen.findByRole("button", { name: "Sign in" });
  expect(kept("/api/things")).toBeUndefined();
});

// What the Tuning page reads of its own, on any of its tabs.
const TUNING_ROUTES = {
  "GET /api/tuning": {
    body: {
      counts: {
        suggestions: 0,
        facts: 0,
        rules: 0,
        severity: 0,
        quiet_hours: 0,
        routines: 0,
        learning: 0,
      },
      today: { candidates: 0, ignored: 0 },
    },
  },
  "GET /api/diagnostics/noise": { body: { days: 30, sources: [] } },
  "GET /api/ignore-rules": { body: { rules: [] } },
};

function signedInAt(path: string) {
  window.history.replaceState(null, "", path);
  return stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": authState({ signed_in: true }),
  });
}

test("each page the app knows opens inside the shell", async () => {
  for (const [path, title, tab] of [
    ["/issues", "Issues", "Issues"],
    ["/logs", "Logs", "Logs"],
    ["/digests", "Digests", "Digests"],
    ["/tuning", "Tuning", "Tuning"],
    ["/tuning/rules", "Tuning", "Ignore rules · Tuning"],
  ] as const) {
    window.history.replaceState(null, "", path);
    stubApi(
      signedInRoutes({
        "GET /api/sources/streams": pickerSources(),
        "GET /api/issues": {
          body: {
            issues: [],
            next: null,
            folds: [],
            totals: { open: 0, hosts: 0, needs: 0, can_wait: 0 },
          },
        },
        "GET /api/digests": { body: { digests: [] } },
        ...TUNING_ROUTES,
      }),
    );
    const { unmount } = render(<App />);
    expect(
      await screen.findByRole("heading", { level: 1, name: title }),
    ).toBeInTheDocument();
    expect(screen.queryByText("Arrives in a later version.")).toBeNull();
    expect(document.title).toBe(`${tab} · Panoptes`);
    unmount();
  }
});

test("unknown paths show No such page inside the shell", async () => {
  signedInAt("/nowhere/at/all");
  render(<App />);
  expect(
    await screen.findByRole("heading", { level: 1, name: "No such page" }),
  ).toBeInTheDocument();
  expect(
    screen.getByText(/There is no page at this address/).closest(".panel"),
  ).toContainElement(screen.getByRole("heading", { level: 1 }));
  expect(
    screen.getByRole("link", { name: "Go to Today" }).closest(".panel"),
  ).not.toBeNull();
  expect(document.title).toBe("No such page · Panoptes");
  expect(screen.getByRole("link", { name: "Go to Today" })).toHaveAttribute(
    "href",
    "/",
  );
  expect(deletedClassesIn()).toEqual([]);
  const side = screen.getByRole("banner");
  expect(within(side).getByRole("link", { name: "Today" })).toBeVisible();
  expect(
    within(side).queryByRole("link", { current: "page" }),
  ).not.toBeInTheDocument();
  fireEvent.click(within(side).getByRole("link", { name: "Today" }));
  expect(
    await screen.findByRole("heading", { level: 1, name: "Today" }),
  ).toBeInTheDocument();
  expect(window.location.pathname).toBe("/");
});

test("signed out, every path shows sign-in", async () => {
  for (const path of ["/", "/issues/42", "/settings/account", "/nowhere"]) {
    window.history.replaceState(null, "", path);
    stubApi({ "GET /api/auth/state": authState() });
    const { unmount } = render(<App />);
    expect(
      await screen.findByRole("heading", { level: 1, name: "Sign in" }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("navigation", { name: "Pages" }),
    ).not.toBeInTheDocument();
    // The address is kept, so that signing in opens the page that was asked for.
    expect(window.location.pathname).toBe(path);
    unmount();
  }
});

test("a sign-in after sign-out sends the new CSRF token", async () => {
  const fetched = stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": [
      authState({ signed_in: true, csrf: "token-session" }),
      authState({ csrf: "token-after-sign-out" }),
      authState({ signed_in: true, csrf: "token-second-session" }),
    ],
    "POST /api/auth/sign-out": { status: 204 },
    "POST /api/auth/sign-in": {
      body: { csrf: "token-second-session", recovery_codes_left: 10 },
    },
  });
  window.history.replaceState(null, "", "/settings/account");
  render(<App />);
  fireEvent.click(await screen.findByRole("button", { name: "Sign out" }));
  await screen.findByRole("heading", { level: 1, name: "Sign in" });
  fill("User name", "owner");
  fill("Password", "a long synthetic passphrase");
  fill("Code from your authenticator", "123456");
  press("Sign in");
  await screen.findByRole("heading", {
    level: 1,
    name: "Account and security",
  });
  expect(
    fetched.to("POST /api/auth/sign-out")[0]?.headers.get("X-CSRF-Token"),
  ).toBe("token-session");
  expect(
    fetched.to("POST /api/auth/sign-in")[0]?.headers.get("X-CSRF-Token"),
  ).toBe("token-after-sign-out");
});

test("several refusals at once read the sign-in state only once more", async () => {
  window.history.replaceState(null, "", "/settings/watching");
  const fetched = stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": [
      authState({ signed_in: true }),
      authState({ csrf: "token-after" }),
    ],
    "GET /api/settings/pipeline": {
      status: 401,
      body: { detail: "Sign in first." },
    },
  });
  render(<App />);
  await screen.findByRole("heading", { level: 1, name: "Sign in" });
  expect(fetched.to("GET /api/settings/pipeline").length).toBeGreaterThan(1);
  expect(fetched.to("GET /api/auth/state")).toHaveLength(2);
});

test("the old sources address opens the Hosts page at its new address", async () => {
  stubApi(
    signedInRoutes({
      "GET /api/sources": { body: { sources: [] } },
    }),
  );
  window.history.replaceState(null, "", "/settings/sources");
  const before = window.history.length;
  render(<App />);
  expect(
    await screen.findByRole("heading", { level: 1, name: "Hosts" }),
  ).toBeInTheDocument();
  expect(window.location.pathname).toBe("/hosts");
  expect(window.history.length).toBe(before);
  expect(screen.getByRole("link", { name: "Hosts" })).toHaveAttribute(
    "aria-current",
    "page",
  );
});

test.each([
  ["/learning", "/tuning", "Suggestions"],
  ["/ignore-rules", "/tuning/rules", "Ignore rules"],
] as const)(
  "the old address %s opens Tuning at %s, in place of its entry in the history",
  async (old, now, tab) => {
    stubApi(signedInRoutes(TUNING_ROUTES));
    window.history.replaceState(null, "", old);
    const before = window.history.length;
    render(<App />);
    expect(
      await screen.findByRole("heading", { level: 1, name: "Tuning" }),
    ).toBeInTheDocument();
    expect(window.location.pathname).toBe(now);
    expect(window.history.length).toBe(before);
    expect(screen.getByRole("link", { name: "Tuning" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    expect(
      within(screen.getByRole("navigation", { name: "Tuning" })).getByRole(
        "link",
        { current: "page" },
      ),
    ).toHaveTextContent(tab);
  },
);

test("an old address keeps its query and its hash on the way", async () => {
  stubApi(signedInRoutes(TUNING_ROUTES));
  window.history.replaceState(null, "", "/ignore-rules?source=3#rule-7");
  render(<App />);
  await screen.findByRole("region", { name: "Ignore rules" });
  const { pathname, search, hash } = window.location;
  expect(pathname + search + hash).toBe("/tuning/rules?source=3#rule-7");
});

test("an address under Tuning that names no tab is no page", async () => {
  for (const path of ["/tuning/nowhere", "/tuning/suggestions"]) {
    stubApi(signedInRoutes(TUNING_ROUTES));
    window.history.replaceState(null, "", path);
    const { unmount } = render(<App />);
    expect(
      await screen.findByRole("heading", { level: 1, name: "No such page" }),
    ).toBeInTheDocument();
    unmount();
  }
});

test("Today is the frame's name for the first page, and the digests are part of it", async () => {
  stubApi(signedInRoutes({ "GET /api/digests": { body: { digests: [] } } }));
  window.history.replaceState(null, "", "/digests");
  render(<App />);
  await screen.findByRole("heading", { level: 1, name: "Digests" });
  const today = screen.getByRole("link", { name: "Today" });
  expect(today).toHaveAttribute("href", "/");
  expect(today).toHaveAttribute("aria-current", "page");
  expect(
    screen.getAllByRole("link", { current: "page" }).map((l) => l.textContent),
  ).toEqual(["Today"]);
});

test("a page that does not fill the frame sits in the page box inside the frame's main", async () => {
  signedInAt("/nowhere/at/all");
  render(<App />);
  const heading = await screen.findByRole("heading", {
    level: 1,
    name: "No such page",
  });
  const main = screen.getByRole("main");
  expect(main).toHaveClass("main");
  expect(main.firstElementChild).toHaveClass("page");
  expect(main.firstElementChild).toContainElement(heading);
});

test("the app shows the words of whatever carries a tooltip, on every screen", async () => {
  stubApi({});
  render(<App />);
  await screen.findByText("The hub is not responding");
  const cell = document.createElement("i");
  cell.dataset.tip = "14:00. 3 seen";
  document.body.appendChild(cell);
  fireEvent.mouseOver(cell);
  expect(document.querySelector(".tip")).toHaveTextContent("14:00. 3 seen");
  cell.remove();
});

function attention(things: number, suggestions = 0, needs = things) {
  return {
    body: {
      needs,
      things,
      suggestions,
      last_run_ms: 1_000,
      next_run_ms: 301_000,
      interval_seconds: 300,
    },
  };
}

function svgIcon(): string | null {
  return (
    document.head
      .querySelector('link[rel="icon"][type="image/svg+xml"]')
      ?.getAttribute("href") ?? null
  );
}

test("opened on a page that reads no needs, the icon, title and Issues count follow the attention route", async () => {
  window.history.replaceState(null, "", "/settings");
  stubApi(
    signedInRoutes({ "GET /api/attention": [attention(2), attention(0)] }),
  );
  render(<App />);
  await waitFor(() => {
    expect(svgIcon()).toBe("/favicon-attention.svg");
  });
  expect(document.title.startsWith("(2) ")).toBe(true);
  expect(document.querySelector(".pillnav .n.hot")).toHaveTextContent("2");
  // Coming back to the tab reads it again.
  fireEvent.focus(window);
  await waitFor(() => {
    expect(svgIcon()).toBe("/favicon.svg");
  });
  expect(document.title.startsWith("(")).toBe(false);
  expect(document.querySelector(".pillnav .n.hot")).toBeNull();
});

test("the Issues count is of things, as the verdict counts them, not of issues", async () => {
  window.history.replaceState(null, "", "/settings");
  // Three issues that began together are one thing to see to.
  stubApi(signedInRoutes({ "GET /api/attention": attention(1, 0, 3) }));
  render(<App />);
  await waitFor(() => {
    expect(document.querySelector(".pillnav .n.hot")).toHaveTextContent("1");
  });
  expect(document.title.startsWith("(1) ")).toBe(true);
});

test("the attention read's suggestions show beside Tuning and leave the Issues count alone", async () => {
  window.history.replaceState(null, "", "/settings");
  stubApi(signedInRoutes({ "GET /api/attention": attention(0, 3) }));
  render(<App />);
  expect(
    await screen.findByRole("link", { name: "Tuning 3 suggestions" }),
  ).toBeInTheDocument();
  expect(document.querySelector(".pillnav .n.hot")).toBeNull();
  expect(svgIcon()).toBe("/favicon.svg");
});

test("a failed attention read keeps what was shown", async () => {
  window.history.replaceState(null, "", "/settings");
  stubApi(
    signedInRoutes({
      "GET /api/attention": [attention(1), { status: 500, body: {} }],
    }),
  );
  render(<App />);
  await waitFor(() => {
    expect(svgIcon()).toBe("/favicon-attention.svg");
  });
  fireEvent.focus(window);
  await new Promise((resolve) => setTimeout(resolve, 20));
  expect(svgIcon()).toBe("/favicon-attention.svg");
});

test("the bar reads again just after the hub's next read, and backs off while it is late", () => {
  const body = { last_run_ms: 0, next_run_ms: 100_000, interval_seconds: 300 };
  expect(attentionWait(body, 40_000, 0)).toBe(65_000);
  // Late: 5 s, then doubling, never past the interval.
  expect(attentionWait(body, 200_000, 0)).toBe(5_000);
  expect(attentionWait(body, 200_000, 3)).toBe(40_000);
  expect(attentionWait(body, 200_000, 10)).toBe(300_000);
  expect(attentionWait({ ...body, next_run_ms: null }, 0, 0)).toBe(300_000);
});

test("/issues/review is the review page, not an issue", async () => {
  window.history.replaceState(null, "", "/issues/review");
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/sources/streams": pickerSources(),
      "GET /api/issues": {
        body: { issues: [], next: null, folds: [], totals: { open: 0 } },
      },
    }),
  );
  render(<App />);
  expect(
    await screen.findByRole("heading", {
      level: 1,
      name: "Review suggestions",
    }),
  ).toBeInTheDocument();
  expect(document.title).toBe("Review suggestions · Panoptes");
  expect(fetched.to("GET /api/issues/review")).toEqual([]);
  const bar = screen.getByRole("banner");
  expect(within(bar).getByRole("link", { current: "page" })).toHaveTextContent(
    "Issues",
  );
});

test("before setup is finished the account page stands alone, with the way back to setup", async () => {
  stubApi({
    "GET /api/health": healthy,
    "GET /api/auth/state": authState({
      signed_in: true,
      setup_complete: false,
      via: "password",
    }),
    "GET /api/account/passkeys": { body: { passkeys: [], possible: false } },
  });
  window.history.replaceState(null, "", "/settings/account");
  render(<App />);
  const heading = await screen.findByRole("heading", {
    level: 1,
    name: "Account and security",
  });
  expect(document.title).toBe("Account and security · Panoptes");
  const main = screen.getByRole("main");
  expect(main).toHaveClass("gate");
  expect(main).toContainElement(heading);
  expect(main.firstElementChild).toHaveClass("gate-col", "page");
  expect(screen.getByRole("link", { name: "Back to setup" })).toHaveAttribute(
    "href",
    "/",
  );
  expect(screen.queryByRole("navigation")).toBeNull();
  expect(deletedClassesIn()).toEqual([]);
});
