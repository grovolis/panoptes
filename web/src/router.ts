import {
  h,
  type AnchorHTMLAttributes,
  type ComponentChildren,
  type JSX,
  type TargetedMouseEvent,
} from "preact";
import { useEffect, useState } from "preact/hooks";

// pushState fires no event of its own, so navigate announces the change.
const CHANGED = "panoptes:navigate";

function current(): string {
  return window.location.pathname;
}

export function usePath(): string {
  const [path, setPath] = useState(current);
  useEffect(() => {
    const update = () => {
      setPath(current());
    };
    window.addEventListener("popstate", update);
    window.addEventListener(CHANGED, update);
    // The address may have changed between the first render and this effect.
    update();
    return () => {
      window.removeEventListener("popstate", update);
      window.removeEventListener(CHANGED, update);
    };
  }, []);
  return path;
}

export function navigate(path: string, opts: { replace?: boolean } = {}): void {
  if (opts.replace === true) {
    window.history.replaceState(null, "", path);
  } else {
    window.history.pushState(null, "", path);
  }
  window.dispatchEvent(new Event(CHANGED));
}

type LinkProps = Omit<AnchorHTMLAttributes, "href"> & {
  href: string;
  class?: string;
  children: ComponentChildren;
};

export function Link(props: LinkProps): JSX.Element {
  const { onClick, ...rest } = props;
  return h("a", {
    ...rest,
    onClick: (event: TargetedMouseEvent<HTMLAnchorElement>) => {
      onClick?.(event);
      // A modified or middle click opens a tab or a window, as on any link.
      if (
        event.defaultPrevented ||
        event.button !== 0 ||
        event.metaKey ||
        event.ctrlKey ||
        event.shiftKey ||
        event.altKey
      ) {
        return;
      }
      event.preventDefault();
      if (props.href !== current()) navigate(props.href);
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
