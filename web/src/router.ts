import {
  h,
  type AnchorHTMLAttributes,
  type ComponentChildren,
  type JSX,
  type TargetedFocusEvent,
  type TargetedMouseEvent,
  type TargetedPointerEvent,
} from "preact";
import { useEffect, useState } from "preact/hooks";

import { aheadOn } from "./ahead";

// pushState fires no event of its own, so navigate announces the change.
const CHANGED = "panoptes:navigate";

function current(): string {
  return window.location.pathname;
}

function address(): string {
  const { pathname, search, hash } = window.location;
  return pathname + search + hash;
}

// Re-renders on every change of address, the query and the hash included.
function useAddress(): string {
  const [where, setWhere] = useState(address);
  useEffect(() => {
    const update = () => {
      setWhere(address());
    };
    // Preact may run the cleanup after the next paint, when the global is
    // already gone with the page, so it keeps the window it subscribed to.
    const page = window;
    page.addEventListener("popstate", update);
    page.addEventListener(CHANGED, update);
    // The address may have changed between the first render and this effect.
    update();
    return () => {
      page.removeEventListener("popstate", update);
      page.removeEventListener(CHANGED, update);
    };
  }, []);
  return where;
}

export function usePath(): string {
  useAddress();
  return current();
}

export function useQuery(): URLSearchParams {
  useAddress();
  return new URLSearchParams(window.location.search);
}

export function navigate(
  path: string,
  opts: { replace?: boolean; state?: unknown } = {},
): void {
  const before = current();
  const state = opts.state ?? null;
  if (opts.replace === true) {
    window.history.replaceState(state, "", path);
  } else {
    window.history.pushState(state, "", path);
  }
  // A new page starts at its top, as after a load; a new query keeps the reader's place.
  if (current() !== before) window.scrollTo(0, 0);
  window.dispatchEvent(new Event(CHANGED));
}

type LinkProps = Omit<AnchorHTMLAttributes, "href"> & {
  href: string;
  class?: string;
  children: ComponentChildren;
  // Kept with the page the link opens, for that page to read.
  state?: unknown;
};

export function Link(props: LinkProps): JSX.Element {
  const {
    onClick,
    state,
    onPointerEnter,
    onPointerLeave,
    onPointerDown,
    onFocus,
    ...rest
  } = props;
  // The page the link opens is read ahead of the click.
  const ahead = aheadOn(props.href);
  return h("a", {
    ...rest,
    onPointerEnter: (event: TargetedPointerEvent<HTMLAnchorElement>) => {
      onPointerEnter?.(event);
      ahead.onPointerEnter(event);
    },
    onPointerLeave: (event: TargetedPointerEvent<HTMLAnchorElement>) => {
      onPointerLeave?.(event);
      ahead.onPointerLeave();
    },
    onPointerDown: (event: TargetedPointerEvent<HTMLAnchorElement>) => {
      onPointerDown?.(event);
      ahead.onPointerDown(event);
    },
    onFocus: (event: TargetedFocusEvent<HTMLAnchorElement>) => {
      onFocus?.(event);
      ahead.onFocus();
    },
    onClick: (event: TargetedMouseEvent<HTMLAnchorElement>) => {
      onClick?.(event);
      // A modified or middle click opens a tab or a window, as on any link,
      // and so do a download and a link to another window.
      if (
        event.defaultPrevented ||
        props.download !== undefined ||
        (props.target !== undefined && props.target !== "_self") ||
        event.button !== 0 ||
        event.metaKey ||
        event.ctrlKey ||
        event.shiftKey ||
        event.altKey
      ) {
        return;
      }
      event.preventDefault();
      if (props.href !== address()) navigate(props.href, { state });
    },
  });
}

function segments(path: string): string[] {
  return path.split("/").filter((part) => part !== "");
}

export function match(
  pattern: string,
  path: string,
): Record<string, string> | null {
  const want = segments(pattern);
  const have = segments(path);
  if (want.length !== have.length) return null;
  const params: Record<string, string> = {};
  for (const [index, part] of want.entries()) {
    const given = have[index] ?? "";
    if (part.startsWith(":")) {
      try {
        params[part.slice(1)] = decodeURIComponent(given);
      } catch {
        return null;
      }
    } else if (part !== given) {
      return null;
    }
  }
  return params;
}
