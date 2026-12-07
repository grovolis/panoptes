import { useEffect, useState } from "preact/hooks";

// Not every browser the tests stand in for has matchMedia.
function list(query: string): MediaQueryList | null {
  return typeof window.matchMedia === "function"
    ? window.matchMedia(query)
    : null;
}

export function matches(query: string): boolean {
  return list(query)?.matches ?? false;
}

// Whether the window matches a media query, followed as the window changes.
// For what is rendered or not by the window's size; what only looks different
// belongs to the stylesheet.
export function useMedia(query: string): boolean {
  const [matched, setMatched] = useState(() => matches(query));
  useEffect(() => {
    const media = list(query);
    if (media === null) return;
    const change = () => {
      setMatched(media.matches);
    };
    // The window may have changed between the first render and this effect.
    change();
    media.addEventListener("change", change);
    return () => {
      media.removeEventListener("change", change);
    };
  }, [query]);
  return matched;
}
