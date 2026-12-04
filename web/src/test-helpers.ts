import { fireEvent, screen, within } from "@testing-library/preact";
import { vi } from "vitest";

// A reply with hang never comes: the request waits until it is aborted. One
// with after comes once that promise settles. One with text is a file, not
// JSON, with the headers given.
export type Reply = {
  status?: number;
  body?: unknown;
  hang?: boolean;
  after?: Promise<unknown>;
  text?: string;
  headers?: Record<string, string>;
};
export type Call = {
  method: string;
  path: string;
  body: unknown;
  headers: Headers;
};
type Route = Reply | Reply[] | ((call: Call) => Reply);

export type AuthState = {
  account: boolean;
  signed_in: boolean;
  setup_complete: boolean;
  csrf: string;
  passkey: boolean;
  passkeys_possible: boolean;
  via: "password" | "passkey" | "proxy" | null;
  proxy_mismatch: string | null;
};

export function authState(overrides: Partial<AuthState> = {}): Reply {
  return {
    body: {
      account: true,
      signed_in: false,
      setup_complete: true,
      csrf: "token-signed-out",
      passkey: false,
      passkeys_possible: false,
      via: null,
      proxy_mismatch: null,
      ...overrides,
    },
  };
}

/**
 * Gives the page a browser that has WebAuthn, in a secure context, with the
 * two ceremonies as mocks. test-setup takes the navigator's parts away again.
 */
export function stubPasskeys(
  ceremonies: { create?: unknown; get?: unknown } = {},
) {
  const create = vi.fn(() => Promise.resolve(ceremonies.create ?? null));
  const get = vi.fn(() => Promise.resolve(ceremonies.get ?? null));
  vi.stubGlobal("PublicKeyCredential", function PublicKeyCredential() {});
  vi.stubGlobal("isSecureContext", true);
  Object.defineProperty(navigator, "credentials", {
    value: { create, get },
    configurable: true,
  });
  return { create, get };
}

export function stubUserAgent(userAgent: string, maxTouchPoints = 0) {
  Object.defineProperty(navigator, "userAgent", {
    value: userAgent,
    configurable: true,
  });
  Object.defineProperty(navigator, "maxTouchPoints", {
    value: maxTouchPoints,
    configurable: true,
  });
}

// A Thursday afternoon in this machine's own zone. What counts the hours of a
// day so far, or lays an axis on round hours, reads differently just after
// midnight than at noon, so a test of it pins the clock here. The clock still
// moves, so that waiting for the page works as it does on a real one.
export const AFTERNOON = new Date(2026, 11, 3, 15, 30).getTime();

export function pinClock(at: number = AFTERNOON): void {
  vi.useFakeTimers({ toFake: ["Date"], shouldAdvanceTime: true });
  vi.setSystemTime(at);
}

export const healthy: Reply = {
  body: { status: "ok", version: "0.1.0.dev0", checks: { database: "ok" } },
};

/**
 * Stands in for fetch, one entry per "METHOD /path". A path with a query is
 * answered by its own entry, or else by the entry for the path without it. A
 * list of replies is answered in turn, the last one repeating. A request
 * nothing answers fails the test by rejecting, and is recorded.
 */
export function stubApi(routes: Record<string, Route>) {
  const calls: Call[] = [];
  const unanswered: string[] = [];
  const turns = new Map<string, number>();
  vi.stubGlobal(
    "fetch",
    vi.fn((input: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      const key = `${method} ${input}`;
      const call: Call = {
        method,
        path: input,
        body:
          typeof init?.body === "string" ? JSON.parse(init.body) : undefined,
        headers: new Headers(init?.headers),
      };
      calls.push(call);
      // Turns are counted for the route that answers, so that a query that
      // moves with the clock, as the overview's first hour does, still takes
      // its replies in order rather than starting them again.
      const routeKey = key in routes ? key : (key.split("?")[0] ?? key);
      const route = routes[routeKey];
      if (route === undefined) {
        unanswered.push(key);
        return Promise.reject(new TypeError(`nothing stubbed for ${key}`));
      }
      let reply: Reply;
      if (typeof route === "function") {
        reply = route(call);
      } else if (Array.isArray(route)) {
        const turn = turns.get(routeKey) ?? 0;
        turns.set(routeKey, turn + 1);
        reply = route[Math.min(turn, route.length - 1)] ?? {};
      } else {
        reply = route;
      }
      if (reply.hang === true) {
        return new Promise<Response>((_, reject) => {
          init?.signal?.addEventListener("abort", () => {
            reject(new DOMException("The request was aborted.", "AbortError"));
          });
        });
      }
      const status = reply.status ?? 200;
      const body =
        status === 204
          ? null
          : reply.text !== undefined
            ? reply.text
            : reply.body === undefined
              ? null
              : JSON.stringify(reply.body);
      const response = () =>
        new Response(body, {
          status,
          headers: {
            "Content-Type":
              reply.text === undefined
                ? "application/json"
                : "application/yaml; charset=utf-8",
            ...reply.headers,
          },
        });
      return reply.after === undefined
        ? Promise.resolve(response())
        : reply.after.then(response);
    }),
  );
  return {
    calls,
    unanswered,
    to(key: string): Call[] {
      return calls.filter(
        (c) =>
          `${c.method} ${c.path}` === key ||
          `${c.method} ${c.path.split("?")[0] ?? ""}` === key,
      );
    },
  };
}

