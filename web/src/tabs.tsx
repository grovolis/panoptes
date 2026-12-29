// Apart from the shared pieces, since Issues alone has tabs and those pieces
// are in every first load.
import { useEffect, useLayoutEffect, useRef, useState } from "preact/hooks";

import { count } from "./format";
import { Link } from "./router";

export type Tab = {
  href: string;
  label: string;
  count?: number;
  // The count is of what needs the owner, and is set on the amber.
  hot?: boolean;
};

// The width of the fade at an edge of a row of tabs that goes on, as the
// stylesheet draws it; a tab under it is not counted as in view.
const FADE = 32;

type More = "before" | "after" | "both" | undefined;

// At which edge a row that scrolls sideways has more to show, followed as it
// scrolls and as the window changes.
function useMore(row: { current: HTMLElement | null }): {
  edge: More;
  measure: () => void;
} {
  const [edge, setEdge] = useState<More>(undefined);
  function measure() {
    const nav = row.current;
    if (nav === null) return;
    const before = nav.scrollLeft > 1;
    const after = nav.scrollLeft + nav.clientWidth < nav.scrollWidth - 1;
    setEdge(
      before && after
        ? "both"
        : before
          ? "before"
          : after
            ? "after"
            : undefined,
    );
  }
  useLayoutEffect(measure, []);
  useEffect(() => {
    window.addEventListener("resize", measure);
    return () => {
      window.removeEventListener("resize", measure);
    };
  }, []);
  return { edge, measure };
}

// The parts of a page, each at its own address, so that one can be linked to
// and the back button moves between them.
export function Tabs(props: { label: string; tabs: Tab[]; current: string }) {
  const row = useRef<HTMLElement>(null);
  const more = useMore(row);

  // Moved by hand rather than with scrollIntoView, which would scroll the page
  // up or down to the tabs as well.
  useLayoutEffect(() => {
    const nav = row.current;
    if (nav === null) return;
    const tab = nav.querySelector('[aria-current="page"]');
    if (tab === null) return;
    const room = nav.getBoundingClientRect();
    const box = tab.getBoundingClientRect();
    const end = nav.scrollWidth - nav.clientWidth;
    const fadeBefore = nav.scrollLeft > 0 ? FADE : 0;
    const fadeAfter = nav.scrollLeft < end ? FADE : 0;
    if (
      box.left >= room.left + fadeBefore &&
      box.right <= room.right - fadeAfter
    ) {
      return;
    }
    const by = box.left + box.width / 2 - (room.left + room.width / 2);
    nav.scrollLeft = Math.min(end, Math.max(0, nav.scrollLeft + by));
    more.measure();
  }, [props.current]);

  return (
    <nav
      class="tabs"
      aria-label={props.label}
      ref={row}
      data-more={more.edge}
      onScroll={more.measure}
    >
      {props.tabs.map((tab) => (
        <Link
          key={tab.href}
          href={tab.href}
          aria-current={tab.href === props.current ? "page" : undefined}
        >
          {tab.label}
          {tab.count !== undefined && (
            <span class={tab.hot === true && tab.count > 0 ? "n hot" : "n"}>
              {count(tab.count)}
            </span>
          )}
        </Link>
      ))}
    </nav>
  );
}
