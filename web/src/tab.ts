import { createContext } from "preact";

import type { RunTiming } from "./run";

// What needs attention, as the shell knows it, so that a page's tab title can
// carry the count without every page being told it.
export const NeedsContext = createContext<number | undefined>(undefined);

export function tabTitle(title: string, needs: number | undefined): string {
  const count = needs !== undefined && needs > 0 ? `(${String(needs)}) ` : "";
  return `${count}${title} · Panoptes`;
}

export function faviconHref(
  needs: number,
  kind: "svg" | "ico" = "svg",
): string {
  return needs > 0 ? `/favicon-attention.${kind}` : `/favicon.${kind}`;
}

// When the hub last read and will next read, as the shell knows it, so that a
// page can read again after each of the hub's reads.
export const RunContext = createContext<RunTiming | undefined>(undefined);

// The count on an installed app's icon, where the browser has the Badging
// API; a browser without it, or one that refuses, is left as it is.
export type Badging = {
  setAppBadge?: (contents: number) => Promise<void>;
  clearAppBadge?: () => Promise<void>;
};

export function setBadge(needs: number, nav: Badging = navigator): void {
  try {
    const done = needs > 0 ? nav.setAppBadge?.(needs) : nav.clearAppBadge?.();
    done?.catch(() => undefined);
  } catch {
    // Some browsers throw when the page is not an installed app.
  }
}
