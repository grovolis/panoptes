import { useLayoutEffect, useRef, useState } from "preact/hooks";

import { useMedia } from "./media";

// The width under which the stylesheet lays the pane over the list.
const OVER = "(max-width: 1180px)";

// A split view's list has the window to itself until a row is chosen, and
// narrows for the pane beside it. Each time the pane opens or closes the
// rows reflow, so the row the owner was at is brought back into view. The
// focus stays in the list, so a screen reader is told that the pane opened.
// Laid over the list the pane takes the focus itself and the list keeps its
// width, so neither is needed. Returns the words for a polite live region.
export function useBeside(
  open: boolean,
  label: string,
  row: () => Element | null,
): string {
  const over = useMedia(OVER);
  const was = useRef(open);
  const [told, setTold] = useState("");
  useLayoutEffect(() => {
    if (was.current === open) return;
    was.current = open;
    setTold(
      open && !over
        ? `${label} is open beside the list. Escape closes it.`
        : "",
    );
    if (over) return;
    const at = row();
    // jsdom has no layout, and so nothing to scroll.
    if (at !== null && typeof at.scrollIntoView === "function") {
      at.scrollIntoView({ block: "nearest" });
    }
  });
  return told;
}
