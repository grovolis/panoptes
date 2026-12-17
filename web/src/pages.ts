import { useEffect, useState } from "preact/hooks";

import { match } from "./router";

// The pages built apart from the frame, so that the first load carries only
// the frame, Today and what every page shares. Each is loaded the first time
// it is drawn or read ahead, and the service worker keeps it after that.

export type Code<M> = {
  load: () => Promise<M>;
  // The page's module once it is in, so that drawing it needs no wait.
  loaded: () => M | null;
};

function code<M>(load: () => Promise<M>): Code<M> {
  let module: M | null = null;
  let loading: Promise<M> | null = null;
  return {
    load: () => {
      loading ??= load().then(
        (found) => {
          module = found;
          return found;
        },
        (error: unknown) => {
          // A failed load, as when the hub was upgraded under an open tab, is
          // tried again the next time rather than kept as failed.
          loading = null;
          throw error;
        },
      );
      return loading;
    },
    loaded: () => module,
  };
}

export const ISSUES = code(() => import("./issues/page"));
export const REVIEW = code(() => import("./issues/review"));
export const HOSTS = code(() => import("./hosts/page"));
export const TIMELINE = code(() => import("./timeline/page"));
export const LOGS = code(() => import("./logs/logs"));
export const DIGESTS = code(() => import("./digests/pages"));
export const TUNING = code(() => import("./tuning/page"));
export const SETTINGS = code(() => import("./settings/pages"));
export const SETUP = code(() => import("./setup/wizard"));
export const SIGN_IN = code(() => import("./auth/sign-in"));
export const CONNECT = code(() => import("./auth/connect"));

const BY_ROOT: Record<string, Code<unknown>> = {
  issues: ISSUES,
  hosts: HOSTS,
  timeline: TIMELINE,
  logs: LOGS,
  digests: DIGESTS,
  tuning: TUNING,
  settings: SETTINGS,
  // The pages that moved, whose redirects need no code of their own.
  learning: TUNING,
  "ignore-rules": TUNING,
};

// The code of the page at an address of the app's own, or null for Today and
// for an address that is not the app's.
export function codeOf(href: string): Code<unknown> | null {
  if (!href.startsWith("/") || href.startsWith("//")) return null;
  const path = href.split(/[?#]/)[0] ?? "/";
  if (match("/issues/review", path) !== null) return REVIEW;
  if (match("/connect", path) !== null) return CONNECT;
  const root = path.split("/")[1] ?? "";
  return Object.hasOwn(BY_ROOT, root) ? (BY_ROOT[root] ?? null) : null;
}

// Whether the code of these pages is in; asks for what is not and draws
// again once it is.
export function useCode(needs: Code<unknown>[]): boolean {
  const ready = needs.every((page) => page.loaded() !== null);
  const [, arrived] = useState(0);
  useEffect(() => {
    if (ready) return;
    let gone = false;
    void Promise.all(needs.map((page) => page.load())).then(
      () => {
        if (!gone) arrived((n) => n + 1);
      },
      // The page stays as it was; the next address, or a reload, tries again.
      () => undefined,
    );
    return () => {
      gone = true;
    };
  });
  return ready;
}
