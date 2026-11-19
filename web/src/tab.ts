import { createContext } from "preact";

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