export function fill(label: string, value: string) {
  fireEvent.input(screen.getByLabelText(label), { target: { value } });
}

export function press(name: string | RegExp) {
  fireEvent.click(screen.getByRole("button", { name }));
}

// The sentence of the save bar whose button has this label, failing the test
// when the button is not in one or its form has another filled button.
export function saveSentence(label = "Save changes"): string {
  const button = screen.getByRole("button", { name: label });
  const bar = button.closest<HTMLElement>(".save-bar");
  if (bar === null) throw new Error(`${label} is not in a save bar`);
  const form = bar.closest("form");
  if (form?.querySelectorAll(".btn.primary").length !== 1) {
    throw new Error(`${label} is not the one filled button of its form`);
  }
  return within(bar).getByRole("status").textContent;
}

// The classes whose rules the redesign deleted; no element may carry one.
export const DELETED_CLASSES = [
  "badge",
  "card",
  "card-group",
  "setup-card",
  "banner",
  "pipe",
  "feed",
  "side",
  "columns",
  "col",
  "filters",
  "panel-actions",
  "form-actions",
  "wait",
  "row",
  "toggle",
  // The Issues page's rows before the ledger.
  "irow",
  "irow-item",
  "irow-words",
  "headline",
  "tmpl",
  "row-actions",
  "sug",
  "sug-wrap",
  "fold-row",
  "fold-item",
  "tw",
  "nested",
  "rest",
  // A fold's members before they were lines.
  "lfold-rest",
  "ig-line",
  "ig-more",
  "ig-unread",
  // The Issues page's tools before its head and toolbar line.
  "issue-tools",
  "more-filters",
  "lrow-glyph",
  // The top bar and its Menu sheet, before the sidebar.
  "topbar",
  "topbar-in",
  "topbar-label",
  "menu-button",
  "sheet",
  "sheet-head",
  "read-label",
  "settings-link",
  // The overview before its timeline: the Lanes and List switch, the lanes,
  // the list of hosts, the needs table and the funnel.
  "view-switch",
  "lanes",
  "lane-head",
  "cross-layer",
  "host-row",
  "host-axis",
  "host-list",
  "spark",
  "overview-issues",
  "foot-link",
  "funnel",
  "stages",
  "boundary",
  // The Issues page before the list on a time axis and the table: its head,
  // filter sentence and band, the ledger's rows, folds and opened wells, the
  // host cards and their mini lanes, and the bar of ticked rows.
  "ihead",
  "ihead-jumps",
  "ihead-since",
  "itools",
  "ifind",
  "searchbox",
  "add-filter",
  "filters-toggle",
  "topic-filter",
  "suggest-band",
  "type-chips",
  "igroup",
  "igroups",
  "ig-head",
  "ig-name",
  "lhead",
  "lrow",
  "lrow-main",
  "lrow-words",
  "lrow-suggest",
  "lrow-chev",
  "lrow-undo",
  "lfold-name",
  "lfold-members",
  "lopen",
  "lopen-open",
  "row-check",
  "bulk-bar",
  "bulk-dock",
  "keys-hint",
  "needs-empty",
  "list-foot",
  // The Hosts page before the roster and the chosen host: the watch window,
  // its lanes, ticks and key, the rows opened in place, and the host's own
  // page with its ruled rows.
  "window",
  "win-top",
  "win-title",
  "cells",
  "cells-gap",
  "ticks",
  "lane-key",
  "tile",
  "host-table",
  "host-item",
  "hrow",
  "hrow-h",
  "hrow-open",
  "hrow-err",
  "hrow-do",
  "hrow-boxes",
  "net-group",
  "net",
  "hosts-head",
  "hosts-acts",
  "host-page",
  "host-head",
  "host-line",
  "host-lane",
  "host-foot",
  "host-error",
  "tr",
  "hiss",
  "nm",
  // The Logs page before its sheet: the form of labelled fields, the panel's
  // notes and the well of events with their facts.
  "log-tools",
  "log-meta",
  "log-text",
  "panel-note",
  "filter-actions",
  "form-note",
];

