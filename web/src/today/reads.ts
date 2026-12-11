import { useEffect, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { midnight } from "../format";
import { kept, keptWhen, prefetch, readKept } from "../kept";
import type { RunTiming } from "../run";
import { messageOf } from "../ui";
import { type DashboardBody, type IssueDetail, thingsOf } from "./model";

export type Loaded = { body: DashboardBody; at: number };

// The day's figures are of today where the page is, from its midnight.
export function dashboardPath(): string {
  return `/api/dashboard?day_start_ms=${String(midnight(Date.now()))}`;
}

// The dashboard this session last read, with when it was read.
function keptLoaded(path: string): Loaded | null {
  const body = kept<DashboardBody>(path);
  const at = keptWhen(path);
  return body === undefined || at === undefined ? null : { body, at };
}

// What the page reads beside the dashboard: some only when something needs
// the owner, the rest whenever anything is watched.
export const BESIDE = {
  needs: "/api/issues/problems?tab=needs&limit=50",
  stories: "/api/stories",
  ongoing: "/api/issues/problems?tab=ongoing&limit=5",
  handled: "/api/handled",
  lanes: "/api/sources/lanes?hours=24",
  trouble: "/api/issues/trouble?hours=24",
  timeline: "/api/timeline?hours=24",
  spend: "/api/settings/spend",
  suggestions: "/api/suggestions",
} as const;

function besideOf(body: DashboardBody): string[] {
  const state = body.verdict.state;
  if (state === "empty") return [];
  const { needs, stories, ...always } = BESIDE;
  return [
    ...(state === "attention" ? [needs, stories] : []),
    ...Object.values(always),
  ];
}

// Reads Today ahead, one read after another: the dashboard, then what its
// verdict says the page will read beside it.
export async function readTodayAhead(): Promise<void> {
  const path = dashboardPath();
  await prefetch(path);
  const body = kept<DashboardBody>(path);
  if (body === undefined) return;
  for (const beside of besideOf(body)) await prefetch(beside);
}

// How long a read may take before it is given up, so that a hub that has
// stopped answering cannot hold back every later refresh.
const READ_TIMEOUT_MS = 15_000;
// The page's own clock, so that ages and the stale note move on even while
// no read is answered.
const TICK_MS = 15_000;
// The hub writes its next run only once a pass has finished, so the page
// looks again shortly after the time it was given, and then on a short beat
// while that time is still past, a limited number of times.
const AFTER_DUE_MS = 5_000;
const RETRY_MS = 15_000;
const MAX_RETRIES = 8;

// Reads the dashboard now, every interval and whenever the window comes back
// into focus, keeping the last answer while a refresh fails.
export function useDashboard(
  onNeeds: (n: number) => void,
  onRun: (t: RunTiming) => void,
) {
  // The last answer of this session, kept with the time it was read, so that
  // the page says how old it is until the fresh one comes.
  const [loaded, setLoaded] = useState<Loaded | null>(() =>
    keptLoaded(dashboardPath()),
  );
  const [error, setError] = useState<string | null>(null);
  const [now, setNow] = useState(Date.now);
  const busy = useRef(false);
  const live = useRef(true);
  const reading = useRef<AbortController | null>(null);
  // Counts the reads after the first, so that what is read beside the
  // dashboard is read again with each of them.
  const [round, setRound] = useState(0);
  const started = useRef(false);
  // Counts the reads that have ended, answered or not, so that the follow-up
  // read is planned again after each.
  const [settled, setSettled] = useState(0);
  const retries = useRef(0);

  async function load() {
    if (busy.current) return;
    busy.current = true;
    if (started.current) setRound((n) => n + 1);
    started.current = true;
    const controller = new AbortController();
    reading.current = controller;
    const timer = window.setTimeout(() => {
      controller.abort();
    }, READ_TIMEOUT_MS);
    try {
      const path = dashboardPath();
      const body = await readKept<DashboardBody>(path, controller.signal);
      const fresh = { body, at: Date.now() };
      if (!live.current) return;
      setLoaded(fresh);
      setError(null);
      onNeeds(thingsOf(body.verdict));
      onRun({
        lastMs: body.verdict.last_run_ms,
        nextMs: body.verdict.next_run_ms,
        intervalS: body.interval_seconds,
      });
    } catch (caught) {
      if (live.current) {
        setError(
          controller.signal.aborted
            ? "The hub did not answer in time."
            : messageOf(caught),
        );
      }
    } finally {
      window.clearTimeout(timer);
      busy.current = false;
      reading.current = null;
      if (live.current) {
        setNow(Date.now());
        setSettled((n) => n + 1);
      }
    }
  }

  useEffect(() => {
    live.current = true;
    void load();
    const onFocus = () => {
      void load();
    };
    window.addEventListener("focus", onFocus);
    const tick = window.setInterval(() => {
      setNow(Date.now());
    }, TICK_MS);
    return () => {
      live.current = false;
      reading.current?.abort();
      window.removeEventListener("focus", onFocus);
      window.clearInterval(tick);
    };
  }, []);

  const interval = loaded?.body.interval_seconds;
  useEffect(() => {
    if (interval === undefined) return;
    const timer = window.setInterval(() => {
      void load();
    }, interval * 1000);
    return () => {
      window.clearInterval(timer);
    };
  }, [interval]);

  const nextRun = loaded?.body.verdict.next_run_ms ?? null;
  useEffect(() => {
    if (nextRun === null) return;
    const left = nextRun - Date.now();
    let delay: number;
    if (left > 0) {
      retries.current = 0;
      delay = left + AFTER_DUE_MS;
    } else {
      if (retries.current >= MAX_RETRIES) return;
      retries.current += 1;
      delay = RETRY_MS;
    }
    const timer = window.setTimeout(() => {
      void load();
    }, delay);
    return () => {
      window.clearTimeout(timer);
    };
  }, [nextRun, settled]);

  return { loaded, error, now, load, round };
}

export type Beside<T> = { body: T | null; failed: boolean };

// A read made beside the dashboard, so that the verdict never waits for it,
// and again with each of the dashboard's reads and whenever `refresh` moves.
// A failed read keeps what was shown; `failed` says the last one was not
// answered. No path, no read.
export function useBeside<T>(
  path: string | null,
  refresh: unknown = null,
  // The address the read will likely have while its own is not yet known,
  // whose kept answer is drawn meanwhile.
  likely: string | null = null,
): Beside<T> {
  const [read, setRead] = useState<{ path: string; body: T } | null>(null);
  const [failedFor, setFailedFor] = useState<string | null>(null);
  useEffect(() => {
    if (path === null) return;
    const controller = new AbortController();
    // A read cut short by leaving the page, or by a newer read, is no failure.
    let left = false;
    const timer = window.setTimeout(() => {
      controller.abort();
    }, READ_TIMEOUT_MS);
    readKept<T>(path, controller.signal)
      .then(
        (body) => {
          if (left) return;
          setRead({ path, body });
          setFailedFor(null);
        },
        () => {
          if (!left) setFailedFor(path);
        },
      )
      .finally(() => {
        window.clearTimeout(timer);
      });
    return () => {
      left = true;
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [path, refresh]);
  const shown = path ?? likely;
  return {
    body:
      read !== null && read.path === path
        ? read.body
        : shown === null
          ? null
          : (kept<T>(shown) ?? null),
    failed: path !== null && failedFor === path,
  };
}

// Notes that the owner is looking now and answers when they looked before
// this visit: `since` is null where they never did, or the hub could not say.
export function useLooked(): { known: boolean; since: number | null } {
  const [looked, setLooked] = useState<{ since: number | null } | null>(null);
  useEffect(() => {
    let left = false;
    api<{ since_ms: number | null }>("POST", "/api/issues/looked").then(
      (body) => {
        if (!left) setLooked({ since: body.since_ms });
      },
      () => {
        if (!left) setLooked({ since: null });
      },
    );
    return () => {
      left = true;
    };
  }, []);
  return { known: looked !== null, since: looked?.since ?? null };
}

// Each block's lead issue in full, for its next step, its details for an
// agent and what changed on its stream; read again with each refresh. One
// that cannot be read leaves its block with what the row gave.
export function useDetails(
  ids: number[],
  refresh: unknown,
): Map<number, IssueDetail> {
  const wanted = ids.join(",");
  const [found, setFound] = useState(() => {
    const from = new Map<number, IssueDetail>();
    for (const id of ids) {
      const detail = kept<IssueDetail>(`/api/issues/${String(id)}`);
      if (detail !== undefined) from.set(id, detail);
    }
    return from;
  });
  useEffect(() => {
    if (wanted === "") return;
    const controller = new AbortController();
    let left = false;
    for (const id of wanted.split(",")) {
      readKept<IssueDetail>(`/api/issues/${id}`, controller.signal).then(
        (detail) => {
          if (left) return;
          setFound((was) => new Map(was).set(Number(id), detail));
        },
        () => undefined,
      );
    }
    return () => {
      left = true;
      controller.abort();
    };
  }, [wanted, refresh]);
  return found;
}
