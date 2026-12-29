import { fireEvent, screen, waitFor, within } from "@testing-library/preact";
import { onTestFinished, vi } from "vitest";

import css from "./style.css?raw";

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
// A reply that waits until the test lets it go.
export function held(reply: Reply): { reply: Reply; release: () => void } {
  let release: () => void = () => undefined;
  const after = new Promise<void>((resolve) => {
    release = resolve;
  });
  return { reply: { ...reply, after }, release };
}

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

// Every move of the focus the page makes from now on: the element, and the name
// of the pane in the page at that moment. jsdom lets what the stylesheet hides
// behind a pane take the focus, where a browser does not.
export function focusMoves(): { to: HTMLElement; pane: string | null }[] {
  const moves: { to: HTMLElement; pane: string | null }[] = [];
  const own = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "focus")
    ?.value as (this: HTMLElement, options?: FocusOptions) => void;
  const spy = vi
    .spyOn(HTMLElement.prototype, "focus")
    .mockImplementation(function (this: HTMLElement, options) {
      moves.push({
        to: this,
        pane:
          document.querySelector("aside.pane")?.getAttribute("aria-label") ??
          null,
      });
      own.call(this, options);
    });
  onTestFinished(() => {
    spy.mockRestore();
  });
  return moves;
}

export const healthy: Reply = {
  body: { status: "ok", version: "0.1.0.dev0", checks: { database: "ok" } },
};

const BULK = "POST /api/issues/actions";

// A call as the actions it stands for: one request on many issues is each
// issue's own action, in the order it named them.
export function perIssue(call: Call): string[] {
  if (`${call.method} ${call.path}` !== BULK) {
    return [`${call.method} ${call.path}`];
  }
  const { action, ids } = call.body as { action: string; ids: number[] };
  return ids.map((id) => `POST /api/issues/${String(id)}/${action}`);
}

// The list's action on many, answered from the test's stubs of each issue's
// own action, so that a test of a selection stubs each issue as before and
// only says which request the page sent.
function bulkFrom(
  routes: Record<string, Route>,
  turns: Map<string, number>,
): Route {
  return (call: Call): Reply => {
    const { action, ids } = call.body as { action: string; ids: number[] };
    const results = ids.map((id) => {
      const key = `POST /api/issues/${String(id)}/${action}`;
      const route = routes[key];
      let reply: Reply = { status: 404, body: { detail: "No such issue." } };
      if (typeof route === "function") reply = route(call);
      else if (Array.isArray(route)) {
        const turn = turns.get(key) ?? 0;
        turns.set(key, turn + 1);
        reply = route[Math.min(turn, route.length - 1)] ?? {};
      } else if (route !== undefined) reply = route;
      const body = reply.body as Record<string, unknown> | undefined;
      if ((reply.status ?? 200) >= 400) {
        const detail = body?.detail;
        return {
          id,
          outcome: "failed",
          detail: typeof detail === "string" ? detail : "Failed.",
        };
      }
      return {
        id,
        outcome: body?.changed === false ? "skipped" : "done",
        issue: body,
      };
    });
    return { body: { results } };
  };
}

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
      // moves with the clock, as Today's first hour does, still takes
      // its replies in order rather than starting them again.
      const routeKey = key in routes ? key : (key.split("?")[0] ?? key);
      const route =
        routes[routeKey] ??
        (routeKey === BULK ? bulkFrom(routes, turns) : undefined);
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

// Until a save has settled the bar is held, so its buttons do nothing yet.
export async function barReleased() {
  await waitFor(() => {
    const save = screen.getByRole("button", { name: "Save" });
    if (save.getAttribute("aria-disabled") === "true") {
      throw new Error("The bar is still held.");
    }
  });
}