export function deletedClassesIn(root: ParentNode = document): string[] {
  return DELETED_CLASSES.filter((name) => root.querySelector(`.${name}`));
}

// A select that is not the system's: a boxed one is `.select` inside its
// `.select-box`, and one set in a sentence is `.pick` inside its `.pick-box`.
export function selectsOutOfSystem(root: ParentNode = document): string[] {
  return [...root.querySelectorAll("select")]
    .filter((select) => {
      const inline = select.classList.contains("pick");
      const own = inline ? "pick-box" : "select-box";
      return (
        !(inline || select.classList.contains("select")) ||
        !select.parentElement?.classList.contains(own)
      );
    })
    .map((select) => select.id || select.outerHTML.slice(0, 60));
}

type Routes = Parameters<typeof stubApi>[0];

/** Stubs what every signed-in page reads, plus the given routes. */
export function signedInRoutes(routes: Routes): Routes {
  return {
    "GET /api/health": healthy,
    "GET /api/auth/state": authState({
      signed_in: true,
      csrf: "token-session",
    }),
    "GET /api/settings/pipeline": {
      body: { values: { interval_seconds: 300 } },
    },
    // No lanes, so that a page landing on the overview does not read them as
    // failed.
    "GET /api/sources/lanes": {
      body: { first_hour_ms: 0, hours: 24, lanes: [] },
    },
    "GET /api/maintenance": { body: { windows: [] } },
    // Unanswered unless a test answers it, so that the sidebar's own read
    // never overrides what a page reports.
    "GET /api/attention": { hang: true },
    "GET /api/suggestions": {
      body: { open: [], open_total: 0, recent: [], notes: [] },
    },
    "GET /api/quiet-hours": { body: { zone: "UTC", quiet_hours: [] } },
    "GET /api/facts": { body: { facts: [] } },
    "GET /api/stories": { body: { stories: [] } },
    ...routes,
  };
}

// The dashboard as the pickers of streams read it: one source, two streams.
type Listed = {
  id: number;
  name: string;
  kind: string;
  enabled?: boolean;
  learning_until_ms?: number;
  streams: { id: number; name: string; state?: string; gone?: boolean }[];
};

// The pickers' list of sources, from sources written as the dashboard
// describes them, so that a test can say a stream is gone either way.
export function pickerSources(
  sources: unknown[] = [
    {
      id: 1,
      name: "nas",
      network: null,
      kind: "docker_local",
      enabled: true,
      state: "healthy",
      error: null,
      events_per_hour: 0,
      last_read_ms: null,
      open_issues: 0,
      learning_until_ms: 0,
      streams: [
        {
          id: 11,
          name: "app",
          key: "app",
          state: "reading",
          events_per_hour: 0,
          last_event_ms: null,
          open_issues: 0,
          no_logs: null,
        },
        {
          id: 12,
          name: "db",
          key: "db",
          state: "reading",
          events_per_hour: 0,
          last_event_ms: null,
          open_issues: 0,
          no_logs: null,
        },
      ],
    },
  ],
): Reply {
  return {
    body: {
      sources: (sources as Listed[]).map((s) => ({
        id: s.id,
        name: s.name,
        kind: s.kind,
        enabled: s.enabled ?? true,
        learning_until_ms: s.learning_until_ms ?? 0,
        streams: s.streams.map((t) => ({
          id: t.id,
          name: t.name,
          gone: t.gone ?? t.state === "gone",
        })),
      })),
    },
  };
}

// Runs `read` as a page in `zone` would; the zone is read each time a date is
// made, so it takes effect at once.
// Only the zone is put back, so that the caller's own stubs stay.
export function inZone<T>(zone: string, read: () => T): T {
  const before = import.meta.env.TZ as string | undefined;
  vi.stubEnv("TZ", zone);
  try {
    return read();
  } finally {
    vi.stubEnv("TZ", before);
  }
}
