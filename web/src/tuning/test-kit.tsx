import { render } from "@testing-library/preact";

import { App } from "../app";
import { signedInRoutes, stubApi, type Reply } from "../test-helpers";

export const HOUR = 3_600_000;
export const DAY = 24 * HOUR;

type Routes = Parameters<typeof stubApi>[0];

// What the page reads of its own on every tab: the counts, with what the
// rules took today.
export function summary(
  counts: Record<string, number> = {},
  today: { candidates: number; ignored: number } = {
    candidates: 0,
    ignored: 0,
  },
): Reply {
  return {
    body: {
      counts: {
        suggestions: 0,
        facts: 0,
        rules: 0,
        severity: 0,
        quiet_hours: 0,
        routines: 0,
        watches: 0,
        ...counts,
      },
      today,
    },
  };
}

// What the Learning tab reads of how well Panoptes judged, for a hub that
// has sent no alert.
export function scorecard(overrides: Record<string, unknown> = {}): Reply {
  return {
    body: {
      days: 30,
      kept_days: 90,
      alerts: 0,
      needed: 0,
      quietened: 0,
      cleared: 0,
      raised: 0,
      weeks: [],
      services: [],
      ...overrides,
    },
  };
}

// The whole app, signed in, at one of the page's addresses.
export function openAt(path: string, routes: Routes = {}) {
  const fetched = stubApi(
    signedInRoutes({
      "GET /api/tuning": summary(),
      "GET /api/diagnostics/noise": { body: { days: 30, sources: [] } },
      "GET /api/tuning/scorecard": scorecard(),
      "GET /api/tuning/ledger": { body: { entries: [], total: 0 } },
      ...routes,
    }),
  );
  window.history.replaceState(null, "", path);
  render(<App />);
  return fetched;
}

export function toast(): HTMLElement {
  const found = document.querySelector<HTMLElement>(".toaster .toast");
  if (found === null) throw new Error("No toast is shown");
  return found;
}

// The row of a table that holds these words.
export function rowOf(cell: HTMLElement): HTMLElement {
  const row = cell.closest("tr");
  if (row === null) throw new Error("Not in a row");
  return row;
}