// What a settings page says of its forms: the bar's sentence while anything is
// not saved, failing the test when there is more than one Save, and else what a
// form's own line says, "Saved." or nothing. `part` names the section of the
// form, on a page with several.
export function saveSentence(part?: string): string {
  const bar = screen.queryByRole("region", { name: "Unsaved changes" });
  if (bar !== null) {
    screen.getByRole("button", { name: "Save" });
    return within(bar).getByText(/not saved yet$/).textContent;
  }
  const place =
    part === undefined
      ? document.body
      : screen.getByRole("region", { name: part });
  const lines = place.querySelectorAll(".save-said");
  if (lines.length !== 1) {
    throw new Error(`${String(lines.length)} forms say whether they are saved`);
  }
  return lines[0]?.textContent ?? "";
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
  // The first top bar and its Menu sheet, before the sidebar.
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
  // The pages before the redesign of December 2026 and the frame of the
  // screens outside them, whose rules its sweep removed.
  ...`
    act activity agent-details all aside assess assess-now assess-stale
    assignment auth auth-brand auth-card auth-col auth-foot auth-mark
    auth-notice badges band bar bare-bar bare-bar-in bare-label baseline
    bulk-actions channel channel-head channel-meta channel-name channels
    chart check chosen-acts chosen-empty chosen-lines chosen-pill
    chosen-say chosen-top chosen-trail chosen-type client-id code
    code-body code-h confirm confirm-row connect connect-facts crumbs d
    decided deliveries digest-items digest-summary digest-what digests dim
    drawing empty ended fact facts figures fill fingerprint go h
    has-errors heartbeat-last heartbeat-test here history host hosts-page
    hp-acts hp-add hp-adding hp-aside hp-boxes hp-changes hp-chip hp-chips
    hp-conn hp-day hp-days hp-dir hp-dots hp-empty hp-err hp-facts hp-gap
    hp-gone hp-group hp-h hp-h-top hp-head hp-host hp-kind hp-last hp-mnt
    hp-note hp-notes hp-num hp-plain hp-reach hp-roster hp-routine
    hp-routine-edit hp-routine-name hp-routines hp-sec hp-split hp-st
    hp-state hp-sum hp-svc hp-table hp-tablewrap hp-tail hp-top hp-track
    hp-two hp-week hub-down il-acts il-aside il-ask il-axis il-chev
    il-chip il-chips il-code il-controls il-counts il-detail il-earlier
    il-empty il-failed il-foot il-grid3 il-group il-group-head il-head
    il-inside il-keys il-keys-toggle il-lab il-lanes-more il-ledger
    il-link il-loading il-member il-members il-meta il-mnt il-more
    il-more-acts il-n il-narrow il-none il-now il-on il-part il-pin
    il-pulse il-review il-say il-search il-span il-t il-tail il-tick
    il-track il-trail il-type il-unit il-units il-why il-words intro issue
    issue-actions issue-cols issue-head issue-list issue-main issue-page
    issue-sample issue-side it-bulk it-close it-dir it-drawer it-empty
    it-grp it-issue it-num it-open it-row it-state it-table it-week
    it-wrap key-field kind l1 l2 l3 l4 lead learned learning left lg-acts
    lg-cap lg-check lg-chip lg-chips lg-cols lg-controls lg-failed lg-foot
    lg-head lg-lines lg-ln lg-lv lg-made lg-mono lg-more lg-note lg-now
    lg-pat lg-pat-text lg-pats lg-pats-box lg-plv lg-prow lg-scope
    lg-search lg-seen lg-share lg-status lg-sum lg-tick lg-ticks lg-tok
    lg-tools lg-txt lg-vol lg-vol-top lg-well linkbtn live ln logs-page
    lopen-actions lopen-btn lrow-under lv-error lv-info lv-warning m
    maint-after maint-line matches menu meta-item meter meter-label mnt
    name narrow narrow-form neutral new no noise-head noise-table notice
    num occ-axis offer offers other-errors ov-below ov-context ov-controls
    ov-day ov-figs ov-handled ov-offnet ov-panel ov-waits page-head pair
    pair-found panel-foot pill pin price price-fields problem
    progress progress-label provenance pulse qr reason-field rec redacted
    related related-more related-offer restore-summary result review
    review-action review-aside review-bars review-body review-btn
    review-card review-crumb review-day review-done review-effect
    review-else review-evidence review-foot review-head review-hint
    review-intro review-lines review-mark review-open review-position
    review-prose review-side review-side-row review-title review-top
    review-type review-well review-where rows rule rule-problem rules
    rules-page run-errors runs s s1 s2 s3 said sample scopes secret
    secret-row section-head sent sentence settings-index settings-layout
    settings-main settings-nav setup setup-body setup-group setup-main
    setup-step setup-ways severity silent snippet stack stack-sm stale
    steps strict-limits strip strong suggested suggestion surface t
    t-error t-info t-mnt t-obs t-warning tag tagline tl-axis tl-bar
    tl-burst tl-col tl-cross tl-edge tl-grid tl-lab tl-mnt
    tl-more tl-names tl-net tl-note tl-now tl-pin tl-plot tl-readout
    tl-row tl-rows tl-sent tl-svc tl-tail tl-tick tl-track tl-vol
    token-once two type-critical type-error type-glyph type-observation
    type-warning verdict-head verdict-notes watch watch-head wh-cell
    wh-cells wh-grp wh-head wh-items wh-key wh-lab wh-lead wh-n wh-row
    wh-tail wh-today what when why wide-narrow wk wordmark worse z
  `
    .trim()
    .split(/\s+/),
  // What each page restated of a field, a select or a button, and the old
  // shared pieces the last screens still carried.
  "muted",
  "actions",
  "chosen",
  "iss-field",
  "iss-select",
  "wiz-choice",
  // The pane's Close before it was a round button.
  "close",
  // The sidebar, before the bar along the top.
  "sidebar",
  "nav",
  "jump",
  "masthead-jump",
  "hub-line",
  // Today before its panels: the head's tools, a line's chevron, the month's
  // gauge and the funnel's posts.
  "tools",
  "date",
  "turn",
  "gauge",
  "model-off",
  "flow",
  "node",
  "gone",
  "last",
  // The Issues page's own buttons and chips, before the shared ones.
  "iss-btn",
  "iss-chip",
  "iss-pair",
  // The timeline before its list and its lanes were one screen.
  "evl",
  "evl-axis",
  "evl-before",
  "evl-col",
  "evl-colcorner",
  "evl-colgrid",
  "evl-colname",
  "evl-cols",
  "evl-controls",
  "evl-count",
  "evl-cursor",
  "evl-grid",
  "evl-group",
  "evl-hint",
  "evl-host",
  "evl-hostname",
  "evl-hourline",
  "evl-hours",
  "evl-key",
  "evl-legend",
  "evl-lines",
  "evl-mark",
  "evl-name",
  "evl-near",
  "evl-near-name",
  "evl-needs",
  "evl-nothing",
  "evl-now",
  "evl-opened",
  "evl-panel",
  "evl-phone",
  "evl-picked",
  "evl-plot",
  "evl-rel",
  "evl-service",
  "evl-state",
  "evl-track",
  "evl-vmark",
  "evl-what",
  "evl-window",
  "evl-zoom",
  "evt",
  "evt-body",
  "evt-failed",
  "evt-foot",
  "evt-group-name",
  "evt-head",
  "evt-lede",
  "evt-more",
  "evt-name",
  "evt-none",
  "evt-now",
  "evt-pick",
  "evt-row",
  "evt-rows",
  "evt-service",
  "evt-steps",
  "evt-time",
  "evt-tools",
  "evt-top",
  "evt-views",
  "evt-where",
  "evt-wide",
  "hs-ax",
  "hs-col-name",
  "hs-fold",
  "hs-kind",
  "hs-wide",
  // A filter of the Logs page, before the shared chip.
  "logs-chip",
  // The two searches with a glass, before the shared field.
  "logs-field",
  "iss-search",
  // Tuning before its panels: a chip of its own, the lines over a list, and
  // a card with nothing beside it.
  "tu-chip",
  "tu-bar",
  "tu-whole",
  "tu-kv",
  "tu-tag",
  // Settings before its panels: the checks as one list of rows.
  "set-doctor",
  "set-flag",
  "set-fix",
  // A Save of its own at each form's foot.
  "save-bar",
  // The digests, setup and the consent page before their panels.
  "dg-none",
  "wiz-side",
  // A second copy of what `.sr` does, in the top bar.
  "next-read-words",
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
    // No lanes, so that a page landing on Today does not read them as
    // failed.
    "GET /api/sources/lanes": {
      body: { first_hour_ms: 0, hours: 24, lanes: [] },
    },
    "GET /api/maintenance": { body: { windows: [] } },
    // Unanswered unless a test answers it, so that the bar's own read
    // never overrides what a page reports.
    "GET /api/attention": { hang: true },
    "GET /api/suggestions": {
      body: { open: [], open_total: 0, recent: [], notes: [] },
    },
    "GET /api/quiet-hours": { body: { zone: "UTC", quiet_hours: [] } },
    // A week with no spot check, so that a page that shows one shows none.
    "GET /api/tuning/spot-checks": {
      body: { week_start_ms: 0, checks: [], checked: 0, missed: 0 },
    },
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
  first_read_ms?: number | null;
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
      first_read_ms: 0,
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
        first_read_ms: s.first_read_ms ?? 0,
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

// A list of selectors apart, the commas inside brackets left alone.
function selectorsOf(list: string): string[] {
  const found: string[] = [];
  let depth = 0;
  let from = 0;
  for (let i = 0; i <= list.length; i += 1) {
    const c = list[i];
    if (c === "(" || c === "[") depth += 1;
    if (c === ")" || c === "]") depth -= 1;
    if (i === list.length || (c === "," && depth === 0)) {
      found.push(list.slice(from, i).trim());
      from = i + 1;
    }
  }
  return found.filter((selector) => selector !== "");
}

// Every rule of a stylesheet as its selectors and body, the comments left out;
// a rule inside an at-rule is listed on its own.
export function rules(text: string): { selectors: string[]; body: string }[] {
  const plain = text.replace(/\/\*[\s\S]*?\*\//g, "");
  return [...plain.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map((m) => ({
    selectors: selectorsOf(m[1] ?? ""),
    body: m[2] ?? "",
  }));
}

// A stylesheet without each block that opens with the given prelude.
export function withoutBlocks(text: string, prelude: string): string {
  let out = text;
  for (let at = out.indexOf(prelude); at !== -1; at = out.indexOf(prelude)) {
    let depth = 0;
    let end = out.indexOf("{", at);
    do {
      if (out[end] === "{") depth += 1;
      if (out[end] === "}") depth -= 1;
      end += 1;
    } while (depth > 0 && end < out.length);
    out = out.slice(0, at) + out.slice(end);
  }
  return out;
}

// The bodies, joined, of every rule of the app's stylesheet that lists exactly
// this selector, whatever the window or the device: outside any `@media`.
export function ruleFor(selector: string): string {
  const plain = css.replace(/\/\*[\s\S]*?\*\//g, "");
  return rules(withoutBlocks(plain, "@media"))
    .filter((rule) => rule.selectors.includes(selector))
    .map((rule) => rule.body)
    .join("\n");
}

// How specific a selector is: its ids, its classes and their like, its tags.
// `:not()` and `:is()` count as the most specific of what they hold.
function specificity(selector: string): [number, number, number] {
  const total: [number, number, number] = [0, 0, 0];
  const add = (part: [number, number, number]) => {
    for (const i of [0, 1, 2] as const) total[i] += part[i];
  };
  const rest = selector.replace(
    /:(?:not|is)\(([^()]*)\)/g,
    (_, inside: string) => {
      const [most] = selectorsOf(inside)
        .map(specificity)
        .sort((a, b) => b[0] - a[0] || b[1] - a[1] || b[2] - a[2]);
      if (most !== undefined) add(most);
      return "";
    },
  );
  const count = (pattern: RegExp) => rest.match(pattern)?.length ?? 0;
  add([
    count(/#[\w-]+/g),
    count(/\.[\w-]+|\[[^\]]*\]|(?<!:):[\w-]+/g),
    count(/(?<![\w.#:[-])[a-z][\w-]*|::[\w-]+/g),
  ]);
  return total;
}

// The value a property takes on an element of the page by the app's
// stylesheet, outside any at-rule: of the rules that match it, the most
// specific one's, and of equals the last. A rule can say the right thing and
// still lose, which reading its body alone does not show.
export function winning(element: Element, property: string): string | null {
  let plain = css.replace(/\/\*[\s\S]*?\*\//g, "");
  for (const block of ["@media", "@supports", "@container", "@keyframes"]) {
    plain = withoutBlocks(plain, block);
  }
  const declared = new RegExp(`(?:^|[;\\s])${property}:\\s*([^;]+)`);
  let best: { at: [number, number, number]; value: string } | null = null;
  for (const rule of rules(plain)) {
    const value = declared.exec(rule.body)?.[1]?.trim();
    if (value === undefined) continue;
    // A face of a font is declared like a rule and matches nothing.
    if (rule.selectors.some((selector) => selector.startsWith("@"))) continue;
    for (const selector of rule.selectors) {
      if (selector.includes("::") || !element.matches(selector)) continue;
      const at = specificity(selector);
      const over =
        best === null
          ? 0
          : at[0] - best.at[0] || at[1] - best.at[1] || at[2] - best.at[2];
      if (over >= 0) best = { at, value };
    }
  }
  return best?.value ?? null;
}

// The rules of the app's stylesheet with a selector that matches, those inside
// an at-rule too.
export function rulesMatching(
  pattern: RegExp,
): { selectors: string[]; body: string }[] {
  return rules(css).filter((rule) =>
    rule.selectors.some((selector) => pattern.test(selector)),
  );
}

// The selectors of the stylesheet's rules that paint with an amber or a red
// and match an element here: what a quiet day must not have. A rule for what
// a pointer or the keyboard is on is passed over, since nothing rendered is
// in that state, and so is a step of an animation.
export function amberOrRedIn(root: ParentNode = document): string[] {
  const plain = css.replace(/\/\*[\s\S]*?\*\//g, "");
  const found = new Set<string>();
  for (const [, list, body] of plain.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    if (!/var\(--(amber|red)[\w-]*\)/.test(body ?? "")) continue;
    for (const selector of selectorsOf(list ?? "")) {
      if (/^(from|to|[\d.]+%)$/.test(selector)) continue;
      if (/:(hover|active|focus|focus-visible|focus-within)\b/.test(selector))
        continue;
      // What a pseudo-element is drawn on is the element itself.
      const subject = selector.replace(/::[\w-]+/g, "");
      if (root.querySelector(subject) !== null) found.add(selector);
    }
  }
  return [...found];
}
